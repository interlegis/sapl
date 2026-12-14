import os
import re

from django.db import migrations, models

# Converte Dispositivo.ordem e Dispositivo.ordem_bloco_atualizador de inteiro
# para chave fracionária (sapl.compilacao.ordem). Cada inteiro vira 'f' + 6
# dígitos base 62: mesma largura, então a ordem das strings é a ordem numérica
# e nada muda de posição. ordem_bloco_atualizador = 0 (fora de bloco) vira '',
# que continua ordenando antes de qualquer chave. As colunas passam a usar
# COLLATE "C": com a collation pt_BR do banco, maiúsculas e minúsculas não
# seguem a ordem dos bytes. As duas colunas mudam no mesmo ALTER TABLE, que
# reescreve a tabela uma única vez.
#
# O AlterField do Django não pode tocar o banco: geraria USING ordem::varchar,
# e '10000' < '2000'.
#
# O ALTER reescreve a tabela e reconstrói os índices sob ACCESS EXCLUSIVE; o
# custo cresce com o tamanho da tabela. Em instalações que rodam o migrate na
# inicialização do container (start.sh), o statement_timeout faz o PostgreSQL
# abortar antes que o container seja reiniciado com o ALTER ainda em curso:
# sem ele, o backend seguiria reescrevendo com o lock tomado e o migrate
# seguinte ficaria preso atrás dele. Se o limite estourar, rodar o migrate
# manualmente com SAPL_ORDEM_STATEMENT_TIMEOUT maior (ex.: '0', sem limite).
STATEMENT_TIMEOUT = os.environ.get('SAPL_ORDEM_STATEMENT_TIMEOUT', '120s')
if not re.fullmatch(r'\d+(ms|s|min|h)?', STATEMENT_TIMEOUT):
    raise ValueError(
        'SAPL_ORDEM_STATEMENT_TIMEOUT inválido: %r (ex.: 120s, 5min, 0)'
        % STATEMENT_TIMEOUT)

_DIGITOS = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'

# LANGUAGE sql sem laço, para o PostgreSQL embutir a função no ALTER.
CREATE_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION sapl_ordem_key(n bigint) RETURNS text
LANGUAGE sql IMMUTABLE STRICT AS $$
SELECT 'f'
""" + ''.join(
    "  || substr('%s', (n / %d %% 62)::int + 1, 1)\n" % (_DIGITOS, 62 ** i)
    for i in range(5, -1, -1)) + """$$;
"""

DROP_FUNCTION_SQL = 'DROP FUNCTION IF EXISTS sapl_ordem_key(bigint);'

# Os nomes das constraints variam entre bancos criados em épocas diferentes:
# os CHECK (>= 0) são localizados pela coluna, não pelo nome.
_CHECKS_DAS_COLUNAS = """
  SELECT c.conname
    FROM pg_constraint c
    JOIN pg_attribute a
      ON a.attrelid = c.conrelid
     AND a.attname IN ('ordem', 'ordem_bloco_atualizador')
   WHERE c.conrelid = 'compilacao_dispositivo'::regclass
     AND c.contype = 'c'
     AND c.conkey = ARRAY[a.attnum]
"""

FORWARD_SQL = """
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '""" + STATEMENT_TIMEOUT + """';

DO $$
DECLARE r record;
BEGIN
  FOR r IN """ + _CHECKS_DAS_COLUNAS + """ LOOP
    EXECUTE format('ALTER TABLE compilacao_dispositivo DROP CONSTRAINT %I',
                   r.conname);
  END LOOP;
END $$;

ALTER TABLE compilacao_dispositivo
  ALTER COLUMN ordem DROP DEFAULT,
  ALTER COLUMN ordem TYPE varchar(255) COLLATE "C"
    USING sapl_ordem_key(ordem),
  ALTER COLUMN ordem_bloco_atualizador DROP DEFAULT,
  ALTER COLUMN ordem_bloco_atualizador TYPE varchar(255) COLLATE "C"
    USING CASE WHEN ordem_bloco_atualizador = 0 THEN ''
               ELSE sapl_ordem_key(ordem_bloco_atualizador) END;
"""

# Chaves fracionárias não voltam a ser inteiros: a volta numera de novo, em
# colunas novas que substituem as antigas. ordem: row_number() * 1000 por
# texto. ordem_bloco_atualizador: dense_rank() * 1000 na tabela toda, que
# preserva a ordem (e os empates) dentro de qualquer bloco; '' volta a 0.
REVERSE_SQL = """
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '""" + STATEMENT_TIMEOUT + """';

ALTER TABLE compilacao_dispositivo
  ADD COLUMN ordem_int integer,
  ADD COLUMN ordem_bloco_atualizador_int integer;

UPDATE compilacao_dispositivo d
   SET ordem_int = n.pos * 1000,
       ordem_bloco_atualizador_int = n.pos_bloco
  FROM (SELECT id,
               row_number() OVER (PARTITION BY ta_id
                                  ORDER BY ordem COLLATE "C") AS pos,
               CASE WHEN ordem_bloco_atualizador = '' THEN 0
                    ELSE dense_rank() OVER (
                        ORDER BY ordem_bloco_atualizador COLLATE "C") * 1000
               END AS pos_bloco
          FROM compilacao_dispositivo) n
 WHERE d.id = n.id;

-- O UPDATE enfileira as verificações das FKs (DEFERRABLE INITIALLY DEFERRED);
-- com eventos pendentes, o PostgreSQL 9.6 recusa o ALTER TABLE.
SET CONSTRAINTS ALL IMMEDIATE;
SET CONSTRAINTS ALL DEFERRED;

ALTER TABLE compilacao_dispositivo
  DROP COLUMN ordem,
  DROP COLUMN ordem_bloco_atualizador;
ALTER TABLE compilacao_dispositivo
  RENAME COLUMN ordem_int TO ordem;
ALTER TABLE compilacao_dispositivo
  RENAME COLUMN ordem_bloco_atualizador_int TO ordem_bloco_atualizador;
ALTER TABLE compilacao_dispositivo
  ALTER COLUMN ordem SET NOT NULL,
  ALTER COLUMN ordem SET DEFAULT 0,
  ALTER COLUMN ordem_bloco_atualizador SET NOT NULL,
  ALTER COLUMN ordem_bloco_atualizador SET DEFAULT 0,
  ADD CONSTRAINT compilacao_dispositivo_ordem_check CHECK (ordem >= 0),
  ADD CONSTRAINT compilacao_dispositivo_ordem_bloco_atualizador_check
      CHECK (ordem_bloco_atualizador >= 0),
  ADD CONSTRAINT compilacao_dispositivo_ta_id_ordem_f4a937d8_uniq
      UNIQUE (ta_id, ordem);
"""


class Migration(migrations.Migration):

    dependencies = [
        ('compilacao', '0019_auto_20220630_1420'),
    ]

    operations = [
        migrations.RunSQL(CREATE_FUNCTION_SQL, DROP_FUNCTION_SQL),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FORWARD_SQL, REVERSE_SQL),
            ],
            state_operations=[
                migrations.AlterField(
                    model_name='dispositivo',
                    name='ordem',
                    field=models.CharField(
                        max_length=255,
                        verbose_name='Ordem de Renderização'),
                ),
                migrations.AlterField(
                    model_name='dispositivo',
                    name='ordem_bloco_atualizador',
                    field=models.CharField(
                        blank=True, default='', max_length=255,
                        verbose_name='Ordem de Renderização no Bloco '
                                     'Atualizador'),
                ),
            ],
        ),
        migrations.RunSQL(DROP_FUNCTION_SQL, CREATE_FUNCTION_SQL),
    ]

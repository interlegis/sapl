# Ordem dos dispositivos da compilação

`Dispositivo.ordem` e `Dispositivo.ordem_bloco_atualizador` são chaves
fracionárias (`sapl/compilacao/ordem.py`), não inteiros. Entre duas chaves
sempre existe outra, então incluir um dispositivo grava só a linha nova, sem
deslocar os seguintes.

As chaves são strings comparadas byte a byte (as colunas usam `COLLATE "C"`).
A migração `compilacao.0020` converte cada inteiro antigo em `'f'` + 6 dígitos
base 62 (`0-9A-Za-z`), o que preserva a ordem. `ordem_bloco_atualizador = 0`
(fora de bloco) vira `''`.

Para converter valores à mão (inteiro ⇄ chave, chave entre dois vizinhos),
abra [`calculadora-ordem.html`](calculadora-ordem.html) no navegador.

## Nota da versão

### API: `ordem` passa a ser texto

Em `/api/compilacao/dispositivo/`, `ordem` e `ordem_bloco_atualizador` agora
são strings e ficam somente leitura. Um dispositivo criado pela API vai para o
fim do texto.

Os filtros de intervalo (`ordem__gt`, `ordem__gte`, `ordem__lt`,
`ordem__lte`) passam a recusar números com 400: comparado como texto, um número
daria resultado errado sem erro. Eles aceitam o valor de `ordem` de um
dispositivo:

| consulta                      | antes                  | agora                  |
|-------------------------------|------------------------|------------------------|
| `?ta=X&ordem__gt=1000`        | todos menos o primeiro | 400                    |
| `?ta=X&ordem__lte=5000`       | os 5 primeiros         | 400                    |
| `?ta=X&ordem__gt=f0000G8`     | —                      | os seguintes à chave   |
| `?ta=X&o=ordem`               | ordem certa            | ordem certa            |

Para ordenar, use `o=ordem` (ou `o=-ordem`) ou compare `ordem` como texto,
byte a byte. Subtrair (`a.ordem - b.ordem`) não funciona mais, e
`localeCompare` também não, porque não segue a ordem dos bytes.

### Migração 0020: tempo limite

A migração reescreve `compilacao_dispositivo` e reconstrói seus índices sob
`ACCESS EXCLUSIVE`. O tempo cresce com o tamanho da tabela. Para não segurar o
lock indefinidamente, ela roda com `lock_timeout = 10s` e `statement_timeout`
definido por `SAPL_ORDEM_STATEMENT_TIMEOUT` (padrão `120s`; aceita `ms`, `s`,
`min`, `h` ou `0`, sem limite).

Se o limite estourar, o `migrate` falha e nada é alterado. Quando o `migrate`
roda na inicialização do container (`start.sh`), o container não sobe. Nesse
caso:

1. Pare as réplicas da aplicação que apontam para o banco.
2. Rode a migração manualmente com um limite maior:

   ```sh
   SAPL_ORDEM_STATEMENT_TIMEOUT=0 python manage.py migrate compilacao 0020
   ```

3. Suba a aplicação de novo; o `migrate` do boot não terá mais nada a fazer
   nessa migração.

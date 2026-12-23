from importlib import import_module

from django.db import migrations

# Versões anteriores das views, para o reverse.
_0073 = import_module(
    'sapl.sessao.migrations.0073_sessao_presencas_e_materias_votacoes_views')
_PRESENCAS_0073 = _0073.Migration.operations[1].sql
_VOTACOES_0073 = _0073.Migration.operations[2].sql


def _presencas(tabela, etapa):
    # EXISTS em vez de JOIN com parlamentares_mandato: o JOIN repetia a
    # linha quando o parlamentar tem mais de um mandato na legislatura
    # (suplente que assumiu duas vezes), o que duplicava o card no telão e
    # contava a presença em dobro. Mesma regra do 3.1.x
    # (mandato_set.filter(...).exists()).
    return """
        SELECT
          presenca.id,
          presenca.sessao_plenaria_id,
          '{etapa}' AS etapa_sessao,
          p.id AS parlamentar_id,
          p.nome_parlamentar AS nome_parlamentar,
          COALESCE(af.sigla, 'Sem Registro') AS filiacao,
          p.ativo
        FROM {tabela} AS presenca
        JOIN sessao_sessaoplenaria AS sp
          ON presenca.sessao_plenaria_id = sp.id
        JOIN parlamentares_parlamentar AS p
          ON presenca.parlamentar_id = p.id
        LEFT JOIN LATERAL (
          SELECT pa.sigla
          FROM parlamentares_filiacao f
          JOIN parlamentares_partido pa ON pa.id = f.partido_id
          WHERE f.parlamentar_id = p.id
            AND f.data <= sp.data_inicio
            AND (f.data_desfiliacao IS NULL OR f.data_desfiliacao >= sp.data_inicio)
          ORDER BY f.data DESC
          LIMIT 1
        ) AS af ON TRUE
        WHERE p.ativo = TRUE
          AND EXISTS (
            SELECT 1
            FROM parlamentares_mandato AS m
            WHERE m.parlamentar_id = p.id
              AND m.legislatura_id = sp.legislatura_id)
    """.format(tabela=tabela, etapa=etapa)


def _votacoes(tabela, etapa, fk):
    return """
        SELECT  x.sessao_plenaria_id,
                x.id id,
                '{etapa}' etapa_sessao,
                x.numero_ordem,
                x.materia_id,
                tm.descricao||' nº '||ml.numero||' de '||ml.ano as materia_texto,
                ml.ementa materia_ementa,
                x.tipo_votacao,
                CASE x.tipo_votacao
                    WHEN 1 THEN 'Simbólica'
                    WHEN 2 THEN 'Nominal'
                    WHEN 3 THEN 'Secreta'
                    WHEN 4 THEN 'Leitura'
                    ELSE ''
                END as tipo_votacao_descricao,
                rv.resultado_votacao,
                x.resultado,
                rv.numero_votos,
                vp.votos_parlamentares,
                x.votacao_aberta
        FROM {tabela} x
        JOIN materia_materialegislativa ml ON (x.materia_id = ml.id)
        JOIN materia_tipomaterialegislativa tm ON (ml.tipo_id = tm.id)
        LEFT JOIN LATERAL (
            SELECT jsonb_build_object(
                        'votos_sim', coalesce(rv.numero_votos_sim, 0),
                        'votos_nao', coalesce(rv.numero_votos_nao, 0),
                        'abstencoes', coalesce(rv.numero_abstencoes, 0),
                        'total_votos', coalesce(rv.numero_votos_sim, 0) +
                            coalesce(rv.numero_votos_nao, 0) +
                            coalesce(rv.numero_abstencoes, 0)
                    ) as numero_votos,
                    trv.nome resultado_votacao
            FROM sessao_registrovotacao rv
            JOIN sessao_tiporesultadovotacao trv
              ON (rv.tipo_resultado_votacao_id = trv.id)
            WHERE rv.{fk} = x.id
              -- se a matéria do item mudar depois da votação, o registro
              -- antigo não conta (o get_votos do 3.1.x filtrava a matéria)
              AND rv.materia_id = x.materia_id
              AND x.tipo_votacao != 4) rv ON TRUE
        LEFT JOIN LATERAL (
            SELECT jsonb_object_agg(
                        vp.parlamentar_id,
                        jsonb_build_object(
                          'materia_id', x.materia_id,
                          'parlamentar_id', vp.parlamentar_id,
                          'parlamentar_nome', p.nome_parlamentar,
                          'voto', vp.voto,
                          'votado_pelo_parlamentar', vp.votado_pelo_parlamentar
                         )) as votos_parlamentares
            FROM sessao_votoparlamentar vp
            JOIN parlamentares_parlamentar p ON (vp.parlamentar_id = p.id)
            WHERE vp.{fk} = x.id AND x.tipo_votacao != 4
        ) vp ON TRUE
    """.format(tabela=tabela, etapa=etapa, fk=fk)


class Migration(migrations.Migration):
    """
    Recria as views do painel:
      - sem CTE: no Postgres 10 a CTE é barreira de otimização, e o filtro
        por id/sessão do painel só era aplicado depois de montar a view
        inteira (~2 s por snapshot numa base grande, contra ~30 ms do
        3.1.x). Sem ela, o filtro desce para cada lado do UNION ALL e usa
        os índices;
      - sem ORDER BY dentro da view, pelo mesmo motivo (quem consulta
        ordena);
      - presenças com EXISTS no mandato, sem linhas repetidas;
      - o RegistroVotacao só conta se for da matéria atual do item.
    """

    dependencies = [
        ('sessao', '0074_sessaomateriasvotacoesview_sessaopresencasview'),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                'DROP VIEW IF EXISTS sessao_presencas_view;',
                'CREATE VIEW sessao_presencas_view AS {} UNION ALL {};'.format(
                    _presencas('sessao_sessaoplenariapresenca', 'expediente'),
                    _presencas('sessao_presencaordemdia', 'ordemdia')),
            ],
            reverse_sql=_PRESENCAS_0073,
        ),
        migrations.RunSQL(
            sql=[
                'DROP VIEW IF EXISTS sessao_materias_votacoes_view;',
                'CREATE VIEW sessao_materias_votacoes_view AS {} UNION ALL {};'.format(
                    _votacoes('sessao_expedientemateria', 'expediente', 'expediente_id'),
                    _votacoes('sessao_ordemdia', 'ordemdia', 'ordem_id')),
            ],
            reverse_sql=_VOTACOES_0073,
        ),
    ]

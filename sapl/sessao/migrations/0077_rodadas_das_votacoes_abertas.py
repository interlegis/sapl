from django.db import migrations


def criar_rodadas_abertas(apps, schema_editor):
    """
    Uma votação aberta durante o deploy continua: ganha a rodada 1, e os
    votos já dados (ainda sem RegistroVotacao) passam a ser dela.
    """
    RodadaVotacao = apps.get_model('sessao', 'RodadaVotacao')
    EventoVotacao = apps.get_model('sessao', 'EventoVotacao')
    VotoParlamentar = apps.get_model('sessao', 'VotoParlamentar')

    for nome_model, campo, etapa in (('OrdemDia', 'ordem', 'ordemdia'),
                                     ('ExpedienteMateria', 'expediente',
                                      'expediente')):
        Item = apps.get_model('sessao', nome_model)
        for item in Item.objects.filter(votacao_aberta=True):
            rodadas = RodadaVotacao.objects.filter(**{campo: item})
            if rodadas.filter(situacao='aberta').exists():
                continue
            ultima = rodadas.order_by('-numero').first()
            rodada = RodadaVotacao.objects.create(
                numero=ultima.numero + 1 if ultima else 1,
                situacao='aberta', etapa=etapa,
                sessao_plenaria_id=item.sessao_plenaria_id,
                materia_id=item.materia_id, tipo_votacao=item.tipo_votacao,
                **{campo: item})
            EventoVotacao.objects.create(rodada=rodada, tipo='abertura',
                                         canal='migracao')
            VotoParlamentar.objects.filter(
                votacao__isnull=True, **{campo: item}).update(rodada=rodada)


class Migration(migrations.Migration):

    dependencies = [
        ('sessao', '0076_rodada_e_evento_de_votacao'),
    ]

    operations = [
        migrations.RunPython(criar_rodadas_abertas,
                             migrations.RunPython.noop),
    ]

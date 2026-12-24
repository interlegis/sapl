import pytest
from django.apps import apps as django_apps
from django.db import IntegrityError, transaction
from model_bakery import baker

from sapl.sessao.models import EventoVotacao, RodadaVotacao, VotoParlamentar
from sapl.sessao.tests import rodada_utils as f
from sapl.votacao.models import SituacaoRodada, TipoEvento


def _rodada(item, numero=1, situacao=SituacaoRodada.ABERTA):
    return RodadaVotacao.objects.create(
        ordem=item, etapa='ordemdia', numero=numero, situacao=situacao,
        sessao_plenaria=item.sessao_plenaria, materia=item.materia,
        tipo_votacao=item.tipo_votacao)


@pytest.mark.django_db
def test_evento_e_append_only():
    rodada = _rodada(f.ordem())
    evento = EventoVotacao.objects.create(rodada=rodada,
                                          tipo=TipoEvento.ABERTURA)

    evento.motivo = 'outro'
    with pytest.raises(TypeError):
        evento.save()
    with pytest.raises(TypeError):
        evento.delete()
    with pytest.raises(TypeError):
        EventoVotacao.objects.filter(pk=evento.pk).delete()
    with pytest.raises(TypeError):
        EventoVotacao.objects.filter(pk=evento.pk).update(motivo='x')


@pytest.mark.django_db
def test_so_uma_rodada_aberta_por_item():
    item = f.ordem()
    _rodada(item)
    with pytest.raises(IntegrityError), transaction.atomic():
        _rodada(item, numero=2)
    _rodada(item, numero=2, situacao=SituacaoRodada.CANCELADA)


@pytest.mark.django_db
def test_rodada_sobrevive_ao_item_apagado():
    item = f.ordem()
    rodada = _rodada(item, situacao=SituacaoRodada.REGISTRADA)
    EventoVotacao.objects.create(rodada=rodada, tipo=TipoEvento.ENCERRAMENTO)

    item.delete()

    rodada.refresh_from_db()
    assert rodada.ordem is None
    assert rodada.materia is not None
    assert rodada.eventos.count() == 1


@pytest.mark.django_db
def test_mesmo_pedido_nao_grava_dois_votos_mas_recusa_pode_repetir():
    rodada = _rodada(f.ordem())
    parlamentar = f.presente(rodada.ordem)
    pedido = '6f1c2d4e-0000-4000-8000-000000000001'
    for _ in range(2):
        EventoVotacao.objects.create(
            rodada=rodada, parlamentar=parlamentar, request_id=pedido,
            tipo=TipoEvento.VOTO_RECUSADO)
    EventoVotacao.objects.create(rodada=rodada, parlamentar=parlamentar,
                                 request_id=pedido,
                                 tipo=TipoEvento.VOTO_ACEITO)
    with pytest.raises(IntegrityError), transaction.atomic():
        EventoVotacao.objects.create(
            rodada=rodada, parlamentar=parlamentar, request_id=pedido,
            tipo=TipoEvento.VOTO_ALTERADO)


@pytest.mark.django_db
def test_migracao_cria_rodada_para_votacao_aberta():
    import importlib
    migracao = importlib.import_module(
        'sapl.sessao.migrations.0077_rodadas_das_votacoes_abertas')
    item = f.ordem(votacao_aberta=True)
    fechado = f.ordem()
    voto = baker.make(VotoParlamentar, ordem=item,
                      parlamentar=f.presente(item), voto='Sim')
    RodadaVotacao.objects.filter(ordem=item).update(
        situacao=SituacaoRodada.CANCELADA)

    migracao.criar_rodadas_abertas(django_apps, None)

    rodada = RodadaVotacao.objects.get(ordem=item,
                                       situacao=SituacaoRodada.ABERTA)
    voto.refresh_from_db()
    assert voto.rodada == rodada
    assert not RodadaVotacao.objects.filter(
        ordem=fechado, situacao=SituacaoRodada.ABERTA).exists()


@pytest.mark.django_db
def test_api_de_rodadas_e_eventos_so_leitura(client, admin_client):
    item = f.ordem()
    aberta = _rodada(item, numero=2)
    registrada = _rodada(item, numero=1,
                         situacao=SituacaoRodada.REGISTRADA)
    EventoVotacao.objects.create(rodada=aberta, tipo=TipoEvento.ABERTURA)

    resp = client.get('/api/sessao/rodadavotacao/')
    assert resp.status_code == 200
    uuids = {r['uuid'] for r in resp.json()['results']}
    assert str(registrada.uuid) in uuids
    assert str(aberta.uuid) not in uuids

    assert client.get('/api/sessao/eventovotacao/').status_code in (401, 403)
    assert admin_client.get('/api/sessao/eventovotacao/').status_code == 200
    assert admin_client.post('/api/sessao/rodadavotacao/', {}).status_code \
        == 405
    assert admin_client.delete(
        f'/api/sessao/eventovotacao/{aberta.eventos.first().pk}/'
    ).status_code == 405

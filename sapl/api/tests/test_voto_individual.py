import uuid

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.urls import reverse
from model_bakery import baker
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from sapl.parlamentares.models import Votante
from sapl.sessao.models import EventoVotacao, VotoParlamentar
from sapl.sessao.rodada import rodada_aberta
from sapl.sessao.tests import rodada_utils as f
from sapl.sessao.views import fechar_votacao_materia
from sapl.votacao.models import Canal, TipoEvento
from sapl.votacao.servicos import Codigo

ESTADO = reverse('sapl.api:votante_estado')
VOTO = reverse('sapl.api:votante_voto')


@pytest.fixture(autouse=True)
def cache_limpo(settings):
    settings.CACHES = {'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
    cache.clear()
    yield
    cache.clear()


def _cliente_votante(item):
    parlamentar = f.presente(item)
    user = get_user_model().objects.create_user(
        username=f'tablet-{parlamentar.pk}', password='x')
    user.user_permissions.add(Permission.objects.get(codename='can_vote'))
    baker.make(Votante, parlamentar=parlamentar, user=user)
    client = APIClient()
    client.credentials(
        HTTP_AUTHORIZATION=f'Token {Token.objects.get_or_create(user=user)[0].key}')
    return parlamentar, client


@pytest.fixture
def aberta():
    item = f.abrir(f.ordem())
    parlamentar, client = _cliente_votante(item)
    return item, rodada_aberta(item), parlamentar, client


def _pedido(rodada, voto='Sim', **extra):
    return {'rodada_id': str(rodada.uuid), 'voto': voto,
            'request_id': str(uuid.uuid4()), **extra}


@pytest.mark.django_db
def test_estado_traz_rodada_e_opcoes(aberta):
    item, rodada, parlamentar, client = aberta
    dados = client.get(ESTADO).json()
    assert dados['rodada_id'] == str(rodada.uuid)
    assert dados['rodada_numero'] == 1
    assert dados['tipo'] == 'materia'
    assert dados['item'] == {'id': item.pk, 'etapa': 'ordemdia'}
    assert dados['parlamentar_id'] == parlamentar.pk
    assert dados['opcoes'] == ['Sim', 'Não', 'Abstenção']
    assert dados['pode_votar'] is True
    assert dados['recibo'] is None


@pytest.mark.django_db
def test_voto_recibo_reenvio_e_confirmacao(aberta):
    item, rodada, parlamentar, client = aberta
    pedido = _pedido(rodada, seq=1)

    resp = client.post(VOTO, pedido, format='json')
    assert resp.status_code == 201
    recibo = resp.json()
    assert recibo['rodada_id'] == str(rodada.uuid)
    assert recibo['request_id'] == pedido['request_id']

    reenvio = client.post(VOTO, pedido, format='json')
    assert reenvio.status_code == 200
    assert reenvio.json()['evento_id'] == recibo['evento_id']

    conf = client.get(VOTO, {'rodada_id': pedido['rodada_id'],
                             'request_id': pedido['request_id']})
    assert conf.status_code == 200
    assert conf.json()['evento_id'] == recibo['evento_id']
    assert client.get(ESTADO).json()['recibo']['evento_id'] == \
        recibo['evento_id']

    evento = EventoVotacao.objects.get(pk=recibo['evento_id'])
    assert evento.canal == Canal.TABLET_API
    assert VotoParlamentar.objects.get(ordem=item).votado_pelo_parlamentar


@pytest.mark.django_db
def test_voto_da_rodada_anterior_recebe_409(aberta):
    item, rodada1, parlamentar, client = aberta
    fechar_votacao_materia(item)
    item.refresh_from_db()
    f.abrir(item)

    resp = client.post(VOTO, _pedido(rodada1), format='json')

    assert resp.status_code == 409
    assert resp.json()['codigo'] == Codigo.RODADA_ENCERRADA
    assert not VotoParlamentar.objects.filter(ordem=item).exists()


@pytest.mark.django_db
def test_parlamentar_vem_da_conta_e_nao_do_pedido(aberta):
    item, rodada, parlamentar, client = aberta
    outro = f.presente(item)
    resp = client.post(VOTO, _pedido(rodada, parlamentar_id=outro.pk),
                       format='json')
    assert resp.status_code == 201
    assert resp.json()['parlamentar_id'] == parlamentar.pk
    assert not VotoParlamentar.objects.filter(parlamentar=outro).exists()


@pytest.mark.django_db
@pytest.mark.parametrize('pedido, status, codigo', [
    ({'voto': 'Sim'}, 400, Codigo.PEDIDO_INVALIDO),
    ({'voto': 'Sim', 'rodada_id': 'x'}, 400, Codigo.PEDIDO_INVALIDO),
    ({'voto': 'Sim', 'rodada_id': str(uuid.UUID(int=1))}, 404,
     Codigo.RODADA_INEXISTENTE),
])
def test_pedidos_invalidos(aberta, pedido, status, codigo):
    *_, client = aberta
    resp = client.post(VOTO, pedido, format='json')
    assert resp.status_code == status
    assert resp.json()['codigo'] == codigo


@pytest.mark.django_db
def test_sem_votante_e_anonimo_sao_recusados(aberta):
    assert APIClient().get(ESTADO).status_code in (401, 403)
    user = get_user_model().objects.create_user(username='sem', password='x')
    client = APIClient()
    client.force_authenticate(user)
    assert client.post(VOTO, {}, format='json').status_code == 403


@pytest.mark.django_db
def test_sessao_exige_csrf(aberta):
    item, rodada, parlamentar, _ = aberta
    user = Votante.objects.get(parlamentar=parlamentar).user
    client = APIClient(enforce_csrf_checks=True)
    client.force_login(user)
    assert client.post(VOTO, _pedido(rodada), format='json').status_code == 403


@pytest.mark.django_db
def test_limite_de_votos_responde_429(aberta, monkeypatch):
    from rest_framework.throttling import ScopedRateThrottle
    *_, rodada, parlamentar, client = aberta
    monkeypatch.setattr(ScopedRateThrottle, 'THROTTLE_RATES',
                        {'voto_individual': '2/min',
                         'voto_individual_estado': None})
    for voto in ('Sim', 'Não'):
        assert client.post(VOTO, _pedido(rodada, voto),
                           format='json').status_code == 201
    resp = client.post(VOTO, _pedido(rodada, 'Sim'), format='json')
    assert resp.status_code == 429
    assert int(resp['Retry-After']) > 0
    # A consulta de estado tem cota própria.
    assert client.get(ESTADO).status_code == 200
    assert EventoVotacao.objects.filter(
        tipo__in=TipoEvento.VOTO_GRAVADO).count() == 2

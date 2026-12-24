"""
O que cada canal mostra de um voto antes da apuração, por tipo de
votação. Os casos da nominal com e sem mostrar_voto (WebSocket público e
da Mesa, API de VotoParlamentar) estão em test_consumers.py e em
sapl/api/tests/test_api_votacao.py; aqui ficam os tipos sem voto
individual e os canais da rodada.
"""
import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.urls import reverse
from model_bakery import baker
from rest_framework.test import APIClient

from sapl.base.models import AppConfig as ConfiguracoesAplicacao
from sapl.painel.views import build_dados_painel
from sapl.parlamentares.models import Votante
from sapl.sessao.models import EventoVotacao, VotoParlamentar
from sapl.sessao.rodada import rodada_aberta
from sapl.sessao.tests import rodada_utils as f


@pytest.fixture(autouse=True)
def cache_limpo(settings):
    settings.CACHES = {'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
    cache.clear()


def _app_config(mostrar_voto):
    baker.make(ConfiguracoesAplicacao, mostrar_voto=mostrar_voto,
               mostrar_brasao_painel=False)


def _votante_api(item):
    parlamentar = f.presente(item)
    user = get_user_model().objects.create_user(
        username=f'tablet-{parlamentar.pk}', password='x')
    user.user_permissions.add(Permission.objects.get(codename='can_vote'))
    baker.make(Votante, parlamentar=parlamentar, user=user)
    client = APIClient()
    client.force_authenticate(user)
    return parlamentar, client


@pytest.mark.django_db
@pytest.mark.parametrize('tipo', [f.SIMBOLICA, f.SECRETA, f.LEITURA])
@pytest.mark.parametrize('mostrar_voto', [False, True])
def test_sem_voto_individual_no_painel(tipo, mostrar_voto):
    _app_config(mostrar_voto)
    item = f.abrir(f.ordem(tipo_votacao=tipo))
    parlamentar = f.presente(item)
    # Mesmo que exista uma linha de voto (gravada por fora), o painel não
    # a mostra nesses tipos.
    VotoParlamentar.objects.create(ordem=item, parlamentar=parlamentar,
                                   voto='Sim')

    for force in (False, True):
        dados = build_dados_painel(None, item.sessao_plenaria_id,
                                   force_mostrar_voto=force)
        assert all(not p.get('voto') for p in dados['presentes'])
        assert dados['numero_votos_sim'] == 0


@pytest.mark.django_db
def test_estado_do_votante_so_mostra_o_proprio_voto():
    _app_config(mostrar_voto=False)
    item = f.abrir(f.ordem())
    eu, client = _votante_api(item)
    colega, client_colega = _votante_api(item)
    rodada = rodada_aberta(item)
    resp = client_colega.post(
        reverse('sapl.api:votante_voto'),
        {'rodada_id': str(rodada.uuid), 'voto': 'Não'}, format='json')
    assert resp.status_code == 201

    dados = client.get(reverse('sapl.api:votante_estado')).json()

    assert dados['voto'] is None
    assert dados['recibo'] is None
    dados.pop('opcoes')
    assert 'Não' not in str(dados)


@pytest.mark.django_db
def test_eventos_da_rodada_nao_sao_publicos_nem_do_votante():
    """A trilha tem o voto de cada um em tempo real: só quem tem permissão
    explícita de sessão (auditoria) a lê."""
    _app_config(mostrar_voto=True)
    item = f.abrir(f.ordem())
    _, client = _votante_api(item)
    url = '/api/sessao/eventovotacao/'

    assert APIClient().get(url).status_code in (401, 403)
    assert client.get(url).status_code == 403
    assert EventoVotacao.objects.exists()


@pytest.mark.django_db
def test_rodada_aberta_nao_aparece_para_anonimo_e_nao_tem_votos():
    item = f.abrir(f.ordem())
    url = '/api/sessao/rodadavotacao/'
    assert APIClient().get(url).json()['results'] == []

    admin = get_user_model().objects.create_superuser('adm', 'a@a.a', 'x')
    client = APIClient()
    client.force_authenticate(admin)
    rodada = client.get(url).json()['results'][0]
    assert rodada['uuid'] == str(rodada_aberta(item).uuid)
    assert not {'voto', 'votos', 'eventos'} & set(rodada)

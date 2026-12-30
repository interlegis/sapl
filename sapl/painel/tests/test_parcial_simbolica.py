"""Contagem da simbólica no telão enquanto a Mesa digita."""
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from model_bakery import baker

from sapl.base.models import AppConfig as ConfiguracoesAplicacao
from sapl.painel.views import build_dados_painel
from sapl.sessao.models import OrdemDia, RegistroVotacao
from sapl.sessao.rodada import rodada_aberta
from sapl.sessao.tests import rodada_utils as f
from sapl.sessao.views import fechar_votacao_materia


@pytest.fixture(autouse=True)
def app_config():
    baker.make(ConfiguracoesAplicacao, mostrar_voto=False,
               mostrar_brasao_painel=False)


def _etapa(item):
    return 'ordemdia' if isinstance(item, OrdemDia) else 'expediente'


def _parcial(client, item, sim=0, nao=0, abstencoes=0, rodada=None):
    rodada = rodada or rodada_aberta(item)
    return client.post(
        reverse('sapl.painel:parcial_simbolica',
                kwargs={'controller_id': item.sessao_plenaria_id}),
        {'votos_sim': sim, 'votos_nao': nao, 'abstencoes': abstencoes,
         'item_id': item.pk, 'item_etapa': _etapa(item),
         'rodada_id': str(rodada.uuid) if rodada else None},
        content_type='application/json')


def _painel(item):
    return build_dados_painel(None, item.sessao_plenaria_id)


@pytest.mark.django_db
@pytest.mark.parametrize('fabrica', [f.ordem, f.expediente])
def test_contagem_aparece_no_telao_e_muda_a_situacao(admin_client, fabrica):
    item = f.abrir(fabrica(tipo_votacao=f.SIMBOLICA))
    assert _painel(item)['tipo_resultado'] == 'Não iniciada'

    assert _parcial(admin_client, item, sim=7, nao=2, abstencoes=1).status_code == 200

    dados = _painel(item)
    assert (dados['numero_votos_sim'], dados['numero_votos_nao'],
            dados['numero_abstencoes'], dados['total_votos']) == (7, 2, 1, 10)
    assert dados['tipo_resultado'] == 'Em votação'

    assert _parcial(admin_client, item).status_code == 200
    assert _painel(item)['tipo_resultado'] == 'Não iniciada'


@pytest.mark.django_db
def test_cancelar_e_reabrir_zera_a_contagem(admin_client):
    item = f.abrir(f.ordem(tipo_votacao=f.SIMBOLICA))
    rodada1 = rodada_aberta(item)
    _parcial(admin_client, item, sim=5)
    fechar_votacao_materia(item)
    item.refresh_from_db()
    assert _painel(item)['tipo_resultado'] == 'Votação cancelada'

    f.abrir(item)
    dados = _painel(item)
    assert dados['numero_votos_sim'] == 0
    assert dados['tipo_resultado'] == 'Não iniciada'
    # A tela aberta antes do cancelamento não escreve na rodada nova.
    assert _parcial(admin_client, item, sim=9, rodada=rodada1).status_code == 409
    assert _painel(item)['numero_votos_sim'] == 0


@pytest.mark.django_db
def test_outro_item_e_recusado(admin_client):
    sessao = f.sessao_plenaria()
    aberto = f.abrir(f.ordem(sessao, tipo_votacao=f.SIMBOLICA))
    outro = f.ordem(sessao, tipo_votacao=f.SIMBOLICA)
    resp = _parcial(admin_client, outro, sim=3, rodada=rodada_aberta(aberto))
    assert resp.status_code == 409
    assert _painel(aberto)['numero_votos_sim'] == 0


@pytest.mark.django_db
@pytest.mark.parametrize('tipo', [f.NOMINAL, f.SECRETA])
def test_so_vale_para_a_simbolica(admin_client, tipo):
    item = f.abrir(f.ordem(tipo_votacao=tipo))
    assert _parcial(admin_client, item, sim=3).status_code == 400
    assert rodada_aberta(item).parcial_sim is None


@pytest.mark.django_db
@pytest.mark.parametrize('valor', [-1, 'x', 10001])
def test_contagem_invalida(admin_client, valor):
    item = f.abrir(f.ordem(tipo_votacao=f.SIMBOLICA))
    assert _parcial(admin_client, item, sim=valor).status_code == 400


@pytest.mark.django_db
def test_sem_permissao_da_mesa(client):
    item = f.abrir(f.ordem(tipo_votacao=f.SIMBOLICA))
    user = get_user_model().objects.create_user(username='u', password='x')
    client.force_login(user)
    resp = _parcial(client, item, sim=3)
    assert resp.status_code == 302
    assert rodada_aberta(item).parcial_sim is None


@pytest.mark.django_db
def test_depois_do_registro_vale_o_resultado(admin_client):
    item = f.abrir(f.ordem(tipo_votacao=f.SIMBOLICA))
    _parcial(admin_client, item, sim=5)
    baker.make(RegistroVotacao, ordem=item, materia=item.materia,
               numero_votos_sim=8, numero_votos_nao=1, numero_abstencoes=0,
               tipo_resultado_votacao=f.tipo_resultado())

    assert _parcial(admin_client, item, sim=2).status_code == 409
    dados = _painel(item)
    assert dados['registro'] is True
    assert dados['numero_votos_sim'] == 8


@pytest.mark.django_db
def test_recarregar_a_tela_traz_a_contagem(admin_client):
    item = f.abrir(f.ordem(tipo_votacao=f.SIMBOLICA))
    _parcial(admin_client, item, sim=4, nao=1)
    resp = admin_client.get(reverse(
        'sapl.sessao:votacaosimbolica_v2',
        kwargs={'pk': item.sessao_plenaria_id, 'oid': item.pk,
                'mid': item.materia_id}))
    assert resp.context['parcial'] == {'votos_sim': 4, 'votos_nao': 1,
                                       'abstencoes': 0}

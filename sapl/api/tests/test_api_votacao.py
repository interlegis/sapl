"""
Votações, votos e leituras na API.

- Seguem a visibilidade da sessão (restringe_sessoes_visiveis), a que chegam
  pela matéria da ordem do dia ou do expediente.
- Na votação nominal, o voto dado pelo tablet fica sem votacao até a Mesa
  encerrar. Como no painel, esse voto só aparece se a Casa exibe o voto antes
  do encerramento (AppConfig.mostrar_voto), exceto para quem pode alterar
  votos.
"""
import datetime

import pytest
from django.utils import timezone
from model_bakery import baker

from sapl.api.tests.conftest import ids
from sapl.base.models import AppConfig
from sapl.materia.models import MateriaLegislativa
from sapl.parlamentares.models import Parlamentar
from sapl.sessao.models import (ExpedienteMateria, OrdemDia, RegistroLeitura,
                                RegistroVotacao, SessaoPlenaria,
                                VotoParlamentar)

NOMINAL, LEITURA = 2, 4

URL_VOTO = '/api/sessao/votoparlamentar/'
URL_VOTACAO = '/api/sessao/registrovotacao/'
URL_LEITURA = '/api/sessao/registroleitura/'


def _sessao(dias, iniciada):
    return baker.make(
        SessaoPlenaria,
        data_inicio=timezone.localdate() + datetime.timedelta(days=dias),
        iniciada=iniciada, publicar_pauta=False)


def _registros(sessao, model_materia, campo):
    """Uma votação nominal apurada e uma leitura na ordem ou no expediente."""
    votada = baker.make(model_materia, sessao_plenaria=sessao,
                        materia=baker.make(MateriaLegislativa),
                        tipo_votacao=NOMINAL)
    lida = baker.make(model_materia, sessao_plenaria=sessao,
                      materia=baker.make(MateriaLegislativa),
                      tipo_votacao=LEITURA)
    votacao = baker.make(RegistroVotacao, materia=votada.materia,
                         numero_votos_sim=1, numero_votos_nao=0,
                         numero_abstencoes=0, **{campo: votada})
    voto = baker.make(VotoParlamentar, votacao=votacao, voto='Sim',
                      parlamentar=baker.make(Parlamentar), **{campo: votada})
    leitura = baker.make(RegistroLeitura, materia=lida.materia,
                         **{campo: lida})
    return {URL_VOTO: voto, URL_VOTACAO: votacao, URL_LEITURA: leitura}


@pytest.fixture
def registros(db):
    """
    Os registros de uma sessão futura, não iniciada e sem pauta (oculta do
    público) e os de uma sessão já realizada, pela ordem do dia e pelo
    expediente.
    """
    oculta = _sessao(30, iniciada=False)
    realizada = _sessao(-30, iniciada=True)
    return {
        'ocultos': [_registros(oculta, OrdemDia, 'ordem'),
                    _registros(oculta, ExpedienteMateria, 'expediente')],
        'visiveis': [_registros(realizada, OrdemDia, 'ordem'),
                     _registros(realizada, ExpedienteMateria, 'expediente')],
    }


def _pks(grupo, url):
    return {registros_da_materia[url].pk for registros_da_materia in grupo}


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('url', [URL_VOTO, URL_VOTACAO, URL_LEITURA])
def test_anonimo_nao_ve_registros_de_sessao_oculta(api, registros, url):
    assert ids(api().get(url)) == _pks(registros['visiveis'], url)

    for pk in _pks(registros['ocultos'], url):
        assert api().get(f'{url}{pk}/').status_code == 404
    for pk in _pks(registros['visiveis'], url):
        assert api().get(f'{url}{pk}/').status_code == 200


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('url', [URL_VOTO, URL_VOTACAO, URL_LEITURA])
def test_usuario_autenticado_ve_registros_de_sessao_oculta(
        api, usuario, registros, url):
    """Como a própria sessão: quem tem login vê as sessões ocultas."""
    client = api(usuario('qualquer'))

    assert ids(client.get(url)) == (_pks(registros['visiveis'], url) |
                                    _pks(registros['ocultos'], url))


@pytest.mark.django_db(transaction=False)
def test_votacao_sem_ordem_nem_expediente_continua_visivel(api):
    """Não pertence a nenhuma sessão, então não há sessão para ocultar."""
    votacao = baker.make(RegistroVotacao, ordem=None, expediente=None,
                         materia=baker.make(MateriaLegislativa),
                         numero_votos_sim=1, numero_votos_nao=0,
                         numero_abstencoes=0)

    assert ids(api().get(URL_VOTACAO)) == {votacao.pk}


@pytest.fixture
def votacao_aberta(db):
    """
    Votação nominal aberta numa sessão iniciada hoje, com dois votos dados
    pelo tablet e ainda não apurados, e uma votação já encerrada na mesma
    sessão.
    """
    sessao = _sessao(0, iniciada=True)
    aberta = baker.make(OrdemDia, sessao_plenaria=sessao,
                        materia=baker.make(MateriaLegislativa),
                        tipo_votacao=NOMINAL, votacao_aberta=True)
    em_andamento = {
        baker.make(VotoParlamentar, ordem=aberta, votacao=None, voto=voto,
                   parlamentar=baker.make(Parlamentar)).pk
        for voto in ('Sim', 'Não')}

    encerrada = baker.make(OrdemDia, sessao_plenaria=sessao,
                           materia=baker.make(MateriaLegislativa),
                           tipo_votacao=NOMINAL)
    votacao = baker.make(RegistroVotacao, ordem=encerrada,
                         materia=encerrada.materia, numero_votos_sim=1,
                         numero_votos_nao=0, numero_abstencoes=0)
    apurado = baker.make(VotoParlamentar, ordem=encerrada, votacao=votacao,
                         voto='Sim', parlamentar=baker.make(Parlamentar)).pk
    return {'aberta': aberta, 'em_andamento': em_andamento,
            'apurados': {apurado}}


@pytest.mark.django_db(transaction=False)
def test_anonimo_nao_ve_voto_ainda_nao_apurado(api, votacao_aberta):
    assert AppConfig.attr('mostrar_voto') is False

    assert ids(api().get(URL_VOTO)) == votacao_aberta['apurados']
    assert ids(api().get(
        URL_VOTO, {'ordem': votacao_aberta['aberta'].pk})) == set()
    for pk in votacao_aberta['em_andamento']:
        assert api().get(f'{URL_VOTO}{pk}/').status_code == 404


@pytest.mark.django_db(transaction=False)
def test_parlamentar_no_tablet_nao_ve_voto_dos_colegas_antes_de_apurar(
        api, usuario, votacao_aberta):
    votante = usuario('votante', 'parlamentares.can_vote')

    assert ids(api(votante).get(URL_VOTO)) == votacao_aberta['apurados']


@pytest.mark.django_db(transaction=False)
def test_quem_pode_alterar_votos_ve_voto_ainda_nao_apurado(
        api, usuario, votacao_aberta):
    operador = usuario('operador', 'sessao.change_votoparlamentar')

    assert ids(api(operador).get(URL_VOTO)) == (
        votacao_aberta['apurados'] | votacao_aberta['em_andamento'])


@pytest.mark.django_db(transaction=False)
def test_casa_que_exibe_o_voto_antes_de_encerrar_mostra_ao_publico(
        api, votacao_aberta):
    baker.make(AppConfig, mostrar_voto=True)

    assert ids(api().get(URL_VOTO)) == (
        votacao_aberta['apurados'] | votacao_aberta['em_andamento'])

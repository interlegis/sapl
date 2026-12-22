"""
Models de parlamentares que não são públicos na API, como nas telas: os
dependentes (dados pessoais de terceiros) e os votantes (a conta que vota
pelo parlamentar).
"""
import datetime

import pytest
from model_bakery import baker

from sapl.api.tests.conftest import ids, resultados
from sapl.parlamentares.models import (Dependente, Parlamentar,
                                       TipoDependente, Votante)

URL_DEPENDENTE = '/api/parlamentares/dependente/'
URL_TIPO_DEPENDENTE = '/api/parlamentares/tipodependente/'
URL_VOTANTE = '/api/parlamentares/votante/'

CPF = '123.456.789-09'


@pytest.fixture
def dependente(db):
    return baker.make(Dependente, parlamentar=baker.make(Parlamentar),
                      tipo=baker.make(TipoDependente, descricao='Filho'),
                      nome='Dependente de teste', cpf=CPF, rg='7654321',
                      titulo_eleitor='012345678901',
                      data_nascimento=datetime.date(2014, 5, 17))


@pytest.fixture
def votante(db, usuario):
    return baker.make(Votante, parlamentar=baker.make(Parlamentar),
                      user=usuario('conta-do-tablet'))


@pytest.mark.django_db(transaction=False)
def test_anonimo_nao_ve_dependentes(api, dependente):
    for url in (URL_DEPENDENTE, f'{URL_DEPENDENTE}{dependente.pk}/'):
        response = api().get(url)
        assert response.status_code == 401, url
        assert CPF not in response.content.decode()

    response = api().get(URL_DEPENDENTE, {'cpf': CPF})
    assert response.status_code == 401


@pytest.mark.django_db(transaction=False)
def test_usuario_sem_permissao_nao_ve_dependentes(api, usuario, dependente):
    """Uma conta de tablet (só can_vote), por exemplo."""
    votante = usuario('votante', 'parlamentares.can_vote')

    response = api(votante).get(URL_DEPENDENTE)

    assert response.status_code == 403
    assert CPF not in response.content.decode()


@pytest.mark.django_db(transaction=False)
def test_quem_pode_ver_dependentes_continua_vendo(api, usuario, dependente):
    operador = usuario('operador', 'parlamentares.list_dependente',
                       'parlamentares.detail_dependente')

    response = api(operador).get(URL_DEPENDENTE)

    assert response.status_code == 200
    assert [obj['cpf'] for obj in resultados(response)] == [CPF]
    assert api(operador).get(
        f'{URL_DEPENDENTE}{dependente.pk}/').json()['cpf'] == CPF


@pytest.mark.django_db(transaction=False)
def test_tipos_de_dependente_continuam_publicos(api, dependente):
    response = api().get(URL_TIPO_DEPENDENTE)

    assert response.status_code == 200
    assert ids(response) == {dependente.tipo_id}


@pytest.mark.django_db(transaction=False)
def test_anonimo_nao_ve_votantes(api, votante):
    for url in (URL_VOTANTE, f'{URL_VOTANTE}{votante.pk}/'):
        response = api().get(url)
        assert response.status_code == 401, url
        assert 'conta-do-tablet' not in response.content.decode()


@pytest.mark.django_db(transaction=False)
def test_usuario_sem_permissao_nao_ve_votantes(api, usuario, votante):
    outro_votante = usuario('outro-votante', 'parlamentares.can_vote')

    response = api(outro_votante).get(URL_VOTANTE)

    assert response.status_code == 403
    assert 'conta-do-tablet' not in response.content.decode()


@pytest.mark.django_db(transaction=False)
def test_quem_pode_ver_votantes_continua_vendo(api, usuario, votante):
    operador = usuario('operador', 'parlamentares.list_votante',
                       'parlamentares.detail_votante')

    response = api(operador).get(URL_VOTANTE)

    assert response.status_code == 200
    assert ids(response) == {votante.pk}

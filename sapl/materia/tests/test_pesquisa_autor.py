import pytest
from django.core.cache import cache
from django.urls import reverse
from model_bakery import baker

from sapl.base.models import Autor
from sapl.materia.models import Autoria, MateriaLegislativa

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def zera_limite_de_requisicoes():
    cache.clear()


def _pesquisa(client, autor, **params):
    return client.get(reverse('sapl.materia:pesquisar_materia'),
                      {'autoria__autor': autor, **params})


@pytest.mark.parametrize('autor', [
    'abc',
    "123' UNION ALL SELECT 'x'-- -",
    ') AND (1=1',
    '1.5',
    '-1',
    '99999999999999999999',
    '1\x00',
])
@pytest.mark.parametrize('extra', [
    {}, {'tipo_listagem': '2'}, {'format': 'csv'}, {'format': 'json'}])
def test_autor_invalido_responde_400(client, autor, extra):
    baker.make(MateriaLegislativa, ementa='ementa qualquer')

    response = _pesquisa(client, autor, **extra)

    assert response.status_code == 400
    assert 'ementa qualquer' not in response.content.decode()


def test_autor_valido_filtra_as_materias(client):
    autor = baker.make(Autor, nome='Fulana')
    dela = baker.make(MateriaLegislativa, ementa='materia da autora')
    baker.make(Autoria, autor=autor, materia=dela)
    baker.make(MateriaLegislativa, ementa='materia de outra pessoa')

    response = _pesquisa(client, autor.pk)

    assert response.status_code == 200
    assert list(response.context['object_list']) == [dela]


@pytest.mark.parametrize('autor,total', [('', 1), ('2147483647', 0)])
def test_autor_vazio_ou_inexistente_responde_200(client, autor, total):
    baker.make(MateriaLegislativa)

    response = _pesquisa(client, autor)

    assert response.status_code == 200
    assert len(response.context['object_list']) == total


def test_outro_campo_invalido_continua_200(client):
    assert _pesquisa(client, '', numero='abc').status_code == 200

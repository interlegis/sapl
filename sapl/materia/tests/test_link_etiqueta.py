import pytest
from django.urls import reverse
from model_bakery import baker

from sapl.materia.models import MateriaLegislativa, TipoMateriaLegislativa


@pytest.fixture
def materia(db):
    return baker.make(
        MateriaLegislativa,
        tipo=baker.make(TipoMateriaLegislativa, sigla='PL', descricao='Projeto'),
        numero=1, ano=2026, ementa='Ementa de teste')


def paginas(materia):
    return [
        (reverse('sapl.materia:materialegislativa_detail',
                 kwargs={'pk': materia.pk}), {}),
        (reverse('sapl.materia:pesquisar_materia'),
         {'tipo': materia.tipo_id, 'pesquisar': 'Pesquisar'}),
    ]


def tem_link(client, url, params, materia):
    response = client.get(url, params)
    html = response.content.decode()
    assert response.status_code == 200
    assert materia.ementa in html
    return reverse('sapl.relatorios:etiqueta_materia_legislativa',
                   kwargs={'pk': materia.pk}) in html


@pytest.mark.django_db(transaction=False)
def test_link_da_etiqueta_oculto_para_anonimo(client, materia):
    for url, params in paginas(materia):
        assert not tem_link(client, url, params, materia), url


@pytest.mark.django_db(transaction=False)
def test_link_da_etiqueta_visivel_para_logado(admin_client, materia):
    for url, params in paginas(materia):
        assert tem_link(admin_client, url, params, materia), url

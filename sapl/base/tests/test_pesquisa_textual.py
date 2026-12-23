from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from django.utils import timezone
from model_bakery import baker

from sapl.base.search_indexes import SessaoPlenariaIndex
from sapl.materia.models import DocumentoAcessorio, MateriaLegislativa
from sapl.norma.models import NormaJuridica
from sapl.sessao.models import SessaoPlenaria, TipoSessaoPlenaria


URL_BUSCA = '/sistema/pesquisa-textual'


@pytest.fixture
def indice(monkeypatch):
    busca = Mock()
    monkeypatch.setattr('sapl.base.views.SearchQuerySet', lambda: busca)

    def retornar(*objetos):
        resultados = [
            SimpleNamespace(object=obj, model=type(obj), pk=str(obj.pk))
            if obj is not None
            else SimpleNamespace(object=None, model=NormaJuridica, pk='-1')
            for obj in objetos
        ]
        busca.filter.return_value = MagicMock()
        busca.filter.return_value.__iter__.return_value = iter(resultados)
        busca.filter.return_value.__getitem__.side_effect = (
            resultados.__getitem__)
        return busca.filter

    return retornar


@pytest.mark.django_db
def test_busca_mista_exibe_ementas_e_identificacao_da_sessao(client, indice):
    norma = baker.make(NormaJuridica, ementa='Institui o programa')
    materia = baker.make(MateriaLegislativa, ementa='Altera a lei')
    documento = baker.make(DocumentoAcessorio, ementa='Parecer')
    sessao = baker.make(SessaoPlenaria, data_inicio=timezone.localdate())
    nome_sessao = str(sessao)
    consulta = indice(norma, sessao, materia, documento)

    resposta = client.get(URL_BUSCA, {'q': '  lei  '})

    consulta.assert_called_once_with(content='lei')
    assert resposta.status_code == 200
    dados = resposta.json()
    assert dados['parametros'] == 'lei'
    assert dados['total'] == 4
    assert [(item['pk'], item['text'], item['model'])
            for item in dados['resultados']] == [
        (norma.pk, 'Institui o programa', str(NormaJuridica)),
        (sessao.pk, nome_sessao, str(SessaoPlenaria)),
        (materia.pk, 'Altera a lei', str(MateriaLegislativa)),
        (documento.pk, 'Parecer', str(DocumentoAcessorio)),
    ]
    objeto_norma = dados['resultados'][0]['objeto']
    assert "'ementa': 'Institui o programa'" in objeto_norma
    assert str(sessao) == nome_sessao


@pytest.mark.django_db
@pytest.mark.parametrize('autenticado', [False, True])
def test_busca_respeita_visibilidade_e_ignora_resultado_excluido(
        client, django_user_model, indice, autenticado):
    futura = timezone.localdate() + timedelta(days=30)
    oculta = baker.make(SessaoPlenaria, data_inicio=futura, iniciada=False,
                        publicar_pauta=False)
    publicada = baker.make(SessaoPlenaria, data_inicio=futura, iniciada=False,
                           publicar_pauta=True)
    indice(oculta, None, publicada)
    if autenticado:
        client.force_login(baker.make(django_user_model))

    resposta = client.get(URL_BUSCA, {'q': 'lei'})

    assert resposta.status_code == 200
    dados = resposta.json()
    ids = [item['pk'] for item in dados['resultados']]
    ids_esperados = [oculta.pk, publicada.pk]
    assert ids == (ids_esperados if autenticado else ids_esperados[1:])
    assert dados['total'] == len(ids)


@pytest.mark.django_db
@pytest.mark.parametrize('parametros, esperados', [
    ({}, {'total': 0, 'resultados': []}),
    ({'q': ''}, {'total': 0, 'resultados': []}),
    ({'q': '   '}, {'total': 0, 'resultados': []}),
    ({'q': 'inexistente'}, {
        'total': 0, 'parametros': 'inexistente', 'resultados': []}),
])
def test_busca_sem_resultados(client, indice, parametros, esperados):
    consulta = indice()

    resposta = client.get(URL_BUSCA, parametros)

    assert resposta.status_code == 200
    assert resposta.json() == esperados
    if 'parametros' in esperados:
        consulta.assert_called_once_with(content='inexistente')
    else:
        consulta.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize('com_excluido, total', [(False, 100), (True, 99)])
def test_busca_preserva_a_ordem_dos_primeiros_100_resultados(
        client, indice, com_excluido, total):
    materias = list(reversed(baker.make(MateriaLegislativa, _quantity=101)))
    candidatos = [None, *materias] if com_excluido else materias
    consulta = indice(*candidatos)

    resposta = client.get(URL_BUSCA, {'q': 'lei'})

    consulta.return_value.__getitem__.assert_called_once_with(slice(None, 100))
    assert resposta.status_code == 200
    dados = resposta.json()
    assert dados['total'] == total
    assert [item['pk'] for item in dados['resultados']] == [
        materia.pk for materia in materias[:total]
    ]


@pytest.mark.django_db
def test_indice_carrega_relacionamentos_da_sessao(django_assert_num_queries):
    numeracao = TipoSessaoPlenaria.TIPO_NUMERACAO_CHOICES
    tipo = baker.make(
        TipoSessaoPlenaria,
        tipo_numeracao=numeracao.sessao_legislativa,
    )
    sessao = baker.make(SessaoPlenaria, tipo=tipo)
    texto_esperado = str(sessao)
    sessoes = SessaoPlenariaIndex().read_queryset()
    sessao_carregada = sessoes.get(pk=sessao.pk)

    with django_assert_num_queries(0):
        assert str(sessao_carregada) == texto_esperado

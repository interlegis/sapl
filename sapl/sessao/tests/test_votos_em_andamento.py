"""
Na votação nominal, o voto dado pelo tablet fica sem votacao até a Mesa
encerrar. As telas públicas da sessão (extrato, ata em PDF, relatório de
votações nominais e transparência da votação) só mostram votos já apurados.

As votações de sessões ocultas seguem a regra de restringe_sessoes_visiveis
nessas telas, no detalhe da votação nominal do expediente e na pesquisa e no
detalhe da matéria.
"""
import datetime

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker

from sapl.base.models import AppConfig, CasaLegislativa
from sapl.materia.models import MateriaLegislativa, TipoMateriaLegislativa
from sapl.parlamentares.models import Parlamentar
from sapl.sessao.models import (ExpedienteMateria, OrdemDia, PresencaOrdemDia,
                                RegistroVotacao, SessaoPlenaria,
                                SessaoPlenariaPresenca, TipoResultadoVotacao,
                                VotoParlamentar)

NOMINAL = 2


@pytest.fixture(autouse=True)
def limpa_cache_appconfig():
    # o cache em arquivo sobrevive ao rollback do teste
    cache.clear()
    yield
    cache.clear()


def _sessao(dias, iniciada):
    return baker.make(
        SessaoPlenaria,
        data_inicio=timezone.localdate() + datetime.timedelta(days=dias),
        iniciada=iniciada, publicar_pauta=False)


def _parlamentar(nome):
    return baker.make(Parlamentar, nome_parlamentar=nome,
                      nome_completo=nome, ativo=True)


def _materia(tipo, numero):
    return baker.make(MateriaLegislativa, tipo=tipo, numero=numero, ano=2026)


def _apurar(materia_sessao, campo, votos, **kwargs):
    votacao = baker.make(RegistroVotacao, materia=materia_sessao.materia,
                         numero_votos_sim=len(votos), numero_votos_nao=0,
                         numero_abstencoes=0, observacao='Apurada',
                         **{campo: materia_sessao}, **kwargs)
    for parlamentar, voto in votos:
        baker.make(VotoParlamentar, votacao=votacao, voto=voto,
                   parlamentar=parlamentar, **{campo: materia_sessao})
    return votacao


@pytest.fixture
def sessao_em_votacao(db):
    """
    Sessão iniciada hoje com uma votação nominal aberta na ordem do dia e
    outra no expediente, ambas com votos dados pelo tablet e ainda não
    apurados, e uma votação nominal já encerrada na ordem do dia.
    """
    baker.make(AppConfig, mostrar_voto=False)
    sessao = _sessao(0, iniciada=True)
    tipo = baker.make(TipoMateriaLegislativa, sigla='PLT',
                      descricao='Projeto de Teste')
    ana, bia, caio = (_parlamentar(nome) for nome in
                      ('Ana Votante', 'Bia Votante', 'Caio Votante'))
    for parlamentar in (ana, bia, caio):
        baker.make(PresencaOrdemDia, sessao_plenaria=sessao,
                   parlamentar=parlamentar)
        baker.make(SessaoPlenariaPresenca, sessao_plenaria=sessao,
                   parlamentar=parlamentar)

    ordem_aberta = baker.make(OrdemDia, sessao_plenaria=sessao,
                              materia=_materia(tipo, 1), numero_ordem=1,
                              tipo_votacao=NOMINAL, votacao_aberta=True)
    baker.make(VotoParlamentar, ordem=ordem_aberta, votacao=None,
               parlamentar=ana, voto='Sim')
    baker.make(VotoParlamentar, ordem=ordem_aberta, votacao=None,
               parlamentar=bia, voto='Não')

    expediente_aberto = baker.make(ExpedienteMateria, sessao_plenaria=sessao,
                                   materia=_materia(tipo, 2), numero_ordem=1,
                                   tipo_votacao=NOMINAL, votacao_aberta=True)
    baker.make(VotoParlamentar, expediente=expediente_aberto, votacao=None,
               parlamentar=caio, voto='Abstenção')

    ordem_encerrada = baker.make(OrdemDia, sessao_plenaria=sessao,
                                 materia=_materia(tipo, 3), numero_ordem=2,
                                 tipo_votacao=NOMINAL,
                                 resultado='Aprovada')
    _apurar(ordem_encerrada, 'ordem', [(caio, 'Sim')])

    return {'sessao': sessao, 'tipo': tipo, 'ordem_aberta': ordem_aberta,
            'expediente_aberto': expediente_aberto,
            'ordem_encerrada': ordem_encerrada}


VOTOS_EM_ANDAMENTO = ('Ana Votante - Sim', 'Bia Votante - Não',
                      'Caio Votante - Abstenção')


@pytest.mark.django_db(transaction=False)
def test_extrato_nao_mostra_voto_ainda_nao_apurado(client, sessao_em_votacao):
    url = reverse('sapl.sessao:resumo_ata',
                  kwargs={'pk': sessao_em_votacao['sessao'].pk})

    response = client.get(url)

    assert response.status_code == 200
    html = response.content.decode()
    for voto in VOTOS_EM_ANDAMENTO:
        assert voto not in html
    assert 'Caio Votante - Sim' in html


@pytest.mark.django_db(transaction=False)
def test_pdf_da_ata_nao_mostra_voto_ainda_nao_apurado(
        client, sessao_em_votacao, monkeypatch):
    baker.make(CasaLegislativa)
    capturado = {}

    def make_pdf(base_url, main_template, header_template, **kwargs):
        capturado['html'] = main_template
        return b'%PDF-teste'

    monkeypatch.setattr('sapl.relatorios.views.make_pdf', make_pdf)
    url = reverse('sapl.relatorios:resumo_ata_pdf',
                  kwargs={'pk': sessao_em_votacao['sessao'].pk})

    assert client.get(url).status_code == 200
    for voto in VOTOS_EM_ANDAMENTO:
        assert voto not in capturado['html']
    assert 'Caio Votante - Sim' in capturado['html']


URL_RELATORIO = 'sapl.relatorios:relatorio_votacoes_nominais'


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('formato', ['json', 'csv'])
def test_relatorio_de_votacoes_nominais_exporta_so_votos_apurados(
        client, sessao_em_votacao, formato):
    response = client.get(reverse(URL_RELATORIO), {'format': formato})

    assert response.status_code == 200
    conteudo = response.content.decode()
    assert 'Caio Votante' in conteudo
    assert 'Ana Votante' not in conteudo
    assert 'Bia Votante' not in conteudo
    assert 'Abstenção' not in conteudo


@pytest.fixture
def votacao_de_sessao_oculta(db):
    """Votação nominal registrada numa sessão futura, oculta do público."""
    oculta = _sessao(30, iniciada=False)
    ordem = baker.make(OrdemDia, sessao_plenaria=oculta,
                       materia=baker.make(MateriaLegislativa),
                       tipo_votacao=NOMINAL, resultado='Aprovada')
    _apurar(ordem, 'ordem', [(_parlamentar('Dora Oculta'), 'Sim')])
    return ordem


@pytest.mark.django_db(transaction=False)
def test_relatorio_de_votacoes_nominais_respeita_sessao_oculta(
        client, votacao_de_sessao_oculta):
    url = reverse(URL_RELATORIO)

    exportado = client.get(url, {'format': 'json'}).json()['results']
    assert exportado == []

    client.force_login(baker.make(get_user_model(), username='operador'))
    exportado = client.get(url, {'format': 'json'}).json()['results']
    assert [linha['parlamentar__nome_parlamentar']
            for linha in exportado] == ['Dora Oculta']


def _url_transparencia(nome, materia_sessao, materia):
    return reverse(f'sapl.sessao:{nome}',
                   kwargs={'pk': materia_sessao.sessao_plenaria_id,
                           'oid': materia_sessao.pk,
                           'mid': materia_sessao.materia_id}
                   ) + f'?&materia={materia}'


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('nome', ['votacao_nominal_transparencia',
                                  'votacao_simbolica_transparencia'])
def test_transparencia_sem_votacao_registrada_responde_404(
        client, sessao_em_votacao, nome):
    """
    Antes, a votação ainda aberta quebrava a tela (500); a tela nominal
    montava, antes de quebrar, a consulta dos votos com votacao=None.
    """
    abertas = ((sessao_em_votacao['ordem_aberta'], 'ordem'),
               (sessao_em_votacao['expediente_aberto'], 'expediente'))

    for materia_sessao, materia in abertas:
        url = _url_transparencia(nome, materia_sessao, materia)
        assert client.get(url).status_code == 404, url


@pytest.mark.django_db(transaction=False)
def test_transparencia_da_votacao_registrada_mostra_os_votos_apurados(
        client, sessao_em_votacao):
    url = _url_transparencia('votacao_nominal_transparencia',
                             sessao_em_votacao['ordem_encerrada'], 'ordem')

    response = client.get(url)

    assert response.status_code == 200
    html = response.content.decode()
    assert 'Caio Votante' in html
    assert 'Ana Votante' not in html


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('nome', ['votacao_nominal_transparencia',
                                  'votacao_simbolica_transparencia'])
def test_transparencia_de_sessao_oculta_so_com_login(
        client, votacao_de_sessao_oculta, nome):
    url = _url_transparencia(nome, votacao_de_sessao_oculta, 'ordem')

    assert client.get(url).status_code == 404

    client.force_login(baker.make(get_user_model(), username='operador'))
    assert client.get(url).status_code == 200


def _url_detalhe_expediente(expediente):
    return reverse('sapl.sessao:votacaonominalexpdetail',
                   kwargs={'pk': expediente.sessao_plenaria_id,
                           'oid': expediente.pk,
                           'mid': expediente.materia_id})


@pytest.mark.django_db(transaction=False)
def test_detalhe_da_votacao_nominal_do_expediente(client, sessao_em_votacao):
    """
    A rota não tem link nas telas, mas é pública. Sem votação registrada,
    404 (antes, 500); a votação registrada mostra os votos apurados.
    """
    aberto = sessao_em_votacao['expediente_aberto']
    assert client.get(_url_detalhe_expediente(aberto)).status_code == 404

    encerrado = baker.make(ExpedienteMateria,
                           sessao_plenaria=sessao_em_votacao['sessao'],
                           materia=baker.make(MateriaLegislativa),
                           numero_ordem=2, tipo_votacao=NOMINAL,
                           resultado='Aprovada')
    _apurar(encerrado, 'expediente', [(_parlamentar('Gil Votante'), 'Não')])

    response = client.get(_url_detalhe_expediente(encerrado))
    assert response.status_code == 200
    assert 'Gil Votante' in response.content.decode()


@pytest.mark.django_db(transaction=False)
def test_detalhe_da_votacao_nominal_do_expediente_de_sessao_oculta(client):
    expediente = baker.make(ExpedienteMateria,
                            sessao_plenaria=_sessao(30, iniciada=False),
                            materia=baker.make(MateriaLegislativa),
                            tipo_votacao=NOMINAL, resultado='Aprovada')
    _apurar(expediente, 'expediente', [(_parlamentar('Eva Oculta'), 'Sim')])
    url = _url_detalhe_expediente(expediente)

    assert client.get(url).status_code == 404

    client.force_login(baker.make(get_user_model(), username='operador'))
    response = client.get(url)
    assert response.status_code == 200
    assert 'Eva Oculta' in response.content.decode()


@pytest.fixture
def materia_votada_em_sessao_oculta(db):
    """Matéria com votação nominal registrada numa sessão oculta."""
    tipo = baker.make(TipoMateriaLegislativa, sigla='PLO',
                      descricao='Projeto Oculto')
    materia = _materia(tipo, 7)
    oculta = _sessao(30, iniciada=False)
    ordem = baker.make(OrdemDia, sessao_plenaria=oculta, materia=materia,
                       tipo_votacao=NOMINAL, resultado='Aprovada')
    _apurar(ordem, 'ordem', [(_parlamentar('Fabio Oculto'), 'Sim')],
            tipo_resultado_votacao=baker.make(TipoResultadoVotacao,
                                              nome='Resultado Antecipado'))
    return {'materia': materia,
            'link_sessao': reverse('sapl.sessao:ordemdia_list',
                                   kwargs={'pk': oculta.pk})}


def _pesquisa(client, materia):
    response = client.get(reverse('sapl.materia:pesquisar_materia'),
                          {'tipo': materia.tipo_id, 'numero': materia.numero,
                           'ano': materia.ano})
    assert response.status_code == 200
    html = response.content.decode()
    # a matéria está no resultado da pesquisa
    assert reverse('sapl.materia:materialegislativa_detail',
                   kwargs={'pk': materia.pk}) in html
    return html


@pytest.mark.django_db(transaction=False)
def test_pesquisa_de_materias_nao_mostra_votacao_de_sessao_oculta(
        client, materia_votada_em_sessao_oculta):
    materia = materia_votada_em_sessao_oculta['materia']
    link_sessao = materia_votada_em_sessao_oculta['link_sessao']

    html = _pesquisa(client, materia)
    assert 'Fabio Oculto' not in html
    assert 'Resultado Antecipado' not in html
    assert link_sessao not in html

    client.force_login(baker.make(get_user_model(), username='operador'))
    html = _pesquisa(client, materia)
    assert 'Fabio Oculto' in html
    assert 'Resultado Antecipado' in html
    assert link_sessao in html


@pytest.mark.django_db(transaction=False)
def test_detalhe_da_materia_nao_mostra_votacao_de_sessao_oculta(
        client, materia_votada_em_sessao_oculta):
    materia = materia_votada_em_sessao_oculta['materia']
    link_sessao = materia_votada_em_sessao_oculta['link_sessao']
    url = reverse('sapl.materia:materialegislativa_detail',
                  kwargs={'pk': materia.pk})

    response = client.get(url)
    assert response.status_code == 200
    assert link_sessao not in response.content.decode()

    client.force_login(baker.make(get_user_model(), username='operador'))
    assert link_sessao in client.get(url).content.decode()

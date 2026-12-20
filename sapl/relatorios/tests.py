import datetime
from contextlib import contextmanager
from datetime import date, time
from unittest import mock
from urllib.parse import urlparse

import pytest
from django.conf import settings
from django.contrib.auth.models import AnonymousUser, Permission
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.template.loader import render_to_string
from django.urls import resolve, reverse
from model_bakery import baker

from sapl.base.models import Autor, CasaLegislativa
from sapl.materia.models import (Autoria, MateriaLegislativa, Numeracao,
                                 StatusTramitacao, Tramitacao)
from sapl.norma.models import AutoriaNorma, NormaJuridica
from sapl.parlamentares.models import Legislatura, Parlamentar
from sapl.protocoloadm.models import Protocolo
from sapl.relatorios import urls as relatorios_urls
from sapl.relatorios import views as relatorios_views
from sapl.relatorios.templates import pdf_etiqueta_protocolo_gerar
from sapl.relatorios.views import get_sessao_plenaria
from sapl.sessao.models import (ExpedienteMateria, ExpedienteSessao, OrdemDia,
                                OradorExpediente, OradorOrdemDia,
                                RegistroLeitura, RegistroVotacao,
                                RetiradaPauta, SessaoPlenaria, TipoExpediente,
                                TipoResultadoVotacao, VotoParlamentar)
from sapl.sessao.views import get_expedientes


def cria_sessao_com_expedientes():
    """Cria uma sessão cujos expedientes têm `ordenacao` inversa à ordem
    alfabética dos nomes -- o caso que expõe o OSTicket #125461."""
    sessao = baker.make(SessaoPlenaria)
    tipo_leitura = baker.make(
        TipoExpediente, nome='Leitura e Aprovação da Ata', ordenacao=1)
    tipo_grande = baker.make(
        TipoExpediente, nome='Grande Expediente', ordenacao=2)

    for tipo in (tipo_grande, tipo_leitura):
        baker.make(ExpedienteSessao, sessao_plenaria=sessao, tipo=tipo,
                   conteudo='<p>Conteúdo de {}.</p>'.format(tipo.nome))

    return sessao


@pytest.mark.django_db(transaction=False)
def test_relatorio_sessao_respeita_ordenacao_do_tipo_expediente():
    """O PDF da Sessão Plenária deve seguir o campo `ordenacao` de
    TipoExpediente, e não a ordem alfabética do nome."""
    sessao = cria_sessao_com_expedientes()
    casa = baker.make(CasaLegislativa)
    user = baker.make('auth.User')

    lst_expedientes = get_sessao_plenaria(sessao, casa, user)[6]
    nomes = [e['nom_expediente'] for e in lst_expedientes]

    assert nomes == ['Leitura e Aprovação da Ata', 'Grande Expediente']


@pytest.mark.django_db(transaction=False)
def test_relatorio_sessao_tem_mesma_ordem_de_expedientes_do_resumo():
    """O PDF e o Resumo exibido em tela não podem divergir: foi essa
    divergência que originou o OSTicket #125461."""
    sessao = cria_sessao_com_expedientes()
    casa = baker.make(CasaLegislativa)
    user = baker.make('auth.User')

    do_pdf = [e['nom_expediente']
              for e in get_sessao_plenaria(sessao, casa, user)[6]]
    da_tela = [e['tipo'].nome for e in get_expedientes(sessao)['expedientes']]

    assert do_pdf == da_tela


MSG_AUTOR_OU_PERIODO = 'Selecione um autor ou informe o período'


def params_materias_por_autor(autor='', inicio='', fim='', **extra):
    return dict(tipo='', data_apresentacao_0=inicio,
                data_apresentacao_1=fim, autoria__autor=autor,
                pesquisar='Pesquisar', **extra)


def params_normas_por_autor(autor='', inicio='', fim='', **extra):
    return dict(tipo='', data_0=inicio, data_1=fim,
                autorianorma__autor=autor, pesquisar='Pesquisar', **extra)


def cria_materia(numero, data_apresentacao, autores):
    materia = baker.make(MateriaLegislativa, numero=numero,
                         ano=data_apresentacao.year,
                         data_apresentacao=data_apresentacao,
                         ementa='Ementa da matéria {}'.format(numero))
    for i, autor in enumerate(autores):
        baker.make(Autoria, materia=materia, autor=autor,
                   primeiro_autor=(i == 0))
    return materia


def cria_norma(numero, data_norma, autores):
    norma = baker.make(NormaJuridica, numero=numero, ano=data_norma.year,
                       data=data_norma,
                       ementa='Ementa da norma {}'.format(numero))
    for i, autor in enumerate(autores):
        baker.make(AutoriaNorma, norma=norma, autor=autor,
                   primeiro_autor=(i == 0))
    return norma


@pytest.fixture
def pdf_html(monkeypatch):
    """Troca o WeasyPrint por uma captura do HTML que iria para o PDF."""
    baker.make(CasaLegislativa, cep='')
    capturado = {}

    def make_pdf(base_url, main_template, header_template, **kwargs):
        capturado['html'] = main_template
        return b'%PDF-fake'

    monkeypatch.setattr(relatorios_views, 'make_pdf', make_pdf)
    return capturado


@pytest.mark.django_db(transaction=False)
def test_materias_por_autor_sem_autor_e_sem_periodo_pede_filtro(client):
    response = client.get(reverse('sapl.relatorios:materia_por_autor'),
                          params_materias_por_autor())

    assert MSG_AUTOR_OU_PERIODO in response.content.decode()
    assert not response.context.get('show_results')


@pytest.mark.django_db(transaction=False)
def test_materias_por_autor_sem_autor_lista_materias_do_periodo(client):
    """OSTicket #885134: sem autor, a pesquisa por período deve listar as
    matérias do período, uma vez cada, mesmo as de mais de um autor."""
    ana = baker.make(Autor, nome='Ana')
    bruno = baker.make(Autor, nome='Bruno')
    m1 = cria_materia(1, date(2025, 3, 1), [ana, bruno])
    m2 = cria_materia(2, date(2025, 6, 1), [bruno])
    cria_materia(3, date(2024, 1, 1), [ana])

    response = client.get(
        reverse('sapl.relatorios:materia_por_autor'),
        params_materias_por_autor(inicio='01/01/2025', fim='31/12/2025'))

    assert list(response.context['object_list']) == [m2, m1]
    content = response.content.decode()
    assert 'Autor: Todos' in content
    assert 'Autor(es)' in content


@pytest.mark.django_db(transaction=False)
def test_materias_por_autor_com_autor_dispensa_periodo(client):
    ana = baker.make(Autor, nome='Ana')
    bruno = baker.make(Autor, nome='Bruno')
    m1 = cria_materia(1, date(2025, 3, 1), [ana, bruno])
    cria_materia(2, date(2025, 6, 1), [bruno])
    m3 = cria_materia(3, date(2024, 1, 1), [ana])

    response = client.get(reverse('sapl.relatorios:materia_por_autor'),
                          params_materias_por_autor(autor=ana.pk))

    assert list(response.context['object_list']) == [m1, m3]


@pytest.mark.django_db(transaction=False)
def test_materias_por_autor_pdf_lista_materias(client, pdf_html):
    """OSTicket #885134: o PDF saía "Nenhum documento encontrado" mesmo com
    a tela listando as matérias do autor."""
    ana = baker.make(Autor, nome='Ana')
    cria_materia(1, date(2025, 3, 1), [ana])

    response = client.get(
        reverse('sapl.relatorios:materia_por_autor'),
        params_materias_por_autor(autor=ana.pk, relatorio='on'))

    assert response['Content-Type'].startswith('application/pdf')
    assert 'Ementa da matéria 1' in pdf_html['html']
    assert 'Nenhum documento encontrado' not in pdf_html['html']


@pytest.mark.django_db(transaction=False)
def test_materias_por_autor_pdf_sem_filtro_volta_ao_form(client, pdf_html):
    response = client.get(
        reverse('sapl.relatorios:materia_por_autor'),
        params_materias_por_autor(relatorio='on'))

    assert response['Content-Type'].startswith('text/html')
    assert MSG_AUTOR_OU_PERIODO in response.content.decode()
    assert 'html' not in pdf_html


@pytest.mark.django_db(transaction=False)
def test_normas_por_autor_sem_autor_e_sem_periodo_pede_filtro(client):
    response = client.get(reverse('sapl.relatorios:normas_por_autor'),
                          params_normas_por_autor())

    assert MSG_AUTOR_OU_PERIODO in response.content.decode()
    assert not response.context.get('show_results')


@pytest.mark.django_db(transaction=False)
def test_normas_por_autor_sem_autor_agrupa_pelo_primeiro_autor(client):
    ana = baker.make(Autor, nome='Ana')
    bruno = baker.make(Autor, nome='Bruno')
    n1 = cria_norma('1', date(2025, 3, 1), [ana, bruno])
    n2 = cria_norma('2', date(2025, 6, 1), [bruno])
    cria_norma('3', date(2024, 1, 1), [ana])

    response = client.get(
        reverse('sapl.relatorios:normas_por_autor'),
        params_normas_por_autor(inicio='01/01/2025', fim='31/12/2025'))

    assert list(response.context['object_list']) == [n1, n2]
    content = response.content.decode()
    assert 'Autor: Todos' in content
    assert 'Autor: Ana' in content
    assert 'Autor: Bruno' in content


RELATORIOS_RML_REMOVIDOS = [
    '/relatorios/materia',
    '/relatorios/espelho',
    '/relatorios/protocolo',
    '/relatorios/capa-processo',
    '/relatorios/relatorio-documento-administrativo',
    '/relatorios/ordem-dia',
]


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('cliente', ['client', 'admin_client'])
@pytest.mark.parametrize('url', RELATORIOS_RML_REMOVIDOS)
def test_relatorios_rml_sem_uso_foram_removidos(request, cliente, url):
    response = request.getfixturevalue(cliente).get(url)

    assert response.status_code == 404


@pytest.mark.django_db(transaction=False)
def test_pdf_antigo_da_sessao_redireciona_para_o_atual(client):
    sessao = baker.make(SessaoPlenaria)

    response = client.get('/relatorios/{}/sessao-plenaria'.format(sessao.pk))

    assert response.status_code == 301
    assert response['Location'] == reverse(
        'sapl.relatorios:relatorio_sessao_plenaria_pdf',
        kwargs={'pk': sessao.pk})


@pytest.fixture
def etiqueta_protocolo(monkeypatch):
    """Cria o protocolo 7/2020 e troca o gerador RML da etiqueta por uma
    captura dos protocolos que iriam para o PDF."""
    baker.make(CasaLegislativa, uf='DF', cep='')
    baker.make(Protocolo, numero=7, ano=2020, tipo_processo=0,
               interessado='Interessado do protocolo',
               assunto_ementa='Assunto do protocolo',
               data=date(2020, 1, 2), hora=time(10, 0), anulado=False,
               autor=None, tipo_materia=None, tipo_documento=None)
    capturado = []

    def principal(imagem, lst_protocolos, dic_cabecalho, lst_rodape):
        capturado.append(lst_protocolos)
        return b'%PDF-fake'

    monkeypatch.setattr(pdf_etiqueta_protocolo_gerar, 'principal', principal)
    return capturado


def url_etiqueta_protocolo():
    return reverse('sapl.relatorios:relatorio_etiqueta_protocolo',
                   kwargs={'nro': 7, 'ano': 2020})


@pytest.mark.django_db(transaction=False)
def test_etiqueta_protocolo_sem_login_vai_para_o_login(
        client, etiqueta_protocolo):
    response = client.get(url_etiqueta_protocolo())

    assert response.status_code == 302
    assert urlparse(response.url).path == urlparse(settings.LOGIN_URL).path
    assert etiqueta_protocolo == []


@pytest.mark.django_db(transaction=False)
def test_etiqueta_protocolo_sem_permissao_nao_gera_pdf(
        client, django_user_model, etiqueta_protocolo):
    usuario = django_user_model.objects.create_user(username='sem_permissao')
    client.force_login(usuario)

    response = client.get(url_etiqueta_protocolo())

    assert response.status_code == 302
    assert etiqueta_protocolo == []


@pytest.mark.django_db(transaction=False)
def test_etiqueta_protocolo_com_permissao_gera_pdf(
        client, django_user_model, etiqueta_protocolo):
    usuario = django_user_model.objects.create_user(username='protocolo')
    usuario.user_permissions.add(Permission.objects.get(
        content_type__app_label='protocoloadm', codename='detail_protocolo'))
    client.force_login(usuario)

    response = client.get(url_etiqueta_protocolo())

    assert response.status_code == 200
    assert response['Content-Type'] == 'application/pdf'
    assert response.content == b'%PDF-fake'
    [protocolos] = etiqueta_protocolo
    assert [p['titulo'] for p in protocolos] == ['7/2020']


MSG_PERIODO_INICIAL = 'Preencha a data do Período Inicial.'
MSG_PERIODO_FINAL = 'Preencha a data do Período Final.'


@pytest.fixture
def legislatura():
    return baker.make(Legislatura, numero=1, data_inicio=date(2021, 1, 1),
                      data_fim=date(2024, 12, 31),
                      data_eleicao=date(2020, 10, 1))


def params_presenca(legislatura, inicio='', fim='', **extra):
    return dict(legislatura=legislatura.pk, sessao_legislativa='', tipo='',
                data_inicio_0=inicio, data_inicio_1=fim,
                pesquisar='Pesquisar', **extra)


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('inicio, fim, msg', [
    ('01/02/2021', '', MSG_PERIODO_FINAL),
    ('', '31/12/2021', MSG_PERIODO_INICIAL),
])
def test_presenca_com_periodo_incompleto_pede_a_outra_data(
        client, legislatura, inicio, fim, msg):
    """Com só uma das datas do período, a pesquisa dava erro 500."""
    response = client.get(reverse('sapl.relatorios:presenca_sessao'),
                          params_presenca(legislatura, inicio, fim))

    assert response.status_code == 200
    assert response.content.decode().count(msg) == 1
    assert not response.context.get('show_results')


@pytest.mark.django_db(transaction=False)
def test_presenca_pdf_com_periodo_incompleto_volta_ao_form(
        client, legislatura, pdf_html):
    response = client.get(
        reverse('sapl.relatorios:presenca_sessao'),
        params_presenca(legislatura, inicio='01/02/2021', relatorio='on'))

    assert response['Content-Type'].startswith('text/html')
    assert MSG_PERIODO_FINAL in response.content.decode()
    assert 'html' not in pdf_html


@pytest.mark.django_db(transaction=False)
def test_presenca_com_periodo_completo_mostra_resultado(client, legislatura):
    response = client.get(
        reverse('sapl.relatorios:presenca_sessao'),
        params_presenca(legislatura, '01/02/2021', '31/12/2021'))

    assert response.context['show_results']
    assert response.context['periodo'] == '01/02/2021 - 31/12/2021'
    content = response.content.decode()
    assert MSG_PERIODO_INICIAL not in content
    assert MSG_PERIODO_FINAL not in content


@pytest.mark.django_db(transaction=False)
def test_presenca_sem_as_datas_na_url_usa_o_periodo_da_legislatura(
        client, legislatura):
    """Sem as chaves data_inicio_0 e data_inicio_1 na URL, a view dava
    erro 500 (MultiValueDictKeyError)."""
    response = client.get(reverse('sapl.relatorios:presenca_sessao'),
                          {'legislatura': legislatura.pk})

    assert response.status_code == 200
    assert response.context['show_results']
    assert response.context['date_range'] == [legislatura.data_inicio,
                                               legislatura.data_fim]


@pytest.mark.django_db(transaction=False)
def test_presenca_campo_do_periodo_tem_o_nome_usado_nas_mensagens(client):
    response = client.get(reverse('sapl.relatorios:presenca_sessao'))

    assert 'Período (Inicial - Final)' in response.content.decode()


URLS_RELATORIO_MIXIN = sorted(
    url.name for url in relatorios_urls.urlpatterns
    if issubclass(getattr(url.callback, 'view_class', object),
                  relatorios_views.RelatorioMixin))


@contextmanager
def espia_get_context_data(url):
    """Conta as chamadas a get_context_data da view da URL, sem mudar o que
    ele faz."""
    view_class = resolve(url).func.view_class
    with mock.patch.object(view_class, 'get_context_data', autospec=True,
                           side_effect=view_class.get_context_data) as espia:
        yield espia


def test_urls_relatorio_mixin_inclui_os_relatorios():
    assert {'materia_por_autor', 'presenca_sessao',
            'relatorio_votacoes_nominais'} <= set(URLS_RELATORIO_MIXIN)


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('url_name', URLS_RELATORIO_MIXIN)
def test_relatorio_monta_contexto_uma_vez(client, url_name):
    url = reverse('sapl.relatorios:' + url_name)

    with espia_get_context_data(url) as espia:
        response = client.get(url)

    assert response.status_code == 200
    assert espia.call_count == 1


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('com_autor, pdf, content_type', [
    (True, False, 'text/html'),
    (True, True, 'application/pdf'),
    # Form inválido com o PDF marcado: volta à tela com o erro
    (False, True, 'text/html'),
])
def test_relatorio_monta_contexto_uma_vez_na_pesquisa_e_no_pdf(
        client, pdf_html, com_autor, pdf, content_type):
    ana = baker.make(Autor, nome='Ana')
    cria_materia(1, date(2025, 3, 1), [ana])
    url = reverse('sapl.relatorios:materia_por_autor')
    params = params_materias_por_autor(autor=ana.pk if com_autor else '')
    if pdf:
        params['relatorio'] = 'on'

    with espia_get_context_data(url) as espia:
        response = client.get(url, params)

    assert response['Content-Type'].startswith(content_type)
    assert espia.call_count == 1
    if content_type == 'application/pdf':
        assert 'Ementa da matéria 1' in pdf_html['html']
    else:
        assert 'html' not in pdf_html
        content = response.content.decode()
        assert ('Ementa da matéria 1' in content) == com_autor
        assert (MSG_AUTOR_OU_PERIODO in content) != com_autor


@pytest.mark.django_db(transaction=False)
def test_relatorio_negado_responde_404_sem_montar_contexto(client,
                                                           monkeypatch):
    monkeypatch.setattr('sapl.utils.is_report_allowed', lambda request: False)
    url = reverse('sapl.relatorios:materia_por_autor')

    with espia_get_context_data(url) as espia:
        response = client.get(url, params_materias_por_autor())

    assert response.status_code == 404
    assert espia.call_count == 0


@pytest.mark.django_db(transaction=False)
def test_votacoes_nominais_pdf_lista_todas_as_votacoes(client, pdf_html,
                                                       monkeypatch):
    """A tela é paginada; o PDF traz todas as votações."""
    monkeypatch.setattr(relatorios_views.RelatorioVotacoesNominaisView,
                        'paginate_by', 2)
    for i in range(3):
        ordem = baker.make(OrdemDia, tipo_votacao=2,
                           materia__ementa='Ementa da votação {}'.format(i))
        baker.make(RegistroVotacao, ordem=ordem, materia=ordem.materia)
    url = reverse('sapl.relatorios:relatorio_votacoes_nominais')
    params = dict(tipo_id='', numero='', ano='', data_hora_0='',
                  data_hora_1='', pesquisar='Pesquisar')

    response = client.get(url, params)

    assert len(response.context['object_list']) == 2
    assert response.context['qtde_votacoes'] == 3

    response = client.get(url, dict(params, relatorio='on'))

    assert response['Content-Type'].startswith('application/pdf')
    assert 'Foram encontradas 3 votações.' in pdf_html['html']
    for i in range(3):
        assert 'Ementa da votação {}'.format(i) in pdf_html['html']


def cria_sessao_com_materias(n):
    sessao = baker.make(SessaoPlenaria, data_inicio=datetime.date(2026, 5, 10),
                        data_fim=None)
    parls = baker.make(Parlamentar, _quantity=3)
    status = baker.make(StatusTramitacao, descricao='Em análise')
    tipo_res = baker.make(TipoResultadoVotacao, nome='Aprovado')
    for i in range(n):
        for model, campo in ((ExpedienteMateria, 'expediente'),
                             (OrdemDia, 'ordem')):
            m = baker.make(MateriaLegislativa,
                           ementa='ementa %d' % i)
            for j, primeiro in enumerate((True, False)):
                autor = baker.make(Autor, nome='Autor %d-%d' % (i, j))
                baker.make(Autoria, materia=m, primeiro_autor=primeiro,
                           autor=autor)
            baker.make(Numeracao, materia=m)
            for d, turno in ((1, 'P'), (5, 'S'), (30, 'U')):
                baker.make(Tramitacao, materia=m, status=status, turno=turno,
                           data_tramitacao=datetime.date(2026, 5, d))
            item = baker.make(model, sessao_plenaria=sessao, materia=m,
                              numero_ordem=n - i, tipo_votacao=(i % 4) + 1,
                              observacao='obs')
            if i % 4 == 0:
                baker.make(RegistroLeitura, materia=m, **{campo: item})
            elif i % 4 == 1:
                rv = baker.make(RegistroVotacao, materia=m,
                                tipo_resultado_votacao=tipo_res,
                                **{campo: item})
                for p in parls:
                    baker.make(VotoParlamentar, votacao=rv, parlamentar=p,
                               voto='Sim', **{campo: item})
            elif i % 4 == 2:
                baker.make(RetiradaPauta, materia=m, **{campo: item})
    for p in parls:
        baker.make(OradorExpediente, sessao_plenaria=sessao, parlamentar=p)
        baker.make(OradorOrdemDia, sessao_plenaria=sessao, parlamentar=p)
    return sessao


@pytest.mark.django_db
def test_consultas_nao_crescem_com_numero_de_materias():
    casa = baker.make(CasaLegislativa)

    def conta(n):
        sessao = cria_sessao_com_materias(n)
        with CaptureQueriesContext(connection) as q:
            get_sessao_plenaria(sessao, casa, AnonymousUser())
        return len(q)

    conta(0)  # aquece o cache: o AppConfig.attr só vai ao banco na 1ª chamada
    assert conta(2) == conta(8)


@pytest.mark.django_db
def test_turno_ignora_tramitacao_posterior_a_sessao():
    casa = baker.make(CasaLegislativa)
    sessao = cria_sessao_com_materias(1)
    (_, _, _, _, _, _, _, lst_expediente_materia, _, _, _, lst_votacao,
     *_) = get_sessao_plenaria(sessao, casa, AnonymousUser())
    # tramitações de 01/05 (1º turno), 05/05 (2º) e 30/05 (único);
    # a sessão é em 10/05
    assert lst_expediente_materia[0]['des_turno'] == 'Segundo'
    assert lst_votacao[0]['des_turno'] == 'Segundo'


@pytest.mark.parametrize('template, variavel, titulo', [
    ('sessao/blocos_ata/materias_expediente.html', 'materia_expediente',
     'Matérias do Expediente'),
    ('sessao/blocos_ata/materias_ordem_dia.html', 'materias_ordem',
     'Matérias da Ordem do Dia'),
])
def test_ata_usa_um_paragrafo_por_materia(template, variavel, titulo):
    # Um único <p> com centenas de matérias torna a paginação do
    # WeasyPrint quadrática: a ata de uma sessão com ~600 matérias
    # levava minutos para gerar o PDF.
    materia = {'numero': 1, 'titulo': 'PL 1/2026', 'ementa': 'Ementa',
               'autor': ['Autor'], 'tipo_votacao': 'Simbólica',
               'resultado': 'Aprovado', 'voto_nominal': []}
    html = render_to_string(template, {variavel: [materia] * 3})

    assert html.count('<p ') == 3
    assert html.count(titulo) == 1
    # O último parágrafo mantém a margem de baixo antes do bloco seguinte
    assert html.count('margin-bottom: 0') == 2

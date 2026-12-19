from datetime import date, time
from urllib.parse import urlparse

import pytest
from django.conf import settings
from django.contrib.auth.models import Permission
from django.urls import reverse
from model_bakery import baker

from sapl.base.models import Autor, CasaLegislativa
from sapl.materia.models import Autoria, MateriaLegislativa
from sapl.norma.models import AutoriaNorma, NormaJuridica
from sapl.parlamentares.models import Legislatura
from sapl.protocoloadm.models import Protocolo
from sapl.relatorios import views as relatorios_views
from sapl.relatorios.templates import pdf_etiqueta_protocolo_gerar
from sapl.relatorios.views import get_sessao_plenaria
from sapl.sessao.models import ExpedienteSessao, SessaoPlenaria, TipoExpediente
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

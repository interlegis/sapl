from datetime import date

import pytest
from django.template.loader import render_to_string
from django.urls import reverse
from model_bakery import baker

from sapl.base.email_utils import criar_email_tramitacao
from sapl.base.models import AppConfig, CasaLegislativa
from sapl.crispy_layout_mixin import get_field_display
from sapl.materia.models import (Anexada, MateriaLegislativa, Orgao,
                                 StatusTramitacao, Tramitacao,
                                 UnidadeTramitacao)
from sapl.protocoloadm.models import TramitacaoAdministrativo
from sapl.sanitize import TextWithLinks, sanitize_field

OFICIO = 'https://example.org/oficio.pdf?ano=2026&numero=9'
DIARIO = 'http://example.org/diario#ato'
ACAO = (f'Ver <a target="_blank" href="{OFICIO}">Ofício</a> e '
        f'<a href="{DIARIO}">publicação</a>.')


def verificar_links(html):
    assert 'href="{}"'.format(OFICIO.replace('&', '&amp;')) in html
    assert f'href="{DIARIO}"' in html
    assert '>Ofício</a>' in html and '>publicação</a>' in html
    assert 'target="_blank"' in html
    assert 'rel="nofollow ugc noopener noreferrer"' in html
    assert '&lt;a ' not in html
    assert '&amp;amp;' not in html


def test_representacoes_do_texto_com_links():
    texto = TextWithLinks(ACAO)
    verificar_links(texto.as_html())
    assert texto.as_text() == 'Ver Ofício e publicação.'
    assert texto.for_storage() == texto.as_html()
    assert texto.as_parts() == [
        'Ver ',
        {'texto': 'Ofício', 'href': OFICIO, 'target': '_blank',
         'rel': 'nofollow ugc noopener noreferrer'},
        ' e ',
        {'texto': 'publicação', 'href': DIARIO,
         'rel': 'nofollow ugc noopener noreferrer'}, '.']


def test_texto_simples_e_escapado_apenas_para_html():
    texto = TextWithLinks('A & B, prazo < 10')
    assert texto.for_storage() == texto.as_text() == 'A & B, prazo < 10'
    assert texto.as_html() == 'A &amp; B, prazo &lt; 10'
    assert texto.as_parts() == ['A & B, prazo < 10']


def test_partes_preservam_ordem_espacos_e_entidades():
    texto = TextWithLinks(
        '  <a href="https://example.org/doc?a=2>1"> A &amp; B </a>'
        f'<a href="{DIARIO}">&lt;Diário&gt;</a>\n')
    assert texto.as_parts() == [
        '  ',
        {'texto': ' A & B ', 'href': 'https://example.org/doc?a=2>1',
         'rel': 'nofollow ugc noopener noreferrer'},
        {'texto': '<Diário>', 'href': DIARIO,
         'rel': 'nofollow ugc noopener noreferrer'}, '\n']


@pytest.mark.parametrize('entrada, esperado', [
    ('', ''),
    ('A &amp; B, prazo &lt; 10', 'A & B, prazo < 10'),
    ('A &amp;amp; B', 'A &amp; B'),
    ('<a href="/doc">Ler &lt;texto&gt;</a>', 'Ler <texto>'),
    ('<a href="/doc" target="_blank">Ofício</a>', 'Ofício'),
    ('<a href="mailto:teste@example.org">Contato</a>', 'Contato'),
])
def test_partes_sem_destino_valido_contem_so_texto(entrada, esperado):
    assert TextWithLinks(entrada).as_parts() == [esperado]


def test_links_estaveis_e_restritos_ao_texto_da_tramitacao_legislativa():
    salvo = sanitize_field(Tramitacao, 'texto', ACAO)
    verificar_links(salvo)
    assert sanitize_field(Tramitacao, 'texto', salvo) == salvo
    rotulos = 'Ver Ofício e publicação.'
    for modelo, campo in [(TramitacaoAdministrativo, 'texto'),
                          (MateriaLegislativa, 'ementa')]:
        assert sanitize_field(modelo, campo, ACAO) == rotulos


@pytest.mark.parametrize('destino', [
    'javascript:void(0)', 'data:text/plain,teste', 'mailto:teste@example.org',
    'tel:123', 'ftp://example.org/doc', '/doc', '//example.org/doc',
    'https://', 'https://[', 'https://example.org:99999/doc',
    'https://usuario@example.org/doc', 'https://exemplo invalido/doc',
])
def test_destino_invalido_preserva_rotulo_sem_link(destino):
    texto = f'<a href="{destino}">Documento</a>'
    salvo = sanitize_field(Tramitacao, 'texto', texto)
    for valor in [texto, salvo]:
        _, exibido = get_field_display(Tramitacao(texto=valor), 'texto')
        assert 'Documento' in exibido
        assert 'href=' not in exibido
    assert 'href=' not in salvo


def test_nao_permite_formatacao_ou_atributos_extras():
    entrada = ('<b>Ver</b><img src="foto.png"><style>remover</style>'
               '<script>remover</script><a href="https://example.org/doc" '
               'class="extra" style="color:red" onclick="extra" '
               'target="outra" rel="opener">Anexo</a>')
    salvo = sanitize_field(Tramitacao, 'texto', entrada)
    for valor in [entrada, salvo]:
        _, exibido = get_field_display(Tramitacao(texto=valor), 'texto')
        assert 'href="https://example.org/doc"' in exibido
        for trecho in ('<b>', '<img', 'remover', 'extra', 'style=', 'onclick',
                       'target=', 'rel="opener"'):
            assert trecho not in exibido
            assert trecho not in salvo


@pytest.mark.parametrize('texto', ['', 'Ofício A & B\n1 < 2 > 0', OFICIO])
def test_texto_simples_nao_recebe_html(texto):
    assert sanitize_field(Tramitacao, 'texto', texto) == texto
    _, exibido = get_field_display(Tramitacao(texto=texto), 'texto')
    assert '<a ' not in exibido
    if '\n' in texto:
        assert 'A &amp; B<br/>1 &lt; 2 &gt; 0' in exibido


def test_marcacao_codificada_permanece_texto_ao_regravar():
    original = '&lt;a href="https://example.org/doc"&gt;Anexo&lt;/a&gt;'
    texto = original
    for _ in range(2):
        texto = sanitize_field(Tramitacao, 'texto', texto)
        assert texto == original
        _, exibido = get_field_display(Tramitacao(texto=texto), 'texto')
        assert '<a ' not in exibido
        assert '&lt;a ' in exibido
        assert TextWithLinks(texto).as_parts() == [
            '<a href="https://example.org/doc">Anexo</a>']


def test_link_em_celula_de_tabela_encerra_o_link_anterior():
    texto = TextWithLinks(
        '<a href="https://example.org/1">Ofício <table><tr><td>'
        '<a href="https://example.org/2">Anexo</a></td></tr></table> fim</a>')
    rel = 'nofollow ugc noopener noreferrer'
    esperado = (f'<a href="https://example.org/1" rel="{rel}">Ofício </a>'
                f'<a href="https://example.org/2" rel="{rel}">Anexo</a> fim')
    assert texto.as_html() == esperado
    assert texto.for_storage() == esperado
    assert TextWithLinks(esperado).for_storage() == esperado
    assert texto.as_parts() == [
        {'texto': 'Ofício ', 'href': 'https://example.org/1', 'rel': rel},
        {'texto': 'Anexo', 'href': 'https://example.org/2', 'rel': rel},
        ' fim']


def test_link_dentro_de_textarea_continua_sendo_texto():
    exemplo = '<a href="https://example.org/doc">Anexo</a>'
    texto = TextWithLinks(f'<textarea>{exemplo}</textarea>')
    assert texto.as_parts() == [exemplo]
    assert TextWithLinks(texto.for_storage()).as_parts() == [exemplo]
    assert '<a ' not in texto.as_html()


def test_aspas_e_entidades_no_endereco_e_no_rotulo():
    original = ('<a href="https://example.org/?q=&quot;Ata&quot;&amp;n=1" '
                'rel="nofollow ugc noopener noreferrer">A &amp; B</a>')
    texto = TextWithLinks(original)
    assert texto.for_storage() == texto.as_html() == original
    assert texto.as_parts() == [
        {'texto': 'A & B', 'href': 'https://example.org/?q="Ata"&n=1',
         'rel': 'nofollow ugc noopener noreferrer'}]


@pytest.mark.django_db
def test_ultima_acao_e_detalhe_de_registro_antigo(client):
    materia = baker.make(MateriaLegislativa, numero=9, ano=2026)
    tramitacao = baker.make(Tramitacao, materia=materia,
                            data_tramitacao=date(2026, 1, 2))
    # Simula o conteúdo anterior ao pre_save, sem regravar o histórico.
    legado = ACAO + '<img src="foto.png">'
    Tramitacao.objects.filter(pk=tramitacao.pk).update(texto=legado)
    pesquisa = reverse('sapl.materia:pesquisar_materia')
    detalhe = reverse('sapl.materia:tramitacao_detail', args=[tramitacao.pk])
    for pagina in [client.get(pesquisa, {'numero': 9}), client.get(detalhe)]:
        assert pagina.status_code == 200
        html = pagina.content.decode()
        verificar_links(html)
        assert 'foto.png' not in html
    tramitacao.refresh_from_db()
    assert tramitacao.texto == legado
    simples = client.get(pesquisa, {'numero': 9, 'tipo_listagem': '2'})
    assert simples.status_code == 200 and b'oficio.pdf' not in simples.content
    baker.make(Tramitacao, materia=materia, texto='',
               data_tramitacao=date(2026, 1, 3))
    atual = client.get(pesquisa, {'numero': 9})
    assert atual.status_code == 200 and b'oficio.pdf' not in atual.content


@pytest.fixture
def materia_com_anexada(db):
    baker.make(AppConfig, tramitacao_materia=True)
    materia = baker.make(MateriaLegislativa)
    anexa = baker.make(MateriaLegislativa)
    baker.make(Anexada, materia_principal=materia, materia_anexada=anexa,
               data_anexacao=date(2020, 1, 1))
    origem = baker.make(UnidadeTramitacao, orgao=baker.make(Orgao))
    destino = baker.make(UnidadeTramitacao, orgao=baker.make(Orgao))
    dados = {'data_tramitacao': '2021-01-01', 'urgente': 'False',
             'unidade_tramitacao_local': origem.pk,
             'unidade_tramitacao_destino': destino.pk,
             'status': baker.make(StatusTramitacao).pk, 'texto': ACAO}
    criar = reverse('sapl.materia:tramitacao_create', args=[materia.pk])
    return materia, anexa, criar, dados


@pytest.mark.django_db
def test_formulario_anexada_e_api(admin_client, client, materia_com_anexada):
    materia, anexa, criar, dados = materia_com_anexada
    assert admin_client.post(criar, dados).status_code == 302
    acao = materia.tramitacao_set.get()
    verificar_links(acao.texto)
    assert anexa.tramitacao_set.get().texto == acao.texto
    editar = reverse('sapl.materia:tramitacao_update', args=[acao.pk])
    dados['texto'] = acao.texto
    assert admin_client.post(editar, dados).status_code == 302
    acao.refresh_from_db()
    assert acao.texto == dados['texto']
    url = f'/api/materia/tramitacao/{acao.pk}/'
    texto_api = client.get(url).json()['texto']
    assert isinstance(texto_api, str)
    assert texto_api == acao.texto
    texto = 'Recebido A & B\nPrazo < 10 dias'
    resposta = admin_client.patch(url, {'texto': texto},
                                  content_type='application/json')
    assert resposta.status_code == 200
    assert client.get(url).json()['texto'] == texto


@pytest.mark.django_db
@pytest.mark.parametrize('nome', [
    'RelatorioDataFimPrazoTramitacao_filter.html',
    'RelatorioMateriasPorTramitacao_filter.html',
    'relatorio_fim_prazo_tramitacao.html',
])
def test_acao_nos_relatorios(nome, client):
    acao = baker.make(Tramitacao, texto=ACAO)
    html = render_to_string(
        'relatorios/' + nome,
        {'filter_url': '?ano=2026', 'show_results': True,
         'object_list': [{'materia': acao.materia, 'tramitacao': acao}]},
        request=client.get('/').wsgi_request)
    verificar_links(html)


@pytest.mark.django_db
def test_notificacao_inclui_destinos_nos_dois_formatos():
    acao = baker.make(Tramitacao, texto=ACAO)
    texto, html = criar_email_tramitacao(
        'https://example.org', baker.make(CasaLegislativa), 'materia',
        acao.materia, acao.status, acao.unidade_tramitacao_destino)
    assert f'Ver Ofício ({OFICIO}) e publicação ({DIARIO}).' in texto
    assert '<a ' not in texto
    verificar_links(html)


@pytest.mark.django_db
def test_notificacao_de_acao_antiga_so_inclui_destinos_permitidos():
    acao = baker.make(Tramitacao)
    original = ('A &amp; B <a href="/relativo">Ata</a> '
                f'<a href="{DIARIO}" class="antigo">Diário</a>')
    Tramitacao.objects.filter(pk=acao.pk).update(texto=original)
    texto, html = criar_email_tramitacao(
        'https://example.org', baker.make(CasaLegislativa), 'materia',
        acao.materia, acao.status, acao.unidade_tramitacao_destino)
    assert f'A & B Ata Diário ({DIARIO})' in texto
    assert f'A &amp; B Ata <a href="{DIARIO}"' in html
    assert 'class="antigo"' not in html
    assert '/relativo' not in texto and '/relativo' not in html
    acao.refresh_from_db()
    assert acao.texto == original


@pytest.mark.parametrize('original, esperado', [
    ('A &amp; B, prazo &lt; 10', 'A & B, prazo < 10'),
    (f'<a href="{DIARIO}">{DIARIO}</a>', DIARIO),
    (f'<a href="{OFICIO}"></a>', OFICIO),
    (f'Ver<a href="{DIARIO}"> Ata </a>hoje', f'Ver Ata ({DIARIO}) hoje'),
    (f'<a href="{DIARIO}">Ata </a><a href="{OFICIO}">Ofício</a>',
     f'Ata ({DIARIO}) Ofício ({OFICIO})'),
    (f'<a href="{DIARIO}">Ata</a><a href="{OFICIO}">Ata</a>',
     f'Ata ({DIARIO}) Ata ({OFICIO})'),
    (f'&lt;b&gt;Ver&lt;/b&gt; <a href="{DIARIO}">Ata</a>',
     f'Ver Ata\n{DIARIO}'),
])
def test_texto_da_notificacao_com_enderecos(original, esperado):
    assert TextWithLinks(original).as_text_with_urls() == esperado


@pytest.mark.django_db
def test_link_sem_rotulo_mostra_endereco_apenas_na_notificacao():
    acao = baker.make(Tramitacao, texto=f'<a href="{DIARIO}"></a>')
    texto, html = criar_email_tramitacao(
        'https://example.org', baker.make(CasaLegislativa), 'materia',
        acao.materia, acao.status, acao.unidade_tramitacao_destino)
    assert f'Texto da ação: {DIARIO}' in texto
    assert f'>{DIARIO}</a>' in html
    assert f'>{DIARIO}</a>' not in acao.texto


@pytest.mark.django_db
def test_api_grava_apenas_links_permitidos(admin_client, client):
    acao = baker.make(Tramitacao)
    url = f'/api/materia/tramitacao/{acao.pk}/'
    dados = {'texto': ACAO + '<img src="foto.png">'}
    resposta = admin_client.patch(url, dados, content_type='application/json')
    assert resposta.status_code == 200
    acao.refresh_from_db()
    verificar_links(acao.texto)
    assert 'foto.png' not in acao.texto
    texto_api = client.get(url).json()['texto']
    assert isinstance(texto_api, str)
    assert texto_api == acao.texto


@pytest.mark.parametrize('destino, esperado', [
    ('https://example.org/Ofício 046.pdf',
     'https://example.org/Ofício%20046.pdf'),
    (f' {DIARIO} ', DIARIO),
    (DIARIO + '\n', DIARIO),
    ('https://example.org/\tdoc\r\n.pdf', 'https://example.org/doc.pdf'),
    ('https://example.org/?q=Câmara Municipal',
     'https://example.org/?q=Câmara%20Municipal'),
    ('https://example.org/a%20b', 'https://example.org/a%20b'),
])
def test_normaliza_destino_sem_perder_link(destino, esperado):
    entrada = f'<a href="{destino}">Anexo</a>'
    salvo = sanitize_field(Tramitacao, 'texto', entrada)
    assert f'href="{esperado}"' in salvo
    assert sanitize_field(Tramitacao, 'texto', salvo) == salvo


def test_limite_do_destino_normalizado_antes_do_validador(monkeypatch):
    url = 'https://example.org/'.ljust(2048, 'a')
    entrada = f'<a href="{url}">Anexo</a>'
    assert url in sanitize_field(Tramitacao, 'texto', entrada)

    validados = []
    monkeypatch.setattr('sapl.sanitize._validar_url', validados.append)
    for longo in [url + 'b', url[:-2] + ' b']:
        entrada = f'<a href="{longo}">Anexo</a>'
        assert sanitize_field(Tramitacao, 'texto', entrada) == 'Anexo'
    assert not validados


@pytest.mark.parametrize('destino', [
    '/doc', 'www.example.org', '//example.org', 'https://example.org\\doc', '',
    'https://example.org:0/doc', 'https://user:pass@example.org/',
    'https://exemplo invalido/doc', ' javascript:void(0) ',
])
def test_link_recusado_deixa_apenas_rotulo_estavel(destino):
    entrada = f'<a href="{destino}" target="_blank">Ofício A &amp; B</a>'
    salvo = sanitize_field(Tramitacao, 'texto', entrada)
    assert salvo == 'Ofício A & B'
    assert sanitize_field(Tramitacao, 'texto', salvo) == salvo


def test_rel_gerado_em_todos_os_links_inclusive_sem_nova_aba():
    salvo = sanitize_field(Tramitacao, 'texto', ACAO)
    assert salvo.count('rel="nofollow ugc noopener noreferrer"') == 2
    assert salvo.count('target="_blank"') == 1


@pytest.mark.django_db
def test_quadro_da_sessao_filtra_legado_sem_regravar(client):
    materia = baker.make(MateriaLegislativa, numero=11, ano=2026)
    status = baker.make(StatusTramitacao, descricao='Em análise')
    acao = baker.make(Tramitacao, materia=materia, status=status)
    legado = ('A &amp; B <a href="/doc">Ofício</a> e '
              f'<a href="{OFICIO}" target="_blank" onclick="extra">PDF</a>'
              f' ou <a href="{DIARIO}">Diário &amp; atos</a>.'
              '<img src="foto.png"><script>remover</script>')
    Tramitacao.objects.filter(pk=acao.pk).update(texto=legado)
    simples = baker.make(Tramitacao, materia=materia, status=status,
                         texto='A & B, prazo < 10')
    vazia = baker.make(Tramitacao, materia=materia, status=status, texto='')
    resposta = client.get('/sessao/recuperar-tramitacao/', {
        'tipo_materia': materia.tipo_id, 'numero_materia': materia.numero,
        'ano_materia': materia.ano})
    assert resposta.status_code == 200
    dados = resposta.json()
    quadro = dados[str(acao.pk)]
    assert quadro['status'] == 'Em análise'
    assert quadro['texto'] == [
        'A & B Ofício e ',
        {'texto': 'PDF', 'href': OFICIO, 'target': '_blank',
         'rel': 'nofollow ugc noopener noreferrer'},
        ' ou ',
        {'texto': 'Diário & atos', 'href': DIARIO,
         'rel': 'nofollow ugc noopener noreferrer'}, '.']
    assert dados[str(simples.pk)]['texto'] == [simples.texto]
    assert dados[str(vazia.pk)]['texto'] == ['']
    assert all('partes_texto' not in item for item in dados.values())
    acao.refresh_from_db()
    assert acao.texto == legado


@pytest.mark.django_db
def test_reenvio_pela_api_mantem_exclusao_e_nova_tramitacao(
        admin_client, materia_com_anexada):
    materia, anexa, criar, dados = materia_com_anexada
    dados['texto'] = '<a href="/doc" target="_blank">Ofício</a>'
    assert admin_client.post(criar, dados).status_code == 302
    acao = materia.tramitacao_set.get()
    url = f'/api/materia/tramitacao/{acao.pk}/'
    resposta = admin_client.patch(url, {'texto': acao.texto},
                                  content_type='application/json')
    assert resposta.status_code == 200
    acao.refresh_from_db()
    assert acao.texto == anexa.tramitacao_set.get().texto
    excluir = reverse('sapl.materia:tramitacao_delete', args=[acao.pk])
    resposta = admin_client.post(excluir, {'confirmar': 'confirmar'})
    assert resposta.status_code == 302
    assert not materia.tramitacao_set.exists()
    assert not anexa.tramitacao_set.exists()
    dados['texto'] = ACAO
    assert admin_client.post(criar, dados).status_code == 302
    nova = materia.tramitacao_set.get()
    verificar_links(nova.texto)
    assert nova.texto == anexa.tramitacao_set.get().texto


@pytest.mark.django_db
@pytest.mark.parametrize('atributos', [
    'target="_blank" href="https://example.org/doc"',
    'href="https://example.org/doc?a=2>1"',
    'href="https://example.org/doc?a=1<2"',
])
def test_patch_preserva_tramitacao_anterior_e_anexada(
        admin_client, materia_com_anexada, atributos):
    materia, anexa, criar, dados = materia_com_anexada
    assert admin_client.post(criar, dados).status_code == 302
    acao = materia.tramitacao_set.get()
    copia = anexa.tramitacao_set.get()
    # Reproduz o formato já gravado, sem passar pelo pre_save atual.
    anterior = (f'<a {atributos} rel="nofollow ugc noopener noreferrer">'
                'Anexo</a>')
    grupo = Tramitacao.objects.filter(pk__in=[acao.pk, copia.pk])
    grupo.update(texto=anterior)

    url = f'/api/materia/tramitacao/{acao.pk}/'
    resposta = admin_client.patch(url, {'urgente': acao.urgente},
                                  content_type='application/json')
    assert resposta.status_code == 200
    assert resposta.json()['texto'] == anterior
    acao.refresh_from_db()
    assert acao.texto == anterior

    editar = reverse('sapl.materia:tramitacao_update', args=[acao.pk])
    dados['texto'] = 'Recebida e encaminhada.'
    assert admin_client.post(editar, dados).status_code == 302
    copia.refresh_from_db()
    assert copia.texto == dados['texto']


def test_ajuda_de_links_na_criacao_edicao_e_lote():
    from sapl.materia.forms import (TramitacaoEmLoteForm, TramitacaoForm,
                                    TramitacaoUpdateForm)

    for classe in (TramitacaoForm, TramitacaoUpdateForm, TramitacaoEmLoteForm):
        ajuda = str(classe.base_fields['texto'].help_text)
        assert 'http://' in ajuda and 'https://' in ajuda
        assert '&lt;a href=' in ajuda and '<a ' not in ajuda


@pytest.mark.parametrize('alvo', ['outra', '_self', '_blank', '_BLANK'])
def test_alvo_antes_do_destino_nao_altera_texto_ao_regravar(alvo):
    entrada = f'<a target="{alvo}" href="{DIARIO}">Diário</a>'
    salvo = sanitize_field(Tramitacao, 'texto', entrada)
    assert f'href="{DIARIO}"' in salvo
    assert sanitize_field(Tramitacao, 'texto', salvo) == salvo
    if alvo.lower() == '_blank':
        assert 'target="_blank"' in salvo
    else:
        assert 'target=' not in salvo

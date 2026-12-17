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
from sapl.sanitize import sanitize_field

OFICIO = 'https://example.org/oficio.pdf?ano=2026&numero=9'
DIARIO = 'http://example.org/diario#ato'
ACAO = (f'Ver <a target="_blank" href="{OFICIO}">Ofício</a> e '
        f'<a href="{DIARIO}">publicação</a>.')


def verificar_links(html):
    assert 'href="{}"'.format(OFICIO.replace('&', '&amp;')) in html
    assert f'href="{DIARIO}"' in html
    assert '>Ofício</a>' in html and '>publicação</a>' in html
    assert 'target="_blank"' in html
    assert 'rel="noopener noreferrer"' in html
    assert '&lt;a ' not in html
    assert '&amp;amp;' not in html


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
    texto = '&lt;a href="https://example.org/doc"&gt;Anexo&lt;/a&gt;'
    for _ in range(2):
        texto = sanitize_field(Tramitacao, 'texto', texto)
        _, exibido = get_field_display(Tramitacao(texto=texto), 'texto')
        assert '<a ' not in exibido
        assert '&lt;a ' in exibido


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


@pytest.mark.django_db
def test_formulario_anexada_e_api(admin_client, client):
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
    assert client.get(url).json()['texto'] == acao.texto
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
def test_notificacao_mantem_rotulos_sem_repassar_html():
    acao = baker.make(Tramitacao, texto=ACAO)
    mensagens = criar_email_tramitacao(
        'https://example.org', baker.make(CasaLegislativa), 'materia',
        acao.materia, acao.status, acao.unidade_tramitacao_destino)
    for mensagem in mensagens:
        assert 'Ver Ofício e publicação.' in mensagem
        assert 'oficio.pdf' not in mensagem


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
    assert client.get(url).json()['texto'] == acao.texto

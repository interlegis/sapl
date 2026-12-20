from datetime import timedelta
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from model_bakery import baker
from reportlab import rl_config

from sapl.base.models import CasaLegislativa
from sapl.protocoloadm.models import Protocolo
from sapl.relatorios.rml import escapa_rml
from sapl.sessao.models import SessaoPlenaria
from sapl.utils import pdf_url_fetcher


@pytest.fixture
def raizes(settings, tmp_path):
    static = tmp_path / 'static'
    media = tmp_path / 'media'
    (static / 'img').mkdir(parents=True)
    (static / 'img' / 'logo-teste.png').write_bytes(b'png')
    (media / 'sapl' / 'public' / 'casa').mkdir(parents=True)
    (media / 'sapl' / 'public' / 'casa' / 'brasao.png').write_bytes(b'png')
    (media / 'sapl' / 'private' / 'x').mkdir(parents=True)
    (media / 'sapl' / 'private' / 'x' / 'sigilo.png').write_bytes(b'png')
    (tmp_path / 'fora.txt').write_text('segredo')
    settings.STATIC_ROOT = str(static)
    settings.MEDIA_ROOT = str(media)
    settings.DEBUG = False
    return tmp_path


@pytest.mark.parametrize('url', [
    'http://qualquer-host/static/img/logo-teste.png',
    'https://sapl.casa.leg.br/media/sapl/public/casa/brasao.png',
])
def test_fetcher_le_static_e_media_publica_do_disco(raizes, url):
    resultado = pdf_url_fetcher(url)
    assert resultado['file_obj'].read() == b'png'
    resultado['file_obj'].close()


@pytest.mark.parametrize('url', [
    'http://169.254.169.254/latest/meta-data/',
    'http://intranet.local/admin',
    'http://qualquer-host/outra/coisa.png',
    'file:///etc/passwd',
    'http://qualquer-host/static/../fora.txt',
    'http://qualquer-host/static/%2e%2e/fora.txt',
    'http://qualquer-host/media/sapl/private/x/sigilo.png',
    'http://qualquer-host/media/sapl/public/documentoadministrativo/1/a.pdf',
    'ftp://qualquer-host/static/img/logo-teste.png',
])
def test_fetcher_recusa_rede_arquivos_locais_e_media_protegida(raizes, url):
    with pytest.raises(ValueError):
        pdf_url_fetcher(url)


def test_fetcher_aceita_data_uri(raizes):
    resultado = pdf_url_fetcher('data:text/plain,ok')
    conteudo = resultado.get('string') or resultado['file_obj'].read()
    assert conteudo == b'ok'


def test_escapa_rml_recursivo():
    dados = [{'a': '<b>&"', 'n': 1, 'rico': '<b>x</b>'}, ('<i>',)]
    assert escapa_rml(dados, exceto={'rico'}) == [
        {'a': '&lt;b&gt;&amp;&quot;', 'n': 1, 'rico': '<b>x</b>'},
        ('&lt;i&gt;',)]


def test_reportlab_so_aceita_uri_data():
    assert rl_config.trustedSchemes == ['data']


@pytest.mark.django_db
def test_fetcher_recusa_media_de_sessao_oculta(raizes):
    cache.clear()
    oculta = baker.make(SessaoPlenaria, iniciada=False, publicar_pauta=False,
                        data_inicio=timezone.localdate() + timedelta(days=7))
    publica = baker.make(SessaoPlenaria, iniciada=True)
    media = raizes / 'media' / 'sapl' / 'public' / 'sessaoplenaria'
    for sessao in (oculta, publica):
        (media / str(sessao.pk)).mkdir(parents=True)
        (media / str(sessao.pk) / 'foto.png').write_bytes(b'png')

    url = 'http://h/media/sapl/public/sessaoplenaria/%s/foto.png'
    pdf_url_fetcher(url % publica.pk)['file_obj'].close()
    with pytest.raises(ValueError):
        pdf_url_fetcher(url % oculta.pk)
    cache.clear()


@pytest.fixture
def etiqueta(client):
    baker.make(CasaLegislativa, nome='Câmara <Teste> & Cia', logotipo='',
               cep='')
    protocolo = baker.make(
        Protocolo, numero=7, ano=2026, tipo_processo=0, anulado=False,
        timestamp=None, data=timezone.localdate(),
        hora=timezone.localtime().time())
    # update() não passa pela sanitização do pre_save, como os dados
    # gravados antes dela
    Protocolo.objects.filter(pk=protocolo.pk).update(
        assunto_ementa='Valor < 10</para><illustration><image '
                       'file="/etc/hostname"/></illustration><para>',
        interessado='<b>x</b>')
    client.force_login(get_user_model().objects.create_superuser(
        'admin_etiqueta', 'a@example.com', 'x'))
    return protocolo


@pytest.mark.django_db
def test_etiqueta_com_marcacao_no_texto_gera_pdf(client, etiqueta):
    """Texto com '<' (ou marcação RML) quebrava o XML da etiqueta ou era
    interpretado como RML."""
    response = client.get('/relatorios/7/2026/etiqueta-protocolo')

    assert response.status_code == 200
    assert response.content.startswith(b'%PDF')


@pytest.mark.django_db
def test_etiqueta_escapa_os_textos_e_mantem_o_negrito_da_data(
        client, etiqueta):
    with mock.patch('sapl.relatorios.views.pdf_etiqueta_protocolo_gerar'
                    '.principal', return_value=b'%PDF') as principal:
        client.get('/relatorios/7/2026/etiqueta-protocolo')

    __, protocolos, cabecalho, __ = principal.call_args[0]
    assert protocolos[0]['txt_assunto'].startswith('Valor &lt; 10&lt;/para')
    assert protocolos[0]['txt_interessado'] == '&lt;b&gt;x&lt;/b&gt;'
    assert protocolos[0]['data'].startswith('<b>Data: </b>')
    assert cabecalho['nom_casa'] == 'Câmara &lt;Teste&gt; &amp; Cia'

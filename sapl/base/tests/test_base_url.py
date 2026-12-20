from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import RequestFactory
from model_bakery import baker

from sapl.base.models import AppConfig, CasaLegislativa
from sapl.materia.models import MateriaLegislativa
from sapl.protocoloadm.models import DocumentoAdministrativo
from sapl.utils import get_base_url

URL_RECUPERAR = '/recuperar-senha/email/'
HOST_FORJADO = 'atacante.example'


@pytest.fixture(autouse=True)
def recaptcha_configurado(db):
    cache.clear()
    baker.make(AppConfig, google_recaptcha_site_key='site',
               google_recaptcha_secret_key='secret')
    resposta = mock.Mock(ok=True, json=lambda: {'success': True})
    with mock.patch('sapl.utils.requests.post', return_value=resposta):
        yield
    cache.clear()


def _pede_recuperacao(client):
    get_user_model().objects.create_user(
        username='vitima', email='vitima@example.com', password='x')
    return client.post(URL_RECUPERAR,
                       {'email': 'vitima@example.com',
                        'g-recaptcha-response': 'ok'},
                       HTTP_HOST=HOST_FORJADO)


@pytest.mark.django_db
def test_link_de_recuperacao_usa_sapl_base_url(client, settings):
    settings.SAPL_BASE_URL = 'https://sapl.casa.leg.br'

    response = _pede_recuperacao(client)

    assert response.status_code == 302
    assert len(mail.outbox) == 1
    corpo = mail.outbox[0].body + str(mail.outbox[0].alternatives)
    assert 'https://sapl.casa.leg.br/' in corpo
    assert HOST_FORJADO not in corpo


@pytest.mark.django_db
def test_sem_endereco_publico_a_recuperacao_fica_desativada(client,
                                                            settings):
    settings.SAPL_BASE_URL = ''
    settings.ALLOWED_HOSTS = ['*']

    response = _pede_recuperacao(client)

    assert response.status_code == 302
    assert response.url != '/recuperar-senha/finalizado/'
    assert mail.outbox == []
    assert client.get(URL_RECUPERAR).status_code == 302


@pytest.mark.django_db
def test_com_allowed_hosts_restrito_o_link_usa_o_host_permitido(client,
                                                                settings):
    settings.SAPL_BASE_URL = ''
    settings.ALLOWED_HOSTS = ['sapl.casa.leg.br']

    assert _pede_recuperacao(client).status_code == 400
    assert mail.outbox == []

    response = client.post(URL_RECUPERAR,
                           {'email': 'vitima@example.com',
                            'g-recaptcha-response': 'ok'},
                           HTTP_HOST='sapl.casa.leg.br')

    assert response.status_code == 302
    assert 'http://sapl.casa.leg.br/' in mail.outbox[0].body


def test_get_base_url(settings):
    request = RequestFactory().get('/', HTTP_HOST=HOST_FORJADO)

    settings.SAPL_BASE_URL = 'https://sapl.casa.leg.br'
    assert get_base_url(request) == 'https://sapl.casa.leg.br'

    settings.SAPL_BASE_URL = ''
    assert get_base_url(request) == f'http://{HOST_FORJADO}'


def _url_acompanhamento(tipo):
    if tipo == 'materia':
        materia = baker.make(MateriaLegislativa)
        return f'/materia/{materia.pk}/acompanhar-materia/'
    documento = baker.make(DocumentoAdministrativo, restrito=False)
    return f'/docadm/{documento.pk}/acompanhar-documento/'


@pytest.fixture
def email_configurado(settings):
    settings.EMAIL_HOST = 'smtp.example'
    settings.EMAIL_RUNNING = True
    baker.make(CasaLegislativa)


@pytest.mark.django_db
@pytest.mark.parametrize('tipo', ['materia', 'documento'])
def test_sem_endereco_publico_o_acompanhamento_fica_desativado(
        client, settings, email_configurado, tipo):
    settings.SAPL_BASE_URL = ''
    settings.ALLOWED_HOSTS = ['*']
    url = _url_acompanhamento(tipo)

    response = client.post(url, {'email': 'alvo@example.com',
                                 'g-recaptcha-response': 'ok'},
                           HTTP_HOST=HOST_FORJADO)

    assert response.status_code == 302
    assert mail.outbox == []
    assert client.get(url).status_code == 302


@pytest.mark.django_db
@pytest.mark.parametrize('tipo', ['materia', 'documento'])
def test_link_de_acompanhamento_usa_sapl_base_url(
        client, settings, email_configurado, tipo):
    settings.SAPL_BASE_URL = 'https://sapl.casa.leg.br'

    response = client.post(_url_acompanhamento(tipo),
                           {'email': 'alvo@example.com',
                            'g-recaptcha-response': 'ok'},
                           HTTP_HOST=HOST_FORJADO)

    assert response.status_code == 302
    assert len(mail.outbox) == 1
    corpo = mail.outbox[0].body + str(mail.outbox[0].alternatives)
    assert 'https://sapl.casa.leg.br/' in corpo
    assert HOST_FORJADO not in corpo

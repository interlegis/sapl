import pytest
from django.core.cache import caches
from django.test import RequestFactory

from sapl.middleware.ratelimit import get_client_ip
from sapl.settings import RATE_LIMITER_RATE


@pytest.fixture
def sem_limite_de_requisicoes():
    """Aqui o limite fica ligado."""


@pytest.fixture
def num_proxies(settings):
    def define(valor):
        settings.REST_FRAMEWORK = dict(settings.REST_FRAMEWORK,
                                       NUM_PROXIES=valor)
    return define


def _ip(xff=None, remote='10.9.9.9'):
    meta = {'REMOTE_ADDR': remote}
    if xff is not None:
        meta['HTTP_X_FORWARDED_FOR'] = xff
    return get_client_ip(RequestFactory().get('/', **meta))


@pytest.mark.parametrize('proxies, xff, esperado', [
    # só o nginx da imagem: vale o último item, que ele acrescentou
    (1, '1.1.1.1, 200.1.1.1', '200.1.1.1'),
    # ingress + nginx: o penúltimo, gravado pelo ingress
    (2, '1.1.1.1, 200.1.1.1, 10.0.0.5', '200.1.1.1'),
    (2, '200.1.1.1, 10.0.0.5', '200.1.1.1'),
    # sem proxy: REMOTE_ADDR, ignorando o cabeçalho
    (0, '1.1.1.1', '10.9.9.9'),
    # cabeçalho inteiro (padrão do DRF) não é IP
    (None, '1.1.1.1, 200.1.1.1', '10.9.9.9'),
    (1, 'lixo', '10.9.9.9'),
])
def test_ip_do_cliente_conta_os_proxies_do_fim(num_proxies, proxies, xff,
                                               esperado):
    num_proxies(proxies)
    assert _ip(xff) == esperado


def test_ip_do_cliente_sem_cabecalho_usa_remote_addr(num_proxies):
    num_proxies(1)
    assert _ip() == '10.9.9.9'


@pytest.mark.django_db
def test_x_forwarded_for_forjado_nao_renova_o_limite_do_login(client,
                                                               num_proxies):
    num_proxies(1)
    limite = int(RATE_LIMITER_RATE.split('/')[0])
    caches['ratelimit'].clear()
    try:
        status = [client.post('/login/', {'username': 'x', 'password': 'y'},
                              # sem estes, o middleware já recusa a primeira
                              HTTP_USER_AGENT='Mozilla/5.0',
                              HTTP_ACCEPT='text/html',
                              HTTP_ACCEPT_LANGUAGE='pt-BR',
                              HTTP_X_FORWARDED_FOR=f'10.0.{i // 250}.'
                                                   f'{i % 250}, 200.1.1.1'
                              ).status_code
                  for i in range(limite + 1)]
    finally:
        caches['ratelimit'].clear()

    assert 200 in status[:limite]
    assert status[-1] in (403, 429)

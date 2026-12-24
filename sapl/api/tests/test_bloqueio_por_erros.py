"""
Bloqueio por excesso de respostas 401, 403 e 404 (RateLimitMiddleware), com a
autenticação real do DRF: ela só define o usuário do token durante a view.
"""
import pytest
from django.core.cache import caches
from rest_framework.authtoken.models import Token

RATELIMIT = 'sapl.middleware.ratelimit.RateLimitMiddleware'
AUTENTICACAO = 'django.contrib.auth.middleware.AuthenticationMiddleware'
URL = '/api/materia/tipomaterialegislativa/'
URL_INEXISTENTE = URL + '999999999/'


@pytest.fixture
def com_limite(settings, sem_limite_de_requisicoes):
    """Religa o middleware que o conftest.py da raiz desliga."""
    middleware = list(settings.MIDDLEWARE)
    middleware.insert(middleware.index(AUTENTICACAO) + 1, RATELIMIT)
    settings.MIDDLEWARE = middleware
    caches['ratelimit'].clear()
    yield
    caches['ratelimit'].clear()


def _get(client, url, token=None):
    cabecalhos = {'HTTP_ACCEPT': 'application/json',
                  'HTTP_ACCEPT_LANGUAGE': 'pt-BR',
                  'HTTP_USER_AGENT': 'Mozilla/5.0'}
    if token:
        cabecalhos['HTTP_AUTHORIZATION'] = f'Token {token}'
    return client.get(url, **cabecalhos).status_code


@pytest.mark.django_db
def test_token_invalido_repetido_bloqueia_so_a_api(com_limite, client):
    assert [_get(client, URL, 'invalido') for _ in range(21)] == \
        [401] * 20 + [429]
    assert _get(client, URL) == 429
    assert _get(client, '/login/') == 200


@pytest.mark.django_db
def test_token_valido_nao_e_bloqueado_por_erros(com_limite, client, usuario):
    token = Token.objects.get(user=usuario('integracao')).key
    assert [_get(client, URL_INEXISTENTE, token) for _ in range(25)] == \
        [404] * 25


@pytest.mark.django_db
def test_paginas_inexistentes_bloqueiam_o_endereco(com_limite, client):
    assert [_get(client, '/nao-existe') for _ in range(21)] == \
        [404] * 20 + [429]
    assert _get(client, URL) == 429

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache, caches
from rest_framework.test import APIClient


def resultados(response):
    """Lista de objetos de uma resposta da API, paginada ou não."""
    data = response.json()
    if isinstance(data, dict) and 'results' in data:
        return data['results']
    return data


def ids(response):
    return {obj['id'] for obj in resultados(response)}


def status_ou_erro(client, url, params):
    """
    Status da resposta ou, se a requisição levantar um erro, a classe dele.
    Permite comparar duas requisições sem fixar como a API responde a um
    filtro inválido.
    """
    try:
        return client.get(url, params).status_code
    except Exception as e:
        return type(e)


@pytest.fixture(autouse=True)
def cache_isolado(settings):
    """
    AppConfig.attr guarda as configurações no cache. Um cache em memória,
    limpo a cada teste, evita que um teste leia o valor gravado por outro.
    """
    settings.CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'sapl-api-tests',
        },
        'ratelimit': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'sapl-api-tests-ratelimit',
        },
    }
    cache.clear()
    caches['ratelimit'].clear()
    yield
    cache.clear()


@pytest.fixture
def usuario(db):
    """Cria um usuário com as permissões informadas ('app_label.codename')."""
    def _usuario(username, *perms, **kwargs):
        user = get_user_model().objects.create_user(
            username=username, password='senha-de-teste', **kwargs)
        for perm in perms:
            app_label, codename = perm.split('.')
            user.user_permissions.add(Permission.objects.get(
                content_type__app_label=app_label, codename=codename))
        return user
    return _usuario


@pytest.fixture
def api():
    """Cliente da API anônimo ou autenticado por sessão."""
    def _api(user=None):
        client = APIClient()
        if user is not None:
            client.force_login(user)
        return client
    return _api

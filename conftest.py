import pytest
from django.core.cache import caches
from django_webtest import DjangoTestApp, WebTestMixin
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle


@pytest.fixture(autouse=True)
def sem_limite_de_requisicoes_da_api(monkeypatch):
    """
    Nos testes, todas as requisições anônimas vêm do mesmo endereço e o
    histórico do limite fica no cache entre um teste e outro. Os testes do
    limite (sapl/api/tests/test_api_abuso.py) definem a própria taxa.
    """
    monkeypatch.setattr(AnonRateThrottle, 'THROTTLE_RATES', {'anon': None})
    monkeypatch.setattr(ScopedRateThrottle, 'THROTTLE_RATES',
                        {'auth_token': None})


@pytest.fixture(autouse=True)
def caches_em_memoria(settings):
    """
    O cache padrão é em arquivo e guarda páginas de anônimos e contadores do
    limite de um teste (e de uma execução) para outro.
    """
    settings.CACHES = {
        nome: {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': f'sapl-tests-{nome}',
        } for nome in ('default', 'ratelimit')
    }
    for nome in settings.CACHES:
        caches[nome].clear()


@pytest.fixture(autouse=True)
def sem_limite_de_requisicoes(settings):
    """
    O cliente de testes não manda cabeçalhos de navegador e usa sempre o
    mesmo endereço: o RateLimitMiddleware responderia 429. Os testes do limite
    redefinem esta fixture.
    """
    settings.RATELIMIT_ENABLE = False
    settings.MIDDLEWARE = [
        m for m in settings.MIDDLEWARE
        if m != 'sapl.middleware.ratelimit.RateLimitMiddleware']


class OurTestApp(DjangoTestApp):

    def __init__(self, *args, **kwargs):
        self.default_user = kwargs.pop('default_user', None)
        super(OurTestApp, self).__init__(*args, **kwargs)

    def get(self, *args, **kwargs):
        kwargs.setdefault('user', self.default_user)
        kwargs.setdefault('auto_follow', True)
        return super(OurTestApp, self).get(*args, **kwargs)


@pytest.fixture(scope='function')
def app(request, admin_user):
    """WebTest's TestApp.

    Patch and unpatch settings before and after each test.

    WebTestMixin, when used in a unittest.TestCase, automatically calls
    _patch_settings() and _unpatchsettings.

    source: https://gist.github.com/magopian/6673250
    """
    wtm = WebTestMixin()
    wtm._patch_settings()
    request.addfinalizer(wtm._unpatch_settings)
    # XXX change this admin user to "saploper"
    return OurTestApp(default_user=admin_user.username)

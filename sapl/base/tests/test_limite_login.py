from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache, caches
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

pytestmark = pytest.mark.django_db

SENHA = 'Senha-antiga-1'
NOVA = 'Senha-nova-22'
IP, OUTRO_IP = '200.1.1.1', '200.1.1.2'


@pytest.fixture(autouse=True)
def limites(settings, monkeypatch):
    settings.LOGIN_FALHAS_USUARIO_IP = (3, 900)
    settings.LOGIN_FALHAS_IP = (6, 900)
    settings.LOGIN_FALHAS_USUARIO = (8, 3600)
    agora = [1_800_000_000]
    monkeypatch.setattr('sapl.base.limite_login.time',
                        SimpleNamespace(time=lambda: agora[0]))
    cache.clear()  # contador do LOGIN_RATE
    return agora


@pytest.fixture(autouse=True)
def usuario():
    return get_user_model().objects.create_superuser(
        'operador', 'operador@example.org', SENHA)


def _login(client, senha, ip=IP, nome='operador', url='/login/'):
    return client.post(url, {'username': nome, 'password': senha},
                       HTTP_X_FORWARDED_FOR=ip)


def _token(client, senha, ip=IP, nome='operador', tipo='application/json'):
    dados = {'username': nome, 'password': senha}
    extra = {'content_type': tipo} if tipo else {}
    return client.post('/api/auth/token', dados, HTTP_X_FORWARDED_FOR=ip,
                       **extra)


@pytest.mark.parametrize('tenta', [
    _login, _token, lambda *a, **k: _token(*a, tipo=None, **k),
    lambda *a, **k: _login(*a, url='/admin/login/', **k)])
def test_falhas_em_qualquer_entrada_bloqueiam_todas(client, tenta):
    for _ in range(3):
        tenta(client, 'errada')

    resposta = _login(client, SENHA)
    assert resposta.status_code == 200
    assert 'Muitas tentativas de login' in resposta.content.decode()
    assert _token(client, SENHA).status_code == 429
    assert _login(client, SENHA, url='/admin/login/').status_code == 200
    # outro endereço continua podendo entrar
    assert _login(client, SENHA, ip=OUTRO_IP).status_code == 302


def test_bloqueio_acaba_com_o_periodo(client, limites):
    for _ in range(3):
        _login(client, 'errada')
    assert _login(client, SENHA).status_code == 200
    limites[0] += 900
    assert _login(client, SENHA).status_code == 302


def test_login_certo_zera_as_falhas_do_usuario(client):
    for _ in range(2):
        for _ in range(2):
            _login(client, 'errada')
        assert _login(client, SENHA).status_code == 302
        client.logout()
        assert _token(client, SENHA).status_code == 200


def test_maiusculas_e_espacos_nao_dao_novas_tentativas(client):
    for nome in ('operador', 'OPERADOR', ' Operador '):
        _login(client, 'errada', nome=nome)
    assert _token(client, SENHA).status_code == 429


def test_varios_usuarios_do_mesmo_endereco(client):
    for i in range(6):
        _login(client, 'errada', nome=f'nome{i}')
    assert _token(client, SENHA).status_code == 429
    assert _token(client, SENHA, ip=OUTRO_IP).status_code == 200


def test_varios_enderecos_contra_o_mesmo_usuario(client):
    for i in range(8):
        _login(client, 'errada', ip=f'200.2.2.{i}')
    assert _token(client, SENHA).status_code == 429


def test_insistir_bloqueado_nao_bloqueia_os_outros_enderecos(client):
    for _ in range(30):
        _login(client, 'errada')
    assert _login(client, SENHA, ip=OUTRO_IP).status_code == 302


def test_endereco_forjado_nao_da_novas_tentativas(client):
    for i in range(3):
        _login(client, 'errada', ip=f'10.0.0.{i}, {IP}')
    assert _token(client, SENHA).status_code == 429


def test_nome_inexistente_recebe_a_mesma_resposta(client):
    def respostas(nome):
        return [_token(client, 'errada', nome=nome, ip=ip).status_code
                for ip in [IP] * 4]
    assert respostas('operador') == [400, 400, 400, 429]
    # o limite por endereço (6) ainda não foi atingido
    assert respostas('naoexiste') == [400, 400, 400, 429]


def test_sessao_aberta_continua_valendo_durante_o_bloqueio(client):
    client.force_login(get_user_model().objects.get(username='operador'))
    for i in range(8):
        _token(client, 'errada', ip=f'200.2.2.{i}')
    assert client.get('/').wsgi_request.user.is_authenticated


def test_recuperar_a_senha_desfaz_o_bloqueio(client, usuario):
    for i in range(8):
        _login(client, 'errada', ip=f'200.2.2.{i}')
    url = reverse('sapl.base:recuperar_senha_confirma', kwargs={
        'uidb64': urlsafe_base64_encode(force_bytes(usuario.pk)),
        'token': default_token_generator.make_token(usuario)})
    destino = client.get(url, follow=True).redirect_chain[-1][0]
    client.post(destino, {'new_password1': NOVA, 'new_password2': NOVA},
                HTTP_X_FORWARDED_FOR=IP)
    assert _login(client, NOVA).status_code == 302


def test_limite_vazio_desativa(client, settings):
    settings.LOGIN_FALHAS_USUARIO_IP = None
    settings.LOGIN_FALHAS_IP = None
    settings.LOGIN_FALHAS_USUARIO = None
    for _ in range(12):
        _login(client, 'errada')
    assert _login(client, SENHA).status_code == 302


@pytest.mark.parametrize('valor, esperado', [
    ('10/15m', (10, 900)), ('100/h', (100, 3600)), ('5/30s', (5, 30)),
    ('', None)])
def test_formato_do_limite(valor, esperado):
    from sapl.settings import _limite_de_falhas
    assert _limite_de_falhas(valor) == esperado


def test_contador_mantem_a_validade(client, monkeypatch):
    validades = set()
    contadores = caches['ratelimit']
    original = contadores.set

    def grava(chave, valor, timeout=None, **kwargs):
        validades.add(timeout)
        return original(chave, valor, timeout, **kwargs)

    monkeypatch.setattr(contadores, 'set', grava)
    for _ in range(2):
        _login(client, 'errada')
    assert validades == {900, 3600}


@pytest.mark.parametrize('url', ['/login/', '/admin/login/'])
def test_limite_de_envios_por_endereco(client, settings, url):
    settings.LOGIN_FALHAS_USUARIO_IP = settings.LOGIN_FALHAS_IP = None
    settings.LOGIN_FALHAS_USUARIO = None

    status = [_login(client, 'errada', url=url).status_code
              for _ in range(36)]

    assert status == [200] * 35 + [429]
    assert client.get(url, HTTP_X_FORWARDED_FOR=IP).status_code == 200
    assert _login(client, SENHA, ip=OUTRO_IP, url=url).status_code == 302

from datetime import timedelta
from importlib import import_module
from ipaddress import ip_network

import pytest
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.authtoken.models import Token

pytestmark = pytest.mark.django_db

SENHA = 'Senha-antiga-1'
NOVA = 'Senha-nova-22'
URL_API = '/api/materia/tipomaterialegislativa/'


@pytest.fixture
def usuario():
    return get_user_model().objects.create_superuser(
        'operador', 'operador@example.org', SENHA)


def _chave(usuario):
    return Token.objects.get(user_id=usuario.pk).key


def _tela_alterar_senha(client, usuario, _monkeypatch):
    client.force_login(usuario)
    client.post(reverse('sapl.base:alterar_senha'), {
        'username': usuario.username, 'old_password': SENHA,
        'new_password1': NOVA, 'new_password2': NOVA})


def _recuperacao_por_email(client, usuario, _monkeypatch):
    url = reverse('sapl.base:recuperar_senha_confirma', kwargs={
        'uidb64': urlsafe_base64_encode(force_bytes(usuario.pk)),
        'token': default_token_generator.make_token(usuario)})
    destino = client.get(url, follow=True).redirect_chain[-1][0]
    client.post(destino, {'new_password1': NOVA, 'new_password2': NOVA})


def _admin_do_django(client, usuario, _monkeypatch):
    client.force_login(usuario)
    client.post(reverse('admin:auth_user_password_change', args=[usuario.pk]),
                {'password1': NOVA, 'password2': NOVA})


def _linha_de_comando(_client, usuario, monkeypatch):
    monkeypatch.setattr('getpass.getpass', lambda *a, **k: NOVA)
    call_command('changepassword', usuario.username)


@pytest.mark.parametrize('troca', [
    _tela_alterar_senha, _recuperacao_por_email, _admin_do_django,
    _linha_de_comando])
def test_trocar_a_senha_troca_o_token(client, usuario, monkeypatch, troca):
    antiga = _chave(usuario)
    troca(client, usuario, monkeypatch)

    usuario.refresh_from_db()
    assert usuario.check_password(NOVA)
    nova = _chave(usuario)
    assert nova != antiga
    client.logout()
    assert client.get(
        URL_API, HTTP_AUTHORIZATION=f'Token {antiga}').status_code == 401
    assert client.get(
        URL_API, HTTP_AUTHORIZATION=f'Token {nova}').status_code == 200


def test_regravar_a_mesma_senha_mantem_o_token(usuario):
    # o que o create_admin.py faz a cada início do container
    antiga = _chave(usuario)
    usuario = get_user_model().objects.get(pk=usuario.pk)
    usuario.set_password(SENHA)
    usuario.save()
    assert _chave(usuario) == antiga


def test_salvar_o_usuario_sem_trocar_a_senha_mantem_o_token(usuario):
    antiga = _chave(usuario)
    usuario = get_user_model().objects.get(pk=usuario.pk)
    usuario.first_name = 'Outro'
    usuario.save()
    assert _chave(usuario) == antiga


def test_nao_cria_token_para_quem_nao_tem(usuario):
    Token.objects.filter(user=usuario).delete()
    usuario.set_password(NOVA)
    usuario.save()
    assert not Token.objects.filter(user=usuario).exists()


def _envelhece(usuario, dias):
    Token.objects.filter(user=usuario).update(
        created=timezone.now() - timedelta(days=dias))


def _obtem(client, **extra):
    return client.post('/api/auth/token', {
        'username': 'operador', 'password': SENHA}, **extra)


@pytest.mark.parametrize('dias, status', [(29, 200), (31, 401)])
def test_token_vale_30_dias(client, usuario, dias, status):
    _envelhece(usuario, dias)
    response = client.get(
        URL_API, HTTP_AUTHORIZATION=f'Token {_chave(usuario)}')
    assert response.status_code == status


def test_obter_token_substitui_so_o_vencido(client, usuario):
    antiga = _chave(usuario)
    assert _obtem(client).json() == {'token': antiga}

    _envelhece(usuario, 31)
    # mesmo mandando o vencido no cabeçalho
    nova = _obtem(client, HTTP_AUTHORIZATION=f'Token {antiga}').json()['token']
    assert nova != antiga
    assert client.get(
        URL_API, HTTP_AUTHORIZATION=f'Token {nova}').status_code == 200


def test_sem_prazo_o_token_nao_expira(client, usuario, settings):
    settings.API_TOKEN_TTL_DAYS = None
    _envelhece(usuario, 4000)
    assert client.get(
        URL_API,
        HTTP_AUTHORIZATION=f'Token {_chave(usuario)}').status_code == 200


def test_migracao_reinicia_a_validade_dos_tokens_antigos(client, usuario):
    _envelhece(usuario, 4000)
    import_module('sapl.api.migrations.0002_reinicia_validade_dos_tokens'
                  ).reinicia_validade(apps, None)
    assert client.get(
        URL_API,
        HTTP_AUTHORIZATION=f'Token {_chave(usuario)}').status_code == 200


def test_tela_do_usuario_mostra_a_validade(client, usuario):
    client.force_login(usuario)
    url = reverse('sapl.base:user_detail', kwargs={'pk': usuario.pk})
    assert 'Vale até' in client.get(url).content.decode()
    _envelhece(usuario, 31)
    assert 'Expirou em' in client.get(url).content.decode()


@pytest.mark.parametrize('ip, status', [
    ('200.1.1.1', 200), ('200.2.0.77', 200), ('2001:db8::5', 200),
    ('200.1.1.2', 403), ('200.1.1.1, 200.1.1.2', 403),
    ('2001:db8::6', 403), ('lixo', 403)])
def test_lista_de_enderecos_que_obtem_token(client, usuario, settings, ip,
                                            status):
    settings.API_TOKEN_IPS = [ip_network(r) for r in (
        '200.1.1.1', '200.2.0.0/24', '2001:db8::5')]
    assert _obtem(client, HTTP_X_FORWARDED_FOR=ip).status_code == status
    # a lista não restringe o uso do token
    assert client.get(
        URL_API, HTTP_X_FORWARDED_FOR=ip,
        HTTP_AUTHORIZATION=f'Token {_chave(usuario)}').status_code == 200

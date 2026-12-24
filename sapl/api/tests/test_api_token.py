import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.management import call_command
from django.urls import reverse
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

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode


def _url(user, token):
    return reverse('sapl.base:confirmar_email', kwargs={
        'uidb64': urlsafe_base64_encode(force_bytes(user.pk)),
        'token': token})


@pytest.fixture
def operador():
    return get_user_model().objects.create_user(
        username='operador', email='op@example.com', password='x')


@pytest.mark.django_db
def test_token_valido_mostra_a_confirmacao(client, operador):
    response = client.get(_url(operador,
                               default_token_generator.make_token(operador)))
    assert response.status_code == 200


@pytest.mark.django_db
def test_conta_desativada_nao_e_reativada(client, operador):
    """O token de um e-mail de recuperação de senha, pedido com a conta
    ativa, é o mesmo gerador e continua valendo depois da desativação."""
    token = default_token_generator.make_token(operador)
    operador.is_active = False
    operador.save()

    client.get(_url(operador, token))

    operador.refresh_from_db()
    assert not operador.is_active


@pytest.mark.django_db
def test_token_invalido_responde_404(client, operador):
    assert client.get(_url(operador, 'abc-0123456789abcdef')
                      ).status_code == 404


@pytest.mark.django_db
def test_token_de_outro_usuario_responde_404(client, operador):
    outro = get_user_model().objects.create_user(
        username='outro', email='o@example.com', password='x')
    token = default_token_generator.make_token(outro)
    assert client.get(_url(operador, token)).status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize('uidb64', ['zzzz', 'OTk5OTk5'])
def test_uid_invalido_ou_inexistente_responde_404(client, uidb64):
    response = client.get(reverse('sapl.base:confirmar_email', kwargs={
        'uidb64': uidb64, 'token': 'abc-0123456789abcdef'}))
    assert response.status_code == 404

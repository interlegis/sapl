import pytest
from django.contrib.auth import get_user_model
from rest_framework.authtoken.models import Token

from sapl.logging.filters import set_request_id
from sapl.middleware.log_usuario import hash_da_sessao

URL_API = '/api/materia/tipomaterialegislativa/'
SENHA = 'Senha-de-teste-1'


@pytest.fixture
def usuario():
    return get_user_model().objects.create_user('josé "x"', password=SENHA)


def _campos(response):
    return tuple(response.get(f'X-Sapl-Log-{c}')
                 for c in ('Usuario', 'Auth', 'Sessao'))


@pytest.mark.django_db
def test_anonimo_sem_sessao(client):
    assert _campos(client.get('/login/')) == (None, 'anon', None)


@pytest.mark.django_db
def test_usuario_com_sessao(client, usuario):
    client.force_login(usuario)
    chave = client.session.session_key
    response = client.get('/login/')

    assert _campos(response) == (
        'jos%C3%A9%20%22x%22', 'sessao', hash_da_sessao(chave))
    assert chave not in str(response.serialize_headers())


@pytest.mark.django_db
def test_requisicao_de_login_ja_registra_o_usuario(client):
    get_user_model().objects.create_user('operador', password=SENHA)
    response = client.post('/login/', {'username': 'operador',
                                       'password': SENHA})

    assert response.status_code == 302
    assert _campos(response) == (
        'operador', 'sessao', hash_da_sessao(client.session.session_key))


@pytest.mark.django_db
def test_login_recusado_nao_registra_o_nome_digitado(client):
    response = client.post('/login/', {'username': 'operador',
                                       'password': 'errada'})
    assert _campos(response) == (None, 'anon', None)


@pytest.mark.django_db
def test_usuario_com_token(client, usuario):
    token = Token.objects.get(user=usuario).key
    response = client.get(URL_API, HTTP_AUTHORIZATION=f'Token {token}')

    assert _campos(response) == ('jos%C3%A9%20%22x%22', 'token', None)
    assert token not in str(response.serialize_headers())


@pytest.fixture
def params_do_solr(monkeypatch):
    from sapl.base.solr_backend import SaplSolrSearchBackend

    backend = SaplSolrSearchBackend('default', URL='http://solr.invalid/x')
    enviados = {}

    def busca(q, **kwargs):
        enviados.update(kwargs)
        raise OSError('sem Solr no teste')

    monkeypatch.setattr(backend.conn, 'search', busca)

    def executa():
        backend.search('lei', models=set())  # o Haystack absorve o OSError
        assert enviados['df'] == 'text'
        return enviados

    yield executa
    set_request_id('-')


@pytest.mark.django_db
@pytest.mark.parametrize('request_id, esperado', [
    ('3f2a9c', '3f2a9c'),
    ('-', None),
    ('a&fq=x', None),
])
def test_consulta_ao_solr_leva_o_request_id(params_do_solr, request_id,
                                            esperado):
    set_request_id(request_id)
    assert params_do_solr().get('sapl_rid') == esperado

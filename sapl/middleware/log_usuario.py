from urllib.parse import quote

from django.utils.crypto import salted_hmac


def hash_da_sessao(session_key):
    """Identifica a sessão nos logs sem expor a chave, que daria acesso a
    ela. Para achar uma sessão conhecida nos logs, aplique esta função."""
    return salted_hmac('sapl.log.sessao', session_key).hexdigest()[:16]


class LogUsuarioMiddleware:
    """Informa ao nginx, em cabeçalhos da resposta, o usuário e a sessão que
    vão para o log de acesso. O nginx os remove antes de responder ao cliente
    (proxy_hide_header em docker/config/nginx/sapl.conf).

    Fica logo após o AuthenticationMiddleware e lê request.user depois da
    view: o DRF só define o usuário do token durante a view, e o login troca
    a sessão.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        session_key = request.session.session_key
        if session_key:
            response['X-Sapl-Log-Sessao'] = hash_da_sessao(session_key)

        if request.user.is_authenticated:
            # Cabeçalho HTTP não leva acento, e aspas quebrariam o log.
            response['X-Sapl-Log-Usuario'] = quote(
                request.user.get_username(), safe='@+')
            por_token = getattr(request, 'auth', None) is not None
            response['X-Sapl-Log-Auth'] = 'token' if por_token else 'sessao'
        else:
            response['X-Sapl-Log-Auth'] = 'anon'
        return response

"""
Limite de falhas de login por usuário e por endereço.

Vale para tudo que passa por django.contrib.auth.authenticate(): /login/,
/admin/login/ e /api/auth/token. Os contadores ficam no cache 'ratelimit',
em janelas fixas de tempo.
"""
import hashlib
import logging
import time

from django.conf import settings
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.core.cache import caches
from django.core.exceptions import PermissionDenied
from django.dispatch import receiver

from sapl.utils import get_client_ip

logger = logging.getLogger(__name__)


def _contadores(request, username):
    """(chave, limite, duração em segundos) de cada contador ativo."""
    ip = get_client_ip(request)
    # Maiúsculas e espaços não dão novas tentativas para o mesmo nome.
    nome = str(username or '').strip().casefold()
    for tipo, valor, limite in (
            ('usuario-ip', f'{nome}|{ip}', settings.LOGIN_FALHAS_USUARIO_IP),
            ('ip', ip, settings.LOGIN_FALHAS_IP),
            ('usuario', nome, settings.LOGIN_FALHAS_USUARIO)):
        if not limite:
            continue
        maximo, duracao = limite
        # POD_NAMESPACE separa as casas quando o cache é compartilhado.
        casa = getattr(settings, 'POD_NAMESPACE', '')
        resumo = hashlib.sha256(valor.encode()).hexdigest()
        janela = int(time.time() // duracao)
        yield (tipo, f'login:{casa}:{tipo}:{resumo}:{janela}', maximo,
               duracao)


class LimiteDeFalhasBackend:
    """Vem antes do ModelBackend e interrompe a autenticação de quem passou
    do limite, sem conferir a senha."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if request is None:  # sem requisição não há cliente a limitar
            return None
        cache = caches['ratelimit']
        for tipo, chave, maximo, _ in _contadores(request, username):
            if (cache.get(chave) or 0) >= maximo:
                request.login_bloqueado = True
                logger.warning('Login bloqueado por excesso de falhas (%s), '
                               'ip=%s', tipo, get_client_ip(request))
                raise PermissionDenied
        return None


@receiver(user_login_failed)
def conta_falha(sender, credentials, request=None, **kwargs):
    # Tentativas já bloqueadas não contam: senão um só endereço, insistindo,
    # bloquearia o usuário para todos os outros.
    if request is None or getattr(request, 'login_bloqueado', False):
        return
    cache = caches['ratelimit']
    for _, chave, _, duracao in _contadores(request,
                                            credentials.get('username')):
        # incr() no cache em arquivo trocaria a validade pela padrão.
        cache.set(chave, (cache.get(chave) or 0) + 1, duracao)


def limpa_falhas(request, username, tipos=('usuario-ip',)):
    caches['ratelimit'].delete_many([
        chave for tipo, chave, _, _ in _contadores(request, username)
        if tipo in tipos])


@receiver(user_logged_in)
def limpa_apos_login(sender, request, user, **kwargs):
    # client.force_login() dos testes manda um request sem endereço
    if request is not None and request.META.get('REMOTE_ADDR'):
        limpa_falhas(request, user.get_username())

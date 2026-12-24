import ipaddress
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework.permissions import BasePermission
from rest_framework.throttling import BaseThrottle


def validade_do_token(token):
    """Até quando o token vale, ou None se tokens não expiram."""
    dias = settings.API_TOKEN_TTL_DAYS
    return token.created + timedelta(days=dias) if dias else None


def token_expirado(token):
    validade = validade_do_token(token)
    return validade is not None and validade <= timezone.now()


class TokenComValidadeAuthentication(TokenAuthentication):

    def authenticate_credentials(self, key):
        user, token = super().authenticate_credentials(key)
        if token_expirado(token):
            raise AuthenticationFailed(
                'Token expirado. Obtenha outro em /api/auth/token.')
        return user, token


class EnderecoPodeObterToken(BasePermission):
    """Restringe a obtenção de token aos endereços de API_TOKEN_IPS."""

    def has_permission(self, request, view):
        if not settings.API_TOKEN_IPS:
            return True
        try:
            ip = ipaddress.ip_address(BaseThrottle().get_ident(request))
        except ValueError:
            ip = None
        if ip is None or not any(ip in rede
                                 for rede in settings.API_TOKEN_IPS):
            # Exceção em vez de False, que o DRF responderia com 401.
            raise PermissionDenied(
                'Este endereço não pode obter token de API.')
        return True

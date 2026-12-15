"""
Cria sessões de login (sem senha) para os usuários do roteiro e imprime
``SESSOES={usuario: sessionid}``. Rodar pelo ``manage.py shell -c`` (o
comando completo está no README), com a mesma SECRET_KEY do servidor que o
roteiro vai acessar.
"""
import json
from importlib import import_module

from django.conf import settings
from django.contrib.auth import (BACKEND_SESSION_KEY, HASH_SESSION_KEY,
                                 SESSION_KEY, get_user_model)

User = get_user_model()
engine = import_module(settings.SESSION_ENGINE)
sessoes = {}
usuarios = (User.objects.filter(username__in=['mesa', 'telao']) |
            User.objects.filter(username__startswith='vot_'))
for usuario in usuarios:
    sessao = engine.SessionStore()
    sessao[SESSION_KEY] = str(usuario.pk)
    sessao[BACKEND_SESSION_KEY] = 'django.contrib.auth.backends.ModelBackend'
    sessao[HASH_SESSION_KEY] = usuario.get_session_auth_hash()
    sessao.set_expiry(24 * 3600)
    sessao.save()
    sessoes[usuario.username] = sessao.session_key
print('SESSOES=' + json.dumps(sessoes))

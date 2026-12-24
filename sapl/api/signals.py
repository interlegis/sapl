from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_save, pre_save
from django.dispatch.dispatcher import receiver
from rest_framework.authtoken.models import Token


def renova_token(user_id):
    """Invalida o token do usuário e devolve o novo."""
    with transaction.atomic():
        Token.objects.filter(user_id=user_id).delete()
        return Token.objects.create(user_id=user_id)


@receiver(pre_save, sender=settings.AUTH_USER_MODEL)
def verifica_troca_de_senha(sender, instance, raw=False, update_fields=None,
                            **kwargs):
    # _password só existe entre set_password() e o fim do save(). Compara a
    # senha, e não o hash, porque o create_admin.py regrava a mesma senha do
    # usuário interlegis a cada início do container.
    instance._senha_trocada = False
    senha = getattr(instance, '_password', None)
    if raw or senha is None or not instance.pk or \
            (update_fields is not None and 'password' not in update_fields):
        return
    antigo = sender._default_manager.filter(pk=instance.pk).first()
    instance._senha_trocada = bool(
        antigo and not antigo.check_password(senha))


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_auth_token(sender, instance=None, created=False, **kwargs):
    if created:
        Token.objects.create(user=instance)
    elif getattr(instance, '_senha_trocada', False) and \
            Token.objects.filter(user=instance).exists():
        renova_token(instance.pk)

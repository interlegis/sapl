import uuid

from django.db import models
from django.utils import timezone
from django.utils.translation import ugettext_lazy as _

from sapl.parlamentares.models import Parlamentar
from sapl.utils import get_settings_auth_user_model


class SituacaoRodada:
    ABERTA = 'aberta'
    REGISTRADA = 'registrada'
    ANULADA = 'anulada'
    CANCELADA = 'cancelada'

    CHOICES = (
        (ABERTA, _('Aberta')),
        (REGISTRADA, _('Registrada')),
        (ANULADA, _('Anulada')),
        (CANCELADA, _('Cancelada')),
    )


class TipoEvento:
    ABERTURA = 'abertura'
    VOTO_ACEITO = 'voto_aceito'
    VOTO_ALTERADO = 'voto_alterado'
    VOTO_REMOVIDO = 'voto_removido'
    VOTO_RECUSADO = 'voto_recusado'
    REGISTRO_BLOQUEADO = 'registro_bloqueado'
    REGISTRO_REABERTO = 'registro_reaberto'
    ENCERRAMENTO = 'encerramento'
    ANULACAO = 'anulacao'
    CANCELAMENTO = 'cancelamento'

    CHOICES = (
        (ABERTURA, _('Abertura')),
        (VOTO_ACEITO, _('Voto aceito')),
        (VOTO_ALTERADO, _('Voto alterado')),
        (VOTO_REMOVIDO, _('Voto removido')),
        (VOTO_RECUSADO, _('Voto recusado')),
        (REGISTRO_BLOQUEADO, _('Registro de votos bloqueado')),
        (REGISTRO_REABERTO, _('Registro de votos reaberto')),
        (ENCERRAMENTO, _('Encerramento')),
        (ANULACAO, _('Anulação')),
        (CANCELAMENTO, _('Cancelamento')),
    )

    # Os que mudam o voto: só eles entram na idempotência por request_id.
    VOTO_GRAVADO = (VOTO_ACEITO, VOTO_ALTERADO, VOTO_REMOVIDO)

    POR_SITUACAO = {
        SituacaoRodada.REGISTRADA: ENCERRAMENTO,
        SituacaoRodada.ANULADA: ANULACAO,
        SituacaoRodada.CANCELADA: CANCELAMENTO,
    }


class Canal:
    TABLET_API = 'tablet_api'
    TABLET_WEB = 'tablet_web'
    MESA_WS = 'mesa_ws'
    MESA_HTTP = 'mesa_http'
    API = 'api'
    SISTEMA = 'sistema'
    MIGRACAO = 'migracao'

    CHOICES = (
        (TABLET_API, _('Tablet (API)')),
        (TABLET_WEB, _('Tablet (página)')),
        (MESA_WS, _('Mesa (tempo real)')),
        (MESA_HTTP, _('Mesa (página)')),
        (API, _('API')),
        (SISTEMA, _('Sistema')),
        (MIGRACAO, _('Migração')),
    )


class AbstractRodadaBase(models.Model):
    """
    Uma rodada é cada abertura da votação de um item: reabrir a mesma
    matéria (ou o mesmo cargo, num escrutínio) cria outra rodada, com outro
    uuid. O uuid é o identificador que os clientes enviam com o voto, e o
    servidor só aceita o voto se ele for o da rodada aberta.
    """
    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False,
                            verbose_name=_('Identificador'))
    numero = models.PositiveSmallIntegerField(
        default=1, verbose_name=_('Rodada'))
    situacao = models.CharField(
        max_length=12, choices=SituacaoRodada.CHOICES,
        default=SituacaoRodada.ABERTA, db_index=True,
        verbose_name=_('Situação'))
    aberta_em = models.DateTimeField(
        default=timezone.now, verbose_name=_('Aberta em'))
    aberta_por = models.ForeignKey(
        get_settings_auth_user_model(), on_delete=models.PROTECT,
        null=True, blank=True,
        related_name='%(app_label)s_%(class)s_abertas',
        verbose_name=_('Aberta por'))
    encerrada_em = models.DateTimeField(
        null=True, blank=True, verbose_name=_('Encerrada em'))
    encerrada_por = models.ForeignKey(
        get_settings_auth_user_model(), on_delete=models.PROTECT,
        null=True, blank=True,
        related_name='%(app_label)s_%(class)s_encerradas',
        verbose_name=_('Encerrada por'))
    motivo_encerramento = models.CharField(
        max_length=200, blank=True, verbose_name=_('Motivo do encerramento'))

    class Meta:
        abstract = True

    @property
    def aberta(self):
        return self.situacao == SituacaoRodada.ABERTA


class EventoQuerySet(models.QuerySet):
    """A trilha só cresce: nem update() nem delete() em lote."""

    def update(self, **kwargs):
        raise TypeError('EventoVotacao não pode ser alterado.')

    def delete(self):
        raise TypeError('EventoVotacao não pode ser apagado.')


class AbstractEventoVotacao(models.Model):
    """
    Trilha append-only de uma rodada: abertura, cada voto aceito, alterado
    ou recusado, bloqueio do registro e o encerramento. O voto vigente fica
    no model de voto de cada lado (VotoParlamentar, VotoEleicao...); esta
    trilha sobrevive quando aqueles votos são apagados numa anulação.

    O model concreto define o FK `rodada` (nulo: uma recusa por rodada
    inexistente também é registrada, com o identificador recebido em
    `rodada_informada`).
    """
    tipo = models.CharField(max_length=20, choices=TipoEvento.CHOICES,
                            verbose_name=_('Evento'))
    canal = models.CharField(max_length=12, choices=Canal.CHOICES,
                             blank=True, verbose_name=_('Canal'))
    rodada_informada = models.UUIDField(
        null=True, blank=True, verbose_name=_('Rodada informada'))
    parlamentar = models.ForeignKey(
        Parlamentar, on_delete=models.PROTECT, null=True, blank=True,
        related_name='%(app_label)s_%(class)s_set',
        verbose_name=_('Parlamentar'))
    voto = models.CharField(max_length=100, blank=True,
                            verbose_name=_('Voto'))
    user = models.ForeignKey(
        get_settings_auth_user_model(), on_delete=models.PROTECT,
        null=True, blank=True,
        related_name='%(app_label)s_%(class)s_set',
        verbose_name=_('Usuário'))
    ip = models.CharField(max_length=60, blank=True, verbose_name=_('IP'))
    request_id = models.UUIDField(
        null=True, blank=True, verbose_name=_('Identificador do pedido'))
    seq = models.PositiveIntegerField(
        null=True, blank=True, verbose_name=_('Sequência'))
    codigo = models.CharField(max_length=30, blank=True,
                              verbose_name=_('Código'))
    motivo = models.CharField(max_length=300, blank=True,
                              verbose_name=_('Motivo'))
    data_hora = models.DateTimeField(default=timezone.now,
                                     verbose_name=_('Data/Hora'))

    objects = EventoQuerySet.as_manager()

    class Meta:
        abstract = True
        ordering = ('id',)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise TypeError('EventoVotacao não pode ser alterado.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise TypeError('EventoVotacao não pode ser apagado.')

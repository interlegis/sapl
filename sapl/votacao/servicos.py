"""
Regras comuns ao voto em qualquer rodada (matéria ou escrutínio):
idempotência por request_id, ordem por seq, recibo e registro de recusas.
Cada lado (sapl.painel.voto, eleicao.servicos) trava o seu item, confere a
elegibilidade e grava o voto; estas funções cuidam do resto do contrato.
"""
import logging
import uuid

from django.db import transaction

from .models import TipoEvento

logger = logging.getLogger(__name__)


class Codigo:
    """Códigos estáveis de recusa, para clientes que não leem a mensagem."""
    RODADA_INEXISTENTE = 'rodada_inexistente'
    RODADA_ENCERRADA = 'rodada_encerrada'
    VOTACAO_FECHADA = 'votacao_fechada'
    REGISTRO_BLOQUEADO = 'registro_bloqueado'
    NAO_PRESENTE = 'nao_presente'
    INATIVO = 'inativo'
    SEM_VOTANTE = 'sem_votante'
    VOTO_INVALIDO = 'voto_invalido'
    FORA_DE_ORDEM = 'fora_de_ordem'
    NAO_NOMINAL = 'nao_nominal'
    VOTO_DO_PARLAMENTAR = 'voto_do_parlamentar'
    PEDIDO_INVALIDO = 'pedido_invalido'


class ErroVotacao(Exception):
    """
    Recusa de uma operação de votação, com a mensagem para quem usa a tela,
    o status HTTP equivalente e um código estável (Codigo).
    """

    def __init__(self, message, status=400, codigo=''):
        super().__init__(message)
        self.message = message
        self.status = status
        self.codigo = codigo


def uuid_ou_erro(valor, campo):
    if valor in (None, ''):
        return None
    try:
        return uuid.UUID(str(valor))
    except (TypeError, ValueError, AttributeError):
        raise ErroVotacao(f'{campo} inválido.', status=400,
                          codigo=Codigo.PEDIDO_INVALIDO)


def seq_ou_erro(valor):
    if valor in (None, ''):
        return None
    try:
        seq = int(valor)
    except (TypeError, ValueError):
        seq = -1
    if seq < 0:
        raise ErroVotacao('seq inválido.', status=400,
                          codigo=Codigo.PEDIDO_INVALIDO)
    return seq


def recibo(evento):
    """Comprovante de um voto gravado: o mesmo a cada reenvio do pedido."""
    rodada = evento.rodada
    return {
        'evento_id': evento.pk,
        'rodada_id': str(rodada.uuid),
        'rodada_situacao': rodada.situacao,
        'parlamentar_id': evento.parlamentar_id,
        'voto': evento.voto,
        'tipo': evento.tipo,
        'request_id': str(evento.request_id) if evento.request_id else None,
        'seq': evento.seq,
        'registrado_em': evento.data_hora.isoformat(),
    }


def evento_do_pedido(evento_model, rodada, parlamentar, request_id):
    """O voto já gravado por este pedido, se houver (reenvio)."""
    if request_id is None:
        return None
    return evento_model.objects.filter(
        rodada=rodada, parlamentar=parlamentar, request_id=request_id,
        tipo__in=TipoEvento.VOTO_GRAVADO).select_related('rodada').first()


def conferir_seq(evento_model, rodada, parlamentar, seq):
    """
    Um pedido mais antigo que o último aceito deste parlamentar nesta
    rodada chegou depois dele (rede, reenvio): não pode sobrescrevê-lo.
    """
    if seq is None:
        return
    ultimo = evento_model.objects.filter(
        rodada=rodada, parlamentar=parlamentar, seq__isnull=False,
        tipo__in=TipoEvento.VOTO_GRAVADO).order_by('-seq').values_list(
        'seq', flat=True).first()
    if ultimo is not None and seq <= ultimo:
        raise ErroVotacao(
            'Este voto é mais antigo que o último registrado por este '
            'parlamentar e foi descartado.', status=409,
            codigo=Codigo.FORA_DE_ORDEM)


def registrar_recusa(evento_model, erro, rodada=None, rodada_informada=None,
                     **campos):
    """
    Grava a recusa numa transação própria, depois do rollback do voto. Uma
    falha aqui não pode esconder a recusa original de quem votou.
    """
    try:
        with transaction.atomic():
            evento_model.objects.create(
                tipo=TipoEvento.VOTO_RECUSADO, rodada=rodada,
                rodada_informada=rodada_informada, codigo=erro.codigo,
                motivo=str(erro.message)[:300], **campos)
    except Exception:
        logger.exception('Falha ao registrar a recusa de um voto.')

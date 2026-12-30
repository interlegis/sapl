"""
Ciclo de vida da RodadaVotacao de uma OrdemDia/ExpedienteMateria.

Abrir e fechar a votação de um item acontece em muitos lugares (telas de
votação legadas, votação em bloco, leitura, a tela v2, a API automática e o
lote do #3866). Por isso a rodada acompanha o próprio campo votacao_aberta:
AbstractOrdemDia.save() chama sincronizar_rodada(), que abre uma rodada
quando a votação está aberta sem rodada e fecha a rodada aberta quando a
votação foi fechada. Quem sabe a situação exata (cancelar, anular, encerrar
com resultado) chama encerrar_rodada() antes, com o usuário, e o save()
depois não tem mais nada a fazer.
"""
from django.db import transaction
from django.utils import timezone

from sapl.votacao.models import Canal, SituacaoRodada, TipoEvento


def _models():
    from sapl.sessao import models
    return models


def etapa(item):
    return 'ordemdia' if isinstance(item, _models().OrdemDia) else 'expediente'


def filtro_item(item):
    return {'ordem': item} if etapa(item) == 'ordemdia' else {'expediente': item}


def rodada_aberta(item):
    return _models().RodadaVotacao.objects.filter(
        situacao=SituacaoRodada.ABERTA, **filtro_item(item)).first()


def ultima_rodada(item):
    return _models().RodadaVotacao.objects.filter(
        **filtro_item(item)).order_by('-numero').first()


def registrar_evento(rodada, tipo, user=None, canal='', **campos):
    if user is not None and not getattr(user, 'is_authenticated', False):
        user = None
    return _models().EventoVotacao.objects.create(
        rodada=rodada, tipo=tipo, user=user, canal=canal, **campos)


def abrir_rodada(item, user=None, canal=Canal.SISTEMA):
    """Nova rodada aberta para o item (a anterior aberta, se houver, cai)."""
    m = _models()
    with transaction.atomic():
        anterior = rodada_aberta(item)
        if anterior:
            encerrar_rodada(anterior, SituacaoRodada.CANCELADA, user=user,
                            canal=canal,
                            motivo='Votação aberta de novo sem encerramento.')
        ultima = ultima_rodada(item)
        if user is not None and not getattr(user, 'is_authenticated', False):
            user = None
        rodada = m.RodadaVotacao.objects.create(
            numero=(ultima.numero + 1) if ultima else 1,
            etapa=etapa(item), sessao_plenaria_id=item.sessao_plenaria_id,
            materia_id=item.materia_id, tipo_votacao=item.tipo_votacao,
            aberta_por=user, **filtro_item(item))
        registrar_evento(rodada, TipoEvento.ABERTURA, user=user, canal=canal)
    return rodada


def encerrar_rodada(rodada, situacao, user=None, canal=Canal.SISTEMA,
                    motivo=''):
    if user is not None and not getattr(user, 'is_authenticated', False):
        user = None
    with transaction.atomic():
        rodada.situacao = situacao
        rodada.encerrada_em = timezone.now()
        rodada.encerrada_por = user
        rodada.motivo_encerramento = motivo[:200]
        rodada.save()
        registrar_evento(rodada, TipoEvento.POR_SITUACAO[situacao],
                         user=user, canal=canal, motivo=motivo[:300])
    return rodada


def _tem_registro(item):
    m = _models()
    filtro = filtro_item(item)
    return (m.RegistroVotacao.objects.filter(**filtro).exists() or
            m.RegistroLeitura.objects.filter(**filtro).exists())


def sincronizar_rodada(item, user=None, canal=Canal.SISTEMA):
    """
    Deixa a rodada de acordo com item.votacao_aberta (ver o docstring do
    módulo). Fechar sem RegistroVotacao/RegistroLeitura é cancelamento.
    """
    m = _models()
    with transaction.atomic():
        aberta = rodada_aberta(item)
        if item.votacao_aberta and not aberta:
            return abrir_rodada(item, user=user, canal=canal)
        if not item.votacao_aberta and aberta:
            if _tem_registro(item):
                encerrar_rodada(aberta, SituacaoRodada.REGISTRADA, user=user,
                                canal=canal)
                m.RegistroVotacao.objects.filter(
                    rodada__isnull=True, **filtro_item(item)).update(
                    rodada=aberta)
            else:
                encerrar_rodada(aberta, SituacaoRodada.CANCELADA, user=user,
                                canal=canal)
        return aberta


def rodada_vigente(item, user=None, canal=Canal.API):
    """
    A rodada aberta do item. Uma votação aberta por um caminho que não
    passa pelo save() (update() em lote, SQL) ganha a rodada aqui.
    """
    aberta = rodada_aberta(item)
    if aberta is None and item.votacao_aberta:
        aberta = abrir_rodada(item, user=user, canal=canal)
    return aberta


def anular_ou_cancelar(item, user=None, canal=Canal.SISTEMA, motivo=''):
    """
    Antes de apagar os votos e o registro do item (fechar_votacao_materia):
    com a votação em curso a rodada é cancelada; com o resultado já
    registrado, a rodada registrada é anulada.
    """
    aberta = rodada_aberta(item)
    if aberta:
        return encerrar_rodada(aberta, SituacaoRodada.CANCELADA, user=user,
                               canal=canal, motivo=motivo)
    registrada = _models().RodadaVotacao.objects.filter(
        situacao=SituacaoRodada.REGISTRADA, **filtro_item(item)).order_by(
        '-numero').first()
    if registrada:
        return encerrar_rodada(registrada, SituacaoRodada.ANULADA, user=user,
                               canal=canal, motivo=motivo)
    return None


def vincular_a_rodada(obj):
    """
    Voto ou registro gravado sem rodada (telas legadas, lote do #3866): fica
    com a rodada aberta do item. Um RegistroVotacao de item que não está em
    votação (votação em bloco, lote fora da sessão) ganha uma rodada já
    registrada, para que toda votação tenha rodada e trilha.
    """
    if obj.rodada_id is not None:
        return
    item = obj.ordem if obj.ordem_id else obj.expediente
    if item is None:
        return
    rodada = rodada_aberta(item)
    if rodada is None and isinstance(obj, _models().RegistroVotacao):
        user = getattr(obj, 'user', None)
        rodada = abrir_rodada(item, user=user)
        encerrar_rodada(rodada, SituacaoRodada.REGISTRADA, user=user,
                        motivo='Resultado registrado sem votação aberta.')
    obj.rodada = rodada

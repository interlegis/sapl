"""
Operações da eleição sobre os models concretos (Mesa ou comissão).

Cada operação roda numa transação e trava o que precisa, como a abertura de
votação de matéria faz em ``sapl.sessao.views.abrir_votacao``. Os erros de
regra saem como ``ValidationError``, com a mensagem para quem opera.
"""
import logging
from collections import Counter

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import ugettext as _

logger = logging.getLogger(__name__)


def _travar(obj):
    return type(obj).objects.select_for_update().get(pk=obj.pk)


def _rodada_aberta_ou_erro(rodada):
    rodada = _travar(rodada)
    if not rodada.aberta:
        raise ValidationError(_('Esta rodada já foi encerrada.'))
    return rodada


def conflitos_de_candidatura(eleicao, parlamentares_por_cargo,
                             candidatura=None):
    """
    Confere as regras de candidatura e devolve as mensagens de erro.

    ``parlamentares_por_cargo`` é a lista de ``(cargo, parlamentar)`` da
    candidatura que se quer gravar (cargo ``None`` quando não se aplica).

    - Ninguém aparece duas vezes na mesma candidatura.
    - Candidato precisa estar apto (mandato na legislatura, ou membro da
      comissão).
    - Por padrão, cada parlamentar entra em uma só candidatura da eleição.
      Com a opção de candidatura a mais de um cargo, ele não pode concorrer
      duas vezes ao mesmo cargo.
    """
    erros = []
    vistos = set()
    aptos = set(eleicao.parlamentares_aptos().values_list('id', flat=True))
    for _cargo, parlamentar in parlamentares_por_cargo:
        if parlamentar.pk in vistos:
            erros.append(_('%(parlamentar)s aparece mais de uma vez na '
                           'candidatura.') % {'parlamentar': parlamentar})
        vistos.add(parlamentar.pk)
        if parlamentar.pk not in aptos:
            erros.append(_('%(parlamentar)s não pode ser candidato nesta '
                           'eleição.') % {'parlamentar': parlamentar})

    outras = eleicao.candidaturas.all()
    if candidatura is not None and candidatura.pk:
        outras = outras.exclude(pk=candidatura.pk)
    ocupacao = {}
    for outra in outras.prefetch_related('integrantes'):
        if outra.parlamentar_id:
            ocupacao.setdefault(outra.parlamentar_id, set()).add(
                outra.cargo_id)
        for integrante in outra.integrantes.all():
            ocupacao.setdefault(integrante.parlamentar_id, set()).add(
                integrante.cargo_id)

    for cargo, parlamentar in parlamentares_por_cargo:
        cargos = ocupacao.get(parlamentar.pk)
        if not cargos:
            continue
        if not eleicao.permite_mais_de_um_cargo:
            erros.append(_(
                '%(parlamentar)s já está em outra candidatura desta eleição. '
                'Se o regimento permitir, marque na eleição a opção de '
                'candidatura a mais de um cargo.') % {
                'parlamentar': parlamentar})
        elif cargo is not None and cargo.pk in cargos:
            erros.append(_(
                '%(parlamentar)s já concorre ao cargo de %(cargo)s em outra '
                'candidatura.') % {'parlamentar': parlamentar,
                                   'cargo': cargo})
    return erros


def candidaturas_bloqueadas(eleicao, cargo=None):
    """
    Mensagem se as candidaturas (do cargo, no cargo a cargo) não podem mais
    mudar: a eleição foi proclamada ou o cargo já teve rodada.
    """
    if eleicao.proclamada:
        return _('A eleição já foi proclamada.')
    if eleicao.por_chapa:
        if eleicao.rodadas.exists():
            return _('A votação já começou. As chapas não podem mais mudar.')
    elif cargo is not None and eleicao.rodadas_do_cargo(cargo).exists():
        return _('A votação deste cargo já começou. As candidaturas dele '
                 'não podem mais mudar.')
    return ''


def abrir_rodada(eleicao, cargo):
    with transaction.atomic():
        eleicao.bloquear_local()
        eleicao = _travar(eleicao)
        if eleicao.proclamada:
            raise ValidationError(_('A eleição já foi proclamada.'))
        if eleicao.por_aclamacao:
            raise ValidationError(_(
                'Esta eleição é por aclamação. Use o botão Aclamar.'))
        mensagem = eleicao.votacao_aberta_no_local()
        if mensagem:
            raise ValidationError(mensagem)
        proxima = eleicao.proxima_rodada(cargo)
        if not proxima:
            raise ValidationError(_('Não há rodada a abrir neste cargo.'))
        numero, candidaturas = proxima
        rodada = eleicao.rodadas.create(numero=numero, cargo=cargo,
                                        aberta=True)
        for candidatura in candidaturas:
            rodada.resultados.create(candidatura=candidatura, votos=0)
    logger.info('Rodada %s aberta na eleição %s.', rodada.pk, eleicao.pk)
    return rodada


def cancelar_rodada(rodada):
    """Desfaz uma rodada aberta por engano, com os votos dela."""
    with transaction.atomic():
        rodada = _rodada_aberta_ou_erro(rodada)
        rodada.votos.all().delete()
        rodada.resultados.all().delete()
        rodada.delete()


def registrar_voto(rodada, parlamentar, candidatura, user=None, ip=''):
    """
    Grava (ou troca) o voto nominal do parlamentar enquanto a rodada está
    aberta. ``candidatura`` ``None`` é o voto em branco.
    """
    with transaction.atomic():
        rodada = _rodada_aberta_ou_erro(rodada)
        eleicao = rodada.eleicao
        if not eleicao.nominal:
            raise ValidationError(_(
                'Só há voto individual na votação nominal.'))
        if not eleicao.votantes_aptos().filter(pk=parlamentar.pk).exists():
            raise ValidationError(_(
                '%(parlamentar)s não pode votar: é preciso ter mandato e '
                'estar presente.') % {'parlamentar': parlamentar})
        if (candidatura is not None and
                not rodada.resultados.filter(
                    candidatura=candidatura).exists()):
            raise ValidationError(_('Esta candidatura não concorre nesta '
                                    'rodada.'))
        voto, _criado = rodada.votos.model.objects.select_for_update(
        ).get_or_create(rodada=rodada, parlamentar=parlamentar)
        voto.candidatura = candidatura
        voto.user = user if user and user.is_authenticated else None
        voto.ip = ip or ''
        voto.save()
    return voto


def remover_voto(rodada, parlamentar):
    with transaction.atomic():
        rodada = _rodada_aberta_ou_erro(rodada)
        rodada.votos.filter(parlamentar=parlamentar).delete()


def lancar_contagem(rodada, votos_por_candidatura, brancos, nulos,
                    votantes):
    """Votação secreta por cédula: grava a contagem que a Mesa apurou."""
    with transaction.atomic():
        rodada = _rodada_aberta_ou_erro(rodada)
        eleicao = rodada.eleicao
        if not eleicao.secreta:
            raise ValidationError(_(
                'A contagem de cédulas só vale na votação secreta.'))
        total = sum(votos_por_candidatura.values()) + brancos + nulos
        if total != votantes:
            raise ValidationError(_(
                'A soma dos votos (%(total)s) não bate com o número de '
                'votantes (%(votantes)s).') % {'total': total,
                                               'votantes': votantes})
        presentes = eleicao.votantes_aptos().count()
        if votantes > presentes:
            raise ValidationError(_(
                'Há mais votantes (%(votantes)s) que parlamentares aptos a '
                'votar (%(presentes)s).') % {'votantes': votantes,
                                             'presentes': presentes})
        for resultado in rodada.resultados.all():
            resultado.votos = votos_por_candidatura.get(
                resultado.candidatura_id, 0)
            resultado.save()
        rodada.votos_brancos = brancos
        rodada.votos_nulos = nulos
        rodada.votantes = votantes
        rodada.save()
    return rodada


def encerrar_rodada(rodada, membros=None):
    """
    Encerra a rodada e apura. Na nominal, a contagem sai dos votos
    gravados. A base de membros fica gravada na rodada.
    """
    with transaction.atomic():
        rodada = _rodada_aberta_ou_erro(rodada)
        eleicao = rodada.eleicao
        if eleicao.nominal:
            votos = list(rodada.votos.all())
            contagem = Counter(v.candidatura_id for v in votos)
            for resultado in rodada.resultados.all():
                resultado.votos = contagem.get(resultado.candidatura_id, 0)
                resultado.save()
            rodada.votos_brancos = contagem.get(None, 0)
            rodada.votos_nulos = 0
            rodada.votantes = len(votos)
        rodada.membros = (membros if membros is not None
                          else eleicao.numero_membros())
        rodada.aberta = False
        rodada.data_hora_encerramento = timezone.now()
        apuracao = rodada.apurar()
        rodada.vencedora = apuracao.vencedora
        rodada.resultado = apuracao.descricao[:500]
        rodada.desempate_aplicado = apuracao.desempate[:300]
        rodada.save()
    logger.info('Rodada %s encerrada: %s', rodada.pk, rodada.resultado)
    return rodada, apuracao


def aclamar(eleicao, cargo):
    """Elege por aclamação a única candidatura do cargo (ou a chapa)."""
    with transaction.atomic():
        eleicao.bloquear_local()
        eleicao = _travar(eleicao)
        if eleicao.proclamada:
            raise ValidationError(_('A eleição já foi proclamada.'))
        if eleicao.rodada_aberta():
            raise ValidationError(_('Encerre a rodada aberta antes.'))
        if eleicao.eleita(cargo):
            raise ValidationError(_('Este cargo já tem eleito.'))
        if eleicao.rodadas_do_cargo(cargo).exists():
            raise ValidationError(_(
                'A votação deste cargo já começou. A aclamação só cabe '
                'antes da primeira rodada.'))
        candidaturas = list(eleicao.candidaturas_do_cargo(cargo))
        if len(candidaturas) != 1:
            raise ValidationError(_(
                'A aclamação só cabe quando há uma única candidatura.'))
        candidatura = candidaturas[0]
        rodada = eleicao.rodadas.create(
            numero=1, cargo=cargo, aberta=False, aclamacao=True,
            data_hora_encerramento=timezone.now(), vencedora=candidatura,
            membros=eleicao.numero_membros(),
            resultado=_('Eleição por aclamação: %(nome)s.') % {
                'nome': candidatura.rotulo})
        rodada.resultados.create(candidatura=candidatura, votos=0)
    return rodada


def decidir_empate(rodada, candidatura):
    """Quem preside decide o empate que o critério não resolveu."""
    with transaction.atomic():
        rodada = _travar(rodada)
        if rodada.aberta:
            raise ValidationError(_('Encerre a rodada antes.'))
        if rodada.vencedora_id:
            raise ValidationError(_('Esta rodada já tem vencedora.'))
        if candidatura not in rodada.apurar().empate:
            raise ValidationError(_('Escolha uma das candidaturas '
                                    'empatadas.'))
        rodada.vencedora = candidatura
        rodada.desempate_aplicado = _('Decidido por quem preside.')
        rodada.resultado = ('%s %s' % (
            rodada.resultado,
            _('Quem preside decidiu o empate: %(nome)s.') % {
                'nome': candidatura.rotulo}))[:500]
        rodada.save()
    return rodada

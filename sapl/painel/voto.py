"""
O único caminho que grava o voto nominal de matéria: tablet (página e
API), Mesa (WebSocket e HTTP). Tudo numa transação, com a linha do item
travada (select_for_update), na ordem:

1. a rodada informada existe e é do item;
2. reenvio do mesmo request_id devolve o recibo original (mesmo que a
   rodada já tenha sido encerrada depois);
3. a rodada é a aberta do item, e a votação segue aberta;
4. seq não é mais antigo que o último aceito deste parlamentar;
5. parlamentar ativo e presente, votação nominal, registro não bloqueado
   pela Mesa, ainda sem RegistroVotacao;
6. a Mesa não altera o voto que o próprio parlamentar deu;
7. grava o VotoParlamentar e o EventoVotacao, e devolve o recibo.

Uma recusa também vira evento (voto_recusado), gravado depois do rollback.
"""
from django.db import transaction

from sapl.sessao.models import (EventoVotacao, PresencaOrdemDia,
                                RegistroVotacao, RodadaVotacao,
                                SessaoPlenariaPresenca, VotoParlamentar)
from sapl.sessao.rodada import filtro_item
from sapl.votacao.models import TipoEvento
from sapl.votacao.servicos import (Codigo, ErroVotacao, conferir_seq,
                                   evento_do_pedido, recibo,
                                   registrar_recusa, seq_ou_erro,
                                   uuid_ou_erro)

VOTACAO_NOMINAL = 2
VOTOS_REAIS = ('Sim', 'Não', 'Abstenção')
# 'Não Votou' só pela Mesa: desfaz o voto que ela lançou.
VALID_VOTE_VALUES = VOTOS_REAIS + ('Não Votou',)

MSG_RODADA_ENCERRADA = ('Esta votação foi encerrada ou reaberta. Atualize a '
                        'tela antes de votar.')


def _usuario(user):
    return user if getattr(user, 'is_authenticated', False) else None


def _conferir_elegibilidade(item, parlamentar):
    if not parlamentar.ativo:
        raise ErroVotacao('O parlamentar não está ativo.', status=409,
                          codigo=Codigo.INATIVO)
    presenca = (PresencaOrdemDia if 'ordem' in filtro_item(item)
                else SessaoPlenariaPresenca)
    if not presenca.objects.filter(sessao_plenaria_id=item.sessao_plenaria_id,
                                   parlamentar=parlamentar).exists():
        raise ErroVotacao('O parlamentar não está presente na sessão.',
                          status=409, codigo=Codigo.NAO_PRESENTE)
    if item.tipo_votacao != VOTACAO_NOMINAL:
        raise ErroVotacao('A matéria aberta não é de votação nominal.',
                          status=409, codigo=Codigo.NAO_NOMINAL)
    if item.registro_aberto:
        raise ErroVotacao('A Mesa encerrou o recebimento de novos votos para '
                          'apurar o resultado desta matéria.', status=409,
                          codigo=Codigo.REGISTRO_BLOQUEADO)
    if RegistroVotacao.objects.filter(**filtro_item(item)).exists():
        raise ErroVotacao('A votação não está mais disponível para novos '
                          'votos.', status=409, codigo=Codigo.VOTACAO_FECHADA)


def registrar_voto(*, rodada_id, parlamentar, voto, user, ip, canal,
                   pelo_parlamentar, request_id=None, seq=None,
                   sessao_id=None):
    """
    Grava o voto e devolve o recibo (sapl.votacao.servicos.recibo), com
    'reenvio': True quando o request_id já tinha sido gravado. Levanta
    ErroVotacao (com codigo) na recusa. `sessao_id`, quando informado,
    exige que a rodada seja daquela sessão (a tela da Mesa).
    """
    rodada_uuid = uuid_ou_erro(rodada_id, 'rodada_id')
    campos = {'parlamentar': parlamentar, 'voto': voto or '',
              'user': _usuario(user), 'ip': ip or '', 'canal': canal}
    rodada = None
    try:
        campos['request_id'] = uuid_ou_erro(request_id, 'request_id')
        campos['seq'] = seq_ou_erro(seq)
        if rodada_uuid is None:
            raise ErroVotacao('Atualize a tela antes de votar.', status=400,
                              codigo=Codigo.PEDIDO_INVALIDO)
        with transaction.atomic():
            rodada, item = _travar_rodada(rodada_uuid, sessao_id)

            anterior = evento_do_pedido(EventoVotacao, rodada, parlamentar,
                                        campos['request_id'])
            if anterior:
                return {**recibo(anterior), 'reenvio': True}

            if voto not in (VOTOS_REAIS if pelo_parlamentar
                            else VALID_VOTE_VALUES):
                raise ErroVotacao('Voto inválido.', status=400,
                                  codigo=Codigo.VOTO_INVALIDO)
            if not rodada.aberta or not item.votacao_aberta:
                raise ErroVotacao(MSG_RODADA_ENCERRADA, status=409,
                                  codigo=Codigo.RODADA_ENCERRADA)
            conferir_seq(EventoVotacao, rodada, parlamentar, campos['seq'])
            _conferir_elegibilidade(item, parlamentar)

            evento = _gravar(rodada, item, parlamentar, voto, campos,
                             rodada_uuid, pelo_parlamentar)
            return {**recibo(evento), 'reenvio': False}
    except ErroVotacao as e:
        registrar_recusa(EventoVotacao, e, rodada=rodada,
                         rodada_informada=rodada_uuid, **campos)
        raise


def _travar_rodada(rodada_uuid, sessao_id):
    rodada = RodadaVotacao.objects.filter(uuid=rodada_uuid).first()
    if rodada is None:
        raise ErroVotacao('Rodada de votação não encontrada.', status=404,
                          codigo=Codigo.RODADA_INEXISTENTE)
    if sessao_id is not None and str(rodada.sessao_plenaria_id) != \
            str(sessao_id):
        raise ErroVotacao(MSG_RODADA_ENCERRADA, status=409,
                          codigo=Codigo.RODADA_ENCERRADA)
    item = rodada.item
    if item is None:
        raise ErroVotacao(MSG_RODADA_ENCERRADA, status=409,
                          codigo=Codigo.RODADA_ENCERRADA)
    # A trava do item serializa votos, encerramento e cancelamento; a
    # situação da rodada é relida depois dela.
    item = type(item).objects.select_for_update().get(pk=item.pk)
    rodada.refresh_from_db()
    return rodada, item


def _gravar(rodada, item, parlamentar, voto, campos, rodada_uuid,
            pelo_parlamentar):
    voto_obj = VotoParlamentar.objects.select_for_update().filter(
        parlamentar=parlamentar, **filtro_item(item)).first()

    # O voto do próprio parlamentar (tablet) prevalece: a Mesa só lança ou
    # corrige votos que ela mesma registrou.
    if not pelo_parlamentar and voto_obj and voto_obj.votado_pelo_parlamentar:
        raise ErroVotacao(
            f'O voto de {parlamentar.nome_parlamentar} já foi registrado '
            f'pelo próprio parlamentar e não pode ser alterado pela Mesa.',
            status=409, codigo=Codigo.VOTO_DO_PARLAMENTAR)

    if voto == 'Não Votou':
        tipo = TipoEvento.VOTO_REMOVIDO
        if voto_obj:
            voto_obj.delete()
    else:
        tipo = (TipoEvento.VOTO_ALTERADO if voto_obj
                else TipoEvento.VOTO_ACEITO)
        if voto_obj is None:
            voto_obj = VotoParlamentar(parlamentar=parlamentar,
                                       **filtro_item(item))
        voto_obj.voto = voto
        voto_obj.user = campos['user']
        voto_obj.ip = campos['ip']
        voto_obj.votado_pelo_parlamentar = pelo_parlamentar
        voto_obj.rodada = rodada
        voto_obj.save()

    return EventoVotacao.objects.create(
        rodada=rodada, tipo=tipo, rodada_informada=rodada_uuid, **campos)


def voto_na_rodada(rodada, parlamentar, request_id=None):
    """
    Confirmação depois de uma resposta perdida: o recibo do pedido, ou do
    último voto gravado deste parlamentar na rodada.
    """
    eventos = EventoVotacao.objects.filter(
        rodada=rodada, parlamentar=parlamentar,
        tipo__in=TipoEvento.VOTO_GRAVADO).select_related('rodada')
    if request_id is not None:
        eventos = eventos.filter(request_id=request_id)
    evento = eventos.order_by('-id').first()
    return recibo(evento) if evento else None

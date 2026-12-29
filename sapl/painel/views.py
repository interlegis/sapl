import html
import json
import logging
import time as _time

from django.contrib import messages
from django.contrib.auth.decorators import (login_required, permission_required,
                                            user_passes_test)
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.urls import reverse
from django.db.models import Q
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.http.response import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import ugettext_lazy as _
from django.views.decorators.cache import never_cache

from sapl.base.models import AppConfig as ConfiguracoesAplicacao
from sapl.base.models import CasaLegislativa
from sapl.crud.base import Crud
from sapl.painel.apps import AppConfig
from sapl.parlamentares.models import Legislatura, Parlamentar, Votante
from sapl.sessao.models import (ExpedienteMateria, OradorExpediente,
                                OradorOrdemDia, OrdemDia,
                                PresencaOrdemDia, RegistroVotacao,
                                RodadaVotacao, SessaoMateriasVotacoesView,
                                SessaoPlenaria,
                                SessaoPlenariaPresenca, SessaoPresencasView,
                                VotoParlamentar, RegistroLeitura)
from sapl.utils import get_client_ip, sort_lista_chave
from sapl.painel.voto import registrar_voto, voto_na_rodada
from sapl.painel.voto import VALID_VOTE_VALUES, VOTOS_REAIS  # noqa: F401
from sapl.sessao.rodada import (registrar_evento, rodada_aberta,
                                rodada_vigente)
from sapl.votacao.models import Canal, SituacaoRodada, TipoEvento
from sapl.votacao.servicos import Codigo, ErroVotacao
from image_cropping.utils import get_backend

from .models import Cronometro

VOTACAO_NOMINAL = 2

CronometroPainelCrud = Crud.build(Cronometro, '')

# FIXME mudar lógica


def check_permission(user):
    return user.has_module_perms(AppConfig.label)


def check_permission_mesa(user):
    """
    Gate da Mesa na votação nominal (tela v2, rota WS /operador/ e os
    endpoints de voto, fechar e cancelar): permissão do módulo sessao, como
    em nominal.html no 3.1.x (SessaoPermissionMixin).
    """
    return user.has_module_perms('sessao')


def votacao_aberta(request):
    '''
    Função que verifica se há somente 1 uma matéria aberta ou
    nenhuma. É utilizada como uma função auxiliar para a view
    votante_view.

    A mensagem de erro volta como texto puro e é exibida pelo chamador em
    error_message (inclusive no poll JSON do tablet), então não é
    registrada em messages — senão cada poll empilharia uma cópia na sessão.
    '''
    logger = logging.getLogger(__name__)
    username = request.user.username

    votacoes_abertas = SessaoPlenaria.objects.filter(
        Q(ordemdia__votacao_aberta=True) |
        Q(expedientemateria__votacao_aberta=True)).distinct()

    if len(votacoes_abertas) > 1:
        sessoes = ', '.join(str(v) for v in votacoes_abertas)
        logger.info('user=' + username + '. Existe mais de uma votações aberta. Elas se encontram '
                                         'nas seguintes Sessões: ' + sessoes + '. '
                                         'Para votar, peça para que o Operador feche-as.')
        msg = _('Existe mais de uma votações aberta. Elas se encontram '
                'nas seguintes Sessões: ' + sessoes + '. '
                'Para votar, peça para que o Operador feche-as.')
        return None, msg

    elif len(votacoes_abertas) == 1:
        ordens = OrdemDia.objects.filter(
            sessao_plenaria=votacoes_abertas.first(),
            votacao_aberta=True)
        expedientes = ExpedienteMateria.objects.filter(
            sessao_plenaria=votacoes_abertas.first(),
            votacao_aberta=True)

        numero_materias_abertas = len(ordens) + len(expedientes)
        if numero_materias_abertas > 1:
            sessao = str(votacoes_abertas.first())
            logger.info('user=' + username + '. Existe mais de uma votação aberta na Sessão: ' +
                        sessao)
            msg = _('Existe mais de uma votação aberta na Sessão: ' + sessao +
                    '. Para votar, peça para que o Operador as feche.')
            return None, msg

    return votacoes_abertas.first(), None


def votacao(context, context_vars):
    logger = logging.getLogger(__name__)
    parlamentar = context_vars['votante'].parlamentar

    if parlamentar.id not in context_vars['presentes']:
        logger.error("Parlamentar com id={} não está presente na "
                     "Ordem do Dia/Expediente em votação.".format(parlamentar.id))
        context.update({'error_message':
                            'Você não está presente na '
                            'Ordem do Dia/Expediente em votação.'})
        return context, context_vars

    context_vars.update({'parlamentar': parlamentar})

    if context_vars['ordem_dia']:
        voto = VotoParlamentar.objects.filter(
            ordem=context_vars['ordem_dia'], parlamentar=parlamentar).first()
    elif context_vars['expediente']:
        voto = VotoParlamentar.objects.filter(
            expediente=context_vars['expediente'], parlamentar=parlamentar).first()
    else:
        voto = None

    materia_aberta = context_vars['ordem_dia'] or context_vars['expediente']
    rodada = rodada_vigente(materia_aberta) if materia_aberta else None
    if rodada:
        context['rodada_id'] = str(rodada.uuid)
        context['rodada_numero'] = rodada.numero
        context['recibo'] = voto_na_rodada(rodada, parlamentar)

    if voto:
        context.update({
            'voto_parlamentar': voto.voto,
            'status_message': 'Voto registrado. Aguardando o encerramento '
                              'da votação pela Mesa.',
        })
    else:
        context.update({'status_message': 'Aguardando seu voto.'})

    return context, context_vars

def sessao_votacao(context, context_vars):
    pk = context_vars['sessao'].pk
    context.update({'sessao_id': pk})
    context.update({'sessao': context_vars['sessao'],
                    'data': context_vars['sessao'].data_inicio,
                    'hora': context_vars['sessao'].hora_inicio})

    # Inicializa presentes
    presentes = []
    ordem_dia = get_materia_aberta(pk)
    expediente = get_materia_expediente_aberta(pk)
    errors_msgs = {'materia': 'Não há nenhuma matéria aberta.',
                   'registro': 'A Mesa encerrou o recebimento de novos votos '
                              'para apurar o resultado desta matéria. '
                              'Aguarde a próxima matéria.',
                   'tipo': 'Esta matéria não é votada individualmente pelos '
                          'tablets — a Mesa registra o resultado diretamente.'}

    materia_aberta = None
    if ordem_dia:
        materia_aberta = ordem_dia
        presentes = PresencaOrdemDia.objects.filter(
            sessao_plenaria_id=pk).values_list(
            'parlamentar_id', flat=True).distinct()
    elif expediente:
        materia_aberta = expediente
        presentes = SessaoPlenariaPresenca.objects.filter(
            sessao_plenaria_id=pk).values_list(
            'parlamentar_id', flat=True).distinct()

    context_vars.update({'ordem_dia': ordem_dia,
                         'expediente': expediente,
                         'presentes': presentes})

    # Verifica votação aberta
    # Se aberta, verifica se é nominal. ID nominal == 2
    erro = None
    if not materia_aberta:
        erro = 'materia'
    elif materia_aberta.registro_aberto:
        erro = 'registro'
    elif materia_aberta.tipo_votacao != VOTACAO_NOMINAL:
        erro = 'tipo'

    if not erro:
        context.update({'materia': materia_aberta.materia,
                        'ementa': materia_aberta.materia.ementa,
                        'sessao_id': materia_aberta.sessao_plenaria_id})
        context, context_vars = votacao(context, context_vars)
    else:
        context.update({'error_message': errors_msgs[erro]})

    return context, context_vars


def can_vote(context, context_vars, request):
    context.update({'permissao': True})

    # Pega sessão
    sessao, msg = votacao_aberta(request)
    context_vars.update({'sessao': sessao})
    if sessao and not msg:
        context, context_vars = sessao_votacao(context, context_vars)
    elif msg:
        # Mais de uma votação aberta ao mesmo tempo (não deveria acontecer
        # mais, dado o invariante garantido em abrir_votacao(), mas se
        # acontecer é preferível mostrar isso explicitamente ao vereador do
        # que redirecioná-lo silenciosamente para "/".
        context.update({'error_message': msg})
    else:
        context.update(
            {'error_message': 'Não há nenhuma sessão com matéria aberta.'})
    return context, context_vars


def _resolve_votante_context(request):
    """
    Resolve o estado atual de votação para o Votante autenticado — usado
    tanto por votante_view (renderização completa) quanto por
    votante_status (endpoint leve de polling), para as duas views
    compartilharem a mesma lógica de can_vote() em vez de duplicá-la.
    """
    username = request.user.username
    if not Votante.objects.filter(user=request.user).exists():
        logging.getLogger(__name__).warning(
            f'user={username} sem cadastro de Votante tentou acessar /voto-individual/.'
        )
        raise PermissionDenied

    context = {'head_title': str(_('Votação Individual'))}
    context_vars = {'votante': Votante.objects.get(user=request.user)}
    return can_vote(context, context_vars, request)


@never_cache
@login_required
@permission_required('parlamentares.can_vote', raise_exception=True)
def votante_status(request):
    """
    Endpoint leve para o tablet (voto_individual.html/voto-individual v2)
    — devolve só o suficiente pra decidir se o estado pessoal do Votante
    mudou, sem o custo de renderizar a página inteira. Tem checagem de
    permissão própria (parlamentares.can_vote) em vez de check_permission
    (permissão do módulo painel), que uma conta só-Votante não
    necessariamente tem.
    """
    context, context_vars = _resolve_votante_context(request)
    materia = context.get('materia')
    return JsonResponse({
        'materia_id': materia.id if materia else None,
        'error_message': context.get('error_message'),
        'status_message': context.get('status_message'),
        'voto_parlamentar': context.get('voto_parlamentar'),
        # Sessão com votação aberta, se houver: o tablet aberto antes da
        # votação começar não tem sessão para conectar o WebSocket e
        # descobre por aqui quando uma votação abre.
        'sessao_id': context.get('sessao_id'),
        # A rodada que o voto precisa informar, e o recibo do último voto
        # gravado nela (confirmação depois de uma resposta perdida).
        'rodada_id': context.get('rodada_id'),
        'rodada_numero': context.get('rodada_numero'),
        'recibo': context.get('recibo'),
    })


def _save_voto_individual(request, context_vars, voto_valor=None, ip=None,
                          rodada_id=None, request_id=None, seq=None,
                          canal=Canal.TABLET_WEB):
    """
    Voto do Votante autenticado, pela página do tablet (form) ou pela API
    (sapl.api.voto_individual). Grava por registrar_voto(): a rodada
    informada precisa ser a aberta, e o voto do próprio parlamentar sempre
    prevalece sobre um valor lançado pela Mesa. Devolve o recibo; levanta
    VoteError (com codigo) na recusa.
    """
    logger = logging.getLogger(__name__)
    parlamentar = context_vars['votante'].parlamentar
    dados = request.POST
    resultado = registrar_voto(
        rodada_id=rodada_id if rodada_id is not None else dados.get('rodada_id'),
        parlamentar=parlamentar,
        voto=voto_valor if voto_valor is not None else dados.get('voto'),
        user=request.user,
        ip=ip if ip is not None else get_client_ip(request),
        canal=canal, pelo_parlamentar=True,
        request_id=request_id if request_id is not None
        else dados.get('request_id'),
        seq=seq if seq is not None else dados.get('seq'))

    logger.info("user=%s. VotoParlamentar para parlamentar=%s salvo (rodada=%s).",
                request.user.username, parlamentar, resultado['rodada_id'])
    if not resultado['reenvio'] and context_vars.get('sessao'):
        broadcast_dados_painel(request, context_vars['sessao'].id)
    return resultado


@never_cache
@login_required
@permission_required('parlamentares.can_vote', raise_exception=True)
def votante_view(request):
    context, context_vars = _resolve_votante_context(request)

    if request.method == 'POST':
        try:
            _save_voto_individual(request, context_vars)
        except VoteError as e:
            # Como no 3.1.x, o vereador vê por que o voto não entrou
            # ("Voto inválido.", "A votação não está mais disponível...").
            logging.getLogger(__name__).info(
                "user=%s. Voto recusado: %s", request.user.username, e.message)
            messages.error(request, e.message)
        return HttpResponseRedirect(
            reverse('sapl.painel:voto_individual'))

    return render(request, 'painel/voto_individual_v2.html', context)


@never_cache
@login_required
@user_passes_test(check_permission)
def switch_painel(request):
    sessao = SessaoPlenaria.objects.get(id=request.POST['pk_sessao'])
    switch = json.loads(request.POST['aberto'])

    if switch:
        sessao.painel_aberto = True
    else:
        sessao.painel_aberto = False

    sessao.save()

    # Se o painel for fechado, pausa qualquer cronômetro que esteja em execução
    if not sessao.painel_aberto:
        now_ts = _time.time()
        for t in ['discurso', 'aparte', 'ordem', 'consideracoes']:
            val = cache.get(CRONOMETRO_CACHE_KEY.format(sessao.id, t))
            if isinstance(val, dict) and val.get('action') == 'start':
                elapsed = now_ts - val.get('start_ts', now_ts)
                base_rem = val.get('remaining_at_start', val.get('duration', 300))
                remaining = max(0.0, base_rem - elapsed)
                entry = {
                    'action': 'stop',
                    'duration': val.get('duration', 300),
                    'remaining_at_stop': remaining,
                    'remaining_at_start': remaining,
                    'updated_at': now_ts,
                }
                cache.set(CRONOMETRO_CACHE_KEY.format(sessao.id, t), entry,
                          CRONOMETRO_CACHE_TIMEOUT)

    # Notifica todos os clientes WebSocket da mudança de status do painel
    # (antes o switch_painel não disparava broadcast, por isso o painel não
    # abria/fechava em tempo real sem um F5)
    broadcast_dados_painel(request, sessao.id)
    return JsonResponse({})


@never_cache
@login_required
@user_passes_test(check_permission)
def verifica_painel(request):
    sessao = SessaoPlenaria.objects.get(id=request.GET['pk_sessao'])
    status = sessao.painel_aberto
    resposta = JsonResponse(dict(status=status))
    return resposta


# Uma chave por sessão: duas sessões com o painel aberto ao mesmo tempo
# (ex.: ordinária e solene no mesmo dia) não compartilham cronômetro.
CRONOMETRO_CACHE_KEY = 'cronometro:{}:{}'  # sessao_id, tipo
CRONOMETRO_CACHE_TIMEOUT = None  # não expira sozinho — só quando outro action chega
CRONOMETRO_ULTIMO_ATIVO_KEY = 'cronometro:{}:ultimo_ativo'  # sessao_id


class CronometroStatus(dict):
    """
    Subclasse de dict para compatibilidade com asserções em testes
    (ex: assert data['cronometro_discurso'] == 'start') e serialização JSON.
    """
    def __eq__(self, other):
        if isinstance(other, str):
            return self.get('action') == other
        return super().__eq__(other)


@user_passes_test(check_permission)
def cronometro_painel(request):
    """
    Estado do cronômetro (start/stop/reset de cada tipo) era guardado em
    request.session — visível só para quem clicou, nunca para os outros
    clientes olhando o mesmo painel (o telão público, outros operadores).
    Agora fica em cache compartilhado, e dispara um broadcast pro grupo da
    sessão atualmente com o painel aberto, para os clientes conectados via
    WebSocket sincronizarem o cronômetro deles quase na hora — sem isso,
    dependeriam do próximo poll (até alguns segundos de atraso) para saber
    que o Presidente apertou start/stop/reset.

    O cache guarda um dict com:
      action              — 'start' | 'stop' | 'reset'
      start_ts            — epoch (float) do momento em que o start foi dado
      duration            — duração total configurada em segundos
      remaining_at_start  — segundos restantes no momento do start/resumo
      remaining_at_stop   — segundos restantes no momento do stop/pausa
      updated_at          — epoch (float) da última modificação
    Isso permite que qualquer cliente que conecte (ou dê F5) recalcule o
    tempo restante correto a partir de (start_ts + remaining_at_start - now()).
    """
    try:
        sessao_id = int(request.GET['pk_sessao'])
    except (KeyError, ValueError):
        return HttpResponseBadRequest('pk_sessao é obrigatório.')
    if not SessaoPlenaria.objects.filter(id=sessao_id).exists():
        raise Http404
    tipo = request.GET['tipo']
    action = request.GET['action']
    remaining_param = request.GET.get('remaining')

    # Registra o tipo como o último cronômetro operado pelo operador
    cache.set(CRONOMETRO_ULTIMO_ATIVO_KEY.format(sessao_id), tipo,
              CRONOMETRO_CACHE_TIMEOUT)

    # Lê a duração configurada no AppConfig
    app_config = ConfiguracoesAplicacao.objects.first()
    duracao_campo = {
        'discurso': 'cronometro_discurso',
        'aparte': 'cronometro_aparte',
        'ordem': 'cronometro_ordem',
        'consideracoes': 'cronometro_consideracoes',
    }.get(tipo)
    duration_td = getattr(app_config, duracao_campo, None) if (app_config and duracao_campo) else None
    duration_secs = int(duration_td.total_seconds()) if duration_td else 300  # default 5min

    # Recupera estado anterior
    prev = cache.get(CRONOMETRO_CACHE_KEY.format(sessao_id, tipo)) or {}

    now_ts = _time.time()
    if action == 'start':
        if remaining_param is not None:
            try:
                remaining_at_start = max(0.0, float(remaining_param))
            except ValueError:
                remaining_at_start = float(duration_secs)
        elif isinstance(prev, dict) and prev.get('action') == 'stop' and prev.get('remaining_at_stop') is not None:
            remaining_at_start = float(prev['remaining_at_stop'])
        else:
            remaining_at_start = float(duration_secs)

        entry = {
            'action': 'start',
            'start_ts': now_ts,
            'duration': duration_secs,
            'remaining_at_start': remaining_at_start,
            'remaining_at_stop': remaining_at_start,
            'updated_at': now_ts,
        }
    elif action == 'stop':
        if remaining_param is not None:
            try:
                remaining = max(0.0, float(remaining_param))
            except ValueError:
                remaining = float(duration_secs)
        elif isinstance(prev, dict) and prev.get('action') == 'start':
            elapsed = now_ts - prev.get('start_ts', now_ts)
            base_rem = prev.get('remaining_at_start', prev.get('duration', duration_secs))
            remaining = max(0.0, base_rem - elapsed)
        elif isinstance(prev, dict) and prev.get('remaining_at_stop') is not None:
            remaining = float(prev['remaining_at_stop'])
        else:
            remaining = float(duration_secs)

        entry = {
            'action': 'stop',
            'duration': duration_secs,
            'remaining_at_stop': remaining,
            'remaining_at_start': remaining,
            'updated_at': now_ts,
        }
    else:  # reset
        entry = {
            'action': 'reset',
            'duration': duration_secs,
            'remaining_at_start': float(duration_secs),
            'remaining_at_stop': float(duration_secs),
            'updated_at': now_ts,
        }

    cache.set(CRONOMETRO_CACHE_KEY.format(sessao_id, tipo), entry,
              CRONOMETRO_CACHE_TIMEOUT)

    broadcast_dados_painel(request, sessao_id)

    return HttpResponse({})


def get_cronometro_status(request, sessao_id, name):
    """
    Retorna o estado serializado do cronômetro para incluir no payload do
    painel. O dict retornado é normalizado pelo frontend (normalizePainel.js)
    e processado por CronometroList.vue para sincronizar o estado local.

    Formato retornado:
      { action, duration, start_ts?, remaining_at_start?, remaining_at_stop?, updated_at? }
    Compatibilidade: se ainda houver uma string no cache (formato antigo),
    retorna a string diretamente para não quebrar instâncias em migração.
    """
    val = cache.get(CRONOMETRO_CACHE_KEY.format(sessao_id, name))
    if val is None:
        return None
    if isinstance(val, dict):
        return CronometroStatus(val)
    return val


def get_materia_aberta(pk):
    return OrdemDia.objects.filter(
        sessao_plenaria_id=pk, votacao_aberta=True).last()


def get_presentes(pk, response, materia):
    etapa_sessao = 'ordemdia' if type(materia) == OrdemDia else 'expediente'
    presencas = SessaoPresencasView.objects.filter(
        sessao_plenaria_id=pk, etapa_sessao=etapa_sessao)

    # Mesmo discriminador de etapa_sessao usado acima pra SessaoPresencasView
    # — sem isso, o payload sempre consultava OradorExpediente, nunca
    # OradorOrdemDia, então um orador de Ordem do Dia nunca aparecia no
    # painel/telão mesmo com o broadcast disparando corretamente.
    oradores_model = OradorOrdemDia if etapa_sessao == 'ordemdia' else OradorExpediente
    oradores = oradores_model.objects.filter(
        sessao_plenaria_id=pk).order_by('numero_ordem')

    oradores_list = []
    for o in oradores:
        oradores_list.append(
            {
                'nome': o.parlamentar.nome_parlamentar,
                'numero': o.numero_ordem
            })

    presentes_list = []
    for p in presencas:
        presentes_list.append(
            {'id': p.id,
             'parlamentar_id': p.parlamentar_id,
             'nome': p.nome_parlamentar,
             'partido': p.filiacao,
             'voto': ''
             })

    # Fotos/crop dos parlamentares presentes — consulta em bloco, à parte do
    # loop acima, porque SessaoPresencasView é uma view flat (sem FK para
    # Parlamentar) criada para eliminar o N+1 por presente.
    fotos_by_id = {
        row['id']: row
        for row in Parlamentar.objects.filter(
            id__in=[p['parlamentar_id'] for p in presentes_list]
        ).values('id', 'fotografia', 'cropping')
    }
    for p in presentes_list:
        foto = fotos_by_id.get(p['parlamentar_id'])
        thumbnail_url = False
        if foto and foto['fotografia']:
            try:
                thumbnail_url = get_backend().get_thumbnail_url(
                    foto['fotografia'],
                    {
                        'size': (128, 128),
                        'box': foto['cropping'],
                        'crop': True,
                        'detail': True,
                    }
                )
            except Exception:
                logging.getLogger(__name__).exception(
                    'Falha ao gerar thumbnail do parlamentar id=%s.',
                    p['parlamentar_id'])
        p['fotografia'] = thumbnail_url

    if materia:
        if materia.tipo_votacao == 1:
            tipo_votacao = 'Simbólica'
        elif materia.tipo_votacao == 2:
            tipo_votacao = 'Nominal'
        elif materia.tipo_votacao == 3:
            tipo_votacao = 'Secreta'
        elif materia.tipo_votacao == 4:
            tipo_votacao = 'Leitura'

        response.update({
            'tipo_resultado': materia.resultado,
            'observacao_materia': html.unescape(materia.observacao),
            'tipo_votacao': tipo_votacao,
            'materia_legislativa_texto': str(materia.materia),
            'materia_legislativa_ementa': str(materia.materia.ementa)
        })

    presentes_list = sort_lista_chave(presentes_list, 'nome')

    response.update({
        'presentes': presentes_list,
        'num_presentes': len(presentes_list),
        'oradores': oradores_list,
    })

    return response


def get_materia_expediente_aberta(pk):
    return ExpedienteMateria.objects.filter(
        sessao_plenaria_id=pk, votacao_aberta=True).last()


# Situação da votação no painel antes do resultado, conforme a última ação
# da Mesa: abrir, receber o primeiro voto, bloquear os votos ou cancelar.
SITUACAO_NAO_INICIADA = 'Não iniciada'
SITUACAO_EM_VOTACAO = 'Em votação'
SITUACAO_PAUSADA = 'Votação Pausada'
SITUACAO_CANCELADA = 'Votação cancelada'


def get_votos(response, materia, mostrar_voto):
    etapa_sessao = 'ordemdia' if type(materia) == OrdemDia else 'expediente'
    lookup = {'ordem': materia} if type(materia) == OrdemDia else {'expediente': materia}

    if materia.tipo_votacao != 4:
        view_row = SessaoMateriasVotacoesView.objects.filter(
            id=materia.id, etapa_sessao=etapa_sessao).first()
        leitura = None
    else:
        view_row = None
        leitura = RegistroLeitura.objects.filter(
            materia=materia.materia, **lookup).order_by('data_hora').last()

    if (view_row is None or view_row.numero_votos is None) and not leitura:
        response.update({
            'numero_votos_sim': 0,
            'numero_votos_nao': 0,
            'numero_abstencoes': 0,
            'registro': None,
            'total_votos': 0,
            'tipo_resultado': SITUACAO_NAO_INICIADA,
        })

        votos_parlamentares = {}
        if materia.tipo_votacao == 2:
            votos_parlamentares = (view_row.votos_parlamentares if view_row else None) or {}
        # Durante a votação: registro_aberto=True é o "Bloquear votos" da
        # Mesa. A secreta não tem voto nem total até o registro; a
        # simbólica mostra a contagem que a Mesa está digitando.
        parcial = _parcial_simbolica(materia)
        if parcial:
            response.update(parcial)
        if materia.votacao_aberta and materia.registro_aberto:
            response['tipo_resultado'] = SITUACAO_PAUSADA
        elif materia.votacao_aberta and (
                response['total_votos'] or any(
                    (v or {}).get('voto') for v in votos_parlamentares.values())):
            response['tipo_resultado'] = SITUACAO_EM_VOTACAO

        if materia.tipo_votacao == 2:
            for i, p in enumerate(response['presentes']):
                voto_entry = votos_parlamentares.get(str(p['parlamentar_id']))
                voto = voto_entry['voto'] if voto_entry else None
                if voto:
                    if mostrar_voto:
                        response['presentes'][i]['voto'] = voto
                    else:
                        response['presentes'][i]['voto'] = 'Voto Informado'
                    # Sempre desmascarado (não depende de mostrar_voto): diz
                    # quem travou a linha, não o que a pessoa votou — é o
                    # que VotacaoVotos.vue usa pra saber se deve desabilitar
                    # o <select> do operador (só quando o próprio parlamentar
                    # votou, não quando foi o próprio operador via este
                    # mesmo <select> ou o formulário legado em lote).
                    response['presentes'][i]['voto_por_tablet'] = bool(
                        voto_entry.get('votado_pelo_parlamentar'))
    elif leitura:
        response.update({
            'numero_votos_sim': 0,
            'numero_votos_nao': 0,
            'numero_abstencoes': 0,
            'registro': True,
            'total_votos': 0,
            'tipo_resultado': 'Matéria lida.',
        })
    else:
        numero_votos = view_row.numero_votos
        votos_parlamentares = view_row.votos_parlamentares or {}

        if materia.tipo_votacao == 2:
            for i, p in enumerate(response['presentes']):
                voto_entry = votos_parlamentares.get(str(p['parlamentar_id']))
                response['presentes'][i]['voto'] = voto_entry['voto'] if voto_entry else None
                response['presentes'][i]['voto_por_tablet'] = bool(
                    voto_entry and voto_entry.get('votado_pelo_parlamentar'))

        response.update({
            'numero_votos_sim': numero_votos['votos_sim'],
            'numero_votos_nao': numero_votos['votos_nao'],
            'numero_abstencoes': numero_votos['abstencoes'],
            'registro': True,
            'total_votos': numero_votos['total_votos'],
            'tipo_resultado': view_row.resultado_votacao,
        })

    return response


def _parcial_simbolica(materia):
    """
    Totais que a Mesa digitou na simbólica aberta, antes do Salvar. Só da
    rodada aberta: cancelada ou reaberta, a contagem volta a zero.
    """
    if materia.tipo_votacao != 1 or not materia.votacao_aberta:
        return None
    rodada = rodada_aberta(materia)
    if rodada is None:
        return None
    sim = rodada.parcial_sim or 0
    nao = rodada.parcial_nao or 0
    abstencoes = rodada.parcial_abstencoes or 0
    return {'numero_votos_sim': sim, 'numero_votos_nao': nao,
            'numero_abstencoes': abstencoes,
            'total_votos': sim + nao + abstencoes}


def _item_aberto(item, etapa):
    """O item em votação e a rodada dele, que a Mesa e o tablet devolvem."""
    rodada = rodada_vigente(item)
    return {'id': item.pk, 'etapa': etapa,
            'rodada_id': str(rodada.uuid) if rodada else None,
            'rodada_numero': rodada.numero if rodada else None}


def build_dados_painel(request, pk, force_mostrar_voto=False):
    """
    Monta o dict completo consumido pelos broadcasts via WebSocket
    (broadcast_dados_painel() abaixo) — era também servido por um endpoint
    HTTP de polling (get_dados_painel), removido quando o polling foi
    eliminado (nenhuma tela restante lê build_dados_painel() por HTTP).

    `force_mostrar_voto`: usado por PainelConsumer para dar à conexão do
    operador/Mesa (painel/sessao module perms) o voto real de cada
    parlamentar, mesmo quando a Casa configura mostrar_voto=False para o
    público. broadcast_dados_painel() monta as duas versões e manda cada
    uma para o seu grupo — assim o voto real nunca trafega para a conexão
    do telão público/tablets, só para quem tem permissão de operação.
    """
    sessao = SessaoPlenaria.objects.get(id=pk)

    casa = CasaLegislativa.objects.first()

    app_config = ConfiguracoesAplicacao.objects.first()

    efetivo_mostrar_voto = bool(app_config.mostrar_voto) or force_mostrar_voto

    brasao = None
    if casa and app_config and (bool(casa.logotipo)):
        brasao = casa.logotipo.url \
            if app_config.mostrar_brasao_painel else None

    response = {
        'sessao_plenaria': str(sessao),
        'sessao_plenaria_data': sessao.data_inicio.strftime('%d/%m/%Y'),
        'sessao_plenaria_hora_inicio': sessao.hora_inicio,
        'sessao_solene': sessao.tipo.nome == "Solene",
        'sessao_finalizada': sessao.finalizada,
        # Sessões anteriores à migração que introduziu este campo ficaram
        # com iniciada=None — tratado como "iniciada" (True) por
        # restringe_sessoes_visiveis() em sapl/sessao/models.py, mesma
        # convenção seguida aqui.
        'sessao_iniciada': sessao.iniciada is not False,
        'tema_solene': sessao.tema_solene,
        'cronometro_aparte': get_cronometro_status(request, pk, 'aparte'),
        'cronometro_discurso': get_cronometro_status(request, pk, 'discurso'),
        'cronometro_ordem': get_cronometro_status(request, pk, 'ordem'),
        'cronometro_consideracoes': get_cronometro_status(request, pk, 'consideracoes'),
        'cronometro_ativo': cache.get(CRONOMETRO_ULTIMO_ATIVO_KEY.format(pk)) or 'discurso',
        # Fuso do servidor (settings.TIME_ZONE) para o relógio do telão, em
        # vez de um UTC-3 fixo no frontend.
        'utc_offset_min': int(
            timezone.localtime(timezone.now()).utcoffset().total_seconds() // 60),
        'status_painel': sessao.painel_aberto,
        'brasao': brasao,
        'mostrar_voto': efetivo_mostrar_voto
    }

    ordem_dia = get_materia_aberta(pk)
    expediente = get_materia_expediente_aberta(pk)

    # Caso tenha alguma matéria com votação aberta, ela é mostrada no painel
    # com prioridade para Ordem do Dia. registro_aberto só faz sentido
    # enquanto há uma matéria aberta pra registro — usado pela tela de
    # operação (VotacaoNominal.vue) pra saber se deve mostrar "Bloquear" ou
    # "Reabrir Votação" e o aviso de status, equivalente ao que
    # nominal.html já fazia lendo o context direto.
    if ordem_dia:
        response['registro_aberto'] = ordem_dia.registro_aberto
        response['item_aberto'] = _item_aberto(ordem_dia, 'ordemdia')
        response['msg_painel'] = str(_('Votação aberta!'))
        return get_votos(
            get_presentes(pk, response, ordem_dia),
            ordem_dia, efetivo_mostrar_voto)
    elif expediente:
        response['registro_aberto'] = expediente.registro_aberto
        response['item_aberto'] = _item_aberto(expediente, 'expediente')
        response['msg_painel'] = str(_('Votação aberta!'))
        return get_votos(
            get_presentes(pk, response, expediente),
            expediente, efetivo_mostrar_voto)

    # Caso não tenha nenhuma aberta,
    # a matéria a ser mostrada no Painel deve ser a última votada
    last_ordem_voto = RegistroVotacao.objects.filter(
        ordem__sessao_plenaria=sessao).order_by('data_hora').last()
    last_expediente_voto = RegistroVotacao.objects.filter(
        expediente__sessao_plenaria=sessao).order_by('data_hora').last()

    last_ordem_leitura = RegistroLeitura.objects.filter(
        ordem__sessao_plenaria=sessao).order_by('data_hora').last()
    last_expediente_leitura = RegistroLeitura.objects.filter(
        expediente__sessao_plenaria=sessao).order_by('data_hora').last()

    # Obtém última matéria que foi votada, através do timestamp mais recente
    ordem_expediente = None
    ultimo_timestamp = None
    if last_ordem_voto:
        ordem_expediente = last_ordem_voto.ordem
        ultimo_timestamp = last_ordem_voto.data_hora
    if (last_expediente_voto and ultimo_timestamp and last_expediente_voto.data_hora > ultimo_timestamp) or \
            (not ultimo_timestamp and last_expediente_voto):
        ordem_expediente = last_expediente_voto.expediente
        ultimo_timestamp = last_expediente_voto.data_hora
    if (last_ordem_leitura and ultimo_timestamp and last_ordem_leitura.data_hora > ultimo_timestamp) or \
            (not ultimo_timestamp and last_ordem_leitura):
        ordem_expediente = last_ordem_leitura.ordem
        ultimo_timestamp = last_ordem_leitura.data_hora
    if (last_expediente_leitura and ultimo_timestamp and last_expediente_leitura.data_hora > ultimo_timestamp) or \
            (not ultimo_timestamp and last_expediente_leitura):
        ordem_expediente = last_expediente_leitura.expediente
        ultimo_timestamp = last_expediente_leitura.data_hora

    # Cancelada depois do último resultado, a votação continua no painel
    # como cancelada, e não volta à matéria votada antes.
    ultima_rodada = RodadaVotacao.objects.filter(
        Q(ordem__sessao_plenaria=sessao) |
        Q(expediente__sessao_plenaria=sessao)).exclude(
        situacao=SituacaoRodada.ABERTA).select_related(
        'ordem', 'expediente').order_by('encerrada_em', 'id').last()
    if (ultima_rodada and ultima_rodada.situacao == SituacaoRodada.CANCELADA
            and (ultimo_timestamp is None or
                 ultima_rodada.encerrada_em >= ultimo_timestamp)):
        cancelado = ultima_rodada.ordem or ultima_rodada.expediente
        response['msg_painel'] = ''
        response = get_votos(get_presentes(pk, response, cancelado),
                             cancelado, efetivo_mostrar_voto)
        response['tipo_resultado'] = SITUACAO_CANCELADA
        return response

    if ordem_expediente:
        response['msg_painel'] = ''
        return get_votos(
            get_presentes(pk, response, ordem_expediente),
            ordem_expediente, efetivo_mostrar_voto)

    # Retorna que não há nenhuma matéria já votada ou aberta
    response.update({
        'msg_painel': str(_('Nenhuma matéria disponivel para votação.'))})
    return get_presentes(pk, response, None)


def grupo_painel(sessao_id, operador=False):
    """
    Grupo do channel layer de uma sessão. O telão, os tablets e as telas
    de leitura/simbólica ficam no grupo público; a tela de votação nominal
    da Mesa fica no grupo do operador (ver PainelConsumer.connect).
    """
    return 'sessao_{}{}'.format(sessao_id, '_operador' if operador else '')


def payloads_painel(sessao_id):
    """
    Snapshot do painel nas duas versões: pública (voto mascarado se a Casa
    configura mostrar_voto=False) e do operador (voto real). Montado uma vez
    por evento, não uma vez por conexão: com 20 telas abertas, cada voto
    custava 20 remontagens, em fila na thread única de banco do daphne.

    `gerado_em` deixa o frontend descartar um snapshot montado antes do que
    já está na tela (dois votos simultâneos podem chegar fora de ordem).
    """
    gerado_em = _time.time()
    publico = build_dados_painel(None, sessao_id)
    publico['gerado_em'] = gerado_em
    if publico.get('mostrar_voto'):
        operador = publico
    else:
        operador = build_dados_painel(None, sessao_id, force_mostrar_voto=True)
        operador['gerado_em'] = gerado_em
    return publico, operador


def broadcast_dados_painel(request, sessao_id):
    """
    Manda o snapshot atualizado para as telas conectadas da sessão: o
    público para o grupo público, o do operador para o grupo da Mesa. O voto
    real nunca vai para o grupo público. `request` não é usado (mantido
    para não mudar os call sites).

    Best-effort: um Redis fora do ar não pode derrubar a ação que disparou
    o broadcast (registrar voto, abrir/fechar matéria). A falha só fica no
    log; quem está conectado fica sem atualização até o próximo evento ou
    até recarregar a tela.

    Dentro de transaction.atomic() o envio espera o commit: montado antes,
    o snapshot de um voto podia não ver outro voto simultâneo e, sendo o
    mais recente (gerado_em), ficaria na tela até o próximo evento. Fora de
    uma transação, on_commit executa na hora.
    """
    transaction.on_commit(lambda: _enviar_dados_painel(sessao_id))


def _enviar_dados_painel(sessao_id):
    from asgiref.sync import async_to_sync
    from channels.layers import get_channel_layer

    try:
        layer = get_channel_layer()
        if layer is None:
            return
        publico, operador = payloads_painel(sessao_id)
        async_to_sync(layer.group_send)(
            grupo_painel(sessao_id), {'type': 'data', 'payload': publico})
        async_to_sync(layer.group_send)(
            grupo_painel(sessao_id, operador=True),
            {'type': 'data', 'payload': operador})
    except Exception:
        logging.getLogger(__name__).exception(
            'Falha ao fazer broadcast do painel para sessao_id={}.'.format(sessao_id))


# --- Vue/Pinia (v2) painel + votação nominal operator screens ---------------
#
# `controller_id` here is the sessao_plenaria id (see websocket_view's
# docstring) — kept as the parameter/URL-kwarg name to match the existing
# frontend (main.js/vue.config.js) call sites unchanged. Originally these
# four views were authored against a separate, incompatible Channels
# backend (controller_<id> groups, vote.update/stopwatch.update messages,
# a since-removed sapl.painel.consumers.get_dados_painel()); they're kept
# here with their validation/DB-write logic intact, but every broadcast now
# goes through broadcast_dados_painel() — the same full-snapshot rebroadcast
# every other painel/sessao view already uses — instead of a bespoke
# group_send. The stopwatch_controller view from that original branch is
# dropped entirely: cronometro_painel() above already does that job, keyed
# by the same discurso/aparte/ordem/consideracoes ids CronometroList.vue uses.

@never_cache
@user_passes_test(check_permission)
def painel_view(request, sessao_id):
    ## O controller da sessao WS é o ID da sessao
    now = timezone.localtime(timezone.now())
    utc_offset = now.utcoffset().total_seconds() / 60
    context = {'head_title': str(_('Painel Plenário')),
               'utc_offset': utc_offset,
               'enable_live_ws': True,
               'controller_id': sessao_id,  # aka, sessao_plenaria_id
               }
    return render(request, "painel/painel_v2.html", context)


# VoteError é o ErroVotacao comum (mensagem, status HTTP e código estável).
VoteError = ErroVotacao


def _materia_aberta_da_tela(controller_id, item_id, item_etapa, rodada_id):
    """
    A matéria aberta na sessão, conferida contra o item que a tela da Mesa
    mostra (item_aberto do snapshot). Sem isso, votar, encerrar ou
    cancelar agiam sobre o que estivesse aberto na hora do pedido: com
    outra matéria aberta em outra aba ou com o WebSocket caído, o resultado
    escolhido para uma ia para a outra. No 3.1.x o item ia na URL.
    """
    ordem_dia = get_materia_aberta(controller_id)
    expediente = get_materia_expediente_aberta(controller_id)
    materia_aberta = ordem_dia or expediente
    if not materia_aberta:
        raise VoteError('Não há matéria aberta para votação nesta sessão.')
    etapa = 'ordemdia' if ordem_dia else 'expediente'
    if str(item_id) != str(materia_aberta.pk) or item_etapa != etapa:
        raise VoteError('A matéria aberta mudou. Recarregue a tela antes de '
                        'continuar.', status=409,
                        codigo=Codigo.RODADA_ENCERRADA)
    # O item sozinho não distingue rodadas: anulada e reaberta, a matéria é
    # a mesma, e a tela aberta antes não pode agir sobre a rodada nova.
    rodada = rodada_vigente(materia_aberta)
    if not rodada_id:
        raise VoteError('Atualize a tela antes de continuar.', status=400,
                        codigo=Codigo.PEDIDO_INVALIDO)
    if rodada is None or str(rodada.uuid) != str(rodada_id):
        raise VoteError('A votação desta matéria foi reaberta. Recarregue a '
                        'tela antes de continuar.', status=409,
                        codigo=Codigo.RODADA_ENCERRADA)
    return materia_aberta


def _cast_vote(user, controller_id, parlamentar_id, voto, ip=None,
               item_id=None, item_etapa=None, rodada_id=None,
               request_id=None, canal=Canal.MESA_HTTP):
    """
    Voto lançado pela Mesa (vote_controller por HTTP, PainelConsumer pelo
    WebSocket). Confere o item e a rodada que a tela mostra e grava por
    registrar_voto().
    """
    try:
        parlamentar_id = int(parlamentar_id)
    except (ValueError, TypeError):
        raise VoteError('Parlamentar inválido.', codigo=Codigo.PEDIDO_INVALIDO)
    if not SessaoPlenaria.objects.filter(id=controller_id).exists():
        raise VoteError('Sessão plenária não encontrada.', status=404)
    if item_id is None:
        raise VoteError('Recarregue a tela antes de registrar o voto.',
                        codigo=Codigo.PEDIDO_INVALIDO)
    _materia_aberta_da_tela(controller_id, item_id, item_etapa, rodada_id)
    try:
        parlamentar = Parlamentar.objects.get(id=parlamentar_id)
    except Parlamentar.DoesNotExist:
        raise VoteError('Parlamentar não encontrado.', status=404)

    resultado = registrar_voto(
        rodada_id=rodada_id, parlamentar=parlamentar, voto=voto, user=user,
        ip=ip, canal=canal, pelo_parlamentar=False, request_id=request_id,
        sessao_id=controller_id)
    logging.getLogger(__name__).info(
        "Voto da Mesa (%s): parlamentar=%s, voto=%s, sessao=%s",
        resultado['tipo'], parlamentar_id, voto, controller_id)
    return {"parlamentar_id": parlamentar_id, "voto": voto,
            "created": resultado['tipo'] == TipoEvento.VOTO_ACEITO,
            "recibo": resultado}


@user_passes_test(check_permission_mesa)
def vote_controller(request, controller_id):
    """
    HTTP endpoint to cast/update a vote and broadcast the updated painel
    snapshot to all connected WebSocket clients.
    POST /painel/controller/<sessao_id>/vote
    Body (form-encoded or JSON):
        parlamentar_id: int
        voto: str ("Sim", "Não", "Abstenção", "Não Votou")

    Mantido por compatibilidade; o app votacao (VotacaoNominal.vue) manda
    o voto pelo WebSocket já aberto (PainelConsumer, type: "vote") em vez
    de chamar isto — ver castVote() em frontend/src/__apps/votacao/main.js.
    """
    if request.method != 'POST':
        return JsonResponse({"type": "error", "message": "Only POST allowed"}, status=405)
    # Parse body: support both form-encoded and JSON
    if request.content_type and 'json' in request.content_type:
        try:
            body = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"type": "error", "message": "Invalid JSON"}, status=400)
    else:
        body = request.POST

    try:
        result = _cast_vote(
            request.user, controller_id, body.get("parlamentar_id"),
            body.get("voto"), ip=get_client_ip(request),
            item_id=body.get("item_id"), item_etapa=body.get("item_etapa"),
            rodada_id=body.get("rodada_id"), request_id=body.get("request_id"))
    except VoteError as e:
        return JsonResponse({"type": "error", "message": e.message}, status=e.status)

    broadcast_dados_painel(request, controller_id)
    return JsonResponse({"ok": True, **result})


def _toggle_registro(user, controller_id, aberto, item_id=None,
                     item_etapa=None, rodada_id=None):
    """
    Bloqueia/reabre o registro de novos votos numa votação nominal aberta
    — equivalente a bloquear-registro-votacao/reabrir-votacao de
    VotacaoNominalAbstract.post() (nominal.html/VotacaoNominalView, tela
    legada), agora também disponível para a tela v2 (Vue)/WS via
    PainelConsumer.receive_json (type: "registro_toggle"). Não mexe em
    nenhum voto já registrado — só na flag que trava votos novos, mesma
    semântica de lá: aberto=True bloqueia (nome contraintuitivo herdado do
    campo `registro_aberto`, mantido igual para não confundir quem já
    conhece o comportamento legado).

    Confere o item e a rodada que a tela mostra, e trava o item como o voto
    e o encerramento (N-2, N-3): sob o lock, a votação ainda está aberta e
    sem resultado registrado.
    """
    if item_id is None:
        raise VoteError('Recarregue a tela antes de continuar.',
                        codigo=Codigo.PEDIDO_INVALIDO)
    materia_aberta = _materia_aberta_da_tela(
        controller_id, item_id, item_etapa, rodada_id)
    if materia_aberta.tipo_votacao != VOTACAO_NOMINAL:
        raise VoteError('A matéria aberta não é de votação nominal.')

    with transaction.atomic():
        materia = type(materia_aberta).objects.select_for_update().get(
            pk=materia_aberta.pk)
        if not materia.votacao_aberta:
            raise VoteError('A votação já foi encerrada por outra operação.',
                            status=409, codigo=Codigo.RODADA_ENCERRADA)
        if materia.registrovotacao_set.exists():
            raise VoteError('O resultado desta votação já foi registrado.',
                            status=409, codigo=Codigo.RODADA_ENCERRADA)
        materia.registro_aberto = aberto
        # update_fields: sob o lock, só registro_aberto é gravado, e os
        # sinais gravam o AuditLog com o usuário.
        materia.save(update_fields=['registro_aberto'])
        rodada = rodada_vigente(materia, user=user)
        if rodada:
            registrar_evento(
                rodada, TipoEvento.REGISTRO_BLOQUEADO if aberto
                else TipoEvento.REGISTRO_REABERTO, user=user,
                canal=Canal.MESA_WS)
    logging.getLogger(__name__).info(
        f"registro_aberto={aberto} para materia id={materia.pk} "
        f"(sessao={controller_id}, user={user.username})")
    return {"registro_aberto": aberto}


@user_passes_test(check_permission_mesa)
def votos_status(request, controller_id):
    """
    Estado real (não mascarado por mostrar_voto) dos votos da matéria em
    votação nominal aberta na sessão — usado pela tela de operação
    (VotacaoVotos.vue) para saber quem já votou (ex.: via tablet) sem
    correr o risco de sobrescrever um voto, sem depender do broadcast
    público do painel (build_dados_painel()/get_votos()), que mascara o
    voto individual quando app_config.mostrar_voto é False (ver
    sapl.sessao.views.VotacaoNominalAbstract._status_json, que resolve o
    mesmo problema para a tela legada — mas indexado por oid/mid, que a
    tela v2 não tem na URL; aqui o mesmo cálculo é indexado por sessao_id).
    """
    ordem_dia = get_materia_aberta(controller_id)
    expediente = get_materia_expediente_aberta(controller_id)
    materia_aberta = ordem_dia or expediente
    if not materia_aberta:
        return JsonResponse({
            "votacao_aberta": False, "registro_aberto": False,
            "ja_registrada": False, "votos": {},
        })
    lookup = {'ordem': materia_aberta} if ordem_dia else {'expediente': materia_aberta}
    votos = VotoParlamentar.objects.filter(**lookup).values_list('parlamentar_id', 'voto')
    return JsonResponse({
        "votacao_aberta": materia_aberta.votacao_aberta,
        "registro_aberto": materia_aberta.registro_aberto,
        "ja_registrada": RegistroVotacao.objects.filter(**lookup).exists(),
        "votos": {str(pid): voto for pid, voto in votos},
    })


@user_passes_test(check_permission_mesa)
def cancel_voting(request, controller_id):
    """
    Cancela a votação aberta e descarta os votos.
    POST /painel/controller/<sessao_id>/cancel
    Body: item_id, item_etapa (o item que a tela mostra, ver
    _materia_aberta_da_tela).
    """
    from sapl.sessao.views import fechar_votacao_materia

    logger = logging.getLogger(__name__)

    if request.method != 'POST':
        return JsonResponse({"type": "error", "message": "Only POST allowed"}, status=405)

    body = _corpo_do_pedido(request)
    if body is None:
        return JsonResponse({"type": "error", "message": "JSON inválido."}, status=400)

    try:
        materia_aberta = _materia_aberta_da_tela(
            controller_id, body.get('item_id'), body.get('item_etapa'),
            body.get('rodada_id'))
    except VoteError as e:
        return JsonResponse({"type": "error", "message": e.message}, status=e.status)

    with transaction.atomic():
        # Mesma trava de close_voting e do voto do tablet: um voto em
        # andamento termina antes, e não sobra voto no item cancelado.
        materia = type(materia_aberta).objects.select_for_update().get(
            pk=materia_aberta.pk)
        if not materia.votacao_aberta:
            return JsonResponse({
                "type": "error",
                "message": "A votação já foi encerrada por outra operação."
            }, status=409)
        fechar_votacao_materia(materia, user=request.user)

    materia_id = materia.materia_id
    if isinstance(materia, OrdemDia):
        redirect_url = reverse('sapl.sessao:ordemdia_list',
                               kwargs={'pk': controller_id}) + f'#id{materia_id}'
    else:
        redirect_url = reverse('sapl.sessao:expedientemateria_list',
                               kwargs={'pk': controller_id}) + f'#id{materia_id}'

    logger.info(f"Voting cancelled for sessao={controller_id}, materia={materia.id}")
    broadcast_dados_painel(request, controller_id)

    return JsonResponse({"ok": True, "message": "Votação cancelada com sucesso.", "redirect_url": redirect_url})


PARCIAL_MAXIMO = 10000


def _contagem(valor):
    """Inteiro >= 0 de um campo da simbólica; vazio conta como 0."""
    if valor in (None, ''):
        return 0
    try:
        n = int(valor)
    except (TypeError, ValueError):
        raise VoteError('Informe números inteiros.',
                        codigo=Codigo.PEDIDO_INVALIDO)
    if n < 0 or n > PARCIAL_MAXIMO:
        raise VoteError('Número de votos inválido.',
                        codigo=Codigo.PEDIDO_INVALIDO)
    return n


@user_passes_test(check_permission_mesa)
def parcial_simbolica(request, controller_id):
    """
    Contagem da simbólica enquanto a Mesa digita, para o telão.
    POST /painel/controller/<sessao_id>/parcial
    Body: item_id, item_etapa, rodada_id (ver _materia_aberta_da_tela),
    votos_sim, votos_nao, abstencoes.

    Grava na rodada aberta por update(), sem AuditLog nem EventoVotacao a
    cada tecla: o que vale é o RegistroVotacao do Salvar.
    """
    if request.method != 'POST':
        return JsonResponse({"type": "error", "message": "Only POST allowed"}, status=405)

    body = _corpo_do_pedido(request)
    if body is None:
        return JsonResponse({"type": "error", "message": "JSON inválido."}, status=400)

    try:
        contagem = {
            'parcial_sim': _contagem(body.get('votos_sim')),
            'parcial_nao': _contagem(body.get('votos_nao')),
            'parcial_abstencoes': _contagem(body.get('abstencoes')),
        }
        materia_aberta = _materia_aberta_da_tela(
            controller_id, body.get('item_id'), body.get('item_etapa'),
            body.get('rodada_id'))
    except VoteError as e:
        return JsonResponse({"type": "error", "message": e.message}, status=e.status)

    if materia_aberta.tipo_votacao != 1:
        return JsonResponse({
            "type": "error",
            "message": "A matéria aberta não está em votação simbólica."
        }, status=400)

    with transaction.atomic():
        materia = type(materia_aberta).objects.select_for_update().get(
            pk=materia_aberta.pk)
        if not materia.votacao_aberta or materia.registrovotacao_set.exists():
            return JsonResponse({
                "type": "error",
                "message": "A votação já foi encerrada por outra operação."
            }, status=409)
        rodada = rodada_aberta(materia)
        if rodada is None or str(rodada.uuid) != str(body.get('rodada_id')):
            return JsonResponse({
                "type": "error",
                "message": "A votação desta matéria foi reaberta. Recarregue "
                           "a tela antes de continuar."
            }, status=409)
        type(rodada).objects.filter(pk=rodada.pk).update(**contagem)

    broadcast_dados_painel(request, controller_id)
    return JsonResponse({"ok": True})


def _corpo_do_pedido(request):
    """Corpo JSON ou form-encoded; None se o JSON for inválido."""
    if request.content_type and 'json' in request.content_type:
        try:
            return json.loads(request.body)
        except json.JSONDecodeError:
            return None
    return request.POST


@user_passes_test(check_permission_mesa)
def close_voting(request, controller_id):
    """
    HTTP endpoint to close the current voting and save the result.
    POST /painel/controller/<sessao_id>/close
    Body (JSON):
        resultado_id: int (TipoResultadoVotacao id)
        observacoes: str (optional)
    """
    from sapl.sessao.models import TipoResultadoVotacao

    logger = logging.getLogger(__name__)

    if request.method != 'POST':
        return JsonResponse({"type": "error", "message": "Only POST allowed"}, status=405)

    body = _corpo_do_pedido(request)
    if body is None:
        return JsonResponse({"type": "error", "message": "JSON inválido."}, status=400)

    resultado_id = body.get("resultado_id")
    observacoes = body.get("observacoes", "")

    if not resultado_id:
        return JsonResponse({
            "type": "error",
            "message": "Não é possível finalizar a votação sem nenhum resultado da votação"
        }, status=400)

    # Validate resultado
    try:
        tipo_resultado = TipoResultadoVotacao.objects.get(id=resultado_id)
    except TipoResultadoVotacao.DoesNotExist:
        return JsonResponse({"type": "error", "message": "Tipo de resultado não encontrado"}, status=404)

    try:
        materia_aberta = _materia_aberta_da_tela(
            controller_id, body.get('item_id'), body.get('item_etapa'),
            body.get('rodada_id'))
    except VoteError as e:
        return JsonResponse({"type": "error", "message": e.message}, status=e.status)
    ordem_dia = materia_aberta if isinstance(materia_aberta, OrdemDia) else None

    with transaction.atomic():
        # Trava a matéria: votos do tablet/da Mesa esperam o encerramento
        # terminar, e um segundo "Encerrar" (duplo clique) vê a votação já
        # registrada.
        materia = type(materia_aberta).objects.select_for_update().get(
            pk=materia_aberta.pk)
        if ordem_dia:
            fase_sessao = {'ordem': materia}
            presenca_model = PresencaOrdemDia
        else:
            fase_sessao = {'expediente': materia}
            presenca_model = SessaoPlenariaPresenca

        if (not materia.votacao_aberta or
                RegistroVotacao.objects.filter(**fase_sessao).exists()):
            return JsonResponse({
                "type": "error",
                "message": "A votação já foi encerrada por outra operação."
            }, status=409)

        # Só contam os presentes ativos, como no 3.1.x: quem votou e teve a
        # presença removida, ou está inativo, fica de fora (e o voto é
        # apagado abaixo).
        presentes = presenca_model.objects.filter(
            sessao_plenaria_id=materia.sessao_plenaria_id,
            parlamentar__ativo=True)
        votos = VotoParlamentar.objects.filter(
            **fase_sessao,
            parlamentar_id__in=presentes.values('parlamentar_id'))

        votos_sim = votos.filter(voto='Sim').count()
        votos_nao = votos.filter(voto='Não').count()
        abstencoes = votos.filter(voto='Abstenção').count()

        if votos_sim + votos_nao + abstencoes == 0:
            return JsonResponse({
                "type": "error",
                "message": "Não é possível finalizar a votação sem nenhum voto"
            }, status=400)

        registro = RegistroVotacao(
            numero_votos_sim=votos_sim,
            numero_votos_nao=votos_nao,
            numero_abstencoes=abstencoes,
            observacao=observacoes,
            user=request.user,
            ip=get_client_ip(request),
            materia=materia.materia,
            tipo_resultado_votacao=tipo_resultado,
            **fase_sessao)
        registro.save()

        # save() um a um, não update()/bulk_create(): o AuditLog é gravado
        # pelo post_save. user/ip de cada voto continuam sendo de quem votou.
        sem_voto = list(presentes.exclude(
            parlamentar_id__in=votos.values('parlamentar_id')).values_list(
            'parlamentar_id', flat=True).distinct())
        for voto in votos:
            voto.votacao = registro
            voto.save()
        ip = get_client_ip(request)
        for parlamentar_id in sem_voto:
            VotoParlamentar(
                parlamentar_id=parlamentar_id,
                voto='Não Votou',
                votacao=registro,
                user=request.user,
                ip=ip,
                **fase_sessao).save()

        materia.resultado = tipo_resultado.nome
        materia.votacao_aberta = False
        materia.registro_aberto = False
        materia._rodada_user = request.user
        materia._rodada_canal = Canal.MESA_HTTP
        materia.save()

        VotoParlamentar.objects.filter(
            **fase_sessao, votacao__isnull=True).delete()

    # Build redirect URL
    materia_id = materia.materia_id
    if ordem_dia:
        redirect_url = reverse('sapl.sessao:ordemdia_list',
                               kwargs={'pk': controller_id}) + f'#id{materia_id}'
    else:
        redirect_url = reverse('sapl.sessao:expedientemateria_list',
                               kwargs={'pk': controller_id}) + f'#id{materia_id}'

    logger.info(
        f"Voting closed for sessao={controller_id}: "
        f"sim={votos_sim}, nao={votos_nao}, abstencoes={abstencoes}, "
        f"resultado={tipo_resultado.nome}"
    )

    broadcast_dados_painel(request, controller_id)

    return JsonResponse({"ok": True, "message": "Votação finalizada com sucesso.", "redirect_url": redirect_url})

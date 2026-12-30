from collections import OrderedDict, defaultdict
import json
import logging
from datetime import datetime
from enum import IntEnum
from re import sub

import pytz
from django.contrib import messages
from django.contrib.auth.decorators import permission_required, user_passes_test
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.db.models import Max, Prefetch, Q
from django.http import JsonResponse, QueryDict
from django.http.response import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.datastructures import MultiValueDictKeyError
from django.utils.decorators import method_decorator
from django.utils.encoding import force_text
from django.utils.html import format_html, strip_tags
from django.utils.translation import ugettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import (FormView, ListView, TemplateView)
from django.views.generic.base import RedirectView
from django.views.generic.detail import DetailView
from django.views.generic.edit import FormMixin
from django_filters.views import FilterView
from ratelimit.decorators import ratelimit

from sapl.base.models import AppConfig as AppsAppConfig
from sapl.crud.base import (RP_DETAIL, RP_LIST, Crud, CrudAux,
                            MasterDetailCrud,
                            PermissionRequiredForAppCrudMixin, make_pagination)
from sapl.materia.forms import filtra_tramitacao_status
from sapl.materia.models import (Autoria, TipoMateriaLegislativa,
                                 Tramitacao, MateriaEmTramitacao)
from sapl.materia.views import MateriaLegislativaPesquisaView
from sapl.painel.views import broadcast_dados_painel
from sapl.sessao.rodada import anular_ou_cancelar, rodada_aberta
from sapl.votacao.models import Canal
from sapl.parlamentares.models import (Filiacao, Legislatura, Mandato,
                                       Parlamentar, SessaoLegislativa)
from sapl.protocoloadm.models import DocumentoAdministrativo, \
    pode_ver_documento_adm
from sapl.sessao.apps import AppConfig
from sapl.sessao.forms import ExpedienteMateriaForm, OrdemDiaForm, OrdemExpedienteLeituraForm, \
    CorrespondenciaForm, CorrespondenciaEmLoteFilterSet
from sapl.sessao.models import Correspondencia
from sapl.settings import TIME_ZONE, RATE_LIMITER_RATE
from sapl.utils import show_results_filter_set, remover_acentos, get_client_ip, \
    filter_url_sem_pagina, \
    MultiFormatOutputMixin, PautaMultiFormatOutputMixin, ratelimit_ip, \
    filiacao_data

from .forms import (AdicionarVariasMateriasFilterSet, AdicionarVariasMateriasForm, BancadaForm,
                    ExpedienteForm, JustificativaAusenciaForm, OcorrenciaSessaoForm,
                    MesaForm, OradorExpedienteForm, OradorForm, PautaSessaoFilterSet,
                    PresencaForm, ResumoOrdenacaoForm, SessaoPlenariaFilterSet,
                    SessaoPlenariaForm, VotacaoEditForm, VotacaoForm,
                    VotacaoNominalForm, RetiradaPautaForm, OradorOrdemDiaForm)
from .models import (Bancada, CargoBancada, CargoMesa,
                     ExpedienteMateria, ExpedienteSessao, OcorrenciaSessao, ConsideracoesFinais, IntegranteMesa,
                     MateriaLegislativa, Orador, OradorExpediente, OrdemDia,
                     PresencaOrdemDia, RegistroVotacao, ResumoOrdenacao,
                     SessaoPlenaria, SessaoPlenariaPresenca, TipoExpediente,
                     TipoResultadoVotacao, TipoSessaoPlenaria, VotoParlamentar, TipoRetiradaPauta,
                     RetiradaPauta, TipoJustificativa, JustificativaAusencia, OradorOrdemDia,
                     ORDENACAO_RESUMO, RegistroLeitura, restringe_sessoes_visiveis,
                     restringe_registros_de_sessoes_visiveis)

TipoSessaoCrud = CrudAux.build(TipoSessaoPlenaria, 'tipo_sessao_plenaria')
TipoJustificativaCrud = CrudAux.build(TipoJustificativa, 'tipo_justificativa')
CargoBancadaCrud = CrudAux.build(CargoBancada, '')
TipoResultadoVotacaoCrud = CrudAux.build(
    TipoResultadoVotacao, 'tipo_resultado_votacao')
TipoRetiradaPautaCrud = CrudAux.build(TipoRetiradaPauta, 'tipo_retirada_pauta')


class TipoVotacao(IntEnum):
    # IntEnum, não Enum puro: obj.tipo_votacao vem do banco como int (o
    # campo é IntegerField) — um Enum comum nunca é igual a nem convertível
    # para o int equivalente (TipoVotacao.NOMINAL == 2 é False), o que
    # quebra toda comparação abaixo e todo filtro do ORM
    # (tipo_votacao=TipoVotacao.LEITURA). IntEnum resolve os dois.
    SIMBOLICA = 1
    NOMINAL = 2
    SECRETA = 3  # not supported, by design
    LEITURA = 4


def reordena_materias(request, pk, tipo, ordenacao):
    TIPOS_MATERIAS = {
        "expediente": ExpedienteMateria,
        "ordemdia": OrdemDia
    }

    TIPOS_ORDENACAO = {
        "1": ("materia__tipo__sequencia_regimental", "materia__ano", "materia__numero"),
        "2": ("materia__ano", "materia__numero"),
        "3": ("-materia__ano", "materia__numero"),
        "4": ("materia__autores", "materia__ano", "materia__numero"),
        "5": ("numero_ordem",)
    }

    TIPOS_URLS_SUCESSO = {
        "expediente": "sapl.sessao:expedientemateria_list",
        "ordemdia": "sapl.sessao:ordemdia_list"
    }

    materias = TIPOS_MATERIAS[tipo].objects.filter(
        sessao_plenaria_id=pk).order_by(*TIPOS_ORDENACAO[ordenacao])

    update_list = []
    for numero, materia in enumerate(materias, 1):
        materia.numero_ordem = numero
        update_list.append(materia)
    TIPOS_MATERIAS[tipo].objects.bulk_update(update_list, ['numero_ordem'])

    return HttpResponseRedirect(reverse(TIPOS_URLS_SUCESSO[tipo], kwargs={'pk': pk}))


def verifica_presenca(request, model, spk, is_leitura=False):
    logger = logging.getLogger(__name__)
    if not model.objects.filter(sessao_plenaria_id=spk).exists():
        username = request.user.username
        if is_leitura:
            text = 'Leitura não pode ser feita sem presenças'
        else:
            text = 'Votação não pode ser aberta sem presenças'

        logger.error("user={}. {} (sessao_plenaria_id={}).".format(
            username, text, spk))
        msg = _(text)
        messages.add_message(request, messages.ERROR, msg)
        return False
    return True


def verifica_votacoes_abertas(request, mensagens):
    """
    Fecha as votações abertas. A mensagem para o usuário vai para
    `mensagens`, e o chamador só a registra depois do commit: se a transação
    for desfeita, as votações não foram fechadas.
    """
    votacoes_abertas = SessaoPlenaria.objects.filter(
        Q(ordemdia__votacao_aberta=True) |
        Q(expedientemateria__votacao_aberta=True)).distinct()

    logger = logging.getLogger(__name__)

    if votacoes_abertas:
        msg_abertas = []
        for v in votacoes_abertas:
            msg_abertas.append('''<li><a href="%s">%s</a></li>''' % (
                reverse('sapl.sessao:sessaoplenaria_detail',
                        kwargs={'pk': v.id}),
                v.__str__()))
        username = request.user.username
        logger.info('user=' + username + '. Já existem votações ou leituras abertas nas seguintes Sessões: ' +
                    ', '.join(msg_abertas) + '. Estas votações ou leituras foram fechadas.')
        msg = _('Já existem votações ou leituras abertas nas seguintes Sessões: ' +
                ', '.join(msg_abertas) + '. Estas votações ou leituras foram fechadas.')
        mensagens.append(msg)

        # save(update_fields=...) só grava estes dois campos, sem regravar
        # um resultado que um "Encerrar Votação" concorrente tenha acabado
        # de salvar, e ainda dispara os sinais que gravam o AuditLog.
        sessoes = set()
        for model in (OrdemDia, ExpedienteMateria):
            for materia in model.objects.filter(votacao_aberta=True):
                materia.votacao_aberta = False
                materia.registro_aberto = False
                materia._rodada_user = request.user
                materia._rodada_canal = Canal.MESA_HTTP
                materia.save(update_fields=['votacao_aberta', 'registro_aberto'])
                sessoes.add(materia.sessao_plenaria_id)
        # Os telões das outras sessões também mostravam a matéria fechada
        # aqui como aberta até o próximo evento delas.
        for sessao_id in sessoes:
            broadcast_dados_painel(request, sessao_id)

    return True


def verifica_sessao_iniciada(request, spk, is_leitura=False):
    logger = logging.getLogger(__name__)
    sessao = SessaoPlenaria.objects.get(id=spk)

    if not sessao.iniciada or sessao.finalizada:
        username = request.user.username
        aux_text = 'leitura' if is_leitura else 'votação'
        logger.info('user=' + username + '. Não é possível abrir matérias para {}. '
                                         'Esta SessaoPlenaria (id={}) não foi iniciada ou está finalizada.'.format(
            aux_text, spk))
        msg = _('Não é possível abrir matérias para {}. '
                'Esta Sessão Plenária não foi iniciada ou está finalizada.'
                ' Vá em "Abertura"->"Dados Básicos" e altere os valores dos campos necessários.'.format(aux_text))
        messages.add_message(request, messages.INFO, msg)
        return False

    return True


@permission_required('sessao.change_expedientemateria',
                     'sessao.change_ordemdia')
def abrir_votacao(request, pk, spk):
    model = None

    if 'tipo_materia' in request.GET:
        if request.GET['tipo_materia'] == 'ordem':
            model = OrdemDia
            presenca_model = PresencaOrdemDia
            redirect_url = 'ordemdia_list'
        elif request.GET['tipo_materia'] == 'expediente':
            model = ExpedienteMateria
            presenca_model = SessaoPlenariaPresenca
            redirect_url = 'expedientemateria_list'
    if not model:
        raise Http404()

    materia_votacao = model.objects.get(id=pk)
    is_leitura = materia_votacao.tipo_votacao == 4
    is_expediente = model is ExpedienteMateria
    opened = False
    mensagens = []

    try:
        with transaction.atomic():
            # select_for_update trava a linha da SessaoPlenaria durante toda a
            # checagem+fechamento+abertura, para que dois "abrir votação"
            # concorrentes (duplo clique, ou uma requisição lenta seguida de
            # nova tentativa) não deixem duas matérias com votacao_aberta=True
            # ao mesmo tempo — sapl/painel/views.py::votacao_aberta() trata
            # esse caso redirecionando todos os tablets sem nenhuma mensagem
            # clara de erro.
            SessaoPlenaria.objects.select_for_update().get(id=spk)
            # Reflete o estado mais atual sob o lock: outra requisição
            # concorrente pode ter mudado votacao_aberta entre o SELECT inicial
            # (antes do lock) e aqui.
            materia_votacao.refresh_from_db()
            ja_aberta = materia_votacao.votacao_aberta

            # Reabrir a própria matéria que já está aberta precisa ser
            # idempotente: verifica_votacoes_abertas() existe para fechar
            # OUTRAS matérias concorrentes, e sua mensagem ("já existem
            # votações abertas... foram fechadas") não faz sentido quando a
            # única "conflitante" é ela mesma.
            if (verifica_presenca(request, presenca_model, spk, is_leitura) and
                    (ja_aberta or verifica_votacoes_abertas(request, mensagens)) and
                    verifica_sessao_iniciada(request, spk, is_leitura)):
                materia_votacao.votacao_aberta = True
                if not ja_aberta:
                    materia_votacao.registro_aberto = False
                sessao = SessaoPlenaria.objects.get(id=spk)
                sessao.painel_aberto = True
                sessao.save()
                materia_votacao._rodada_user = request.user
                materia_votacao._rodada_canal = Canal.MESA_HTTP
                materia_votacao.save()
                opened = True
        for msg in mensagens:
            messages.add_message(request, messages.INFO, msg)
    except IntegrityError:
        # O lock acima é por sessão, mas a unicidade de votacao_aberta é
        # global: uma abertura simultânea em outra sessão cai no índice
        # parcial.
        opened = False
        messages.add_message(request, messages.ERROR, _(
            'Outra votação foi aberta simultaneamente. Tente novamente.'))

    if opened:
        broadcast_dados_painel(request, spk)

        # Leva direto para a tela de registro do tipo de votação recém
        # aberta, em vez de voltar para a lista — sem isso, o usuário
        # precisa de um segundo clique em "Registrar Votação"/"Registrar
        # Leitura" (que só aparece depois que a lista recarrega) para
        # chegar aonde queria.
        registro_view_names_ordem = {
            # Simbólica e Leitura (Ordem do Dia) vão para as telas de
            # registro v2 (Vue) — mesmo raciocínio do NOMINAL abaixo.
            # Secreta fica na legada: não tem tela v2, por decisão de
            # design (VotacaoView/votacao.html atende Simbólica e Secreta
            # hoje; só Simbólica ganhou uma tela v2 dedicada, Secreta
            # nunca vai ganhar). NOMINAL aqui não é usado — tratado à
            # parte logo abaixo (única URL v2 sem oid/mid, unificada para
            # Ordem e Expediente).
            TipoVotacao.SIMBOLICA: 'votacaosimbolica_v2', TipoVotacao.NOMINAL: 'votacaonominal',
            TipoVotacao.SECRETA: 'votacaosecreta', TipoVotacao.LEITURA: 'leituraod_v2',
        }
        registro_view_names_expediente = {
            # Simbólica e Leitura de Expediente também vão para telas v2
            # (Vue), mesma unificação do NOMINAL abaixo — só Secreta
            # continua na legada, para os dois lados.
            TipoVotacao.SIMBOLICA: 'votacaosimbolicaexp_v2', TipoVotacao.NOMINAL: 'votacaonominalexp',
            TipoVotacao.SECRETA: 'votacaosecretaexp', TipoVotacao.LEITURA: 'leituraexp_v2',
        }
        registro_view_names = (registro_view_names_expediente if is_expediente
                               else registro_view_names_ordem)

        if materia_votacao.tipo_votacao == TipoVotacao.NOMINAL:
            # Votação Nominal (Ordem do Dia OU Expediente) vai para a tela
            # de registro v2 (Vue) em vez da legada — é a única com
            # submissão por parlamentar (VotacaoVotos.vue -> WS "vote",
            # salva e transmite a cada troca de voto, sem esperar o
            # "Encerrar Votação" em lote). votacaonominal_v2 não tem
            # oid/mid na URL — a matéria aberta é resolvida via o broadcast
            # do WebSocket (get_materia_aberta/get_materia_expediente_aberta,
            # que já checam os dois lados), não por parâmetro de rota — daí
            # a mesma URL servir os dois casos.
            success_url = reverse('sapl.sessao:votacaonominal_v2', kwargs={'pk': spk})
        else:
            registro_view_name = registro_view_names[materia_votacao.tipo_votacao]
            success_url = reverse('sapl.sessao:' + registro_view_name, kwargs={
                'pk': spk, 'oid': materia_votacao.pk,
                'mid': materia_votacao.materia_id})
            if 'page' in request.GET:
                success_url += '?page={}'.format(request.GET['page'])
    else:
        query_params = "?"
        if 'page' in request.GET:
            query_params += 'page={}&'.format(request.GET['page'])
        query_params += "#id{}".format(materia_votacao.materia.id)
        success_url = reverse('sapl.sessao:' + redirect_url,
                              kwargs={'pk': spk}) + query_params

    return HttpResponseRedirect(success_url)


def customize_link_materia(context, pk, has_permission, is_expediente):
    # sessao_plenaria is the same for every row — resolve once
    object_list = context['object_list']
    if object_list:
        sessao_plenaria = object_list[0].sessao_plenaria
    else:
        sessao_plenaria = SessaoPlenaria.objects.get(id=pk)
    data_sessao = sessao_plenaria.data_fim or sessao_plenaria.data_inicio

    for i, row in enumerate(context['rows']):
        obj = object_list[i]
        materia = obj.materia  # already select_related

        url_materia = reverse(
            'sapl.materia:materialegislativa_detail', kwargs={'pk': materia.id})

        numeracao = materia._numeracao_prefetch[0] if materia._numeracao_prefetch else "-"

        todos_autoria = materia._autoria_prefetch
        autoria = [a for a in todos_autoria if a.primeiro_autor]
        autor = ', '.join([str(a.autor) for a in autoria]) if autoria else "-"
        todos_autores = ', '.join([str(a.autor) for a in todos_autoria]) if autoria else "-"

        num_protocolo = materia.numero_protocolo or "-"

        tramitacao = next(
            (t for t in materia._tramitacao_prefetch if t.data_tramitacao <= data_sessao),
            None,
        )
        turno = '-'
        if tramitacao:
            for t in Tramitacao.TURNO_CHOICES:
                if t[0] == tramitacao.turno:
                    turno = t[1]
                    break

        # idUnica para cada materia
        idAutor = "autor" + str(i)
        idAutores = "autores" + str(i)
        link_texto_original = ''
        if materia.texto_original:
            link_texto_original = f"""
            <strong>
                <a href="{materia.texto_original.url}" target="_blank">
                    Texto original
                </a>
            </strong>"""
        title_materia = f"""<div onmouseover = "mostra_autores({idAutor}, {idAutores})" onmouseleave = "autor_unico({idAutor}, {idAutores})">
                                <a id={obj.materia.id} href={url_materia}>{row[1][0]}</a></br>
                                <b>Processo:</b> {numeracao}</br>
                                <span id='{idAutor}'><b>Autor:</b> {autor}</br></span>
                                <span id='{idAutores}' style="display: none"><b>Autor:</b> {todos_autores}</br></span>
                                <b>Protocolo:</b> {num_protocolo}</br>
                                <b>Turno:</b> {turno}</br>
                                {link_texto_original}
                            </div>
                        """
        # Na linha abaixo, o segundo argumento é None para não colocar
        # url em toda a string de title_materia
        context['rows'][i][1] = (title_materia, None)

        # A matéria do item pode ter sido trocada depois de votada: só contam
        # os registros da matéria atual.
        votacoes = [r for r in obj._votacao_prefetch
                    if r.materia_id == obj.materia_id]
        retiradas = [r for r in obj._retirada_prefetch
                     if r.materia_id == obj.materia_id]
        leituras = [r for r in obj._leitura_prefetch
                    if r.materia_id == obj.materia_id]
        exist_resultado = bool(votacoes)
        exist_retirada = bool(retiradas)
        exist_leitura = bool(leituras)

        if (obj.tipo_votacao != TipoVotacao.LEITURA and not exist_resultado and not exist_retirada) or \
                (obj.tipo_votacao == TipoVotacao.LEITURA and not exist_leitura):
            if obj.votacao_aberta:
                url = ''
                if is_expediente:
                    if obj.tipo_votacao == TipoVotacao.SIMBOLICA:
                        url = reverse('sapl.sessao:votacaosimbolicaexp_v2',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})
                    elif obj.tipo_votacao == TipoVotacao.NOMINAL:
                        # Nominal (Ordem do Dia e Expediente) unificado na
                        # mesma tela v2 sem oid/mid — mesmo raciocínio do
                        # branch "else" (Ordem do Dia) logo abaixo.
                        url = reverse('sapl.sessao:votacaonominal_v2',
                                      kwargs={'pk': obj.sessao_plenaria_id})
                    elif obj.tipo_votacao == TipoVotacao.SECRETA:
                        url = reverse('sapl.sessao:votacaosecretaexp',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})
                    elif obj.tipo_votacao == TipoVotacao.LEITURA:
                        url = reverse('sapl.sessao:leituraexp_v2',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})

                else:
                    # Ordem do Dia: Simbólica/Nominal/Leitura têm tela de
                    # registro v2 (Vue) — mesmo link que abrir_votacao()
                    # usa para redirecionar direto após abrir. Secreta
                    # continua na legada (sem tela v2). votacaonominal_v2
                    # não tem oid/mid na URL (matéria resolvida via o
                    # broadcast do WebSocket).
                    if obj.tipo_votacao == TipoVotacao.SIMBOLICA:
                        url = reverse('sapl.sessao:votacaosimbolica_v2',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})
                    elif obj.tipo_votacao == TipoVotacao.NOMINAL:
                        url = reverse('sapl.sessao:votacaonominal_v2',
                                      kwargs={'pk': obj.sessao_plenaria_id})
                    elif obj.tipo_votacao == TipoVotacao.SECRETA:
                        url = reverse('sapl.sessao:votacaosecreta',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})
                    elif obj.tipo_votacao == TipoVotacao.LEITURA:
                        url = reverse('sapl.sessao:leituraod_v2',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})

                page_number = ""
                if 'page' in context:
                    # url += "?page={}".format(context['page'])
                    page_number = "<input type='hidden' name='page' value='%s' />" % context['page']

                if has_permission:
                    if obj.tipo_votacao != TipoVotacao.LEITURA:
                        btn_registrar = '''
                                        <form action="%s">
                                        <input type="submit" class="btn btn-primary"
                                        value="Registrar Votação" />
                                        %s
                                    </form>''' % (
                            url, page_number)
                    else:
                        btn_registrar = '''
                                        <form action="%s">
                                        <input type="submit" class="btn btn-primary"
                                        value="Registrar Leitura" />
                                        %s
                                    </form>''' % (
                            url, page_number)

                    resultado = btn_registrar
                else:
                    resultado = '''Não há resultado'''
            else:
                if is_expediente:
                    url = reverse('sapl.sessao:abrir_votacao', kwargs={
                        'pk': obj.pk,
                        'spk': obj.sessao_plenaria_id,
                    }) + '?tipo_materia=expediente'

                    if 'page' in context:
                        url += '&page=' + context['page']

                else:
                    url = reverse('sapl.sessao:abrir_votacao', kwargs={
                        'pk': obj.pk,
                        'spk': obj.sessao_plenaria_id
                    }) + '?tipo_materia=ordem'

                    if 'page' in context:
                        url += '&page=' + context['page']

                if has_permission:
                    if not obj.tipo_votacao == TipoVotacao.LEITURA:
                        btn_abrir = '''
                                            Matéria não votada<br />
                                            <a href="%s"
                                            class="btn btn-primary"
                                            role="button">Abrir Votação</a>''' % (url)
                        resultado = btn_abrir
                    else:
                        btn_abrir = '''
                                            Matéria não lida<br />
                                            <a href="%s"
                                            class="btn btn-primary"
                                            role="button">Abrir para Leitura</a>''' % (url)
                        resultado = btn_abrir
                else:
                    resultado = '''Não há resultado'''

        elif exist_retirada:
            retirada = retiradas[-1]
            retirada_descricao = retirada.tipo_de_retirada.descricao
            retirada_observacao = retirada.observacao
            url = reverse('sapl.sessao:retiradapauta_detail',
                          kwargs={'pk': retirada.id})
            resultado = ('<a href="%s">%s<br/>%s</a>' %
                         (url,
                          retirada_descricao,
                          retirada_observacao))

        else:
            if obj.tipo_votacao == TipoVotacao.LEITURA:
                resultado = leituras[-1]
                resultado_descricao = "Matéria lida"
                resultado_observacao = resultado.observacao
            else:
                resultado = votacoes[-1]
                resultado_descricao = resultado.tipo_resultado_votacao.nome
                resultado_observacao = resultado.observacao

            if has_permission:
                url = ''
                if is_expediente:
                    if obj.tipo_votacao == TipoVotacao.SIMBOLICA:
                        url = reverse(
                            'sapl.sessao:votacaosimbolicaexpedit',
                            kwargs={
                                'pk': obj.sessao_plenaria_id,
                                'oid': obj.pk,
                                'mid': obj.materia_id})
                    elif obj.tipo_votacao == TipoVotacao.NOMINAL:
                        url = reverse('sapl.sessao:votacaonominalexpedit',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})
                    elif obj.tipo_votacao == TipoVotacao.SECRETA:
                        url = reverse('sapl.sessao:votacaosecretaexpedit',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})
                    elif obj.tipo_votacao == TipoVotacao.LEITURA:
                        url = reverse('sapl.sessao:leituraexp',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})
                else:
                    if obj.tipo_votacao == TipoVotacao.SIMBOLICA:
                        url = reverse('sapl.sessao:votacaosimbolicaedit',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})
                    elif obj.tipo_votacao == TipoVotacao.NOMINAL:
                        url = reverse('sapl.sessao:votacaonominaledit',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})
                    elif obj.tipo_votacao == TipoVotacao.SECRETA:
                        url = reverse('sapl.sessao:votacaosecretaedit',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})
                    elif obj.tipo_votacao == TipoVotacao.LEITURA:
                        url = reverse('sapl.sessao:leituraod',
                                      kwargs={
                                          'pk': obj.sessao_plenaria_id,
                                          'oid': obj.pk,
                                          'mid': obj.materia_id})

                resultado = (
                        '<a href="%s?page=%s">%s<br/><br/>%s</a>' % (
                    url,
                    context.get('page', 1),
                    resultado_descricao,
                    resultado_observacao))
            else:

                if obj.tipo_votacao == TipoVotacao.NOMINAL:
                    if is_expediente:
                        url = reverse(
                            'sapl.sessao:votacao_nominal_transparencia',
                            kwargs={
                                'pk': obj.sessao_plenaria_id,
                                'oid': obj.pk,
                                'mid': obj.materia_id}) + \
                              '?&materia=expediente'
                    else:
                        url = reverse(
                            'sapl.sessao:votacao_nominal_transparencia',
                            kwargs={
                                'pk': obj.sessao_plenaria_id,
                                'oid': obj.pk,
                                'mid': obj.materia_id}) + \
                              '?&materia=ordem'

                    resultado = ('<a href="%s">%s<br/>%s</a>' %
                                 (url,
                                  resultado_descricao,
                                  resultado_observacao))

                elif obj.tipo_votacao == TipoVotacao.SIMBOLICA:
                    if is_expediente:
                        url = reverse(
                            'sapl.sessao:votacao_simbolica_transparencia',
                            kwargs={
                                'pk': obj.sessao_plenaria_id,
                                'oid': obj.pk,
                                'mid': obj.materia_id}) + \
                              '?&materia=expediente'
                    else:
                        url = reverse(
                            'sapl.sessao:votacao_simbolica_transparencia',
                            kwargs={
                                'pk': obj.sessao_plenaria_id,
                                'oid': obj.pk,
                                'mid': obj.materia_id}) + \
                              '?&materia=ordem'

                    resultado = ('<a href="%s">%s<br/>%s</a>' %
                                 (url,
                                  resultado_descricao,
                                  resultado_observacao))
                else:
                    resultado = ('%s<br/>%s' %
                                 (resultado_descricao,
                                  resultado_observacao))
        context['rows'][i][3] = (resultado, None)
    return context


def get_presencas_generic(model, sessao, legislatura):
    presentes = [p.parlamentar for p in model.objects.filter(
        sessao_plenaria=sessao)]

    parlamentares_mandato = Mandato.objects.filter(
        legislatura=legislatura,
        data_inicio_mandato__lte=sessao.data_inicio,
        data_fim_mandato__gte=sessao.data_inicio
    ).distinct().order_by(
        'parlamentar__nome_parlamentar')

    for m in parlamentares_mandato:
        if m.parlamentar in presentes:
            yield (m.parlamentar, True)
        else:
            yield (m.parlamentar, False)


# Constantes de identificação de categoria de Matéria Legislativa
# para Cópia de Matérias entre Sessões
MATERIAS_EXPEDIENTE = 1
MATERIAS_ORDEMDIA = 2


def filtra_materias_copia_sessao_ajax(request):
    categoria_materia = int(request.GET['categoria_materia'])
    sessao_plenaria = request.GET['sessao_plenaria_atual']
    sessao_plenaria_destino = request.GET['sessao_plenaria_destino']

    if categoria_materia == MATERIAS_EXPEDIENTE:
        materias_sessao_destino = ExpedienteMateria.objects.filter(
            sessao_plenaria=sessao_plenaria_destino
        ).values_list('materia__id')

        lista_materias_disponiveis_copia = ExpedienteMateria.objects.filter(
            sessao_plenaria=sessao_plenaria
        ).exclude(materia__id__in=materias_sessao_destino)

    elif categoria_materia == MATERIAS_ORDEMDIA:
        materias_sessao_destino = OrdemDia.objects.filter(
            sessao_plenaria=sessao_plenaria_destino
        ).values_list('materia__id')

        lista_materias_disponiveis_copia = OrdemDia.objects.filter(
            sessao_plenaria=sessao_plenaria
        ).exclude(materia__id__in=materias_sessao_destino)

    lista_materias = [
        {
            'id': opcao.id,
            'materia_id': opcao.materia.id,
            'materia_tipo_sigla': opcao.materia.tipo.sigla,
            'materia_numero': opcao.materia.numero,
            'materia_ano': opcao.materia.ano,
            'materia_tipo_descricao': opcao.materia.tipo.descricao
        } for opcao in lista_materias_disponiveis_copia
    ]

    return JsonResponse({'materias': lista_materias})


class TransferenciaMateriasSessaoAbstract(PermissionRequiredMixin, ListView):
    logger = logging.getLogger(__name__)
    template_name = 'sessao/transf_mat_sessao.html'

    def get_context_data(self, **kwargs):
        context = super(
            TransferenciaMateriasSessaoAbstract, self
        ).get_context_data(**kwargs)

        sessao_plenaria_atual = SessaoPlenaria.objects.get(
            pk=self.kwargs['pk'])

        context['subnav_template_name'] = 'sessao/subnav.yaml'
        context['root_pk'] = self.kwargs['pk']

        if not sessao_plenaria_atual.finalizada:
            msg = _('A sessão plenária deve estar finalizada.')
            messages.add_message(self.request, messages.ERROR, msg)
            return context

        if self.expediente:
            context['title'] = format_html(
                '{} <small>({})</small>',
                self.title, sessao_plenaria_atual
            )

            context["categoria_materia"] = self.categoria_materia
            materias_sessao = ExpedienteMateria.objects.filter(
                sessao_plenaria=sessao_plenaria_atual
            ).exists()

        elif self.ordem:
            context["title"] = format_html(
                '{} <small>({})</small>',
                self.title, sessao_plenaria_atual
            )

            context["categoria_materia"] = self.categoria_materia
            materias_sessao = OrdemDia.objects.filter(
                sessao_plenaria=sessao_plenaria_atual
            ).exists()

        if materias_sessao:
            context['sessoes_destino'] = SessaoPlenaria.objects.filter(
                data_inicio__gte=sessao_plenaria_atual.data_inicio
            ).exclude(pk=sessao_plenaria_atual.pk).order_by("-data_inicio")

        context['materias_sessao'] = materias_sessao
        return context

    def post(self, request, *args, **kwargs):
        marcadas = request.POST.getlist('opcao_id')

        if not marcadas:
            msg = _('Nenhuma matéria foi selecionada.')
            messages.add_message(request, messages.ERROR, msg)
            return self.get(request, self.kwargs)

        sessao_plenaria_destino_id = request.POST['sessao_plenaria']
        if not sessao_plenaria_destino_id:
            self.logger.error(
                "Sessão plenária de destino inexistente."
            )

            msg = _('Ocorreu um erro inesperado. Tente novamente.')
            messages.add_message(request, messages.ERROR, msg)

            msg_c = _(
                'Se o problema persistir, entre em contato com o suporte do '
                'Interlegis.'
            )
            messages.add_message(request, messages.WARNING, msg_c)

            return self.get(request, self.kwargs)

        sessao = SessaoPlenaria.objects.get(id=sessao_plenaria_destino_id)
        if self.expediente:
            lista_expediente = []

            exp = ExpedienteMateria.objects.filter(sessao_plenaria=sessao)
            numero_ordem = exp.last().numero_ordem if exp.exists() else 0
            for num_ordem, expediente in enumerate(
                    ExpedienteMateria.objects.filter(id__in=marcadas),
                    numero_ordem + 1
            ):
                lista_expediente.append(
                    ExpedienteMateria(
                        sessao_plenaria=sessao, materia=expediente.materia,
                        data_ordem=expediente.data_ordem,
                        observacao=expediente.observacao,
                        numero_ordem=num_ordem,
                        tipo_votacao=expediente.tipo_votacao,
                        votacao_aberta=False, registro_aberto=False
                    )
                )
            ExpedienteMateria.objects.bulk_create(lista_expediente)

        elif self.ordem:
            lista_ordemdia = []

            o = OrdemDia.objects.filter(sessao_plenaria=sessao)
            numero_ordem = o.last().numero_ordem if o.exists() else 0
            for num_ordem, ordemdia in enumerate(
                    OrdemDia.objects.filter(id__in=marcadas), numero_ordem + 1
            ):
                lista_ordemdia.append(
                    OrdemDia(
                        sessao_plenaria=sessao, materia=ordemdia.materia,
                        data_ordem=ordemdia.data_ordem,
                        observacao=ordemdia.observacao,
                        numero_ordem=num_ordem,
                        tipo_votacao=ordemdia.tipo_votacao,
                        votacao_aberta=False, registro_aberto=False
                    )
                )
            OrdemDia.objects.bulk_create(lista_ordemdia)

        msg = _('Matéria(s) copiada(s) com sucesso.')
        messages.add_message(request, messages.SUCCESS, msg)

        success_url = reverse(
            self.listagem_url, kwargs={'pk': sessao_plenaria_destino_id}
        )
        return HttpResponseRedirect(success_url)


class TransferenciaMateriasExpediente(TransferenciaMateriasSessaoAbstract):
    expediente = True
    ordem = False
    title = "Copiar Matérias do Expediente"
    categoria_materia = MATERIAS_EXPEDIENTE
    listagem_url = 'sapl.sessao:expedientemateria_list'

    model = ExpedienteMateria
    permission_required = ('sessao.change_expedientemateria',)


class TransferenciaMateriasOrdemDia(TransferenciaMateriasSessaoAbstract):
    expediente = False
    ordem = True
    title = "Copiar Matérias da Ordem do Dia"
    categoria_materia = MATERIAS_ORDEMDIA
    listagem_url = 'sapl.sessao:ordemdia_list'

    model = OrdemDia
    permission_required = ('sessao.change_ordemdia',)


class TipoExpedienteCrud(CrudAux):
    model = TipoExpediente

    class DeleteView(CrudAux.DeleteView):

        def delete(self, *args, **kwargs):
            self.object = self.get_object()

            # Se todas as referências a este tipo forem de conteúdo vazio,
            # significa que pode ser apagado
            if self.object.expedientesessao_set.filter(conteudo='').count() == \
                    self.object.expedientesessao_set.all().count():
                self.object.expedientesessao_set.all().delete()

            return CrudAux.DeleteView.delete(self, *args, **kwargs)


class MateriaOrdemDiaCrud(MasterDetailCrud):
    model = OrdemDia
    parent_field = 'sessao_plenaria'
    help_topic = 'sessao_plenaria_materias_ordem_dia'
    public = [RP_LIST, RP_DETAIL]

    class BaseMixin(MasterDetailCrud.BaseMixin):
        list_field_names = ['numero_ordem', 'materia',
                            ('materia__ementa', '', 'tramitacao', 'observacao'),
                            'resultado']

    class CreateView(MasterDetailCrud.CreateView):
        form_class = OrdemDiaForm

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            context["tipo_materia_sessao"] = MATERIAS_ORDEMDIA
            return context

        def get_initial(self):
            self.initial['data_ordem'] = SessaoPlenaria.objects.get(
                pk=self.kwargs['pk']).data_inicio.strftime('%d/%m/%Y')
            max_numero_ordem = OrdemDia.objects.filter(
                sessao_plenaria=self.kwargs['pk']).aggregate(
                Max('numero_ordem'))['numero_ordem__max']
            self.initial['numero_ordem'] = (
                                               max_numero_ordem if max_numero_ordem else 0) + 1
            return self.initial

        def get_success_url(self):
            return reverse('sapl.sessao:ordemdia_list',
                           kwargs={'pk': self.kwargs['pk']})

    class UpdateView(MasterDetailCrud.UpdateView):
        form_class = OrdemDiaForm

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)

            context["tipo_materia_sessao"] = MATERIAS_ORDEMDIA

            context["tipo_materia_salvo"] = self.object.materia.tipo.id
            context["numero_materia_salvo"] = self.object.materia.numero
            context["ano_materia_salvo"] = self.object.materia.ano
            context["tramitacao_salvo"] = None if not self.object.tramitacao else self.object.tramitacao.id

            return context

        def get_initial(self):
            initial = super().get_initial()

            initial['tipo_materia'] = self.object.materia.tipo.id
            initial['numero_materia'] = self.object.materia.numero
            initial['ano_materia'] = self.object.materia.ano
            initial['numero_ordem'] = self.object.numero_ordem
            initial['tramitacao'] = None if not self.object.tramitacao else self.object.tramitacao.id

            return initial

    class DetailView(MasterDetailCrud.DetailView):
        layout_key = 'OrdemDiaDetail'

    class ListView(MasterDetailCrud.ListView):
        paginate_by = None
        ordering = ['numero_ordem', 'materia', 'resultado']

        def get_context_data(self, **kwargs):
            self.paginate_by = 50 if self.object_list.count() > 500 else None
            context = super().get_context_data(**kwargs)
            has_permition = self.request.user.has_module_perms(AppConfig.label)
            return customize_link_materia(context, self.kwargs['pk'], has_permition, False)

        def get_queryset(self):
            return prefetch_materias_sessao(
                super().get_queryset().select_related(
                    'sessao_plenaria', 'tramitacao__materia__tipo',
                    'tramitacao__status'),
                com_situacao=False)


def recuperar_materia(request):
    tipo = TipoMateriaLegislativa.objects.get(pk=request.GET['tipo_materia'])
    numero = request.GET['numero_materia']
    ano = request.GET['ano_materia']

    try:
        materia = MateriaLegislativa.objects.get(tipo=tipo,
                                                 ano=ano,
                                                 numero=numero)
        response = JsonResponse({'ementa': materia.ementa,
                                 'id': materia.id,
                                 'indexacao': materia.indexacao})
    except ObjectDoesNotExist:
        response = JsonResponse({'ementa': '', 'id': 0, 'indexacao': ''})

    return response


def recuperar_tramitacao(request):
    tipo = request.GET['tipo_materia']
    numero = request.GET['numero_materia']
    ano = request.GET['ano_materia']

    try:
        materia = MateriaLegislativa.objects.get(tipo_id=tipo,
                                                 ano=ano,
                                                 numero=numero)
        tramitacao = {}
        for obj in materia.tramitacao_set.select_related('status'):
            tramitacao[obj.id] = {
                'status': (obj.status.descricao if obj.status is not None
                           else _('Status não informado')),
                'texto': obj.texto,
                'data_tramitacao': obj.data_tramitacao.strftime('%d/%m/%Y'),
                'unidade_tramitacao_local': str(obj.unidade_tramitacao_local),
                'unidade_tramitacao_destino': str(obj.unidade_tramitacao_destino)

            }

        response = JsonResponse(tramitacao)
    except ObjectDoesNotExist:
        response = JsonResponse({'id': 0})

    return response


class ExpedienteMateriaCrud(MasterDetailCrud):
    model = ExpedienteMateria
    parent_field = 'sessao_plenaria'
    help_topic = 'sessao_plenaria_materia_expediente'
    public = [RP_LIST, RP_DETAIL]

    class BaseMixin(MasterDetailCrud.BaseMixin):
        list_field_names = ['numero_ordem', 'materia',
                            ('materia__ementa', '', 'observacao'),
                            'resultado']

    class ListView(MasterDetailCrud.ListView):
        paginate_by = None
        ordering = ['numero_ordem', 'materia', 'resultado']

        def get_context_data(self, **kwargs):
            self.paginate_by = 50 if self.object_list.count() > 500 else None
            context = super().get_context_data(**kwargs)
            if self.request.GET.get('page'):
                context['page'] = self.request.GET.get('page')
            has_permition = self.request.user.has_module_perms(AppConfig.label)
            return customize_link_materia(context, self.kwargs['pk'], has_permition, True)

        def get_queryset(self):
            return prefetch_materias_sessao(
                super().get_queryset().select_related('sessao_plenaria'),
                com_situacao=False)

    class CreateView(MasterDetailCrud.CreateView):
        form_class = ExpedienteMateriaForm

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            context["tipo_materia_sessao"] = MATERIAS_EXPEDIENTE
            return context

        def get_initial(self):
            initial = super().get_initial()
            initial['data_ordem'] = SessaoPlenaria.objects.get(
                pk=self.kwargs['pk']).data_inicio.strftime('%d/%m/%Y')
            max_numero_ordem = ExpedienteMateria.objects.filter(
                sessao_plenaria=self.kwargs['pk']).aggregate(
                Max('numero_ordem'))['numero_ordem__max']
            initial['numero_ordem'] = (
                                          max_numero_ordem if max_numero_ordem else 0) + 1
            return initial

        def get_success_url(self):
            return reverse('sapl.sessao:expedientemateria_list',
                           kwargs={'pk': self.kwargs['pk']})

    class UpdateView(MasterDetailCrud.UpdateView):
        form_class = ExpedienteMateriaForm

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)

            context["tipo_materia_sessao"] = MATERIAS_EXPEDIENTE

            context["tipo_materia_salvo"] = self.object.materia.tipo.id
            context["numero_materia_salvo"] = self.object.materia.numero
            context["ano_materia_salvo"] = self.object.materia.ano
            context["tramitacao_salvo"] = self.object.tramitacao.id if self.object.tramitacao is not None else ''

            return context

        def get_initial(self):
            initial = super().get_initial()

            initial['tipo_materia'] = self.object.materia.tipo.id
            initial['numero_materia'] = self.object.materia.numero
            initial['ano_materia'] = self.object.materia.ano
            initial['numero_ordem'] = self.object.numero_ordem
            initial['tramitacao'] = self.object.tramitacao.id if self.object.tramitacao is not None else ''

            return initial

    class DetailView(MasterDetailCrud.DetailView):

        layout_key = 'ExpedienteMateriaDetail'


class BroadcastPainelOnSaveMixin:
    """
    Oradores entram no payload do painel (oradores[]) — sem WS polling como
    rede de segurança, a fila de oradores só chega ao painel se create/
    update/delete avisarem explicitamente.

    Não usa self.kwargs['pk']: em MasterDetailCrud isso só é o pk da
    SessaoPlenaria pai em CreateView (nested direto sob a URL do pai) — em
    UpdateView/DeleteView 'pk' é o pk do próprio Orador sendo editado ou
    apagado (ver MasterDetailCrud.DeleteView.get_url_regex(), que usa o
    mesmo padrão de URL "<model>/<pk>/delete"; get_success_url() já
    resolve o pai via self.object, não via kwargs, pelo mesmo motivo).
    form_valid() sempre tem self.object populado (form.save()) depois do
    super(); delete() precisa capturar o pai antes de apagar, senão não há
    mais o que ler.
    """

    def form_valid(self, form):
        response = super().form_valid(form)
        broadcast_dados_painel(self.request, self.object.sessao_plenaria_id)
        return response

    def delete(self, request, *args, **kwargs):
        sessao_pk = self.get_object().sessao_plenaria_id
        response = super().delete(request, *args, **kwargs)
        broadcast_dados_painel(request, sessao_pk)
        return response


# Orador das Explicações Pessoais
class OradorCrud(MasterDetailCrud):
    model = Orador
    parent_field = 'sessao_plenaria'
    help_topic = 'sessao_plenaria_oradores'
    public = [RP_LIST, RP_DETAIL]

    class ListView(MasterDetailCrud.ListView):
        ordering = ['numero_ordem', 'parlamentar']

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            sessao_pk = context['root_pk']
            sessao = SessaoPlenaria.objects.get(id=sessao_pk)
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            return context

    class CreateView(BroadcastPainelOnSaveMixin, MasterDetailCrud.CreateView):

        form_class = OradorForm
        template_name = 'sessao/oradores_create.html'

        def get_initial(self):
            return {'id_sessao': self.kwargs['pk']}

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            sessao_pk = context['root_pk']
            sessao = SessaoPlenaria.objects.get(id=sessao_pk)
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            ultimo_orador = Orador.objects.filter(
                sessao_plenaria=kwargs['root_pk']).order_by("-numero_ordem").first()
            context["ultima_ordem"] = ultimo_orador.numero_ordem if ultimo_orador else 0
            return context

        def get_success_url(self):
            return reverse('sapl.sessao:orador_list',
                           kwargs={'pk': self.kwargs['pk']})

    class DetailView(MasterDetailCrud.DetailView):

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            sessao_pk = context['root_pk']
            sessao = SessaoPlenaria.objects.get(id=sessao_pk)
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            return context

    class UpdateView(BroadcastPainelOnSaveMixin, MasterDetailCrud.UpdateView):

        form_class = OradorForm

        def get_initial(self):
            initial = super().get_initial()
            initial.update({'id_sessao': self.object.sessao_plenaria.id})
            initial.update({'numero': self.object.numero_ordem})
            return initial

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            sessao_pk = context['root_pk']
            sessao = SessaoPlenaria.objects.get(id=sessao_pk)
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            return context

    class DeleteView(BroadcastPainelOnSaveMixin, MasterDetailCrud.DeleteView):

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            sessao_pk = context['root_pk']
            sessao = SessaoPlenaria.objects.get(id=sessao_pk)
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            return context


class OradorExpedienteCrud(OradorCrud):
    model = OradorExpediente

    class CreateView(BroadcastPainelOnSaveMixin, MasterDetailCrud.CreateView):

        form_class = OradorExpedienteForm
        template_name = 'sessao/oradores_create.html'

        def get_initial(self):
            return {'id_sessao': self.kwargs['pk']}

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            pk = context['root_pk']
            sessao = SessaoPlenaria.objects.get(id=pk)
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            ultimo_orador = OradorExpediente.objects.filter(
                sessao_plenaria=kwargs['root_pk']).order_by("-numero_ordem").first()
            context["ultima_ordem"] = ultimo_orador.numero_ordem if ultimo_orador else 0
            return context

        def get_success_url(self):
            return reverse('sapl.sessao:oradorexpediente_list',
                           kwargs={'pk': self.kwargs['pk']})

    class UpdateView(BroadcastPainelOnSaveMixin, MasterDetailCrud.UpdateView):
        form_class = OradorExpedienteForm

        def get_initial(self):
            return {'id_sessao': self.object.sessao_plenaria.id,
                    'numero': self.object.numero_ordem}

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            pk = context['root_pk']
            sessao = SessaoPlenaria.objects.get(id=pk)
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            return context

    class ListView(MasterDetailCrud.ListView):
        ordering = ['numero_ordem']

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            pk = context['root_pk']
            sessao = SessaoPlenaria.objects.get(id=pk)
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            return context

    class DetailView(MasterDetailCrud.DetailView):

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            pk = context['root_pk']
            sessao = SessaoPlenaria.objects.get(id=pk)
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            return context

    class DeleteView(BroadcastPainelOnSaveMixin, MasterDetailCrud.DeleteView):

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            sessao_pk = context['root_pk']
            sessao = SessaoPlenaria.objects.get(id=sessao_pk)
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            return context


class OradorOrdemDiaCrud(OradorCrud):
    model = OradorOrdemDia

    class CreateView(BroadcastPainelOnSaveMixin, MasterDetailCrud.CreateView):
        form_class = OradorOrdemDiaForm
        template_name = 'sessao/oradores_create.html'

        def get_initial(self):
            return {'id_sessao': self.kwargs['pk']}

        def get_success_url(self):
            return reverse('sapl.sessao:oradorordemdia_list',
                           kwargs={'pk': self.kwargs['pk']})

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            ultimo_orador = OradorOrdemDia.objects.filter(
                sessao_plenaria=kwargs['root_pk']).order_by("-numero_ordem").first()
            context["ultima_ordem"] = ultimo_orador.numero_ordem if ultimo_orador else 0
            return context

    class UpdateView(BroadcastPainelOnSaveMixin, MasterDetailCrud.UpdateView):
        form_class = OradorOrdemDiaForm

        def get_initial(self):
            initial = super().get_initial()

            initial.update({'id_sessao': self.object.sessao_plenaria.id})
            initial.update({'numero': self.object.numero_ordem})

            return initial


class BancadaCrud(CrudAux):
    model = Bancada
    public = [RP_DETAIL, RP_LIST]

    class CreateView(CrudAux.CreateView):
        form_class = BancadaForm

        def get_success_url(self):
            return reverse('sapl.sessao:bancada_list')

    class UpdateView(CrudAux.UpdateView):
        form_class = BancadaForm

        def get_success_url(self):
            return reverse('sapl.sessao:bancada_list')


def recuperar_numero_sessao_view(request):
    try:
        tipo = TipoSessaoPlenaria.objects.get(pk=request.GET.get('tipo'))
        sl = request.GET.get('sessao_legislativa')
        l = request.GET.get('legislatura')
        data = request.GET.get('data_inicio', timezone.now())

        if isinstance(data, str):
            if data:
                data = timezone.datetime.strptime(data, '%d/%m/%Y').date()
            else:
                data = timezone.now().date()

        sessao = SessaoPlenaria.objects.filter(
            tipo.build_predicados_queryset(
                l, sl, data
            )).last()

    except ObjectDoesNotExist:
        numero = 1
    else:
        if sessao:
            numero = sessao.numero + 1
        else:
            numero = 1

    return JsonResponse({'numero': numero})


def sessao_legislativa_legislatura_ajax(request):
    try:
        sessao = SessaoLegislativa.objects.filter(
            legislatura=request.GET['legislatura']).order_by('-data_inicio')
    except ObjectDoesNotExist:
        sessao = SessaoLegislativa.objects.all().order_by('-data_inicio')

    lista_sessoes = [(s.id, s.__str__()) for s in sessao]

    return JsonResponse({'sessao_legislativa': lista_sessoes})


def recuperar_nome_tipo_sessao(request):
    try:
        tipo = TipoSessaoPlenaria.objects.get(pk=request.GET['tipo'])
        tipo_nome = tipo.nome
    except ObjectDoesNotExist:
        tipo_nome = ''

    return JsonResponse({'nome_tipo': tipo_nome})


class SessaoCrud(Crud):
    model = SessaoPlenaria
    help_topic = 'sessao_legislativa'
    public = [RP_DETAIL]

    class BaseMixin(Crud.BaseMixin):
        list_field_names = ['data_inicio', 'legislatura', 'sessao_legislativa',
                            'tipo']

        list_url = ''

        @property
        def search_url(self):
            namespace = self.model._meta.app_config.name
            return reverse('%s:%s' % (namespace, 'pesquisar_sessao'))

    class ListView(Crud.ListView, RedirectView):

        def get_redirect_url(self, *args, **kwargs):
            namespace = self.model._meta.app_config.name
            return reverse('%s:%s' % (namespace, 'pesquisar_sessao'))

        def get(self, request, *args, **kwargs):
            return RedirectView.get(self, request, *args, **kwargs)

    class UpdateView(Crud.UpdateView):

        form_class = SessaoPlenariaForm

        @property
        def layout_key(self):
            return 'SessaoSolene'

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            sessao = context['object']
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            return context

        def get_initial(self):
            return {'sessao_legislativa': self.object.sessao_legislativa}

    class CreateView(Crud.CreateView):

        form_class = SessaoPlenariaForm
        logger = logging.getLogger(__name__)

        @property
        def layout_key(self):
            return 'SessaoSolene'

        @property
        def cancel_url(self):
            return self.search_url

        def get_initial(self):
            legislatura = Legislatura.objects.order_by('-data_inicio').first()

            if legislatura:
                return {
                    'legislatura': legislatura,
                    'sessao_legislativa': legislatura.sessaolegislativa_set.filter(
                        legislatura_id=legislatura.id,
                        data_inicio__year=timezone.now().year
                    ).first()
                }
            else:
                msg = _('Cadastre alguma legislatura antes de adicionar ' +
                        'uma sessão plenária!')

                username = self.request.user.username
                self.logger.error('user=' + username + '. Cadastre alguma legislatura antes de adicionar '
                                                       'uma sessão plenária!')

                messages.add_message(self.request, messages.ERROR, msg)
                return {}

    class DeleteView(Crud.DeleteView, RedirectView):

        def get_success_url(self):
            namespace = self.model._meta.app_config.name
            return reverse('%s:%s' % (namespace, 'sessaoplenaria_list'))

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            sessao = context['object']
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            return context

    class DetailView(Crud.DetailView):

        def get(self, request, *args, **kwargs):
            if not restringe_sessoes_visiveis(
                    SessaoPlenaria.objects.filter(pk=kwargs.get('pk')),
                    request.user).exists():
                raise Http404()
            return super().get(request, *args, **kwargs)

        @property
        def layout_key(self):
            sessao = self.object
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                return 'SessaoSolene'
            return 'SessaoPlenaria'

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            sessao = context['object']
            tipo_sessao = sessao.tipo
            if tipo_sessao.nome == "Solene":
                context.update(
                    {'subnav_template_name': 'sessao/subnav-solene.yaml'})
            return context


class SessaoPermissionMixin(PermissionRequiredForAppCrudMixin,
                            FormMixin,
                            DetailView):
    model = SessaoPlenaria
    app_label = AppConfig.label,


class PresencaMixin:

    def get_presencas(self):
        return get_presencas_generic(
            SessaoPlenariaPresenca,
            self.object,
            self.object.legislatura)

    def get_presencas_ordem(self):
        return get_presencas_generic(
            PresencaOrdemDia,
            self.object,
            self.object.legislatura)


class PresencaView(FormMixin, PresencaMixin, DetailView):
    template_name = 'sessao/presenca.html'
    form_class = PresencaForm
    model = SessaoPlenaria
    logger = logging.getLogger(__name__)

    def get_context_data(self, **kwargs):
        context = FormMixin.get_context_data(self, **kwargs)
        context['title'] = format_html(
            '{} <small>({})</small>', _('Presença'), self.object)
        sessao = context['object']
        tipo_sessao = sessao.tipo
        if tipo_sessao.nome == "Solene":
            context.update(
                {'subnav_template_name': 'sessao/subnav-solene.yaml'})
        return context

    @method_decorator(permission_required(
        'sessao.add_sessaoplenariapresenca'))
    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form = self.get_form()

        if form.is_valid():
            # Pegar os presentes salvos no banco
            presentes_banco = set(SessaoPlenariaPresenca.objects.filter(
                sessao_plenaria_id=self.object.id).values_list(
                'parlamentar_id', flat=True))

            # Id dos parlamentares presentes
            marcados = set(int(p) for p in
                           request.POST.getlist('presenca_ativos')
                           + request.POST.getlist('presenca_inativos'))

            # Deletar os que foram desmarcados
            SessaoPlenariaPresenca.objects.filter(
                parlamentar_id__in=presentes_banco - marcados,
                sessao_plenaria_id=self.object.id).delete()

            # Criar apenas quem ainda não tem presença registrada. O
            # ignore_conflicts descarta a inserção duplicada quando o
            # formulário é submetido duas vezes em paralelo, em vez de
            # gravar uma segunda linha para o mesmo parlamentar.
            username = request.user.username
            novos = marcados - presentes_banco
            SessaoPlenariaPresenca.objects.bulk_create(
                [SessaoPlenariaPresenca(sessao_plenaria=self.object,
                                        parlamentar_id=p) for p in novos],
                ignore_conflicts=True)
            for p in novos:
                self.logger.info(
                    "user=" + username + ". SessaoPlenariaPresenca salva com sucesso (parlamentar_id={})!".format(p))
            msg = _('Presença em Sessão salva com sucesso!')
            messages.add_message(request, messages.SUCCESS, msg)

            # Presença entra no payload do painel (presentes[]) — sem WS
            # polling como rede de segurança, o painel só sabe que alguém
            # chegou/saiu se este POST avisar.
            broadcast_dados_painel(request, self.object.id)

            return self.form_valid(form)
        else:
            return self.form_invalid(form)

    def get_success_url(self):
        pk = self.kwargs['pk']
        return reverse('sapl.sessao:presenca', kwargs={'pk': pk})


class PainelView(PermissionRequiredForAppCrudMixin, TemplateView):
    template_name = 'sessao/painel.html'
    app_label = 'painel'
    logger = logging.getLogger(__name__)

    def get(self, request, *args, **kwargs):
        if request.user.is_anonymous:
            # painel/index.html foi removido nesta branch; o telão público
            # é servido por painel_v2.html (sapl.painel:painel_principal).
            # Ramo inalcançável hoje (has_module_perms é sempre False para
            # AnonymousUser, PermissionRequiredForAppCrudMixin barra antes
            # de chegar aqui) — mantido por segurança caso isso mude.
            self.template_name = 'painel/painel_v2.html'

        request.session['discurso'] = 'stop'
        request.session['aparte'] = 'stop'
        request.session['ordem'] = 'stop'
        request.session['consideracoes'] = 'stop'

        return TemplateView.get(self, request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        cronometro_discurso = AppsAppConfig.attr('cronometro_discurso')
        cronometro_aparte = AppsAppConfig.attr('cronometro_aparte')
        cronometro_ordem = AppsAppConfig.attr('cronometro_ordem')
        cronometro_consideracoes = AppsAppConfig.attr(
            'cronometro_consideracoes')

        if (not cronometro_discurso or not cronometro_aparte
                or not cronometro_ordem or not cronometro_consideracoes):

            username = self.request.user.username
            self.logger.error('user=' + username + '. Você precisa primeiro configurar os cronômetros'
                                                   ' nas Configurações da Aplicação')
            msg = _(
                'Você precisa primeiro configurar os cronômetros \
                nas Configurações da Aplicação')
            messages.add_message(self.request, messages.ERROR, msg)

        else:
            cronometro_discurso = cronometro_discurso.seconds
            cronometro_aparte = cronometro_aparte.seconds
            cronometro_ordem = cronometro_ordem.seconds
            cronometro_consideracoes = cronometro_consideracoes.seconds

        sessao_pk = kwargs['pk']
        sessao = SessaoPlenaria.objects.get(pk=sessao_pk)
        context = TemplateView.get_context_data(self, **kwargs)

        from django.core.cache import cache
        from sapl.painel.views import CRONOMETRO_CACHE_KEY
        cronometros_status = {
            'discurso': cache.get(CRONOMETRO_CACHE_KEY.format(sessao_pk, 'discurso')),
            'aparte': cache.get(CRONOMETRO_CACHE_KEY.format(sessao_pk, 'aparte')),
            'ordem': cache.get(CRONOMETRO_CACHE_KEY.format(sessao_pk, 'ordem')),
            'consideracoes': cache.get(CRONOMETRO_CACHE_KEY.format(sessao_pk, 'consideracoes')),
        }

        context.update({
            'head_title': str(_('Painel Plenário')),
            'sessao_id': sessao_pk,
            'root_pk': sessao_pk,
            'sessaoplenaria': sessao,
            'cronometro_discurso': cronometro_discurso,
            'cronometro_aparte': cronometro_aparte,
            'cronometro_ordem': cronometro_ordem,
            'cronometro_consideracoes': cronometro_consideracoes,
            'cronometros_status_json': json.dumps(cronometros_status)})

        tipo_sessao = sessao.tipo
        if tipo_sessao.nome == "Solene":
            context.update(
                {'subnav_template_name': 'sessao/subnav-solene.yaml'})

        return context


class PresencaOrdemDiaView(FormMixin, PresencaMixin, DetailView):
    template_name = 'sessao/presenca_ordemdia.html'
    form_class = PresencaForm
    model = SessaoPlenaria
    logger = logging.getLogger(__name__)

    def get_context_data(self, **kwargs):
        context = FormMixin.get_context_data(self, **kwargs)
        context['title'] = format_html(
            '{} <small>({})</small>', _('Presença Ordem do Dia'), self.object)
        return context

    @method_decorator(permission_required('sessao.add_presencaordemdia'))
    def post(self, request, *args, **kwargs):

        self.object = self.get_object()
        form = self.get_form()

        if form.is_valid():
            # Pegar os presentes salvos no banco
            presentes_banco = set(PresencaOrdemDia.objects.filter(
                sessao_plenaria_id=self.object.id).values_list(
                'parlamentar_id', flat=True))

            # Id dos parlamentares presentes
            marcados = set(int(p) for p in
                           request.POST.getlist('presenca_ativos')
                           + request.POST.getlist('presenca_inativos'))

            # Deletar os que foram desmarcados
            PresencaOrdemDia.objects.filter(
                parlamentar_id__in=presentes_banco - marcados,
                sessao_plenaria_id=self.object.id).delete()

            # Criar apenas quem ainda não tem presença registrada. Ver
            # comentário equivalente em PresencaView.post.
            username = request.user.username
            novos = marcados - presentes_banco
            PresencaOrdemDia.objects.bulk_create(
                [PresencaOrdemDia(sessao_plenaria=self.object,
                                  parlamentar_id=p) for p in novos],
                ignore_conflicts=True)
            for p in novos:
                self.logger.info(
                    'user=' + username + '. PresencaOrdemDia (parlamentar com id={}) salva com sucesso!'.format(p))

            msg = _('Presença em Ordem do Dia salva com sucesso!')
            messages.add_message(request, messages.SUCCESS, msg)

            broadcast_dados_painel(request, self.object.id)

            return self.form_valid(form)
        else:
            return self.form_invalid(form)

    def get_success_url(self):
        pk = self.kwargs['pk']
        return reverse('sapl.sessao:presencaordemdia', kwargs={'pk': pk})


class MesaView(FormMixin, DetailView):
    template_name = 'sessao/mesa.html'
    form_class = MesaForm
    model = SessaoPlenaria
    logger = logging.getLogger(__name__)

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        context = self.get_context_data(object=self.object)
        username = request.user.username

        try:
            self.logger.debug(
                "user=" + username + ". Tentando obter SessaoPlenaria com id={}".format(kwargs['pk']))
            sessao = SessaoPlenaria.objects.get(
                id=kwargs['pk'])
        except ObjectDoesNotExist:
            self.logger.error(
                "user=" + username + ". SessaoPlenaria com id={} não existe.".format(kwargs['pk']))
            mensagem = _('Esta Sessão Plenária não existe!')
            messages.add_message(request, messages.INFO, mensagem)

            return self.render_to_response(context)

        mesa = sessao.integrantemesa_set.all().order_by('cargo_id') if sessao else []
        cargos_ocupados = [m.cargo for m in mesa]
        cargos = CargoMesa.objects.all()
        cargos_vagos = list(set(cargos) - set(cargos_ocupados))

        # FIX-ME: tem formas melhores de fazer isso, poupando linhas.
        parlamentares = Legislatura.objects.get(
            id=sessao.legislatura_id).mandato_set.all()
        parlamentares_ocupados = [m.parlamentar for m in mesa]
        parlamentares_vagos = list(
            set(
                [p.parlamentar for p in parlamentares]) - set(
                parlamentares_ocupados))
        org_parlamentares_vagos = parlamentares_vagos
        org_parlamentares_vagos.sort(
            key=lambda x: remover_acentos(x.nome_parlamentar))
        org_parlamentares_vagos = [
            p for p in org_parlamentares_vagos if p.ativo]
        # Se todos os cargos estiverem ocupados, a listagem de parlamentares
        # deve ser renderizada vazia
        if not cargos_vagos:
            org_parlamentares_vagos = []

        context.update(
            {'composicao_mesa': mesa,
             'parlamentares': org_parlamentares_vagos,
             'cargos_vagos': cargos_vagos})

        return self.render_to_response(context)

    def get_context_data(self, **kwargs):
        context = FormMixin.get_context_data(self, **kwargs)
        context['title'] = format_html(
            '{} <small>({})</small>', _('Mesa Diretora'), self.object)
        sessao = context['object']
        tipo_sessao = sessao.tipo
        if tipo_sessao.nome == "Solene":
            context.update(
                {'subnav_template_name': 'sessao/subnav-solene.yaml'})
        return context

    def get_success_url(self):
        pk = self.kwargs['pk']
        return reverse('sapl.sessao:mesa', kwargs={'pk': pk})


def atualizar_mesa(request):
    """
        Esta função lida com qualquer alteração nos campos
        da Mesa Diretora, atualizando os campos após cada alteração
    """
    logger = logging.getLogger(__name__)
    username = request.user.username
    try:
        logger.debug("user=" + username +
                     ". Tentando obter SessaoPlenaria com id={}.".format(request.GET['sessao']))
        sessao = SessaoPlenaria.objects.get(
            id=int(request.GET['sessao']))
    except ObjectDoesNotExist:
        logger.error("user=" + username +
                     ". SessaoPlenaria com id={} inexistente.".format(request.GET['sessao']))
        return JsonResponse({'msg': ('Sessão Inexistente!', 0)})

    # Atualiza os componentes da view após a mudança
    composicao_mesa = IntegranteMesa.objects.filter(
        sessao_plenaria=sessao.id).order_by('cargo__id_ordenacao', 'cargo_id')

    cargos_ocupados = [m.cargo for m in composicao_mesa]
    cargos = CargoMesa.objects.all()
    cargos_vagos = list(set(cargos) - set(cargos_ocupados))

    parlamentares = Legislatura.objects.get(
        id=sessao.legislatura.id).mandato_set.all()
    parlamentares_ocupados = [m.parlamentar for m in composicao_mesa]
    parlamentares_vagos = list(
        set(
            [p.parlamentar for p in parlamentares]) - set(
            parlamentares_ocupados))

    lista_composicao = [(c.id, c.parlamentar.__str__(),
                         c.cargo.__str__()) for c in composicao_mesa]
    lista_parlamentares = [(
        p.id, p.nome_parlamentar)
        for p in parlamentares_vagos if p.ativo]
    lista_cargos = [(c.id, c.__str__()) for c in cargos_vagos]
    lista_parlamentares.sort(key=lambda x: remover_acentos(x[1]))

    return JsonResponse(
        {'lista_composicao': lista_composicao,
         'lista_parlamentares': lista_parlamentares,
         'lista_cargos': lista_cargos,
         'msg': ('', 1)})


def insere_parlamentar_composicao(request):
    """
        Esta função lida com qualquer operação de inserção
        na composição da Mesa Diretora
    """
    logger = logging.getLogger(__name__)
    username = request.user.username
    if request.user.has_perm(
            '%s.add_%s' % (
                    AppConfig.label, IntegranteMesa._meta.model_name)):

        composicao = IntegranteMesa()

        try:
            logger.debug(
                "user=" + username + ". Tentando obter SessaoPlenaria com id={}.".format(request.POST['sessao']))
            composicao.sessao_plenaria = SessaoPlenaria.objects.get(
                id=int(request.POST['sessao']))
        except MultiValueDictKeyError:
            logger.error(
                "user=" + username + ". SessaoPlenaria com id={} não existe.".format(request.POST['sessao']))
            return JsonResponse({'msg': ('A Sessão informada não existe!', 0)})

        try:
            logger.debug(
                "user=" + username + ". Tentando obter Parlamentar com id={}.".format(request.POST['parlamentar']))
            composicao.parlamentar = Parlamentar.objects.get(
                id=int(request.POST['parlamentar']))
        except MultiValueDictKeyError:
            logger.error(
                "user=" + username + ". Parlamentar com id={} não existe.".format(request.POST['parlamentar']))
            return JsonResponse({
                'msg': ('Nenhum parlamentar foi inserido!', 0)})

        try:
            composicao.cargo = CargoMesa.objects.get(
                id=int(request.POST['cargo']))
            parlamentar_ja_inserido = IntegranteMesa.objects.filter(
                sessao_plenaria_id=composicao.sessao_plenaria.id,
                cargo_id=composicao.cargo.id).exists()

            if parlamentar_ja_inserido:
                logger.debug(
                    "user=" + username +
                    ". Parlamentar (id={}) já inserido na sessao_plenaria(id={}) e cargo(ìd={})."
                    .format(request.POST['parlamentar'], composicao.sessao_plenaria.id, composicao.cargo.id))
                return JsonResponse({'msg': ('Parlamentar já inserido!', 0)})

            composicao.save()

        except MultiValueDictKeyError as e:
            logger.error("user=" + username +
                         ". Nenhum cargo foi inserido! " + str(e))
            return JsonResponse({'msg': ('Nenhum cargo foi inserido!', 0)})

        logger.info("user=" + username +
                    ". Parlamentar (id={}) inserido com sucesso na sessao_plenaria(id={}) e cargo(ìd={}).")
        return JsonResponse({'msg': ('Parlamentar inserido com sucesso!', 1)})

    else:
        return JsonResponse(
            {'msg': ('Você não tem permissão para esta operação!', 0)})


def remove_parlamentar_composicao(request):
    """
        Essa função lida com qualquer operação de remoção
        na composição da Mesa Diretora
    """
    logger = logging.getLogger(__name__)
    username = request.user.username
    if request.POST and request.user.has_perm(
            '%s.delete_%s' % (
                    AppConfig.label, IntegranteMesa._meta.model_name)):

        if 'composicao_mesa' in request.POST:
            try:
                logger.debug("user=" + username + ". Tentando remover IntegranteMesa com id={}".format(
                    request.POST['composicao_mesa']))
                IntegranteMesa.objects.get(
                    id=int(request.POST['composicao_mesa'])).delete()
            except ObjectDoesNotExist:
                logger.error("user=" + username + ". IntegranteMesa com id={} não existe e não pôde ser removido."
                             .format(request.POST['composicao_mesa']))
                return JsonResponse(
                    {'msg': (
                        'Composição da Mesa não pôde ser removida!', 0)})

            logger.info("user=" + username +
                        ". IntegranteMesa com id={} removido com sucesso.")
            return JsonResponse(
                {'msg': (
                    'Parlamentar excluido com sucesso!', 1)})
        else:
            logger.debug("user=" + username +
                         ". Nenhum parlamentar selecionado para ser excluido!")
            return JsonResponse(
                {'msg': (
                    'Selecione algum parlamentar para ser excluido!', 0)})


class ResumoOrdenacaoView(PermissionRequiredMixin, FormView):
    template_name = 'sessao/resumo_ordenacao.html'
    form_class = ResumoOrdenacaoForm
    permission_required = {'sessao.change_resumoordenacao'}

    def get_tupla(self, tupla_key):
        for tupla in ORDENACAO_RESUMO:
            if tupla[0] == tupla_key:
                return tupla

    def get_initial(self):
        ordenacao = ResumoOrdenacao.objects.get_or_create()[0]

        initial = {
            'primeiro': self.get_tupla(ordenacao.primeiro),
            'segundo': self.get_tupla(ordenacao.segundo),
            'terceiro': self.get_tupla(ordenacao.terceiro),
            'quarto': self.get_tupla(ordenacao.quarto),
            'quinto': self.get_tupla(ordenacao.quinto),
            'sexto': self.get_tupla(ordenacao.sexto),
            'setimo': self.get_tupla(ordenacao.setimo),
            'oitavo': self.get_tupla(ordenacao.oitavo),
            'nono': self.get_tupla(ordenacao.nono),
            'decimo': self.get_tupla(ordenacao.decimo),
            'decimo_primeiro': self.get_tupla(ordenacao.decimo_primeiro),
            'decimo_segundo': self.get_tupla(ordenacao.decimo_segundo),
            'decimo_terceiro': self.get_tupla(ordenacao.decimo_terceiro),
            'decimo_quarto': self.get_tupla(ordenacao.decimo_quarto),
            'decimo_quinto': self.get_tupla(ordenacao.decimo_quinto),
            'decimo_sexto': self.get_tupla(ordenacao.decimo_sexto)
        }

        return initial

    def get_success_url(self):
        return reverse('sapl.base:sistema')

    def form_valid(self, form):
        form.save()
        return HttpResponseRedirect(self.get_success_url())


def get_turno(turno):
    for i in Tramitacao.TURNO_CHOICES:
        if i[0] == turno:
            return str(i[1])
    else:
        return ''


def get_identificacao_basica(sessao_plenaria):
    # =====================================================================
    # Identificação Básica
    data_inicio = sessao_plenaria.data_inicio
    abertura = data_inicio.strftime('%d/%m/%Y') if data_inicio else ''
    data_fim = sessao_plenaria.data_fim
    encerramento = data_fim.strftime('%d/%m/%Y') + ' -' if data_fim else ''
    tema_solene = sessao_plenaria.tema_solene
    context = {'basica': [
        _('Tipo de Sessão: %(tipo)s') % {'tipo': sessao_plenaria.tipo},
        _('Abertura: %(abertura)s - %(hora_inicio)s') % {
            'abertura': abertura, 'hora_inicio': sessao_plenaria.hora_inicio},
        _('Encerramento: %(encerramento)s %(hora_fim)s') % {
            'encerramento': encerramento, 'hora_fim': sessao_plenaria.hora_fim},
    ],
        'sessaoplenaria': sessao_plenaria}
    if sessao_plenaria.tipo.nome == "Solene" and tema_solene:
        context.update(
            {'tema_solene': 'Tema da Sessão Solene: %s' % tema_solene})
    return context


def get_conteudo_multimidia(sessao_plenaria):
    context = {}
    if sessao_plenaria.url_audio:
        context['multimidia_audio'] = _(
            'Audio: ') + str(sessao_plenaria.url_audio)
    else:
        context['multimidia_audio'] = _('Audio: Indisponível')
    if sessao_plenaria.url_video:
        context['multimidia_video'] = _(
            'Video: ') + str(sessao_plenaria.url_video)
    else:
        context['multimidia_video'] = _('Video: Indisponível')
    return context


def prefetch_filiacao():
    """Prefetch de `filiacao_set` para os Parlamentares exibidos no resumo.

    Permite que `filiacao_data` (usada pelo filtro `filiacao_data_filter` nos
    blocos do resumo/ata) resolva a sigla do partido em memória, sem uma query
    por parlamentar. A ordenação replica `Filiacao.Meta.ordering`.
    """
    return Prefetch(
        'parlamentar__filiacao_set',
        queryset=Filiacao.objects.select_related('partido').order_by(
            '-data', '-data_desfiliacao'))


def get_mesa_diretora(sessao_plenaria):
    mesa = IntegranteMesa.objects.filter(
        sessao_plenaria=sessao_plenaria).select_related(
        'parlamentar', 'cargo').prefetch_related(
        prefetch_filiacao()).order_by('cargo_id')
    integrantes = [{'parlamentar': m.parlamentar,
                    'cargo': m.cargo} for m in mesa]
    return {'mesa': integrantes}


def get_presenca_sessao(sessao_plenaria):
    parlamentares_sessao = [p.parlamentar for p in SessaoPlenariaPresenca.objects.filter(
        sessao_plenaria_id=sessao_plenaria.id
    ).select_related('parlamentar').prefetch_related(
        prefetch_filiacao()).order_by('parlamentar__nome_parlamentar').distinct()]

    ausentes_sessao = JustificativaAusencia.objects.filter(
        sessao_plenaria_id=sessao_plenaria.id
    ).select_related('parlamentar', 'tipo_ausencia').distinct().order_by(
        'parlamentar__nome_parlamentar')

    return ({'presenca_sessao': parlamentares_sessao,
             'justificativa_ausencia': ausentes_sessao})


def get_correspondencias(sessao_plenaria, user):
    qs = sessao_plenaria.correspondencia_set.select_related(
        'documento', 'documento__tipo')

    is_anon = user.is_anonymous
    is_ostensivo = AppsAppConfig.attr(
        'documentos_administrativos') == 'O'

    if is_anon and not is_ostensivo:
        qs = qs.none()

    if is_anon:
        qs = qs.filter(documento__restrito=False)

    results = []
    for c in qs:
        d = c.documento
        results.append(
            {
                'id': d.id,
                'tipo': c.get_tipo_display(),
                'epigrafe': str(d),
                'data': d.data.strftime('%d/%m/%Y'),
                'interessado': d.interessado,
                'assunto': d.assunto,
                'restrito': d.restrito,
                'is_ostensivo': is_ostensivo
            }
        )
    return {'correspondencias': results}


def get_expedientes(sessao_plenaria):
    expediente = ExpedienteSessao.objects.filter(
        sessao_plenaria_id=sessao_plenaria.id).select_related(
        'tipo').order_by('tipo__ordenacao', 'tipo__nome')
    expedientes = []
    for e in expediente:
        tipo = e.tipo
        conteudo = e.conteudo
        ex = {'tipo': tipo, 'conteudo': conteudo}
        expedientes.append(ex)
    return ({'expedientes': expedientes})


def prefetch_materias_sessao(qs, com_situacao=True):
    """Prefetches compartilhados por `get_materias_expediente`,
    `get_materias_ordem_do_dia` e pelas ListViews de OrdemDia e
    ExpedienteMateria.

    Os querysets dos `Prefetch` não recebem `order_by` explícito justamente
    para herdarem o `Meta.ordering` de cada model — é dele que dependem os
    `.first()` / `.last()` que este código substitui por indexação de lista.

    `com_situacao=False` dispensa o prefetch de `MateriaEmTramitacao`, que
    as ListViews não usam.
    """
    prefetches = [
        Prefetch(
            'materia__tramitacao_set',
            queryset=Tramitacao.objects.exclude(turno='').order_by(
                '-data_tramitacao', '-id'),
            to_attr='_tramitacao_prefetch'),
        Prefetch('materia__numeracao_set', to_attr='_numeracao_prefetch'),
        Prefetch(
            'materia__autoria_set',
            queryset=Autoria.objects.select_related('autor').prefetch_related(
                'autor__autor_related'),
            to_attr='_autoria_prefetch'),
        Prefetch(
            'registrovotacao_set',
            queryset=RegistroVotacao.objects.select_related(
                'tipo_resultado_votacao'),
            to_attr='_votacao_prefetch'),
        Prefetch(
            'retiradapauta_set',
            queryset=RetiradaPauta.objects.select_related('tipo_de_retirada'),
            to_attr='_retirada_prefetch'),
        Prefetch('registroleitura_set', to_attr='_leitura_prefetch'),
    ]
    if com_situacao:
        prefetches.append(Prefetch(
            'materia__materiaemtramitacao_set',
            queryset=MateriaEmTramitacao.objects.select_related(
                'tramitacao', 'tramitacao__status'),
            to_attr='_met_prefetch'))
    return qs.select_related('materia', 'materia__tipo').prefetch_related(
        *prefetches)


def turno_na_sessao(materia, data_sessao):
    """Turno da última tramitação com turno até `data_sessao`, lido do
    `_tramitacao_prefetch` de `prefetch_materias_sessao`."""
    tramitacao = next((t for t in materia._tramitacao_prefetch
                       if t.data_tramitacao <= data_sessao), None)
    return get_turno(tramitacao.turno) if tramitacao else ''


def registros_da_materia(item):
    """Votação, retirada e leitura da matéria atual de um item de pauta
    (ExpedienteMateria ou OrdemDia) preparado por `prefetch_materias_sessao`."""
    def primeiro(registros):
        return next((r for r in registros
                     if r.materia_id == item.materia_id), None)
    return (primeiro(item._votacao_prefetch),
            primeiro(item._retirada_prefetch),
            primeiro(item._leitura_prefetch))


def agrupa_votos_por_materia(campo, ids):
    """Busca todos os VotoParlamentar apurados de uma seção em uma única query.

    `campo` é 'expediente' ou 'ordem' — as FKs desnormalizadas de
    VotoParlamentar. O agrupamento preserva a ordem da query, que herda o
    `Meta.ordering = ('id',)` do model.

    Só entram os votos já apurados (com votacao): durante a votação nominal,
    o voto dado pelo tablet fica sem votacao até a Mesa encerrar, e o resumo
    e a ata são públicos.
    """
    votos = defaultdict(list)
    if not ids:
        return votos
    qs = VotoParlamentar.objects.filter(
        **{'%s_id__in' % campo: ids},
        votacao__isnull=False).select_related('parlamentar')
    for voto in qs:
        votos[getattr(voto, '%s_id' % campo)].append(voto)
    return votos


def get_materias_expediente(sessao_plenaria):
    materias_expediente = []
    data_sessao = sessao_plenaria.data_fim if sessao_plenaria.data_fim else sessao_plenaria.data_inicio

    expedientes = list(prefetch_materias_sessao(
        ExpedienteMateria.objects.filter(
            sessao_plenaria_id=sessao_plenaria.id)))
    votos_por_materia = agrupa_votos_por_materia(
        'expediente', [m.id for m in expedientes])

    for m in expedientes:
        rv, rp, rl = registros_da_materia(m)
        if rv:
            resultado = rv.tipo_resultado_votacao.nome
            resultado_observacao = rv.observacao
        elif rp:
            resultado = rp.tipo_de_retirada.descricao
            resultado_observacao = rp.observacao
        elif rl:
            resultado = _('Matéria lida')
            resultado_observacao = rl.observacao
        else:
            resultado = _('Matéria não lida') if m.tipo_votacao == 4 else _(
                'Matéria não votada')
            resultado_observacao = ''

        voto_nominal = []
        if m.tipo_votacao == 2:
            for voto in votos_por_materia[m.id]:
                voto_nominal.append(
                    (voto.parlamentar.nome_completo, voto.voto))

        voto = m._votacao_prefetch[-1] if m._votacao_prefetch else None
        if voto:
            voto_sim = voto.numero_votos_sim
            voto_nao = voto.numero_votos_nao
            voto_abstencoes = voto.numero_abstencoes
        else:
            voto_sim = " Não Informado"
            voto_nao = " Não Informado"
            voto_abstencoes = " Não Informado"

        met = m.materia._met_prefetch
        materia_em_tramitacao = met[0] if met else None
        numeracao = m.materia._numeracao_prefetch
        materias_expediente.append({
            'ementa': m.materia.ementa,
            'titulo': m.materia,
            'numero': m.numero_ordem,
            'turno': turno_na_sessao(m.materia, data_sessao) or None,
            'situacao': materia_em_tramitacao.tramitacao.status if materia_em_tramitacao else _("Não informada"),
            'resultado': resultado,
            'resultado_observacao': resultado_observacao,
            'autor': [str(x.autor) for x in m.materia._autoria_prefetch],
            'numero_protocolo': m.materia.numero_protocolo,
            'numero_processo': numeracao[-1] if numeracao else None,
            'tipo_votacao': m.TIPO_VOTACAO_CHOICES[m.tipo_votacao],
            'voto_sim': voto_sim,
            'voto_nao': voto_nao,
            'voto_abstencoes': voto_abstencoes,
            'voto_nominal': voto_nominal,
            'observacao_materia': m.materia.observacao,
            'observacao': m.observacao
        })

    return {'materia_expediente': materias_expediente}


def get_oradores_expediente(sessao_plenaria):
    oradores = []
    for orador in OradorExpediente.objects.filter(
            sessao_plenaria_id=sessao_plenaria.id).select_related(
            'parlamentar').prefetch_related(
            prefetch_filiacao()).order_by('numero_ordem'):
        numero_ordem = orador.numero_ordem
        url_discurso = orador.url_discurso
        observacao = orador.observacao
        parlamentar = orador.parlamentar
        ora = {'numero_ordem': numero_ordem,
               'url_discurso': url_discurso,
               'parlamentar': parlamentar,
               'observacao': observacao
               }
        oradores.append(ora)
    return {'oradores': oradores}


def get_presenca_ordem_do_dia(sessao_plenaria):
    parlamentares_ordem = [p.parlamentar for p in PresencaOrdemDia.objects.filter(
        sessao_plenaria_id=sessao_plenaria.id
    ).select_related('parlamentar').prefetch_related(
        prefetch_filiacao()).distinct().order_by('parlamentar__nome_parlamentar')]

    return {'presenca_ordem': parlamentares_ordem}


def get_assinaturas(sessao_plenaria, mesa=None, presenca_ordem=None):
    """`mesa` e `presenca_ordem` podem ser reaproveitados de
    `get_mesa_diretora` / `get_presenca_ordem_do_dia` quando o chamador já os
    calculou, evitando repetir as duas queries. O `.distinct()` que
    `get_presenca_ordem_do_dia` aplica é um no-op (a projeção inclui a PK),
    então as duas listas são equivalentes.
    """
    mesa_dia = get_mesa_diretora(
        sessao_plenaria)['mesa'] if mesa is None else mesa

    presidente_dia = [next(iter(
        [m['parlamentar'] for m in mesa_dia if m['cargo'].descricao == 'Presidente']),
        '')]

    if presenca_ordem is None:
        presenca_ordem = [p.parlamentar for p in PresencaOrdemDia.objects.filter(
            sessao_plenaria_id=sessao_plenaria.id
        ).select_related('parlamentar').prefetch_related(
            prefetch_filiacao()).order_by('parlamentar__nome_parlamentar')]
    parlamentares_ordem = presenca_ordem

    parlamentares_mesa = [m['parlamentar'] for m in mesa_dia]

    # filtra parlamentares retirando os que sao da mesa
    parlamentares_ordem = [
        p for p in parlamentares_ordem if p not in parlamentares_mesa]

    context = {}
    config_assinatura_ata = AppsAppConfig.attr('assinatura_ata')
    if config_assinatura_ata == 'T' and parlamentares_ordem:
        context.update(
            {'texto_assinatura': 'Assinatura de Todos os Parlamentares Presentes na Sessão'})
        context.update({'assinatura_mesa': mesa_dia,
                        'assinatura_presentes': parlamentares_ordem})
    elif config_assinatura_ata == 'M' and mesa_dia:
        context.update(
            {'texto_assinatura': 'Assinatura da Mesa Diretora da Sessão'})
        context.update({'assinatura_mesa': mesa_dia})
    elif config_assinatura_ata == 'P' and presidente_dia and presidente_dia[0]:
        context.update(
            {'texto_assinatura': 'Assinatura do Presidente da Sessão'})
        assinatura_presidente = [
            {'parlamentar': presidente_dia[0], 'cargo': "Presidente"}]
        context.update({'assinatura_mesa': assinatura_presidente})

    return context


def get_assinaturas_presidente(sessao_plenaria):
    mesa_dia = get_mesa_diretora(sessao_plenaria)['mesa']

    presidente_dia = [m['parlamentar']
                      for m in mesa_dia if m['cargo'].descricao == 'Presidente']
    presidente_dia = presidente_dia[0] if presidente_dia else ''

    context = {}
    assinatura_presidente = [
        {'parlamentar': presidente_dia, 'cargo': "Presidente"}]
    context.update({'assinatura_mesa': assinatura_presidente})

    return context


def get_materias_ordem_do_dia(sessao_plenaria):
    materias_ordem = []
    data_sessao = sessao_plenaria.data_fim if sessao_plenaria.data_fim else sessao_plenaria.data_inicio

    ordens = list(prefetch_materias_sessao(
        OrdemDia.objects.filter(sessao_plenaria_id=sessao_plenaria.id)))
    votos_por_materia = agrupa_votos_por_materia(
        'ordem', [o.id for o in ordens])

    for o in ordens:
        rv, rp, rl = registros_da_materia(o)
        if rv:
            resultado = rv.tipo_resultado_votacao.nome
            resultado_observacao = rv.observacao
        elif rp:
            resultado = rp.tipo_de_retirada.descricao
            resultado_observacao = rp.observacao
        elif rl:
            resultado = _('Matéria lida')
            resultado_observacao = rl.observacao
        else:
            resultado = _('Matéria não lida') if o.tipo_votacao == 4 else _(
                'Matéria não votada')
            resultado_observacao = ''

        voto_nominal = []
        if o.tipo_votacao == 2:
            for voto in votos_por_materia[o.id]:
                voto_nominal.append(
                    (voto.parlamentar.nome_parlamentar, voto.voto))

        voto = o._votacao_prefetch[-1] if o._votacao_prefetch else None
        if voto:
            voto_sim = voto.numero_votos_sim
            voto_nao = voto.numero_votos_nao
            voto_abstencoes = voto.numero_abstencoes
        else:
            voto_sim = " Não Informado"
            voto_nao = " Não Informado"
            voto_abstencoes = " Não Informado"

        met = o.materia._met_prefetch
        materia_em_tramitacao = met[0] if met else None
        numeracao = o.materia._numeracao_prefetch
        materias_ordem.append({
            'ementa': o.materia.ementa,
            'ementa_observacao': o.observacao,
            'titulo': o.materia,
            'numero': o.numero_ordem,
            'turno': turno_na_sessao(o.materia, data_sessao) or None,
            'situacao': materia_em_tramitacao.tramitacao.status if materia_em_tramitacao else _("Não informada"),
            'resultado': resultado,
            'resultado_observacao': resultado_observacao,
            'autor': [str(x.autor) for x in o.materia._autoria_prefetch],
            'numero_protocolo': o.materia.numero_protocolo,
            'numero_processo': numeracao[-1] if numeracao else None,
            'tipo_votacao': o.TIPO_VOTACAO_CHOICES[o.tipo_votacao],
            'voto_sim': voto_sim,
            'voto_nao': voto_nao,
            'voto_abstencoes': voto_abstencoes,
            'voto_nominal': voto_nominal,
            'observacao': o.observacao
        })

    return {'materias_ordem': materias_ordem}


def get_oradores_ordemdia(sessao_plenaria):
    oradores = []

    oradores_ordem_dia = OradorOrdemDia.objects.filter(
        sessao_plenaria_id=sessao_plenaria.id
    ).select_related('parlamentar').prefetch_related(
        prefetch_filiacao()).order_by('numero_ordem')

    for orador in oradores_ordem_dia:
        numero_ordem = orador.numero_ordem
        url_discurso = orador.url_discurso
        observacao = orador.observacao
        parlamentar = orador.parlamentar
        o = {
            'numero_ordem': numero_ordem,
            'url_discurso': url_discurso,
            'parlamentar': parlamentar,
            'observacao': observacao
        }
        oradores.append(o)

    context = {'oradores_ordemdia': oradores}
    return context


def get_oradores_explicacoes_pessoais(sessao_plenaria):
    oradores_explicacoes = []
    for orador in Orador.objects.filter(
            sessao_plenaria_id=sessao_plenaria.id).select_related(
            'parlamentar').prefetch_related(
            prefetch_filiacao()).order_by('numero_ordem'):
        parlamentar = orador.parlamentar
        # Antes era Filiacao...last() (a filiação mais antiga, dado o
        # ordering decrescente por data), enquanto o PDF usava .first().
        # Unifica no critério já usado pelas listas de presença: o partido
        # vigente na data da sessão.
        sigla = filiacao_data(parlamentar, sessao_plenaria.data_inicio)
        observacao = orador.observacao
        url_discurso = orador.url_discurso

        oradores = {
            'numero_ordem': orador.numero_ordem,
            'parlamentar': parlamentar,
            'sgl_partido': sigla,
            'observacao': observacao,
            'url_discurso': url_discurso
        }
        oradores_explicacoes.append(oradores)
    context = {'oradores_explicacoes': oradores_explicacoes}
    return context


def get_ocorrencias_da_sessao(sessao_plenaria):
    ocorrencias_sessao = OcorrenciaSessao.objects.filter(
        sessao_plenaria_id=sessao_plenaria.id)
    context = {'ocorrencias_da_sessao': ocorrencias_sessao}
    return context


def get_consideracoes_finais(sessao_plenaria):
    consideracoes_finais = ConsideracoesFinais.objects.filter(
        sessao_plenaria_id=sessao_plenaria.id)
    context = {'consideracoes_finais': consideracoes_finais}
    return context


def get_votos_nominais(sessao_plenaria_id, model, campo):
    """Blocos de votação nominal de uma seção, em 3 queries em vez de 2 por matéria.

    Replica `VotoParlamentar.objects.filter(votacao__in=registro).order_by('parlamentar')`:
    a query dos votos é ordenada globalmente por parlamentar e o agrupamento
    preserva essa ordem dentro de cada matéria.
    """
    materias = list(model.objects.filter(
        sessao_plenaria_id=sessao_plenaria_id, tipo_votacao=2
    ).select_related('materia__tipo').order_by('numero_ordem'))

    votos_por_materia = defaultdict(list)
    if materias:
        registro_para_materia = {
            r.id: getattr(r, '%s_id' % campo)
            for r in RegistroVotacao.objects.filter(
                **{'%s_id__in' % campo: [m.id for m in materias]})
        }
        if registro_para_materia:
            for vp in VotoParlamentar.objects.filter(
                    votacao_id__in=registro_para_materia).select_related(
                    'parlamentar').order_by('parlamentar'):
                votos_por_materia[registro_para_materia[vp.votacao_id]].append(vp)

    return [{'titulo': m.materia, 'votos': votos_por_materia[m.id]}
            for m in materias]


class ResumoView(DetailView):
    template_name = 'sessao/resumo.html'
    model = SessaoPlenaria
    logger = logging.getLogger(__name__)

    def get_queryset(self):
        return restringe_sessoes_visiveis(
            SessaoPlenaria.objects.all(), self.request.user)

    def get_context(self, *args, **kwargs):
        self.object = self.get_object()
        context = self.get_context_data(object=self.object)

        # Votos de Votação Nominal de Matérias Expediente
        context.update({'votos_nominais_materia_expediente': get_votos_nominais(
            self.object.id, ExpedienteMateria, 'expediente')})

        # =====================================================================
        # Identificação Básica
        context.update(get_identificacao_basica(self.object))
        # =====================================================================
        # Conteúdo Multimídia
        context.update(get_conteudo_multimidia(self.object))
        # =====================================================================
        # Mesa Diretora
        context.update(get_mesa_diretora(self.object))
        # =====================================================================
        # Presença Sessão
        context.update(get_presenca_sessao(self.object))
        # =====================================================================
        # Correspondências
        context.update(get_correspondencias(self.object, self.request.user))
        # =====================================================================
        # Expedientes
        context.update(get_expedientes(self.object))
        # =====================================================================
        # Matérias Expediente
        context.update(get_materias_expediente(self.object))
        # =====================================================================
        # Oradores Expediente
        context.update(get_oradores_expediente(self.object))
        # =====================================================================
        # Presença Ordem do Dia
        context.update(get_presenca_ordem_do_dia(self.object))
        # =====================================================================
        # Assinaturas
        context.update(get_assinaturas(
            self.object,
            mesa=context['mesa'],
            presenca_ordem=context['presenca_ordem']))
        # =====================================================================
        # Matérias Ordem do Dia
        # Votos de Votação Nominal de Matérias Ordem do Dia
        context.update({'votos_nominais_materia_ordem_dia': get_votos_nominais(
            self.object.id, OrdemDia, 'ordem')})

        context.update(get_materias_ordem_do_dia(self.object))
        # =====================================================================
        # Oradores Ordem do Dia
        context.update(get_oradores_ordemdia(self.object))
        # =====================================================================
        # Oradores nas Explicações Pessoais
        context.update(get_oradores_explicacoes_pessoais(self.object))
        # =====================================================================
        # Ocorrẽncias da Sessão
        context.update(get_ocorrencias_da_sessao(self.object))
        # =====================================================================
        # Consideracoes Finais da Sessão
        context.update(get_consideracoes_finais(self.object))
        # =====================================================================
        # Indica a ordem com a qual o template será renderizado
        dict_ord_template = {
            'cont_mult': 'conteudo_multimidia.html',
            'correspondencia': 'correspondencias.html',
            'exp': 'expedientes.html',
            'id_basica': 'identificacao_basica.html',
            'lista_p': 'lista_presenca_sessao.html',
            'lista_p_o_d': 'lista_presenca_ordem_dia.html',
            'mat_exp': 'materias_expediente.html',
            'v_n_mat_exp': 'votos_nominais_materias_expediente.html',
            'mat_o_d': 'materias_ordem_dia.html',
            'v_n_mat_o_d': 'votos_nominais_materias_ordem_dia.html',
            'mesa_d': 'mesa_diretora.html',
            'oradores_exped': 'oradores_expediente.html',
            'oradores_o_d': 'oradores_ordemdia.html',
            'oradores_expli': 'oradores_explicacoes.html',
            'ocorr_sessao': 'ocorrencias_da_sessao.html',
            'cons_finais': 'consideracoes_finais.html'
        }

        ordenacao = ResumoOrdenacao.objects.get_or_create()[0]
        try:
            context.update({
                'primeiro_ordenacao': dict_ord_template[ordenacao.primeiro],
                'segundo_ordenacao': dict_ord_template[ordenacao.segundo],
                'terceiro_ordenacao': dict_ord_template[ordenacao.terceiro],
                'quarto_ordenacao': dict_ord_template[ordenacao.quarto],
                'quinto_ordenacao': dict_ord_template[ordenacao.quinto],
                'sexto_ordenacao': dict_ord_template[ordenacao.sexto],
                'setimo_ordenacao': dict_ord_template[ordenacao.setimo],
                'oitavo_ordenacao': dict_ord_template[ordenacao.oitavo],
                'nono_ordenacao': dict_ord_template[ordenacao.nono],
                'decimo_ordenacao': dict_ord_template[ordenacao.decimo],
                'decimo_primeiro_ordenacao': dict_ord_template[ordenacao.decimo_primeiro],
                'decimo_segundo_ordenacao': dict_ord_template[ordenacao.decimo_segundo],
                'decimo_terceiro_ordenacao': dict_ord_template[ordenacao.decimo_terceiro],
                'decimo_quarto_ordenacao': dict_ord_template[ordenacao.decimo_quarto],
                'decimo_quinto_ordenacao': dict_ord_template[ordenacao.decimo_quinto],
                'decimo_sexto_ordenacao': dict_ord_template[ordenacao.decimo_sexto]
            })
        except KeyError as e:
            self.logger.error("KeyError: " + str(e) + ". Erro ao tentar utilizar "
                                                      "configuração de ordenação. Utilizando ordenação padrão.")
            context.update({
                'primeiro_ordenacao': 'identificacao_basica.html',
                'segundo_ordenacao': 'conteudo_multimidia.html',
                'terceiro_ordenacao': 'mesa_diretora.html',
                'quarto_ordenacao': 'lista_presenca_sessao.html',
                'quinto_ordenacao': 'correspondencias.html',
                'sexto_ordenacao': 'expedientes.html',
                'setimo_ordenacao': 'materias_expediente.html',
                'oitavo_ordenacao': 'votos_nominais_materias_expediente.html',
                'nono_ordenacao': 'oradores_expediente.html',
                'decimo_ordenacao': 'lista_presenca_ordem_dia.html',
                'decimo_primeiro_ordenacao': 'materias_ordem_dia.html',
                'decimo_segundo_ordenacao': 'votos_nominais_materias_ordem_dia.html',
                'decimo_terceiro_ordenacao': 'oradores_ordemdia.html',
                'decimo_quarto_ordenacao': 'oradores_explicacoes.html',
                'decimo_quinto_ordenacao': 'ocorrencias_da_sessao.html',
                'decimo_sexto_ordenacao': 'consideracoes_finais.html'
            })

        sessao = context['object']
        tipo_sessao = sessao.tipo
        if tipo_sessao.nome == "Solene":
            context.update(
                {'subnav_template_name': 'sessao/subnav-solene.yaml'})
        return context

    def get(self, request, *args, **kwargs):
        context = self.get_context()
        return self.render_to_response(context)


class ResumoAtaView(ResumoView):
    template_name = 'sessao/resumo_ata.html'
    logger = logging.getLogger(__name__)


class ExpedienteView(FormMixin, DetailView):
    template_name = 'sessao/expediente.html'
    form_class = ExpedienteForm
    model = SessaoPlenaria

    logger = logging.getLogger(__name__)

    def get_context_data(self, **kwargs):
        context = FormMixin.get_context_data(self, **kwargs)
        context['title'] = format_html(
            '{} <small>({})</small>', _('Expediente Diversos'), self.object)
        sessao = context['object']
        tipo_sessao = sessao.tipo
        if tipo_sessao.nome == "Solene":
            context.update(
                {'subnav_template_name': 'sessao/subnav-solene.yaml'})
        return context

    @method_decorator(permission_required('sessao.add_expedientesessao'))
    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form = ExpedienteForm(request.POST)
        username = request.user.username

        if 'apagar-expediente' in request.POST:
            ExpedienteSessao.objects.filter(
                sessao_plenaria_id=self.object.id).delete()
            self.logger.info(
                'user=' + username + '. ExpedienteSessao de sessao_plenaria_id={} deletado.'.format(self.object.id))
            return self.form_valid(form)

        if form.is_valid():
            list_tipo = request.POST.getlist('tipo')
            list_conteudo = request.POST.getlist('conteudo')

            for tipo, conteudo in zip(list_tipo, list_conteudo):
                ExpedienteSessao.objects.filter(
                    sessao_plenaria_id=self.object.id,
                    tipo_id=tipo).delete()

                expediente = ExpedienteSessao()
                expediente.sessao_plenaria_id = self.object.id
                expediente.tipo_id = tipo
                expediente.conteudo = conteudo
                expediente.save()

                msg = _('Registro salvo com sucesso')
                messages.add_message(self.request, messages.SUCCESS, msg)
                self.logger.info(
                    'user=' + username +
                    '. ExpedienteSessao(sessao_plenaria_id={} e tipo_id={}) salvo com sucesso.'
                    .format(self.object.id, tipo))

            return self.form_valid(form)
        else:
            self.logger.error(
                "user=" + username + ". Erro ao salvar registro (sessao_plenaria_id={}).".format(self.object.id))
            msg = _('Erro ao salvar ExpedienteSessao')
            messages.add_message(self.request, messages.SUCCESS, msg)
            return self.form_invalid(form)

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        context = self.get_context_data(object=self.object)
        tipos = TipoExpediente.objects.all().order_by('ordenacao', 'nome')
        expedientes_sessao = ExpedienteSessao.objects.filter(
            sessao_plenaria_id=self.object.id).order_by('tipo__ordenacao', 'tipo__nome')

        expedientes_salvos = [e.tipo.id for e in expedientes_sessao]

        tipos_null = TipoExpediente.objects.all().exclude(
            id__in=expedientes_salvos).order_by('ordenacao', 'nome')

        expedientes = []
        for e, t in zip(expedientes_sessao, tipos):
            expedientes.append({'tipo': e.tipo,
                                'conteudo': e.conteudo
                                })
        context.update({'expedientes': expedientes})

        for e in tipos_null:
            expedientes.append({'tipo': e,
                                'conteudo': ''
                                })

        context.update({'expedientes': expedientes})
        return self.render_to_response(context)

    def get_success_url(self):
        pk = self.kwargs['pk']
        return reverse('sapl.sessao:expediente', kwargs={'pk': pk})


class OcorrenciaSessaoView(FormMixin, DetailView):
    template_name = 'sessao/ocorrencias_da_sessao.html'
    form_class = OcorrenciaSessaoForm
    model = SessaoPlenaria

    logger = logging.getLogger(__name__)

    def get_context_data(self, **kwargs):
        context = FormMixin.get_context_data(self, **kwargs)
        context['title'] = format_html(
            'Ocorrências da Sessão <small>({})</small>', self.object)
        sessao = context['object']
        tipo_sessao = sessao.tipo
        if tipo_sessao.nome == "Solene":
            context.update(
                {'subnav_template_name': 'sessao/subnav-solene.yaml'})
        return context

    def delete(self):
        OcorrenciaSessao.objects.filter(sessao_plenaria=self.object).delete()

        username = self.request.user.username
        self.logger.info('user=' + username + '. OcorrenciaSessao com SessaoPlenaria de id={} deletada.'
                         .format(self.object.id))

        msg = _('Registro deletado com sucesso')
        messages.add_message(self.request, messages.SUCCESS, msg)

    def save(self, form):
        conteudo = form.cleaned_data['conteudo']

        OcorrenciaSessao.objects.filter(sessao_plenaria=self.object).delete()

        ocorrencia = OcorrenciaSessao()
        ocorrencia.sessao_plenaria_id = self.object.id
        ocorrencia.conteudo = conteudo
        ocorrencia.save()

        msg = _('Registro salvo com sucesso')
        messages.add_message(self.request, messages.SUCCESS, msg)

        username = self.request.user.username
        self.logger.info(
            'user=' + username + '. OcorrenciaSessao de sessao_plenaria_id={} atualizada com sucesso.'.format(
                self.object.id))

    @method_decorator(permission_required('sessao.add_ocorrenciasessao'))
    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form = OcorrenciaSessaoForm(request.POST)

        if not form.is_valid():
            return self.form_invalid(form)

        if request.POST.get('delete'):
            self.delete()

        elif request.POST.get('save'):
            self.save(form)

        return self.form_valid(form)

    def get_success_url(self):
        pk = self.kwargs['pk']
        return reverse('sapl.sessao:ocorrencia_sessao', kwargs={'pk': pk})


class ConsideracoesFinaisView(FormMixin, DetailView):
    template_name = 'sessao/consideracoes_finais.html'
    form_class = OcorrenciaSessaoForm
    model = SessaoPlenaria

    logger = logging.getLogger(__name__)

    def get_context_data(self, **kwargs):
        context = FormMixin.get_context_data(self, **kwargs)
        context['title'] = format_html(
            'Considerações Finais <small>({})</small>', self.object)
        sessao = context['object']
        tipo_sessao = sessao.tipo
        if tipo_sessao.nome == "Solene":
            context.update(
                {'subnav_template_name': 'sessao/subnav-solene.yaml'})
        return context

    def delete(self):
        ConsideracoesFinais.objects.filter(
            sessao_plenaria=self.object).delete()

        username = self.request.user.username
        self.logger.info('user=' + username + '. ConsideracoesFinais com SessaoPlenaria de id={} deletada.'
                         .format(self.object.id))

        msg = _('Registro deletado com sucesso')
        messages.add_message(self.request, messages.SUCCESS, msg)

    def save(self, form):
        conteudo = form.cleaned_data['conteudo']

        ConsideracoesFinais.objects.filter(
            sessao_plenaria=self.object).delete()

        consideracao = ConsideracoesFinais()
        consideracao.sessao_plenaria_id = self.object.id
        consideracao.conteudo = conteudo
        consideracao.save()

        msg = _('Registro salvo com sucesso')
        messages.add_message(self.request, messages.SUCCESS, msg)

        username = self.request.user.username
        self.logger.info(
            'user=' + username + '. consideracoesFinais de sessao_plenaria_id={} atualizada com sucesso.'.format(
                self.object.id))

    @method_decorator(permission_required('sessao.add_consideracoesfinais'))
    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form = OcorrenciaSessaoForm(request.POST)

        if not form.is_valid():
            return self.form_invalid(form)

        if request.POST.get('delete'):
            self.delete()

        elif request.POST.get('save'):
            self.save(form)

        return self.form_valid(form)

    def get_success_url(self):
        pk = self.kwargs['pk']
        return reverse('sapl.sessao:consideracoes_finais', kwargs={'pk': pk})


class VotacaoEditView(SessaoPermissionMixin):
    '''
        Votação Simbólica e Secreta
    '''

    template_name = 'sessao/votacao/votacao_edit.html'

    def post(self, request, *args, **kwargs):

        self.object = self.get_object()
        form = VotacaoEditForm(request.POST)

        materia_id = kwargs['mid']
        ordem_id = kwargs['oid']

        if (int(request.POST['anular_votacao']) == 1):
            RegistroVotacao.objects.filter(ordem_id=ordem_id).delete()

            ordem = OrdemDia.objects.get(id=ordem_id)
            ordem.votacao_aberta = False
            ordem.resultado = ''
            ordem.save()

        return self.form_valid(form)

    def get(self, request, *args, **kwargs):
        context = {}

        url = request.get_full_path()

        if "votacao/simbolica" in url:
            titulo = _("Votação Simbólica")
        elif "votacao/secreta" in url:
            titulo = _("Votação Secreta")
        else:
            titulo = _("Não definida")

        materia_id = kwargs['mid']
        ordem_id = kwargs['oid']

        ordem = OrdemDia.objects.get(id=ordem_id)

        materia = {'materia': ordem.materia, 'ementa': ordem.materia.ementa}
        context.update({'materia': materia})

        votacao = RegistroVotacao.objects.filter(materia_id=materia_id,
                                                 ordem_id=ordem_id).last()
        votacao_existente = {'observacao': sub(
            '&nbsp;', ' ', strip_tags(votacao.observacao)),
            'resultado': votacao.tipo_resultado_votacao.nome,
            'tipo_resultado':
                votacao.tipo_resultado_votacao_id}
        context.update({'votacao_titulo': titulo,
                        'votacao': votacao_existente,
                        'tipos': self.get_tipos_votacao()})

        return self.render_to_response(context)

    def get_tipos_votacao(self):
        for tipo in TipoResultadoVotacao.objects.all():
            yield tipo

    def get_success_url(self):
        page = ''
        if 'page' in self.request.GET:
            page = '?page={}'.format(self.request.GET['page'])

        pk = self.kwargs['pk']
        return reverse('sapl.sessao:ordemdia_list',
                       kwargs={'pk': pk}) + page


def _check_sessao_permission(user):
    from sapl.painel.views import check_permission_mesa
    return check_permission_mesa(user)


@never_cache
@user_passes_test(_check_sessao_permission)
def votacao_nominal_v2_view(request, pk):
    """
    Shell da página Vue de votação nominal. tipos_resultado nunca vem do
    broadcast do painel (build_dados_painel() não o inclui) — renderizado
    aqui, uma vez, no contexto inicial, e lido pelo Vue no mount (ver GAP
    3 do plano de merge). A rota anterior era um TemplateView puro, sem
    nenhuma checagem de permissão — fechado aqui, mesmo padrão de
    sapl.painel.views.check_permission.
    """
    # Como nominal.html no 3.1.x (N-1a): sem nominal aberta a tela não
    # abre. Sem isso ela mostrava "em aberto" com os selects, ou a última
    # matéria votada como se estivesse aberta.
    ordem = OrdemDia.objects.filter(sessao_plenaria_id=pk, votacao_aberta=True).last()
    expediente = ExpedienteMateria.objects.filter(
        sessao_plenaria_id=pk, votacao_aberta=True).last()
    aberta = ordem or expediente
    if not aberta or aberta.tipo_votacao != 2:
        messages.add_message(
            request, messages.ERROR,
            _('Não há matéria com votação nominal aberta nesta sessão.'))
        lista = 'sapl.sessao:expedientemateria_list' if (expediente and not ordem) \
            else 'sapl.sessao:ordemdia_list'
        return HttpResponseRedirect(reverse(lista, kwargs={'pk': pk}))

    context = {
        'pk': pk,
        'tipos_resultado': list(TipoResultadoVotacao.objects.all().values('id', 'nome')),
    }
    return render(request, 'sessao/votacao/votacao_v2.html', context)


@never_cache
@user_passes_test(_check_sessao_permission)
def votacao_simbolica_v2_view(request, pk, oid, mid, fase='ordem'):
    """
    Shell da página Vue de votação simbólica — mesmo racional de
    votacao_nominal_v2_view acima. Uma só view/template pra Ordem do Dia e
    Expediente (mesma unificação do Nominal); `fase` só afeta qual tabela
    de presença conta ('ordem' -> PresencaOrdemDia, 'expediente' ->
    SessaoPlenariaPresenca — mesmo par usado em sessao_votacao() e
    get_presentes()). total_presentes/total_votantes seguem o mesmo
    cálculo de VotacaoView.get()/VotacaoExpedienteView.get() (contagem de
    presentes ativos/inativos) — não vêm de build_dados_painel(), cujo
    num_presentes reflete a etapa como um todo, não necessariamente a
    mesma contagem "com/sem presidente" que esta tela usa.
    """
    presenca_model = PresencaOrdemDia if fase == 'ordem' else SessaoPlenariaPresenca
    presentes_id = [
        presente.parlamentar_id for presente in presenca_model.objects.filter(
            sessao_plenaria_id=pk)
    ]
    total_presentes = len(presentes_id)
    total_votantes = Parlamentar.objects.filter(
        id__in=presentes_id, ativo=True).count()

    # A contagem já enviada ao telão volta para o formulário: recarregar a
    # tela não pode zerar o que o telão mostra na próxima tecla.
    item_model = OrdemDia if fase == 'ordem' else ExpedienteMateria
    item = item_model.objects.filter(pk=oid, sessao_plenaria_id=pk).first()
    rodada = rodada_aberta(item) if item else None
    parcial = {
        'votos_sim': (rodada and rodada.parcial_sim) or 0,
        'votos_nao': (rodada and rodada.parcial_nao) or 0,
        'abstencoes': (rodada and rodada.parcial_abstencoes) or 0,
    }

    context = {
        'pk': pk,
        'oid': oid,
        'mid': mid,
        'fase': fase,
        'total_presentes': total_presentes,
        'total_votantes': total_votantes,
        'parcial': parcial,
        'tipos_resultado': list(TipoResultadoVotacao.objects.all().values('id', 'nome')),
    }
    return render(request, 'sessao/votacao/votacao_simbolica_v2.html', context)


class VotacaoView(SessaoPermissionMixin):
    """
        Votação Simbólica e Secreta
    """

    template_name = 'sessao/votacao/votacao.html'
    form_class = VotacaoForm

    logger = logging.getLogger(__name__)

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        context = self.get_context_data(object=self.object)
        url = request.get_full_path()

        # TODO: HACK, VERIFICAR MELHOR FORMA DE FAZER ISSO
        if "votacao/simbolica" in url:
            titulo = _("Votação Simbólica")
        elif "votacao/secreta" in url:
            titulo = _("Votação Secreta")
        else:
            titulo = _("Não definida")

        ordem_id = kwargs['oid']
        ordem = OrdemDia.objects.get(id=ordem_id)

        presentes_id = [
            presente.parlamentar.id for presente in PresencaOrdemDia.objects.filter(
                sessao_plenaria_id=self.kwargs['pk']
            )
        ]
        qtde_presentes = len(presentes_id)

        presenca_ativos = Parlamentar.objects.filter(
            id__in=presentes_id, ativo=True
        )
        qtde_ativos = len(presenca_ativos)

        materia = {'materia': ordem.materia, 'ementa': ordem.materia.ementa}
        context.update({'votacao_titulo': titulo,
                        'materia': materia,
                        'total_presentes': qtde_presentes,
                        'total_votantes': qtde_ativos})

        return self.render_to_response(context)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()

        # Branch JSON usada pela página Vue de votação simbólica — gated
        # em content_type pra não afetar em nada os posts HTML normais
        # (votacaosecreta e votacaosimbolicabloco, que também passam por
        # esta view e nunca mandam application/json).
        wants_json = request.content_type == 'application/json'
        if wants_json:
            try:
                body = json.loads(request.body)
            except json.JSONDecodeError:
                return JsonResponse({"ok": False, "message": "JSON inválido."}, status=400)
            post_data = QueryDict('', mutable=True)
            post_data.update({k: str(v) for k, v in body.items()})
        else:
            post_data = request.POST

        form = VotacaoForm(post_data)
        context = self.get_context_data(object=self.object)
        url = request.get_full_path()

        # ====================================================
        if "votacao/simbolica" in url:
            titulo = _("Votação Simbólica")
        elif "votacao/secreta" in url:
            titulo = _("Votação Secreta")
        else:
            titulo = _("Não definida")

        ordem_id = kwargs['oid']
        ordem = OrdemDia.objects.get(id=ordem_id)

        presentes_id = [
            presente.parlamentar.id for presente in PresencaOrdemDia.objects.filter(
                sessao_plenaria_id=self.kwargs['pk']
            )
        ]
        qtde_presentes = len(presentes_id)

        presenca_ativos = Parlamentar.objects.filter(
            id__in=presentes_id, ativo=True
        )
        qtde_ativos = len(presenca_ativos)

        materia = {'materia': ordem.materia, 'ementa': ordem.materia.ementa}
        context.update({'votacao_titulo': titulo,
                        'materia': materia,
                        'total_presentes': qtde_presentes,
                        'total_votantes': qtde_ativos})
        context.update({'form': form})
        # ====================================================

        if 'cancelar-votacao' in post_data:
            ordem.votacao_aberta = False
            ordem.save()
            # Faltava aqui: fechar/cancelar a votação nunca notificava o
            # painel via WebSocket, só no próximo poll (ver plano de merge).
            broadcast_dados_painel(request, self.kwargs['pk'])
            if wants_json:
                return JsonResponse({"ok": True, "redirect_url": self.get_success_url()})
            return self.form_valid(form)

        if form.is_valid():
            materia_id = kwargs['mid']
            ordem_id = kwargs['oid']

            qtde_votos = (int(post_data['votos_sim']) +
                          int(post_data['votos_nao']) +
                          int(post_data['abstencoes']))

            if (int(post_data['voto_presidente']) == 0):
                qtde_ativos -= 1

            if qtde_votos != qtde_ativos:
                msg = _(
                    'O total de votos não corresponde com a quantidade de votantes!')
                if wants_json:
                    return JsonResponse({"ok": False, "message": str(msg)}, status=400)
                messages.add_message(request, messages.ERROR, msg)
                return self.render_to_response(context)
            else:
                try:
                    votacao = RegistroVotacao()
                    votacao.numero_votos_sim = int(post_data['votos_sim'])
                    votacao.numero_votos_nao = int(post_data['votos_nao'])
                    votacao.numero_abstencoes = int(post_data['abstencoes'])
                    votacao.observacao = post_data['observacao']
                    votacao.materia_id = materia_id
                    votacao.ordem_id = ordem_id
                    votacao.tipo_resultado_votacao_id = int(
                        post_data['resultado_votacao'])
                    votacao.user = request.user
                    votacao.ip = get_client_ip(request)
                    votacao.save()
                except Exception as e:
                    username = request.user.username
                    self.logger.error('user=' + username + '. Problemas ao salvar RegistroVotacao da materia de id={} '
                                                           'e da ordem de id={}. '.format(materia_id, ordem_id) + str(
                        e))
                    if wants_json:
                        return JsonResponse({"ok": False, "message": "Erro ao salvar o registro de votação."},
                                            status=400)
                    return self.form_invalid(form)
                else:
                    ordem = OrdemDia.objects.get(id=ordem_id)
                    resultado = TipoResultadoVotacao.objects.get(
                        id=post_data['resultado_votacao'])
                    ordem.resultado = resultado.nome
                    ordem.votacao_aberta = False
                    ordem.save()
                    # Idem: fechar a votação com resultado nunca notificava
                    # o painel via WebSocket.
                    broadcast_dados_painel(request, self.kwargs['pk'])

                if wants_json:
                    return JsonResponse({"ok": True, "redirect_url": self.get_success_url()})
                return self.form_valid(form)
        else:
            if wants_json:
                errors = {f: e[0] for f, e in form.errors.items()}
                return JsonResponse({"ok": False, "message": "Formulário inválido.", "errors": errors}, status=400)
            return self.render_to_response(context)

    def get_tipos_votacao(self):
        for tipo in TipoResultadoVotacao.objects.all():
            yield tipo

    def get_success_url(self):
        page = ''
        if 'page' in self.request.GET:
            page = '?page={}'.format(self.request.GET['page'])

        pk = self.kwargs['pk']
        return reverse('sapl.sessao:ordemdia_list',
                       kwargs={'pk': pk}) + page + "#id{}".format(self.kwargs['mid'])


def fechar_votacao_materia(materia, user=None, canal=Canal.MESA_HTTP,
                           motivo=''):
    """
    Cancela a votação em curso ou anula a já registrada: a rodada fica
    cancelada/anulada (com a trilha de eventos) e os votos e o registro do
    item são apagados.
    """
    anular_ou_cancelar(materia, user=user, canal=canal, motivo=motivo)
    if type(materia) == OrdemDia:
        RegistroVotacao.objects.filter(ordem=materia).delete()
        VotoParlamentar.objects.filter(ordem=materia).delete()

    elif type(materia) == ExpedienteMateria:
        RegistroVotacao.objects.filter(expediente=materia).delete()
        VotoParlamentar.objects.filter(expediente=materia).delete()

    if materia.resultado:
        materia.resultado = ''
    materia.votacao_aberta = False
    materia.registro_aberto = False
    materia.save()


class VotacaoNominalEditAbstract(SessaoPermissionMixin):
    template_name = 'sessao/votacao/nominal_edit.html'

    logger = logging.getLogger(__name__)

    def get(self, request, *args, **kwargs):
        context = {}
        username = request.user.username

        if self.ordem:
            ordem_id = kwargs['oid']

            ordem = OrdemDia.objects.filter(id=ordem_id).last()
            votacao = RegistroVotacao.objects.filter(ordem_id=ordem_id).last()

            if not ordem or not votacao:
                self.logger.error(
                    'user=' + username + '. Objeto OrdemDia com id={} ou RegistroVotacao de OrdemDia não existe.'.format(
                        ordem_id))
                raise Http404()

            materia = ordem.materia
            ementa = ordem.materia.ementa

        elif self.expediente:
            expediente_id = kwargs['oid']

            expediente = ExpedienteMateria.objects.filter(
                id=expediente_id).last()
            votacao = RegistroVotacao.objects.filter(
                expediente_id=expediente_id).last()

            if not expediente or not votacao:
                self.logger.error('user=' + username + '. Objeto ExpedienteMateria com id={} ou RegistroVotacao de ' +
                                  'ExpedienteMateria não existe.'.format(expediente_id))
                raise Http404()

            materia = expediente.materia
            ementa = expediente.materia.ementa

        votos = VotoParlamentar.objects.filter(votacao_id=votacao.id)

        list_votos = []
        for v in votos:
            parlamentar = Parlamentar.objects.get(id=v.parlamentar_id)
            list_votos.append({'parlamentar': parlamentar, 'voto': v.voto})

        context.update({'votos': list_votos})

        materia = {'materia': materia,
                   'ementa': sub(
                       '&nbsp;', ' ', strip_tags(ementa))}
        context.update({'materia': materia})

        votosSim = votosNao = abstencoes = naoRegistrados = 0
        for v in votos:
            if v.voto == 'Sim':
                votosSim += 1
            elif v.voto == 'Não':
                votosNao += 1
            elif v.voto == 'Abstenção':
                abstencoes += 1
            elif v.voto == 'Não Votou':
                naoRegistrados += 1

        list_contagem = {'votosSim': votosSim, 'votosNao': votosNao, 'abstencoes': abstencoes,
                         'naoRegistrados': naoRegistrados}

        context.update({'contagem': list_contagem})

        votacao_existente = {'observacao': sub(
            '&nbsp;', ' ', strip_tags(votacao.observacao)),
            'resultado': votacao.tipo_resultado_votacao.nome,
            'tipo_resultado':
                votacao.tipo_resultado_votacao_id}
        context.update({'votacao': votacao_existente,
                        'tipos': self.get_tipos_votacao()})

        return self.render_to_response(context)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form = VotacaoEditForm(request.POST)
        username = request.user.username

        if self.ordem:
            ordem_id = kwargs['oid']

            try:
                materia_votacao = OrdemDia.objects.get(id=ordem_id)
            except ObjectDoesNotExist:
                self.logger.error(
                    'user=' + username + '. Objeto OrdemDia com id={} não existe.'.format(ordem_id))
                raise Http404()

        elif self.expediente:
            expediente_id = kwargs['oid']

            try:
                materia_votacao = ExpedienteMateria.objects.get(
                    id=expediente_id)
            except ObjectDoesNotExist:
                self.logger.error(
                    'user=' + username + '. Objeto ExpedienteMateria com id={} não existe.'.format(expediente_id))
                raise Http404()

        if (int(request.POST['anular_votacao']) == 1):
            fechar_votacao_materia(materia_votacao, user=request.user)

        return self.form_valid(form)

    def get_tipos_votacao(self):
        for tipo in TipoResultadoVotacao.objects.all():
            yield tipo

    def get_success_url(self):
        page = ''
        if 'page' in self.request.GET:
            page = '?page={}'.format(self.request.GET['page'])

        pk = self.kwargs['pk']

        if self.ordem:
            return reverse(
                'sapl.sessao:ordemdia_list',
                kwargs={'pk': pk}
            ) + page + "#id{}".format(self.kwargs['mid'])
        elif self.expediente:
            return reverse(
                'sapl.sessao:expedientemateria_list',
                kwargs={'pk': pk}
            ) + page + "#id{}".format(self.kwargs['mid'])


class VotacaoNominalEditView(VotacaoNominalEditAbstract):
    ordem = True
    expediente = False


class VotacaoNominalExpedienteEditView(VotacaoNominalEditAbstract):
    expediente = True
    ordem = False


class RegistroVotacaoTransparenciaMixin:
    # 'ordem' ou 'expediente'; se None, vem de ?materia=ordem|expediente
    materia_votacao = None

    def get_registro_votacao(self):
        """
        A última votação registrada da matéria da ordem do dia ou do
        expediente, se a sessão for visível. Enquanto a votação não termina,
        não há registro: 404. Sem essa checagem, o filtro votacao=None dos
        votos nominais pegaria os votos ainda não apurados de todas as
        votações abertas.
        """
        materia_votacao = self.materia_votacao or self.request.GET.get(
            'materia', None)
        if materia_votacao not in ('ordem', 'expediente'):
            raise Http404()

        votacao = restringe_registros_de_sessoes_visiveis(
            RegistroVotacao.objects.filter(
                **{materia_votacao: self.kwargs['oid']}),
            self.request.user).last()
        if votacao is None:
            raise Http404()
        return votacao


class VotacaoNominalTransparenciaDetailView(RegistroVotacaoTransparenciaMixin,
                                            TemplateView):
    template_name = 'sessao/votacao/nominal_transparencia.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        votacao = self.get_registro_votacao()

        context['votacao'] = votacao

        voto_parlamentar = VotoParlamentar.objects.filter(
            votacao=votacao).order_by('parlamentar__nome_parlamentar')

        context['voto_parlamentar'] = voto_parlamentar

        votacao_existente = {'observacao': sub(
            '&nbsp;', ' ', strip_tags(votacao.observacao)),
            'resultado': votacao.tipo_resultado_votacao.nome,
            'tipo_resultado':
                votacao.tipo_resultado_votacao_id}
        context.update({'resultado_votacao': votacao_existente,
                        'tipos': self.get_tipos_votacao()})

        return context

    def get_tipos_votacao(self):
        for tipo in TipoResultadoVotacao.objects.all():
            yield tipo


class VotacaoNominalExpedienteDetailView(RegistroVotacaoTransparenciaMixin,
                                         DetailView):
    template_name = 'sessao/votacao/nominal_detail.html'
    materia_votacao = 'expediente'

    def get(self, request, *args, **kwargs):
        context = {}

        votacao = self.get_registro_votacao()
        expediente = votacao.expediente
        votos = VotoParlamentar.objects.filter(votacao_id=votacao.id)

        list_votos = []
        for v in votos:
            parlamentar = Parlamentar.objects.get(id=v.parlamentar_id)
            list_votos.append({'parlamentar': parlamentar, 'voto': v.voto})

        context.update({'votos': list_votos})

        materia = {'materia': expediente.materia,
                   'ementa': sub(
                       '&nbsp;', ' ', strip_tags(expediente.materia.ementa))}
        context.update({'materia': materia})

        votacao_existente = {'observacao': sub(
            '&nbsp;', ' ', strip_tags(votacao.observacao)),
            'resultado': votacao.tipo_resultado_votacao.nome,
            'tipo_resultado':
                votacao.tipo_resultado_votacao_id}
        context.update({'votacao': votacao_existente,
                        'tipos': self.get_tipos_votacao()})

        return self.render_to_response(context)

    def get_tipos_votacao(self):
        for tipo in TipoResultadoVotacao.objects.all():
            yield tipo

    def get_success_url(self):
        page = ''
        if 'page' in self.request.GET:
            page = '?page={}'.format(self.request.GET['page'])

        pk = self.kwargs['pk']
        return reverse('sapl.sessao:expedientemateria_list',
                       kwargs={'pk': pk}) + page


class VotacaoSimbolicaTransparenciaDetailView(
        RegistroVotacaoTransparenciaMixin, TemplateView):
    template_name = 'sessao/votacao/simbolica_transparencia.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        votacao = self.get_registro_votacao()

        context['votacao'] = votacao

        registro_votacao = {'numero_votos_sim': votacao.numero_votos_sim,
                            'numero_votos_nao': votacao.numero_votos_nao,
                            'numero_abstencoes': votacao.numero_abstencoes}
        context.update({'registro_votacao': registro_votacao})

        votacao_existente = {'observacao': sub(
            '&nbsp;', ' ', strip_tags(votacao.observacao)),
            'resultado': votacao.tipo_resultado_votacao.nome,
            'tipo_resultado':
                votacao.tipo_resultado_votacao_id}
        context.update({'resultado_votacao': votacao_existente,
                        'tipos': self.get_tipos_votacao()})

        return context

    def get_tipos_votacao(self):
        for tipo in TipoResultadoVotacao.objects.all():
            yield tipo


class VotacaoExpedienteView(SessaoPermissionMixin):
    """
        Votação Simbólica e Secreta
    """

    template_name = 'sessao/votacao/votacao.html'
    form_class = VotacaoForm
    logger = logging.getLogger(__name__)

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        context = self.get_context_data(object=self.object)
        url = request.get_full_path()

        # TODO: HACK, VERIFICAR MELHOR FORMA DE FAZER ISSO
        if "votacao/simbolica" in url:
            titulo = _("Votação Simbólica")
        elif "votacao/secreta" in url:
            titulo = _("Votação Secreta")
        else:
            titulo = _("Não definida")

        expediente_id = kwargs['oid']
        expediente = ExpedienteMateria.objects.get(id=expediente_id)

        presentes_id = [
            presente.parlamentar.id for presente in SessaoPlenariaPresenca.objects.filter(
                sessao_plenaria_id=self.kwargs['pk']
            )
        ]
        qtde_presentes = len(presentes_id)

        presentes_ativos = Parlamentar.objects.filter(
            id__in=presentes_id, ativo=True
        )
        qtde_ativos = len(presentes_ativos)

        materia = {'materia': expediente.materia,
                   'ementa': expediente.materia.ementa}
        context.update({'votacao_titulo': titulo,
                        'materia': materia,
                        'total_presentes': qtde_presentes,
                        'total_votantes': qtde_ativos})

        return self.render_to_response(context)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()

        # Branch JSON usada pela página Vue de votação simbólica (mesma de
        # VotacaoView.post, agora também para Expediente) — gated em
        # content_type pra não afetar os posts HTML normais (secreta e
        # simbólicabloco, que também passam por esta view).
        wants_json = request.content_type == 'application/json'
        if wants_json:
            try:
                body = json.loads(request.body)
            except json.JSONDecodeError:
                return JsonResponse({"ok": False, "message": "JSON inválido."}, status=400)
            post_data = QueryDict('', mutable=True)
            post_data.update({k: str(v) for k, v in body.items()})
        else:
            post_data = request.POST

        form = VotacaoForm(post_data)
        context = self.get_context_data(object=self.object)
        url = request.get_full_path()

        # ====================================================
        if "votacao/simbolica" in url:
            titulo = _("Votação Simbólica")
        elif "votacao/secreta" in url:
            titulo = _("Votação Secreta")
        else:
            titulo = _("Não definida")

        expediente_id = kwargs['oid']
        expediente = ExpedienteMateria.objects.get(id=expediente_id)

        presentes_id = [
            presente.parlamentar.id for presente in SessaoPlenariaPresenca.objects.filter(
                sessao_plenaria_id=self.kwargs['pk']
            )
        ]
        qtde_presentes = len(presentes_id)

        presentes_ativos = Parlamentar.objects.filter(
            id__in=presentes_id, ativo=True
        )
        qtde_ativos = len(presentes_ativos)

        materia = {'materia': expediente.materia,
                   'ementa': expediente.materia.ementa}
        context.update({'votacao_titulo': titulo,
                        'materia': materia,
                        'total_presentes': qtde_presentes,
                        'total_votantes': qtde_ativos})
        context.update({'form': form})
        # ====================================================

        if 'cancelar-votacao' in post_data:
            expediente.votacao_aberta = False
            expediente.save()
            # Mesmo gap de VotacaoView.post: cancelar não notificava o
            # painel via WebSocket, só no próximo poll (removido).
            broadcast_dados_painel(request, self.kwargs['pk'])
            if wants_json:
                return JsonResponse({"ok": True, "redirect_url": self.get_success_url()})
            return self.form_valid(form)

        if form.is_valid():
            materia_id = kwargs['mid']
            expediente_id = kwargs['oid']

            qtde_votos = (int(post_data['votos_sim']) +
                          int(post_data['votos_nao']) +
                          int(post_data['abstencoes']))

            if (int(post_data['voto_presidente']) == 0):
                qtde_ativos -= 1

            if qtde_votos != qtde_ativos:
                msg = _(
                    'O total de votos não corresponde com a quantidade de votantes!')
                if wants_json:
                    return JsonResponse({"ok": False, "message": str(msg)}, status=400)
                messages.add_message(request, messages.ERROR, msg)
                return self.render_to_response(context)
            else:
                try:
                    votacao = RegistroVotacao()
                    votacao.numero_votos_sim = int(post_data['votos_sim'])
                    votacao.numero_votos_nao = int(post_data['votos_nao'])
                    votacao.numero_abstencoes = int(post_data['abstencoes'])
                    votacao.observacao = post_data['observacao']
                    votacao.materia_id = materia_id
                    votacao.expediente_id = expediente_id
                    votacao.tipo_resultado_votacao_id = int(
                        post_data['resultado_votacao'])
                    votacao.user = request.user
                    votacao.ip = get_client_ip(request)
                    votacao.save()
                except Exception as e:
                    username = request.user.username
                    self.logger.error("user=" + username + ". " + str(e))
                    if wants_json:
                        return JsonResponse({"ok": False, "message": "Erro ao salvar o registro de votação."},
                                            status=400)
                    return self.form_invalid(form)
                else:
                    expediente = ExpedienteMateria.objects.get(
                        id=expediente_id)
                    resultado = TipoResultadoVotacao.objects.get(
                        id=post_data['resultado_votacao'])
                    expediente.resultado = resultado.nome
                    expediente.votacao_aberta = False
                    expediente.save()
                    # Idem: fechar com resultado não notificava o painel.
                    broadcast_dados_painel(request, self.kwargs['pk'])

                if wants_json:
                    return JsonResponse({"ok": True, "redirect_url": self.get_success_url()})
                return self.form_valid(form)
        else:
            if wants_json:
                errors = {f: e[0] for f, e in form.errors.items()}
                return JsonResponse({"ok": False, "message": "Formulário inválido.", "errors": errors}, status=400)
            return self.render_to_response(context)

    def get_tipos_votacao(self):
        for tipo in TipoResultadoVotacao.objects.all():
            yield tipo

    def get_success_url(self):
        page = ''
        if 'page' in self.request.GET:
            page = '?page={}'.format(self.request.GET['page'])

        pk = self.kwargs['pk']
        return reverse(
            'sapl.sessao:expedientemateria_list',
            kwargs={'pk': pk}
        ) + page + "#id{}".format(self.kwargs['mid'])


class VotacaoExpedienteEditView(SessaoPermissionMixin):
    """
        Votação Simbólica e Secreta
    """

    template_name = 'sessao/votacao/votacao_edit.html'
    form_class = VotacaoEditForm

    def get_success_url(self):
        page = ''
        if 'page' in self.request.GET:
            page = '?page={}'.format(self.request.GET['page'])

        pk = self.kwargs['pk']
        return reverse(
            'sapl.sessao:expedientemateria_list',
            kwargs={'pk': pk}
        ) + page + "#id{}".format(self.kwargs['mid'])

    def get_tipos_votacao(self):
        for tipo in TipoResultadoVotacao.objects.all():
            yield tipo

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        context = self.get_context_data(object=self.object)

        url = request.get_full_path()

        if "votacao/simbolica" in url:
            titulo = _("Votação Simbólica")
        elif "votacao/secreta" in url:
            titulo = _("Votação Secreta")
        else:
            titulo = _("Não definida")

        materia_id = kwargs['mid']
        expediente_id = kwargs['oid']

        expediente = ExpedienteMateria.objects.get(id=expediente_id)

        materia = {'materia': expediente.materia,
                   'ementa': expediente.materia.ementa}
        context.update({'materia': materia})

        votacao = RegistroVotacao.objects.filter(materia_id=materia_id,
                                                 expediente_id=expediente_id
                                                 ).last()
        votacao_existente = {'observacao': sub(
            '&nbsp;', ' ', strip_tags(votacao.observacao)),
            'resultado': votacao.tipo_resultado_votacao.nome,
            'tipo_resultado':
                votacao.tipo_resultado_votacao_id}
        context.update({'votacao_titulo': titulo,
                        'votacao': votacao_existente})

        return self.render_to_response(context)

    def post(self, request, *args, **kwargs):

        self.object = self.get_object()
        form = VotacaoEditForm(request.POST)

        materia_id = kwargs['mid']
        expediente_id = kwargs['oid']

        if int(request.POST['anular_votacao']) == 1:
            RegistroVotacao.objects.filter(
                expediente_id=expediente_id).delete()
            expediente = ExpedienteMateria.objects.get(id=expediente_id)
            expediente.votacao_aberta = False
            expediente.resultado = ''
            expediente.save()

        return self.form_valid(form)


class SessaoListView(ListView):
    template_name = "sessao/sessao_list.html"
    paginate_by = 10
    model = SessaoPlenaria

    def get_queryset(self):
        return SessaoPlenaria.objects.all().order_by('-data_inicio')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        paginator = context['paginator']
        page_obj = context['page_obj']

        context['page_range'] = make_pagination(
            page_obj.number, paginator.num_pages)
        return context


@method_decorator(ratelimit(key=ratelimit_ip,
                            rate=RATE_LIMITER_RATE,
                            block=True),
                  name='dispatch')
class PautaSessaoView(TemplateView):
    model = SessaoPlenaria
    template_name = "sessao/pauta_inexistente.html"

    def get(self, request, *args, **kwargs):
        sessao = SessaoPlenaria.objects.filter(
            publicar_pauta=True).order_by("-data_inicio").first()

        if not sessao:
            return self.render_to_response({})

        return HttpResponseRedirect(
            reverse('sapl.sessao:pauta_sessao_detail', kwargs={'pk': sessao.pk}))


@method_decorator(ratelimit(key=ratelimit_ip,
                            rate=RATE_LIMITER_RATE,
                            block=True),
                  name='dispatch')
class PautaSessaoDetailView(PautaMultiFormatOutputMixin, DetailView):
    template_name = "sessao/pauta_sessao_detail.html"
    model = SessaoPlenaria

    export_fields = (
        ('id', 'ID'),
        ('periodo', 'Período'),
        ('titulo', 'Matéria'),
        ('autor', 'Autor'),
        ('ementa', 'Ementa'),
        ('situacao', 'Situação')
    )

    def get_queryset(self):
        qs = SessaoPlenaria.objects.all()
        if not self.request.user.is_authenticated:
            qs = qs.filter(publicar_pauta=True)
        return qs

    def hook_autor(self, obj):
        return ','.join(obj['autor'])

    def hook_titulo(self, obj):
        return str(obj['titulo'])

    def hook_situacao(self, obj):
        return str(obj['situacao'])

    def get(self, request, *args, **kwargs):
        from sapl.relatorios.views import relatorio_pauta_sessao_weasy  # Evitar import ciclico

        self.object = self.get_object()
        context = self.get_context_data(object=self.object)

        # =====================================================================
        # Identificação Básica
        abertura = self.object.data_inicio.strftime('%d/%m/%Y')
        encerramento = self.object.data_fim.strftime(
            '%d/%m/%Y') if self.object.data_fim else ""
        hora_inicio = self.object.hora_inicio
        hora_fim = self.object.hora_fim

        context.update({
            'basica': [
                _(f'Tipo de Sessão: {self.object.tipo}'),
                _(f'Abertura: {abertura} - {hora_inicio}'),
                _(f'Encerramento: {encerramento} - {hora_fim}')
            ]
        })
        context.update(get_assinaturas_presidente(self.object))
        # =====================================================================
        # Matérias Expediente
        materias_expediente = []
        for m in ExpedienteMateria.objects \
                .prefetch_related('registrovotacao_set') \
                .select_related("materia", "materia__tipo") \
                .filter(sessao_plenaria_id=self.object.id):
            rv = m.registrovotacao_set.first()
            if rv:
                resultado = rv.tipo_resultado_votacao.nome
                resultado_observacao = rv.observacao
            else:
                resultado = _('Matéria não votada')
                resultado_observacao = _(' ')

            sessao_plenaria = SessaoPlenaria.objects.get(id=self.object.id)
            data_sessao = sessao_plenaria.data_inicio.strftime("%Y-%m-%d ")
            data_hora_sessao = datetime.strptime(
                data_sessao + sessao_plenaria.hora_inicio, "%Y-%m-%d %H:%M")
            data_hora_sessao_utc = pytz.timezone(TIME_ZONE).localize(
                data_hora_sessao).astimezone(pytz.utc)
            ultima_tramitacao = m.materia.tramitacao_set.filter(timestamp__lt=data_hora_sessao_utc).order_by(
                '-data_tramitacao', '-id').first() if m.tramitacao is None else m.tramitacao
            numeracao = m.materia.numeracao_set.first()

            materias_expediente.append({
                'id': m.materia_id,
                'ementa': m.materia.ementa,
                'observacao': m.observacao,
                'titulo': m.materia,
                'numero': m.numero_ordem,
                'resultado': resultado,
                'resultado_observacao': resultado_observacao,
                'situacao': ultima_tramitacao.status if ultima_tramitacao else _("Não informada"),
                'processo': f'{str(numeracao.numero_materia)}/{str(numeracao.ano_materia)}' if numeracao else '-',
                'autor': [str(x.autor) for x in m.materia.autoria_set.select_related('autor').all()],
                'turno': get_turno(ultima_tramitacao.turno) if ultima_tramitacao else '',
                'periodo': 'expediente',
            })
        context.update({'materia_expediente': materias_expediente})

        # =====================================================================
        # Correspondencias
        correspondencias = []
        qs = self.object.correspondencia_set.all()
        is_anon = request.user.is_anonymous
        is_ostensivo = AppsAppConfig.attr('documentos_administrativos') == 'O'
        if is_anon and not is_ostensivo:
            qs = qs.none()
        elif is_anon:
            qs = qs.filter(documento__restrito=False)
        for c in qs:
            d = c.documento
            correspondencias.append(
                {
                    'id': d.id,
                    'tipo': c.get_tipo_display(),
                    'epigrafe': str(d),
                    'data': d.data.strftime('%d/%m/%Y'),
                    'interessado': d.interessado,
                    'assunto': d.assunto,
                    'restrito': d.restrito,
                    'is_ostensivo': is_ostensivo
                }
            )
        context.update({'correspondencias': correspondencias})
        # =====================================================================
        # Expedientes
        expedientes = []
        for e in ExpedienteSessao.objects.select_related("tipo").filter(sessao_plenaria_id=self.object.id) \
                .order_by('tipo__ordenacao'):
            conteudo = e.conteudo
            from sapl.relatorios.views import is_empty
            if not is_empty(conteudo):
                tipo = e.tipo
                conteudo = sub('&nbsp;', ' ', conteudo)
                expedientes.append({'tipo': tipo, 'conteudo': conteudo})

        context.update({'expedientes': expedientes})
        # =====================================================================
        # Orador Expediente
        context.update({
            'oradores': OradorExpediente.objects.filter(sessao_plenaria_id=self.object.id).order_by('numero_ordem')
        })
        # =====================================================================
        # Matérias Ordem do Dia
        materias_ordem = []
        for o in OrdemDia.objects \
                .prefetch_related('registrovotacao_set') \
                .select_related("materia", "materia__tipo") \
                .filter(sessao_plenaria_id=self.object.id):
            # Verificar resultado
            rv = o.registrovotacao_set.first()
            if rv:
                resultado = rv.tipo_resultado_votacao.nome
                resultado_observacao = rv.observacao
            else:
                resultado = _('Matéria não votada')
                resultado_observacao = _(' ')

            sessao_plenaria = SessaoPlenaria.objects.get(id=self.object.id)
            data_sessao = sessao_plenaria.data_inicio.strftime("%Y-%m-%d ")
            data_hora_sessao = datetime.strptime(
                data_sessao + sessao_plenaria.hora_inicio, "%Y-%m-%d %H:%M")
            data_hora_sessao_utc = pytz.timezone(TIME_ZONE).localize(
                data_hora_sessao).astimezone(pytz.utc)
            ultima_tramitacao = o.materia.tramitacao_set.filter(timestamp__lt=data_hora_sessao_utc).order_by(
                '-data_tramitacao', '-id').first() if o.tramitacao is None else o.tramitacao
            numeracao = o.materia.numeracao_set.first()

            materias_ordem.append({
                'id': o.materia_id,
                'ementa': o.materia.ementa,
                'observacao': o.observacao,
                'titulo': o.materia,
                'numero': o.numero_ordem,
                'resultado': resultado,
                'resultado_observacao': resultado_observacao,
                'situacao': ultima_tramitacao.status if ultima_tramitacao else _("Não informada"),
                'processo': f'{str(numeracao.numero_materia)}/{str(numeracao.ano_materia)}' if numeracao else '-',
                'autor': [str(x.autor) for x in
                          Autoria.objects.select_related("autor").filter(materia_id=o.materia_id)],
                'turno': get_turno(ultima_tramitacao.turno) if ultima_tramitacao else '',
                'periodo': 'ordem dia',
            })

        context.update({
            'materias_ordem': materias_ordem,
            'subnav_template_name': 'sessao/pauta_subnav.yaml'
        })

        # Verifica se é um PDF
        if request.build_absolute_uri().split('/')[-1] == 'pdf':
            return relatorio_pauta_sessao_weasy(self, request, context)
        else:
            return self.render_to_response(context)


@method_decorator(ratelimit(key=ratelimit_ip,
                            rate=RATE_LIMITER_RATE,
                            block=True),
                  name='dispatch')
class PesquisarSessaoPlenariaView(MultiFormatOutputMixin, FilterView):
    model = SessaoPlenaria
    filterset_class = SessaoPlenariaFilterSet
    paginate_by = 10

    logger = logging.getLogger(__name__)

    viewname = 'sapl.sessao:pesquisar_sessao'

    queryset_values_for_formats = False

    export_fields = [
        'id', 'data_inicio', 'hora_inicio', 'data_fim', 'hora_fim', '',
    ]

    def get_filterset_kwargs(self, filterset_class):
        super().get_filterset_kwargs(filterset_class)

        kwargs = {'data': self.request.GET or None}

        qs = self.get_queryset().select_related(
            'tipo', 'sessao_legislativa', 'legislatura')

        qs = restringe_sessoes_visiveis(qs, self.request.user)

        qs = qs.distinct().order_by(
            '-legislatura__numero', '-data_inicio', '-hora_inicio')

        kwargs.update({
            'queryset': qs,
        })
        return kwargs

    def hook_header_(self):
        return force_text(_('Título'))

    def hook_(self, obj):
        return str(obj)

    def hook_data_inicio(self, obj):
        return str(obj.data_inicio or '')

    def hook_data_fim(self, obj):
        return str(obj.data_fim or '')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        context['title'] = _('Pesquisar Sessão Plenária')

        paginator = context['paginator']
        page_obj = context['page_obj']

        context['page_range'] = make_pagination(
            page_obj.number, paginator.num_pages)

        context['show_results'] = show_results_filter_set(
            self.request.GET.copy())

        if self.filterset.data:
            context['filter_url'] = filter_url_sem_pagina(self.request.GET)

        context['numero_res'] = len(self.object_list)

        return context

    def get(self, request, *args, **kwargs):

        r = super().get(request)

        data = self.filterset.data
        if not data:
            return HttpResponseRedirect(
                reverse(
                    self.viewname
                ) + f'?data_inicio__year={timezone.now().year}'
            )

        username = request.user.username
        self.logger.debug('user=' + username + '. Pesquisa de SessaoPlenaria.')

        return r


class PesquisarPautaSessaoView(PesquisarSessaoPlenariaView):
    filterset_class = PautaSessaoFilterSet
    template_name = 'sessao/pauta_sessao_filter.html'

    logger = logging.getLogger(__name__)

    viewname = 'sapl.sessao:pesquisar_pauta'

    def get_filterset_kwargs(self, filterset_class):
        kwargs = super().get_filterset_kwargs(filterset_class)
        qs = kwargs.get('queryset')
        qs = qs.filter(publicar_pauta=True)
        kwargs['queryset'] = qs
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = _('Pesquisar Pauta de Sessão')
        return context


def retira_materias_ja_adicionadas(id_sessao, model):
    lista = model.objects.filter(
        sessao_plenaria_id=id_sessao)
    lista_id_materias = [l.materia_id for l in lista]
    return lista_id_materias


def verifica_materia_sessao_plenaria_ajax(request):
    # Define se a matéria é do expediente ou da ordem do dia
    tipo_materia_sessao = int(request.GET['tipo_materia_sessao'])

    id_materia_selecionada = request.GET['id_materia_selecionada']
    pk_sessao_plenaria = request.GET['pk_sessao_plenaria']

    if tipo_materia_sessao == MATERIAS_EXPEDIENTE:
        is_materia_presente = ExpedienteMateria.objects.filter(
            sessao_plenaria=pk_sessao_plenaria, materia=id_materia_selecionada
        ).exists()
        is_materia_presente_any_sessao = ExpedienteMateria.objects.filter(
            materia=id_materia_selecionada
        ).exists()
    elif tipo_materia_sessao == MATERIAS_ORDEMDIA:
        is_materia_presente = OrdemDia.objects.filter(
            sessao_plenaria=pk_sessao_plenaria, materia=id_materia_selecionada
        ).exists()
        is_materia_presente_any_sessao = OrdemDia.objects.filter(
            materia=id_materia_selecionada
        ).exists()

    return JsonResponse(
        {'is_materia_presente': is_materia_presente, 'is_materia_presente_any_sessao': is_materia_presente_any_sessao})


class AdicionarVariasMateriasExpediente(PermissionRequiredForAppCrudMixin,
                                        MateriaLegislativaPesquisaView):
    filterset_class = AdicionarVariasMateriasFilterSet
    template_name = 'sessao/adicionar_varias_materias_expediente.html'
    app_label = AppConfig.label
    tipo_materia_sessao = MATERIAS_EXPEDIENTE

    logger = logging.getLogger(__name__)

    def get_filterset_kwargs(self, filterset_class):
        super().get_filterset_kwargs(filterset_class)

        kwargs = {'data': self.request.GET or None}

        qs = self.get_queryset()

        if 'tramitacao__status' in self.request.GET:
            if self.request.GET['tramitacao__status']:
                lista_status = filtra_tramitacao_status(
                    self.request.GET['tramitacao__status'])

                lista_materias_adicionadas = retira_materias_ja_adicionadas(
                    self.kwargs['pk'], ExpedienteMateria)

                qs = qs.filter(id__in=lista_status).exclude(
                    id__in=lista_materias_adicionadas).distinct()

                kwargs.update({
                    'queryset': qs,
                })

        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        context['title'] = _('Pesquisar Matéria Legislativa')
        context['root_pk'] = self.kwargs['pk']

        self.filterset.form.fields['o'].label = _('Ordenação')

        form = AdicionarVariasMateriasForm
        context['form'] = form
        # O pai já define filter_url sem 'page'. Aqui show_results considera
        # o GET inteiro: uma URL só com ?page=N também mostra os resultados.
        context['show_results'] = show_results_filter_set(self.request.GET)
        context['pk_sessao'] = self.kwargs['pk']

        context["tipo_materia_sessao"] = self.tipo_materia_sessao

        return context

    def post(self, request, *args, **kwargs):
        marcadas = request.POST.getlist('materia_id')
        username = request.user.username

        for m in marcadas:
            try:
                tipo_votacao = request.POST['tipo_votacao_%s' % m]
                msg = _('%s adicionado(a) com sucesso!'
                        % MateriaLegislativa.objects.get(id=m))
                messages.add_message(request, messages.SUCCESS, msg)
                self.logger.info(
                    "user=" + username + ". MateriaLegislativa de id={} adicionado(a) com sucesso!".format(m))
            except MultiValueDictKeyError:
                msg = _('Formulário Inválido. Você esqueceu de selecionar ' +
                        '%s' %
                        MateriaLegislativa.objects.get(id=m))
                messages.add_message(request, messages.ERROR, msg)
                self.logger.error("user=" + username + '. Formulário Inválido. Você esqueceu de ' +
                                  'selecionar o tipo de votação de MateriaLegislativa de id={}.'.format(m))
                return self.get(request, self.kwargs)

            if tipo_votacao:
                lista_materias_expediente = ExpedienteMateria.objects.filter(
                    sessao_plenaria_id=self.kwargs[
                        'pk'])

                materia = MateriaLegislativa.objects.get(id=m)

                expediente = ExpedienteMateria()
                expediente.sessao_plenaria_id = self.kwargs['pk']
                expediente.materia_id = materia.id
                if lista_materias_expediente:
                    posicao = lista_materias_expediente.last().numero_ordem + 1
                    expediente.numero_ordem = posicao
                else:
                    expediente.numero_ordem = 1
                expediente.data_ordem = timezone.now()
                expediente.tipo_votacao = request.POST['tipo_votacao_%s' % m]
                expediente.save()

        pk = self.kwargs['pk']

        return HttpResponseRedirect(
            reverse('sapl.sessao:expedientemateria_list', kwargs={'pk': pk}))


class AdicionarVariasMateriasOrdemDia(AdicionarVariasMateriasExpediente):
    filterset_class = AdicionarVariasMateriasFilterSet
    template_name = 'sessao/adicionar_varias_materias_ordem.html'
    tipo_materia_sessao = MATERIAS_ORDEMDIA

    logger = logging.getLogger(__name__)

    def get_filterset_kwargs(self, filterset_class):
        super().get_filterset_kwargs(filterset_class)

        kwargs = {'data': self.request.GET or None}

        qs = self.get_queryset()

        if 'tramitacao__status' in self.request.GET:
            if self.request.GET['tramitacao__status']:
                lista_status = filtra_tramitacao_status(
                    self.request.GET['tramitacao__status'])

                lista_materias_adicionadas = retira_materias_ja_adicionadas(
                    self.kwargs['pk'], OrdemDia)

                qs = qs.filter(id__in=lista_status).exclude(
                    id__in=lista_materias_adicionadas).distinct()

                kwargs.update({
                    'queryset': qs,
                })
        return kwargs

    def post(self, request, *args, **kwargs):
        marcadas = request.POST.getlist('materia_id')
        username = request.user.username

        for m in marcadas:
            try:
                tipo_votacao = request.POST['tipo_votacao_%s' % m]
                msg = _('%s adicionado(a) com sucesso!'
                        % MateriaLegislativa.objects.get(id=m))
                messages.add_message(request, messages.SUCCESS, msg)
                self.logger.debug(
                    'user=' + username + '. MateriaLegislativa de id={} adicionado(a) com sucesso!'.format(m))
            except MultiValueDictKeyError:
                msg = _('Formulário Inválido. Você esqueceu de selecionar ' +
                        'o tipo de votação de %s' %
                        MateriaLegislativa.objects.get(id=m))
                messages.add_message(request, messages.ERROR, msg)
                self.logger.error('user=' + username + '. Formulário Inválido. Você esqueceu de selecionar '
                                                       'o tipo de votação de MateriaLegislativa com id={}'.format(m))

                return self.get(request, self.kwargs)

            if tipo_votacao:
                lista_materias_ordem_dia = OrdemDia.objects.filter(
                    sessao_plenaria_id=self.kwargs[
                        'pk'])

                materia = MateriaLegislativa.objects.get(id=m)

                ordem_dia = OrdemDia()
                ordem_dia.sessao_plenaria_id = self.kwargs['pk']
                ordem_dia.materia_id = materia.id
                if lista_materias_ordem_dia:
                    posicao = lista_materias_ordem_dia.last().numero_ordem + 1
                    ordem_dia.numero_ordem = posicao
                else:
                    ordem_dia.numero_ordem = 1
                ordem_dia.data_ordem = timezone.now()
                ordem_dia.tipo_votacao = tipo_votacao
                ordem_dia.save()

        return HttpResponseRedirect(
            reverse('sapl.sessao:ordemdia_list', kwargs=self.kwargs))


@csrf_exempt
@permission_required('sessao.change_expedientemateria',
                     'sessao.change_ordemdia')
def mudar_ordem_materia_sessao(request):
    # Pega os dados vindos da requisição
    posicao_inicial = int(request.POST['pos_ini']) + 1
    posicao_final = int(request.POST['pos_fim']) + 1
    pk_sessao = int(request.POST['pk_sessao'])
    logger = logging.getLogger(__name__)

    materia = request.POST['materia']

    # Verifica se está nas Matérias do Expediente ou da Ordem do Dia
    if materia == 'expediente':
        materia = ExpedienteMateria
    elif materia == 'ordem':
        materia = OrdemDia
    else:
        return JsonResponse({}, safe=False)

    # Testa se existe alguma matéria na posição recebida
    try:
        materia_1 = materia.objects.get(
            sessao_plenaria=pk_sessao,
            numero_ordem=posicao_inicial)
    except ObjectDoesNotExist:
        username = request.user.username
        logger.error("user=" + username +
                     ". Materia com sessao_plenaria={} e numero_ordem={}.".format(pk_sessao, posicao_inicial))
        raise  # TODO tratar essa exceção

    # Se a posição inicial for menor que a final, todos que
    # estiverem acima da nova posição devem ter sua ordem decrementada
    # em uma posição
    if posicao_inicial < posicao_final:
        materias_expediente = materia.objects.filter(
            sessao_plenaria=pk_sessao,
            numero_ordem__lte=posicao_final,
            numero_ordem__gte=posicao_inicial)
        for m in materias_expediente:
            m.numero_ordem = m.numero_ordem - 1
            m.save()

    # Se a posição inicial for maior que a final, todos que
    # estiverem abaixo da nova posição devem ter sua ordem incrementada
    # em uma posição
    elif posicao_inicial > posicao_final:
        materias_expediente = materia.objects.filter(
            sessao_plenaria=pk_sessao,
            numero_ordem__gte=posicao_final,
            numero_ordem__lte=posicao_inicial)
        for m in materias_expediente:
            m.numero_ordem = m.numero_ordem + 1
            m.save()

    materia_1.numero_ordem = posicao_final
    materia_1.save()

    return JsonResponse({}, safe=False)


class JustificativaAusenciaCrud(MasterDetailCrud):
    model = JustificativaAusencia
    public = [RP_LIST]
    parent_field = 'sessao_plenaria'

    class BaseMixin(MasterDetailCrud.BaseMixin):
        list_field_names = ['parlamentar', 'sessao_plenaria', 'ausencia', 'tipo_ausencia',
                            'data']

        @property
        def layout_display(self):
            layout = super().layout_display

            if self.object.ausencia == 2:
                # rm materias_da_ordem_do_dia do detail
                layout[0]['rows'].pop(6)
                # rm materias_do_expediente do detail
                layout[0]['rows'].pop(5)

            return layout

    class ListView(MasterDetailCrud.ListView):
        paginate_by = 10

    class CreateView(MasterDetailCrud.CreateView):
        form_class = JustificativaAusenciaForm
        layout_key = None

        def get_context_data_old(self, **kwargs):
            context = super().get_context_data(**kwargs)

            presencas = SessaoPlenariaPresenca.objects.filter(
                sessao_plenaria_id=kwargs['root_pk']
            ).order_by('parlamentar__nome_parlamentar')

            parlamentares_sessao = [p.parlamentar for p in presencas]

            context.update({'presenca_sessao': parlamentares_sessao})

            expedientes = ExpedienteMateria.objects.filter(
                sessao_plenaria_id=kwargs['root_pk'])

            expedientes_materia = [e.materia for e in expedientes]

            context.update({'expedientes': expedientes})

            ordens = OrdemDia.objects.filter(
                sessao_plenaria_id=kwargs['root_pk'])

            ordem_materia = [o.materia for o in ordens]

            context.update({'ordens': ordens})

            return context

        def get_initial(self):
            sessao_plenaria = SessaoPlenaria.objects.get(id=self.kwargs['pk'])
            return {'sessao_plenaria': sessao_plenaria}

        def get_success_url(self):
            return reverse('sapl.sessao:justificativaausencia_list',
                           kwargs={'pk': self.kwargs['pk']})

    class UpdateView(MasterDetailCrud.UpdateView):
        form_class = JustificativaAusenciaForm
        layout_key = None

        def get_initial(self):
            sessao_plenaria = JustificativaAusencia.objects.get(
                id=self.kwargs['pk']).sessao_plenaria
            return {'sessao_plenaria': sessao_plenaria}

    class DeleteView(MasterDetailCrud.DeleteView):
        pass


class LeituraEmBloco(PermissionRequiredForAppCrudMixin, ListView):
    template_name = 'sessao/leitura/leitura_bloco.html'
    app_label = AppConfig.label
    expediente = True
    paginate_by = 100

    def get_queryset(self):
        return ExpedienteMateria.objects.filter(sessao_plenaria_id=self.kwargs['pk'],
                                                retiradapauta=None, tipo_votacao=TipoVotacao.LEITURA, registroleitura__materia=None)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['pk'] = self.kwargs['pk']
        context['root_pk'] = self.kwargs['pk']
        if not verifica_sessao_iniciada(self.request, self.kwargs['pk']):
            context['sessao_iniciada'] = False
            return context
        context['sessao_iniciada'] = True
        context['turno_choices'] = Tramitacao.TURNO_CHOICES
        context['title'] = SessaoPlenaria.objects.get(id=self.kwargs['pk'])
        if self.expediente:
            context['expediente'] = True
        else:
            context['expediente'] = False
        return context

    def post(self, request, *args, **kwargs):
        if 'marcadas_4' in request.POST:
            models = None
            selectedlist = request.POST.getlist('marcadas_4')
            if request.POST['origem'] == 'ordem':
                models = OrdemDia.objects.filter(id__in=selectedlist)
                presenca_model = PresencaOrdemDia
            elif request.POST['origem'] == 'expediente':
                models = ExpedienteMateria.objects.filter(id__in=selectedlist)
                presenca_model = SessaoPlenariaPresenca

            if (not verifica_presenca(request, presenca_model, self.kwargs['pk'], True) or
                    not verifica_sessao_iniciada(request, self.kwargs['pk'], True)):
                return self.get(request, self.kwargs)

            if not models:
                messages.add_message(self.request, messages.ERROR,
                                     _('Impossível localizar as matérias selecionadas'))
                return self.get(request, self.kwargs)

            materias = [m.materia for m in models]
            RegistroLeitura.objects.filter(materia__in=materias).delete()
            leituras = []
            for m in models:
                obj = None
                if isinstance(m, ExpedienteMateria):
                    obj = RegistroLeitura(expediente=m, materia=m.materia,
                                          observacao=request.POST['observacao'],
                                          user=self.request.user,
                                          ip=get_client_ip(self.request))
                elif isinstance(m, OrdemDia):
                    obj = RegistroLeitura(ordem=m, materia=m.materia,
                                          observacao=request.POST['observacao'],
                                          user=self.request.user,
                                          ip=get_client_ip(self.request))
                leituras.append(obj)

            RegistroLeitura.objects.bulk_create(leituras)
            models.update(resultado='Matéria Lida')

        else:
            messages.add_message(self.request, messages.ERROR, _(
                'Nenhuma matéria selecionada para leitura em Bloco'))
            return self.get(request, self.kwargs)

        broadcast_dados_painel(request, self.kwargs['pk'])

        return HttpResponseRedirect(self.get_success_url())

    def get_success_url(self):
        if self.request.POST['origem'] == 'ordem':
            return reverse('sapl.sessao:ordemdia_list',
                           kwargs={'pk': self.kwargs['pk']})
        else:
            return reverse('sapl.sessao:expedientemateria_list',
                           kwargs={'pk': self.kwargs['pk']})


class LeituraEmBlocoExpediente(LeituraEmBloco):
    expediente = True
    paginate_by = 100

    def get_queryset(self):
        return ExpedienteMateria.objects.filter(sessao_plenaria_id=self.kwargs['pk'],
                                                retiradapauta=None, tipo_votacao=TipoVotacao.LEITURA, registroleitura__materia=None)


class LeituraEmBlocoOrdemDia(LeituraEmBloco):
    expediente = False
    paginate_by = 100

    def get_queryset(self):
        return OrdemDia.objects.filter(sessao_plenaria_id=self.kwargs['pk'],
                                       retiradapauta=None, tipo_votacao=TipoVotacao.LEITURA, registroleitura__materia=None)


class VotacaoEmBlocoExpediente(PermissionRequiredForAppCrudMixin, ListView):
    template_name = 'sessao/votacao/votacao_bloco.html'
    app_label = AppConfig.label
    expediente = True
    paginate_by = 100

    def get_queryset(self):
        return ExpedienteMateria.objects.filter(sessao_plenaria_id=self.kwargs['pk'],
                                                resultado='',
                                                retiradapauta=None)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['pk'] = self.kwargs['pk']
        context['root_pk'] = self.kwargs['pk']
        if not verifica_sessao_iniciada(self.request, self.kwargs['pk']):
            context['sessao_iniciada'] = False
            return context
        context['sessao_iniciada'] = True
        context['turno_choices'] = Tramitacao.TURNO_CHOICES
        context['title'] = SessaoPlenaria.objects.get(id=self.kwargs['pk'])
        if self.expediente:
            context['expediente'] = True
        else:
            context['expediente'] = False
        return context


class VotacaoEmBlocoOrdemDia(VotacaoEmBlocoExpediente):
    expediente = False
    paginate_by = 100

    def get_queryset(self):
        return OrdemDia.objects.filter(sessao_plenaria_id=self.kwargs['pk'],
                                       resultado='',
                                       retiradapauta=None)


class VotacaoEmBlocoSimbolicaView(PermissionRequiredForAppCrudMixin, TemplateView):
    """
        Votação Simbólica
    """
    app_label = AppConfig.label
    template_name = 'sessao/votacao/votacao_simbolica_bloco.html'
    logger = logging.getLogger(__name__)

    def post(self, request, *args, **kwargs):

        if not 'context' in locals():
            context = {'pk': self.kwargs['pk'],
                       'root_pk': self.kwargs['pk'],
                       'title': SessaoPlenaria.objects.get(id=self.kwargs['pk']),
                       'origem': request.POST['origem'],
                       'subnav_template_name': 'sessao/subnav.yaml'
                       }

        if 'marcadas_1' in request.POST:

            context.update({'resultado_votacao': TipoResultadoVotacao.objects.all(),
                            'origem': request.POST['origem']})

            # marcadas_1 se refere a votação simbólica e marcadas_2 a votação
            # nominal
            if request.POST['origem'] == 'ordem':
                ordens = OrdemDia.objects.filter(
                    id__in=request.POST.getlist('marcadas_1'))

                presentes_id = [
                    presente.parlamentar.id for presente in PresencaOrdemDia.objects.filter(
                        sessao_plenaria_id=self.kwargs['pk']
                    )
                ]
                qtde_presentes = len(presentes_id)

                presenca_ativos = Parlamentar.objects.filter(
                    id__in=presentes_id, ativo=True
                )
                qtde_ativos = len(presenca_ativos)

                context.update({'ordens': ordens,
                                'total_presentes': qtde_presentes,
                                'total_votantes': qtde_ativos})
            else:
                expedientes = ExpedienteMateria.objects.filter(
                    id__in=request.POST.getlist('marcadas_1'))

                presentes_id = [
                    presente.parlamentar.id for presente in SessaoPlenariaPresenca.objects.filter(
                        sessao_plenaria_id=self.kwargs['pk']
                    )
                ]
                qtde_presentes = len(presentes_id)

                presenca_ativos = Parlamentar.objects.filter(
                    id__in=presentes_id, ativo=True
                )
                qtde_ativos = len(presenca_ativos)

                context.update({'expedientes': expedientes,
                                'total_presentes': qtde_presentes,
                                'total_votantes': qtde_ativos})

        if 'salvar-votacao' in request.POST:
            form = VotacaoForm(request.POST)

            if form.is_valid():

                origem = request.POST['origem']

                if origem == 'ordem':
                    ordens = OrdemDia.objects.filter(
                        id__in=request.POST.getlist('ordens'))

                    for ordem in ordens:
                        try:
                            votacao = RegistroVotacao()
                            votacao.numero_votos_sim = int(
                                request.POST['votos_sim'])
                            votacao.numero_votos_nao = int(
                                request.POST['votos_nao'])
                            votacao.numero_abstencoes = int(
                                request.POST['abstencoes'])
                            votacao.observacao = request.POST['observacao']
                            votacao.materia = ordem.materia
                            votacao.ordem = ordem
                            resultado = TipoResultadoVotacao.objects.get(
                                id=request.POST['resultado_votacao'])
                            votacao.tipo_resultado_votacao = resultado
                            votacao.user = request.user
                            votacao.ip = get_client_ip(request)
                            votacao.save()
                        except Exception as e:
                            username = request.user.username
                            self.logger.error('user=' + username + '. Problemas ao salvar '
                                                                   'RegistroVotacao da materia de id={} '
                                                                   'e da ordem de id={}. '
                                              .format(ordem.materia.id, ordem.id) + str(e))
                            return self.form_invalid(form, context)
                        else:
                            ordem.resultado = resultado.nome
                            ordem.votacao_aberta = False
                            ordem.save()

                else:
                    expedientes = ExpedienteMateria.objects.filter(
                        id__in=request.POST.getlist('expedientes'))
                    for expediente in expedientes:
                        try:
                            votacao = RegistroVotacao()
                            votacao.numero_votos_sim = int(
                                request.POST['votos_sim'])
                            votacao.numero_votos_nao = int(
                                request.POST['votos_nao'])
                            votacao.numero_abstencoes = int(
                                request.POST['abstencoes'])
                            votacao.observacao = request.POST['observacao']
                            votacao.materia = expediente.materia
                            votacao.expediente = expediente
                            resultado = TipoResultadoVotacao.objects.get(
                                id=request.POST['resultado_votacao'])
                            votacao.tipo_resultado_votacao = resultado
                            votacao.user = request.user
                            votacao.ip = get_client_ip(request)
                            votacao.save()
                        except Exception as e:
                            username = request.user.username
                            self.logger.error(
                                'user=' + username + '. Problemas ao salvar RegistroVotacao da materia de id={} '
                                                     'e da ordem de id={}. '.format(expediente.materia.id,
                                                                                    expediente.id) + str(e))
                            return self.form_invalid(form, context)
                        else:
                            expediente.resultado = resultado.nome
                            expediente.votacao_aberta = False
                            expediente.save()

                broadcast_dados_painel(request, self.kwargs['pk'])

                return HttpResponseRedirect(self.get_success_url())

            else:
                return self.form_invalid(form, context)

        if 'cancelar-votacao' in request.POST:
            if request.POST['origem'] == 'ordem':
                ordens = OrdemDia.objects.filter(
                    id__in=request.POST.getlist('ordens'))
                for ordem in ordens:
                    ordem.votacao_aberta = False
                    ordem.save()
            else:
                expedientes = ExpedienteMateria.objects.filter(
                    id__in=request.POST.getlist('expedientes'))
                for expediente in expedientes:
                    expediente.votacao_aberta = False
                    expediente.save()

            broadcast_dados_painel(request, self.kwargs['pk'])

            return HttpResponseRedirect(self.get_success_url())

        return self.render_to_response(context)

    def get_tipos_votacao(self):
        for tipo in TipoResultadoVotacao.objects.all():
            yield tipo

    def get_success_url(self):
        if self.request.POST['origem'] == 'ordem':
            return reverse('sapl.sessao:ordemdia_list',
                           kwargs={'pk': self.kwargs['pk']})
        else:
            return reverse('sapl.sessao:expedientemateria_list',
                           kwargs={'pk': self.kwargs['pk']})

    def form_invalid(self, form, context):

        errors_tuple = [(form[e].label, form.errors[e])
                        for e in form.errors if e in form.fields]
        error_message = '<ul>'
        for e in errors_tuple:
            error_message += '<li><b>%s</b>: %s</li>' % (e[0], e[1][0])
        for e in form.non_field_errors():
            error_message += '<li>%s</li>' % e
        error_message += '</ul>'

        messages.add_message(self.request, messages.ERROR, error_message)

        if self.request.POST['origem'] == 'ordem':
            ordens = OrdemDia.objects.filter(
                id__in=self.request.POST.getlist('ordens'))

            presentes_id = [
                presente.parlamentar.id for presente in PresencaOrdemDia.objects.filter(
                    sessao_plenaria_id=self.kwargs['pk']
                )
            ]
            qtde_presentes = len(presentes_id)

            presenca_ativos = Parlamentar.objects.filter(
                id__in=presentes_id, ativo=True
            )
            qtde_ativos = len(presenca_ativos)

            context.update({'ordens': ordens,
                            'total_presentes': qtde_presentes,
                            'total_votantes': qtde_ativos})
        elif self.request.POST['origem'] == 'expediente':
            expedientes = ExpedienteMateria.objects.filter(
                id__in=self.request.POST.getlist('expedientes'))

            presentes_id = [
                presente.parlamentar.id for presente in SessaoPlenariaPresenca.objects.filter(
                    sessao_plenaria_id=self.kwargs['pk']
                )
            ]
            qtde_presentes = len(presentes_id)

            presenca_ativos = Parlamentar.objects.filter(
                id__in=presentes_id, ativo=True
            )
            qtde_ativos = len(presenca_ativos)

            context.update({'expedientes': expedientes,
                            'total_presentes': qtde_presentes,
                            'total_votantes': qtde_ativos})

        context.update({'resultado_votacao': TipoResultadoVotacao.objects.all(),
                        'form': form,
                        'origem': self.request.POST['origem']})

        return self.render_to_response(context)


class VotacaoEmBlocoNominalView(PermissionRequiredForAppCrudMixin, TemplateView):
    """
        Votação Nominal
    """
    app_label = AppConfig.label
    template_name = 'sessao/votacao/votacao_nominal_bloco.html'
    logger = logging.getLogger(__name__)

    def post(self, request, *args, **kwargs):
        username = request.user.username
        form = VotacaoNominalForm(request.POST)

        if not 'context' in locals():
            context = {'pk': self.kwargs['pk'],
                       'root_pk': self.kwargs['pk'],
                       'title': SessaoPlenaria.objects.get(id=self.kwargs['pk']),
                       'origem': request.POST['origem'],
                       'subnav_template_name': 'sessao/subnav.yaml'}

        if 'marcadas_2' in request.POST:

            context.update({'resultado_votacao': TipoResultadoVotacao.objects.all(),
                            'origem': request.POST['origem']})

            # marcadas_1 se refere a votação simbólica e marcadas_2 a votação
            # nominal
            if request.POST['origem'] == 'ordem':
                ordens = OrdemDia.objects.filter(
                    id__in=request.POST.getlist('marcadas_2'))
                presentes = PresencaOrdemDia.objects.filter(
                    sessao_plenaria_id=kwargs['pk'])
                context.update({'ordens': ordens})
            else:
                expedientes = ExpedienteMateria.objects.filter(
                    id__in=request.POST.getlist('marcadas_2'))
                presentes = SessaoPlenariaPresenca.objects.filter(
                    sessao_plenaria_id=kwargs['pk'])
                context.update({'expedientes': expedientes})
            total_presentes = presentes.count()
            parlamentares = list(self.get_parlamentares())
            context.update({'parlamentares': parlamentares,
                            'parlamentares_json': self._parlamentares_json(parlamentares),
                            'total_presentes': total_presentes})

        if 'cancelar-votacao' in request.POST:
            if request.POST['origem'] == 'ordem':
                for ordem_id in request.POST.getlist('ordens'):
                    ordem = OrdemDia.objects.get(id=ordem_id)
                    fechar_votacao_materia(ordem, user=request.user)
                broadcast_dados_painel(request, self.kwargs['pk'])
                return HttpResponseRedirect(reverse(
                    'sapl.sessao:ordemdia_list', kwargs={'pk': self.kwargs['pk']}))
            else:
                for expediente_id in request.POST.getlist('expedientes'):
                    expediente = ExpedienteMateria.objects.get(
                        id=expediente_id)
                    fechar_votacao_materia(expediente, user=request.user)
                broadcast_dados_painel(request, self.kwargs['pk'])
                return HttpResponseRedirect(reverse(
                    'sapl.sessao:expedientemateria_list',
                    kwargs={'pk': self.kwargs['pk']}))

        if 'salvar-votacao' in request.POST:

            if form.is_valid():
                if form.cleaned_data['resultado_votacao'] == None:
                    form.add_error(None, 'Não é possível finalizar a votação sem '
                                         'nenhum resultado da votação.')
                    return self.form_invalid(form, context)

                qtde_votos = (int(request.POST['votos_sim']) +
                              int(request.POST['votos_nao']) +
                              int(request.POST['abstencoes']) +
                              int(request.POST['nao_votou']))

                # Caso todas as opções sejam 'Não votou', fecha a votação
                if int(request.POST['nao_votou']) == qtde_votos:
                    self.logger.error('user=' + username + '. Não é possível finalizar a votação sem '
                                                           'nenhum voto.')
                    form.add_error(None, 'Não é possível finalizar a votação sem '
                                         'nenhum voto.')
                    return self.form_invalid(form, context)

                if request.POST['origem'] == 'ordem':
                    for ordem_id in request.POST.getlist('ordens'):
                        ordem = OrdemDia.objects.get(id=ordem_id)
                        # Remove todas as votação desta matéria, caso existam
                        RegistroVotacao.objects.filter(
                            ordem_id=ordem_id).delete()
                        votacao = RegistroVotacao()
                        votacao.numero_votos_sim = int(
                            request.POST['votos_sim'])
                        votacao.numero_votos_nao = int(
                            request.POST['votos_nao'])
                        votacao.numero_abstencoes = int(
                            request.POST['abstencoes'])
                        votacao.observacao = request.POST['observacao']
                        votacao.materia = ordem.materia
                        votacao.ordem = ordem
                        votacao.tipo_resultado_votacao = form.cleaned_data['resultado_votacao']
                        votacao.user = request.user
                        votacao.ip = get_client_ip(request)
                        votacao.save()

                        for votos in request.POST.getlist('voto_parlamentar'):
                            v = votos.split(':')
                            voto = v[0]
                            parlamentar_id = v[1]

                            voto_parlamentar = VotoParlamentar.objects.get_or_create(
                                parlamentar_id=parlamentar_id,
                                ordem_id=ordem_id)[0]

                            voto_parlamentar.voto = voto
                            voto_parlamentar.parlamentar_id = parlamentar_id
                            voto_parlamentar.votacao_id = votacao.id
                            voto_parlamentar.user = request.user
                            voto_parlamentar.ip = get_client_ip(request)
                            # Registro da Mesa, não do parlamentar — explícito
                            # (não só o default) pra sobrescrever, se preciso,
                            # um voto que já tinha chegado por tablet.
                            voto_parlamentar.votado_pelo_parlamentar = False
                            voto_parlamentar.save()

                            ordem.resultado = form.cleaned_data['resultado_votacao'].nome
                            ordem.votacao_aberta = False
                            ordem.save()

                    VotoParlamentar.objects.filter(
                        ordem_id=ordem_id,
                        votacao__isnull=True).delete()

                else:
                    for expediente_id in request.POST.getlist('expedientes'):
                        expediente = ExpedienteMateria.objects.get(
                            id=expediente_id)
                        RegistroVotacao.objects.filter(
                            expediente_id=expediente_id).delete()
                        votacao = RegistroVotacao()
                        votacao.numero_votos_sim = int(
                            request.POST['votos_sim'])
                        votacao.numero_votos_nao = int(
                            request.POST['votos_nao'])
                        votacao.numero_abstencoes = int(
                            request.POST['abstencoes'])
                        votacao.observacao = request.POST['observacao']
                        votacao.materia = expediente.materia
                        votacao.expediente = expediente
                        votacao.tipo_resultado_votacao = form.cleaned_data['resultado_votacao']
                        votacao.user = request.user
                        votacao.ip = get_client_ip(request)
                        votacao.save()

                        # Salva os votos de cada parlamentar
                        for votos in request.POST.getlist('voto_parlamentar'):
                            v = votos.split(':')
                            voto = v[0]
                            parlamentar_id = v[1]

                            voto_parlamentar = VotoParlamentar.objects.get_or_create(
                                parlamentar_id=parlamentar_id,
                                expediente_id=expediente_id)[0]

                            voto_parlamentar.voto = voto
                            voto_parlamentar.parlamentar_id = parlamentar_id
                            voto_parlamentar.votacao_id = votacao.id
                            voto_parlamentar.user = request.user
                            voto_parlamentar.ip = get_client_ip(request)
                            # Registro da Mesa, não do parlamentar — explícito
                            # (não só o default) pra sobrescrever, se preciso,
                            # um voto que já tinha chegado por tablet.
                            voto_parlamentar.votado_pelo_parlamentar = False
                            voto_parlamentar.save()

                            expediente.resultado = form.cleaned_data['resultado_votacao'].nome
                            expediente.votacao_aberta = False
                            expediente.save()

                    VotoParlamentar.objects.filter(
                        expediente_id=expediente_id,
                        votacao__isnull=True).delete()

                broadcast_dados_painel(request, self.kwargs['pk'])

                return HttpResponseRedirect(self.get_success_url())

            else:
                return self.form_invalid(form, context)

        return self.render_to_response(context)

    def get_parlamentares(self):

        # campos hidden ainda não preenchidos
        if 'marcadas_2' in self.request.POST:
            if self.request.POST['origem'] == 'ordem':
                presencas = PresencaOrdemDia.objects.filter(
                    sessao_plenaria_id=self.kwargs['pk'])
                ordens_id = self.request.POST.getlist('marcadas_2')
                voto_parlamentar = VotoParlamentar.objects.filter(
                    ordem=ordens_id[0])
            else:
                presencas = SessaoPlenariaPresenca.objects.filter(
                    sessao_plenaria_id=self.kwargs['pk'])
                expedientes_id = self.request.POST.getlist('marcadas_2')
                voto_parlamentar = VotoParlamentar.objects.filter(
                    expediente=expedientes_id[0])

        # campos hidden já preenchidos
        else:
            if self.request.POST['origem'] == 'ordem':
                presencas = PresencaOrdemDia.objects.filter(
                    sessao_plenaria_id=self.kwargs['pk'])
                ordens_id = self.request.POST.getlist('ordens')
                voto_parlamentar = VotoParlamentar.objects.filter(
                    ordem=ordens_id[0])
            else:
                presencas = SessaoPlenariaPresenca.objects.filter(
                    sessao_plenaria_id=self.kwargs['pk'])
                expedientes_id = self.request.POST.getlist('expedientes')
                voto_parlamentar = VotoParlamentar.objects.filter(
                    expediente=expedientes_id[0])

        presentes = [p.parlamentar for p in presencas]

        for parlamentar in Parlamentar.objects.filter(ativo=True):
            if parlamentar in presentes:
                try:
                    voto = voto_parlamentar.get(
                        parlamentar=parlamentar)
                except ObjectDoesNotExist:
                    username = self.request.user.username
                    self.logger.warning('User={}. Objeto voto_parlamentar do parlamentar de id={} não existe.'
                                        .format(username, parlamentar.pk))
                    yield [parlamentar, None]
                else:
                    yield [parlamentar, voto.voto]

    def get_success_url(self):
        if self.request.POST['origem'] == 'ordem':
            return reverse('sapl.sessao:ordemdia_list',
                           kwargs={'pk': self.kwargs['pk']})
        else:
            return reverse('sapl.sessao:expedientemateria_list',
                           kwargs={'pk': self.kwargs['pk']})

    def form_invalid(self, form, context):

        errors_tuple = [(form[e].label, form.errors[e])
                        for e in form.errors if e in form.fields]
        error_message = '<ul>'
        for e in errors_tuple:
            error_message += '<li><b>%s</b>: %s</li>' % (e[0], e[1][0])
        for e in form.non_field_errors():
            error_message += '<li>%s</li>' % e
        error_message += '</ul>'

        messages.add_message(self.request, messages.ERROR, error_message)

        if self.request.POST['origem'] == 'ordem':
            ordens = OrdemDia.objects.filter(
                id__in=self.request.POST.getlist('ordens'))
            presentes = PresencaOrdemDia.objects.filter(
                sessao_plenaria_id=self.kwargs['pk'])
            context.update({'ordens': ordens})
        elif self.request.POST['origem'] == 'expediente':
            expedientes = ExpedienteMateria.objects.filter(
                id__in=self.request.POST.getlist('expedientes'))
            presentes = SessaoPlenariaPresenca.objects.filter(
                sessao_plenaria_id=self.kwargs['pk'])
            context.update({'expedientes': expedientes})

        total_presentes = presentes.count()
        parlamentares = list(self.get_parlamentares())
        context.update({'parlamentares': parlamentares,
                        'parlamentares_json': self._parlamentares_json(parlamentares),
                        'total_presentes': total_presentes,
                        'resultado_votacao': TipoResultadoVotacao.objects.all(),
                        'form': form,
                        'origem': self.request.POST['origem']})

        return self.render_to_response(context)

    @staticmethod
    def _parlamentares_json(parlamentares):
        # [parlamentar, voto|None] -> shape que VotacaoNominalBloco.vue
        # espera (frontend/src/components/votacao-nominal-bloco/).
        return [
            {
                'parlamentar_id': p.id,
                'nome_parlamentar': p.nome_parlamentar,
                'voto': voto,
            }
            for p, voto in parlamentares
        ]


class RetiradaPautaCrud(MasterDetailCrud):
    model = RetiradaPauta
    public = [RP_LIST, RP_DETAIL, ]
    parent_field = 'sessao_plenaria'

    class BaseMixin(MasterDetailCrud.BaseMixin):
        list_field_names = ['tipo_de_retirada',
                            'materia', 'observacao', 'parlamentar']

    class ListView(MasterDetailCrud.ListView):
        paginate_by = 10

    class CreateView(MasterDetailCrud.CreateView):
        form_class = RetiradaPautaForm
        layout_key = None

        def get_initial(self):
            sessao_plenaria = SessaoPlenaria.objects.get(id=self.kwargs['pk'])
            return {'sessao_plenaria': sessao_plenaria}

        def get_success_url(self):
            return reverse('sapl.sessao:retiradapauta_list',
                           kwargs={'pk': self.kwargs['pk']})

    class UpdateView(MasterDetailCrud.UpdateView):
        form_class = RetiradaPautaForm
        layout_key = None

        def get_initial(self):
            sessao_plenaria = RetiradaPauta.objects.get(
                id=self.kwargs['pk']).sessao_plenaria
            return {'sessao_plenaria': sessao_plenaria}

    class DeleteView(MasterDetailCrud.DeleteView):
        pass


@never_cache
@user_passes_test(_check_sessao_permission)
def leitura_v2_view(request, pk, oid, mid, fase='ordem'):
    """
    Shell da página Vue de leitura de matéria — Ordem do Dia e Expediente
    (mesma unificação de votacao_simbolica_v2_view/votacaonominal_v2);
    `fase` decide qual modelo é `oid` (OrdemDia vs ExpedienteMateria) e
    qual FK de RegistroLeitura preencher, mesmo par usado em
    leitura_v2_action logo abaixo e no resto do código (ver
    votos_status()/get_presentes()).
    """
    materia = MateriaLegislativa.objects.get(id=mid)
    model = OrdemDia if fase == 'ordem' else ExpedienteMateria
    lookup_field = 'ordem' if fase == 'ordem' else 'expediente'
    materia_votacao = model.objects.get(id=oid)
    registro = RegistroLeitura.objects.filter(
        materia=materia, **{lookup_field: materia_votacao}).first()
    context = {
        'pk': pk,
        'oid': oid,
        'mid': mid,
        'fase': fase,
        'materia_texto': str(materia),
        'materia_ementa': materia.ementa,
        'observacao': registro.observacao if registro else '',
    }
    return render(request, 'sessao/votacao/leitura_v2.html', context)


@user_passes_test(_check_sessao_permission)
def leitura_v2_action(request, pk, oid, mid, fase='ordem'):
    """
    Registra a leitura direto, sem passar por OrdemExpedienteLeituraForm
    (cujos campos materia/ordem/user/ip são HiddenInput preenchidos via
    initial — desenhado pra um form HTML renderizado pelo Django, não
    pra receber um POST JSON de fora). update_or_create porque a tela
    legada permite reeditar a observação de uma leitura já registrada.
    """
    if request.method != 'POST':
        return JsonResponse({"ok": False, "message": "Only POST allowed"}, status=405)
    if request.content_type == 'application/json':
        try:
            body = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"ok": False, "message": "JSON inválido."}, status=400)
    else:
        body = request.POST

    model = OrdemDia if fase == 'ordem' else ExpedienteMateria
    lookup_field = 'ordem' if fase == 'ordem' else 'expediente'
    # O item precisa ser desta sessão e desta matéria (a URL leva os três).
    materia_votacao = model.objects.filter(
        id=oid, sessao_plenaria_id=pk, materia_id=mid).select_related(
        'materia').first()
    if materia_votacao is None:
        raise Http404()
    materia = materia_votacao.materia

    # Só item de leitura, e aberto; uma leitura já registrada pode ter a
    # observação editada, como na tela legada.
    ja_lida = RegistroLeitura.objects.filter(
        materia=materia, **{lookup_field: materia_votacao}).exists()
    if materia_votacao.tipo_votacao != 4:
        return JsonResponse({"ok": False, "message":
                             "Esta matéria não é de leitura."}, status=400)
    if RegistroVotacao.objects.filter(**{lookup_field: materia_votacao}).exists():
        return JsonResponse({"ok": False, "message":
                             "Esta matéria já foi votada."}, status=409)
    if not materia_votacao.votacao_aberta and not ja_lida:
        return JsonResponse({"ok": False, "message":
                             "A leitura desta matéria não está aberta."}, status=409)

    RegistroLeitura.objects.update_or_create(
        materia=materia, **{lookup_field: materia_votacao},
        defaults={
            'observacao': body.get('observacao', ''),
            'user': request.user,
            'ip': get_client_ip(request),
        })

    materia_votacao.resultado = "Matéria lida"
    materia_votacao.votacao_aberta = False
    materia_votacao.save()

    # Mesmo gap encontrado em VotacaoView.post(): registrar a leitura
    # também muda o estado da matéria no painel e nunca notificava via
    # WebSocket, só no próximo poll.
    broadcast_dados_painel(request, pk)

    lista_url = 'sapl.sessao:ordemdia_list' if fase == 'ordem' \
        else 'sapl.sessao:expedientemateria_list'
    return JsonResponse({
        "ok": True,
        "redirect_url": reverse(lista_url, kwargs={'pk': pk}),
    })


class AbstractLeituraView(FormView):
    template_name = 'sessao/votacao/leitura_form.html'
    success_url = '/'
    form_class = OrdemExpedienteLeituraForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['materia'] = MateriaLegislativa.objects.get(
            id=self.kwargs['mid'])
        return context

    def get_initial(self):
        initial = super().get_initial()
        materia = MateriaLegislativa.objects.get(id=self.kwargs['mid'])
        initial['materia'] = materia
        initial['materia__ementa'] = materia.ementa
        if self.expediente:
            expediente = ExpedienteMateria.objects.get(id=self.kwargs['oid'])
            instance = RegistroLeitura.objects.filter(
                materia=materia, expediente=expediente)
            initial['expediente'] = expediente
        else:
            ordem = OrdemDia.objects.get(id=self.kwargs['oid'])
            instance = RegistroLeitura.objects.filter(
                materia=materia, ordem=ordem)
            initial['ordem'] = ordem
        initial['instance'] = instance
        initial['user'] = self.request.user
        initial['ip'] = get_client_ip(self.request)
        return initial

    def form_valid(self, form):
        if self.expediente:
            model = ExpedienteMateria
        else:
            model = OrdemDia
        ordem_expediente = model.objects.get(id=self.kwargs['oid'])
        ordem_expediente.resultado = "Matéria lida"
        ordem_expediente.votacao_aberta = False
        ordem_expediente.save()
        form.save()
        return super().form_valid(form)

    def get_success_url(self):
        page = ''
        if 'page' in self.request.GET:
            page = '?page={}'.format(self.request.GET['page'])

        pk = self.kwargs['pk']
        if self.expediente:
            url = reverse('sapl.sessao:expedientemateria_list',
                          kwargs={'pk': pk}) + page
        else:
            url = reverse('sapl.sessao:ordemdia_list',
                          kwargs={'pk': pk}) + page
        return url

    def cancel_url(self):
        page = ''
        if 'page' in self.request.GET:
            page = '?page={}'.format(self.request.GET['page'])
        url = reverse('sapl.sessao:retirar_leitura',
                      kwargs={
                          'pk': self.kwargs['pk'],
                          'iso': 1 if not self.expediente else 0,
                          'oid': self.kwargs['oid'],
                      },
                      ) + page
        return url


class ExpedienteLeituraView(AbstractLeituraView):
    expediente = True


class OrdemDiaLeituraView(AbstractLeituraView):
    expediente = False


@permission_required('sessao.change_expedientemateria',
                     'sessao.change_ordemdia')
def retirar_leitura(request, pk, iso, oid):
    page = ''
    if 'page' in request.GET:
        page = '?page={}'.format(request.GET['page'])

    is_ordem = bool(int(iso))
    if not is_ordem:
        ordem_expediente = ExpedienteMateria.objects.get(id=oid)
        RegistroLeitura.objects.filter(
            materia=ordem_expediente.materia, expediente=ordem_expediente).delete()
        succ_url = reverse('sapl.sessao:expedientemateria_list',
                           kwargs={'pk': pk}) + page
    else:
        ordem_expediente = OrdemDia.objects.get(id=oid)
        RegistroLeitura.objects.filter(
            materia=ordem_expediente.materia, ordem=ordem_expediente).delete()
        succ_url = reverse('sapl.sessao:ordemdia_list',
                           kwargs={'pk': pk}) + page
    ordem_expediente.resultado = ""
    ordem_expediente.votacao_aberta = False
    ordem_expediente.save()
    broadcast_dados_painel(request, ordem_expediente.sessao_plenaria_id)
    return HttpResponseRedirect(succ_url)


def recuperar_documento(request):
    tipo = request.GET['tipo_documento']
    numero = request.GET['numero_documento']
    ano = request.GET['ano_documento']

    is_ostensivo = AppsAppConfig.attr('documentos_administrativos') == 'O'

    qs = DocumentoAdministrativo.objects.order_by('-id')
    qs = qs.filter(tipo_id=tipo, ano=ano, numero=numero)
    d = qs.first()

    # a busca é do formulário de correspondência: além de quem pode ver o
    # documento, vale para quem cadastra correspondências
    gerencia_correspondencias = any(
        request.user.has_perm(perm) for perm in (
            'sessao.add_correspondencia', 'sessao.change_correspondencia'))
    if not d or not (gerencia_correspondencias or
                     pode_ver_documento_adm(request.user, d)):
        return JsonResponse({'detail': 'Documento administrativo não encontrado.'})
    return JsonResponse(
        {
            'id': d.id,
            'epigrafe': str(d),
            'data': d.data.strftime('%d/%m/%Y'),
            'assunto': d.assunto,
            'restrito': d.restrito,
            'is_ostensivo': is_ostensivo
        }
    )


class CorrespondenciaCrud(MasterDetailCrud):
    model = Correspondencia
    parent_field = 'sessao_plenaria'
    help_topic = 'sessaoplenaria_correspondencia'
    public = [RP_LIST, RP_DETAIL]

    class BaseMixin(MasterDetailCrud.BaseMixin):
        list_field_names = ['numero_ordem',
                            ('documento__data', 'documento__interessado'), 'documento', 'documento__assunto']

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            s = SessaoPlenaria.objects.get(pk=context['root_pk'])
            context.update({
                'subnav_template_name': 'sessao/subnav-solene.yaml'
                if s.tipo.nome == "Solene" else 'sessao/subnav.yaml'})

            return context

        @property
        def verbose_name(self):
            return _('Correspondência')

        @property
        def verbose_name_plural(self):
            return _('Correspondências')

        @property
        def title(self):
            return self.object.sessao_plenaria

    class ListView(MasterDetailCrud.ListView):

        def get_queryset(self):
            qs = super().get_queryset()

            is_anon = self.request.user.is_anonymous
            is_ostensivo = AppsAppConfig.attr(
                'documentos_administrativos') == 'O'

            if is_anon and not is_ostensivo:
                return qs.none()

            if is_anon:
                return qs.filter(documento__restrito=False)

            return qs

        def hook_header_numero_ordem(self, *args, **kwargs):
            return force_text(_('Ordem / Tipo')) if not self.request.user.is_anonymous else force_text(_('Tipo'))

        def hook_numero_ordem(self, obj, ss, url):
            if not self.request.user.is_anonymous:
                return f'{obj.numero_ordem} - {obj.get_tipo_display()}', url
            else:
                return f'{obj.get_tipo_display()}', url

    class CreateView(MasterDetailCrud.CreateView):
        form_class = CorrespondenciaForm

        def get_initial(self):
            initial = super().get_initial()
            max_numero_ordem = Correspondencia.objects.filter(
                sessao_plenaria=self.kwargs['pk']).aggregate(
                Max('numero_ordem'))['numero_ordem__max']
            initial['numero_ordem'] = (
                                          max_numero_ordem if max_numero_ordem else 0) + 1

            return initial

    class UpdateView(MasterDetailCrud.UpdateView):
        form_class = CorrespondenciaForm

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            context['title'] = self.object.documento
            return context

        def get_initial(self):
            initial = super().get_initial()
            initial['tipo_documento'] = self.object.documento.tipo.id
            initial['numero_documento'] = self.object.documento.numero
            initial['ano_documento'] = self.object.documento.ano

            return initial

    class DetailView(MasterDetailCrud.DetailView):

        @property
        def layout_key(self):
            return 'CorrespondenciaDetail'

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            context['title'] = self.object.sessao_plenaria
            return context

        def hook_header_sessao_plenaria(self, *args, **kwargs):
            return _('Sessão Plenária')

        def hook_documento(self, obj, verbose_name=None, field_display=None):
            d = obj.documento
            url = reverse(
                'sapl.protocoloadm:documentoadministrativo_detail',
                kwargs={'pk': d.id}
            )
            return (
                verbose_name,
                format_html('<a href="{}">{}</a><br>{}', url, d, d.assunto)
            )

        def get_object(self, queryset=None):

            obj = super().get_object(queryset=queryset)

            is_anon = self.request.user.is_anonymous
            is_ostensivo = AppsAppConfig.attr(
                'documentos_administrativos') == 'O'

            if is_anon and not is_ostensivo:
                raise Http404()

            if is_anon and obj.documento.restrito:
                raise Http404()

            return obj


@method_decorator(ratelimit(key=ratelimit_ip,
                            rate=RATE_LIMITER_RATE,
                            block=True),
                  name='dispatch')
class CorrespondenciaEmLoteView(PermissionRequiredMixin, FilterView):
    filterset_class = CorrespondenciaEmLoteFilterSet
    template_name = 'sessao/em_lote/correspondencia.html'
    permission_required = ('sessao.add_correspondencia',)

    def get_queryset(self):
        qs = super().get_queryset()
        return qs.filter(sessao_plenaria_id=self.kwargs['pk'])

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        s = SessaoPlenaria.objects.get(pk=self.kwargs['pk'])

        context['root_pk'] = self.kwargs['pk']
        context['title'] = format_html(
            _('Correspondencias em Lote <small>({})</small>'), s)

        # Verifica se os campos foram preenchidos
        msg = None
        if not self.request.GET.get('tipo', " "):
            msg = _('Por favor, selecione um tipo de documento administrativo.')
            messages.add_message(self.request, messages.ERROR, msg)

        if not self.request.GET.get('data_0', " ") or not self.request.GET.get('data_1', " "):
            msg = _('Por favor, preencha as datas.')
            messages.add_message(self.request, messages.ERROR, msg)

        if msg:
            return context

        qr = self.request.GET.copy()
        if not len(qr):
            context['object_list'] = []
        else:
            context['object_list'] = context['object_list'].order_by(
                'numero', '-ano')
            sessao_plenaria = SessaoPlenaria.objects.get(
                pk=self.kwargs['pk'])
            not_list = [self.kwargs['pk']] + \
                       [m for m in sessao_plenaria.correspondencias.values_list(
                           'id', flat=True)]
            context['object_list'] = context['object_list'].exclude(
                pk__in=not_list)

        context['numero_res'] = len(context['object_list'])

        context['filter_url'] = ('&' + qr.urlencode()) if len(qr) > 0 else ''

        context['show_results'] = show_results_filter_set(qr)

        return context

    def post(self, request, *args, **kwargs):
        marcados = request.POST.getlist('documento_id')

        if len(marcados) == 0:
            msg = _('Nenhum documento foi selecionado.')
            messages.add_message(request, messages.ERROR, msg)
            return self.get(request, self.kwargs)

        sessao_plenaria = SessaoPlenaria.objects.get(pk=kwargs['pk'])

        max_numero_ordem = Correspondencia.objects.filter(
            sessao_plenaria=self.kwargs['pk']).aggregate(
            Max('numero_ordem'))['numero_ordem__max'] or 0

        for documento in DocumentoAdministrativo.objects.filter(
                id__in=marcados
        ).values_list('id', flat=True):
            max_numero_ordem += 1
            c = Correspondencia()
            c.numero_ordem = max_numero_ordem
            c.sessao_plenaria = sessao_plenaria
            c.documento_id = documento
            c.tipo = request.POST.get('tipo')
            c.save()

        msg = _('Correspondencias adicionadas.')
        messages.add_message(request, messages.SUCCESS, msg)

        success_url = reverse('sapl.sessao:correspondencia_list',
                              kwargs={'pk': kwargs['pk']})
        return HttpResponseRedirect(success_url)

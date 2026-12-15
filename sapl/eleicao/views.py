"""
Views comuns da eleição. A Mesa (``sapl.sessao.views_eleicao``) e a comissão
(``sapl.comissoes.views_eleicao``) passam uma ``Configuracao`` com o que muda
entre elas: models, namespace das urls, permissões e o menu da página.
"""
import logging

import waffle
from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import ugettext_lazy as _
from django.views.generic import FormView, View

from sapl.eleicao import servicos
from sapl.eleicao.forms import (ContagemForm, DesempateForm,
                                EncerrarRodadaForm, ProclamarForm,
                                VotosNominaisForm)
from sapl.utils import get_client_ip

logger = logging.getLogger(__name__)

SWITCH_ELEICAO = 'eleicao_mesa'


def eleicao_ativa():
    """Switch do waffle que liga a eleição, casa a casa."""
    return waffle.switch_is_active(SWITCH_ELEICAO)


class SwitchEleicaoMixin:

    def dispatch(self, request, *args, **kwargs):
        if not eleicao_ativa():
            raise Http404()
        return super().dispatch(request, *args, **kwargs)


class Configuracao:
    """O que muda entre a eleição da Mesa e a da comissão."""
    eleicao_model = None
    candidatura_model = None
    rodada_model = None
    namespace = None
    perm_operar = None
    perms_proclamar = ()
    subnav_template_name = None

    @classmethod
    def root_pk(cls, eleicao):
        """pk do objeto que o menu da página usa (sessão ou comissão)."""
        raise NotImplementedError

    @classmethod
    def url(cls, model, sufixo, pk):
        return reverse('%s:%s_%s' % (cls.namespace, model._meta.model_name,
                                     sufixo), kwargs={'pk': pk})

    @classmethod
    def url_eleicao(cls, eleicao):
        return cls.url(cls.eleicao_model, 'detail', eleicao.pk)

    @classmethod
    def mesas_para_substituir(cls, eleicao):
        return None

    @classmethod
    def proclamar(cls, eleicao, substituir=None):
        raise NotImplementedError

    @classmethod
    def destino_proclamacao(cls, eleicao):
        """``(url, texto)`` do que a proclamação gravou, ou None."""
        return None


def contexto_eleicao(config, eleicao, user):
    """Contexto da página da eleição: candidaturas, cargos e ações."""
    pode_operar = user.has_perm(config.perm_operar)
    rodada_aberta = eleicao.rodada_aberta()
    cargos = eleicao.situacao_cargos()
    for item in cargos:
        aberta = item['aberta']
        item['url_abrir'] = config.url(config.eleicao_model, 'abrir',
                                       eleicao.pk)
        item['url_aclamar'] = config.url(config.eleicao_model, 'aclamar',
                                         eleicao.pk)
        item['pode_aclamar'] = (
            not eleicao.proclamada and rodada_aberta is None and
            not item['eleita'] and not item['rodadas'] and
            len(item['candidaturas']) == 1)
        item['pode_abrir'] = (
            not eleicao.proclamada and not eleicao.por_aclamacao and
            rodada_aberta is None and item['proxima'] is not None)
        if aberta:
            for acao in ('votos', 'contagem', 'encerrar', 'cancelar'):
                item['url_%s' % acao] = config.url(config.rodada_model,
                                                   acao, aberta.pk)
            item['votos_registrados'] = aberta.votos.count()
        if item['empate']:
            item['url_desempate'] = config.url(config.rodada_model,
                                               'desempate',
                                               item['empate'].pk)
    candidaturas = list(eleicao.candidaturas.select_related(
        'cargo', 'parlamentar').prefetch_related(
        'integrantes__cargo', 'integrantes__parlamentar').order_by(
        'cargo__id_ordenacao', 'numero'))
    # Candidatura muda até a votação começar: na chapa, a primeira rodada
    # trava todas; no cargo a cargo, só as do cargo que já votou.
    cargos_votados = set(eleicao.rodadas.values_list('cargo_id', flat=True))
    for candidatura in candidaturas:
        candidatura.editavel = not eleicao.proclamada and (
            not cargos_votados if eleicao.por_chapa
            else candidatura.cargo_id not in cargos_votados)
    return {
        'eleicao': eleicao,
        'cargos': cargos,
        'candidaturas': candidaturas,
        'pode_operar': pode_operar,
        'rodada_aberta': rodada_aberta,
        'url_nova_candidatura': config.url(config.candidatura_model,
                                           'create', eleicao.pk),
        'candidaturas_bloqueadas': servicos.candidaturas_bloqueadas(eleicao)
        if eleicao.por_chapa else (eleicao.proclamada and _(
            'A eleição já foi proclamada.')),
        'nome_url_candidatura': '%s:%s' % (
            config.namespace, config.candidatura_model._meta.model_name),
        'pode_proclamar': (eleicao.pode_proclamar() and pode_operar and
                           all(user.has_perm(p)
                               for p in config.perms_proclamar)),
        'url_proclamar': config.url(config.eleicao_model, 'proclamar',
                                    eleicao.pk),
        'composicao_eleita': eleicao.composicao_eleita(),
        'destino_proclamacao': config.destino_proclamacao(eleicao),
        'numero_votantes': eleicao.votantes_aptos().count(),
        'numero_membros': eleicao.numero_membros(),
    }


class _BaseMixin(SwitchEleicaoMixin, PermissionRequiredMixin):
    config = None

    def get_permission_required(self):
        return (self.config.perm_operar,)

    def contexto_menu(self, eleicao):
        return {'root_pk': self.config.root_pk(eleicao),
                'subnav_template_name': self.config.subnav_template_name,
                'eleicao': eleicao,
                'url_eleicao': self.config.url_eleicao(eleicao)}


class AcaoEleicaoView(_BaseMixin, View):
    """Ação por POST na eleição, que volta para a página dela."""

    def get_eleicao(self):
        return get_object_or_404(self.config.eleicao_model,
                                 pk=self.kwargs['pk'])

    def cargo(self, eleicao):
        pk = self.request.POST.get('cargo') or ''
        if eleicao.por_chapa or not pk:
            return None
        return get_object_or_404(eleicao.cargo_model, pk=pk)

    def post(self, request, *args, **kwargs):
        eleicao = self.get_eleicao()
        try:
            self.executar(eleicao)
        except ValidationError as erro:
            for mensagem in erro.messages:
                messages.error(request, mensagem)
        return HttpResponseRedirect(self.config.url_eleicao(eleicao))

    def executar(self, eleicao):
        raise NotImplementedError


class AbrirRodadaView(AcaoEleicaoView):

    def executar(self, eleicao):
        rodada = servicos.abrir_rodada(eleicao, self.cargo(eleicao))
        messages.success(self.request, _('%(rodada)s aberto.') % {
            'rodada': rodada.descricao})


class AclamarView(AcaoEleicaoView):

    def executar(self, eleicao):
        rodada = servicos.aclamar(eleicao, self.cargo(eleicao))
        messages.success(self.request, rodada.resultado)


class _RodadaMixin(_BaseMixin):

    def get_rodada(self):
        if not hasattr(self, '_rodada'):
            self._rodada = get_object_or_404(
                self.config.rodada_model.objects.select_related(
                    'eleicao', 'cargo'), pk=self.kwargs['pk'])
        return self._rodada

    def url_eleicao(self):
        return self.config.url_eleicao(self.get_rodada().eleicao)

    @property
    def cancel_url(self):
        return self.url_eleicao()


class CancelarRodadaView(_RodadaMixin, View):

    def post(self, request, *args, **kwargs):
        rodada = self.get_rodada()
        url = self.url_eleicao()
        try:
            servicos.cancelar_rodada(rodada)
            messages.success(request, _('Rodada cancelada.'))
        except ValidationError as erro:
            for mensagem in erro.messages:
                messages.error(request, mensagem)
        return HttpResponseRedirect(url)


class RodadaFormView(_RodadaMixin, FormView):
    template_name = 'eleicao/rodada_form.html'
    precisa_aberta = True

    def _rodada_encerrada(self):
        if self.precisa_aberta and not self.get_rodada().aberta:
            messages.error(self.request, _('Esta rodada já foi encerrada.'))
            return HttpResponseRedirect(self.url_eleicao())
        return None

    def get(self, request, *args, **kwargs):
        return self._rodada_encerrada() or super().get(request, *args,
                                                       **kwargs)

    def post(self, request, *args, **kwargs):
        return self._rodada_encerrada() or super().post(request, *args,
                                                        **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['rodada'] = self.get_rodada()
        return kwargs

    def get_success_url(self):
        return self.url_eleicao()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rodada = self.get_rodada()
        context.update(self.contexto_menu(rodada.eleicao))
        context.update({
            'rodada': rodada,
            'title': format_html('{} <small>({})</small>', rodada.eleicao,
                                 rodada.descricao),
        })
        return context


class VotosNominaisView(RodadaFormView):
    """O operador lança os votos nominais (ou corrige os do tablet)."""
    form_class = VotosNominaisForm
    template_name = 'eleicao/rodada_votos.html'

    def form_valid(self, form):
        rodada = self.get_rodada()
        ip = get_client_ip(self.request)
        alterados = set(form.changed_data)
        try:
            with transaction.atomic():
                for parlamentar, escolha in form.votos():
                    # Só o que o operador mudou: os votos que chegaram pelo
                    # tablet enquanto a tela estava aberta ficam como estão.
                    if 'voto_%s' % parlamentar.pk not in alterados:
                        continue
                    if escolha is False:
                        servicos.remover_voto(rodada, parlamentar)
                    else:
                        servicos.registrar_voto(rodada, parlamentar, escolha,
                                                self.request.user, ip)
        except ValidationError as erro:
            form.add_error(None, erro)
            return self.form_invalid(form)
        messages.success(self.request, _('Votos gravados.'))
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['url_atualizar'] = self.request.path
        return context


class ContagemView(RodadaFormView):
    """Votação secreta: o operador lança a contagem das cédulas."""
    form_class = ContagemForm

    def form_valid(self, form):
        dados = form.cleaned_data
        try:
            servicos.lancar_contagem(
                self.get_rodada(), form.votos_por_candidatura(),
                dados['votos_brancos'], dados['votos_nulos'],
                dados['votantes'])
        except ValidationError as erro:
            form.add_error(None, erro)
            return self.form_invalid(form)
        messages.success(self.request, _('Contagem gravada. Confira e '
                                         'encerre a rodada para apurar.'))
        return super().form_valid(form)


class EncerrarRodadaView(RodadaFormView):
    form_class = EncerrarRodadaForm
    template_name = 'eleicao/rodada_encerrar.html'

    def form_valid(self, form):
        try:
            rodada, _apuracao = servicos.encerrar_rodada(
                self.get_rodada(), form.cleaned_data['membros'])
        except ValidationError as erro:
            form.add_error(None, erro)
            return self.form_invalid(form)
        messages.success(self.request, rodada.resultado)
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rodada = self.get_rodada()
        eleicao = rodada.eleicao
        if eleicao.nominal:
            votos = {v.parlamentar_id: v for v in rodada.votos.select_related(
                'candidatura__parlamentar')}
            context['quadro_votos'] = [
                (p, votos.get(p.pk)) for p in eleicao.votantes_aptos()]
        return context


class DesempateView(RodadaFormView):
    form_class = DesempateForm
    precisa_aberta = False

    def form_valid(self, form):
        try:
            rodada = servicos.decidir_empate(self.get_rodada(),
                                             form.escolhida())
        except ValidationError as erro:
            form.add_error(None, erro)
            return self.form_invalid(form)
        messages.success(self.request, rodada.resultado)
        return super().form_valid(form)


class ProclamarView(_BaseMixin, FormView):
    form_class = ProclamarForm
    template_name = 'eleicao/proclamar.html'

    def get_permission_required(self):
        return (self.config.perm_operar,) + tuple(self.config.perms_proclamar)

    def get_eleicao(self):
        if not hasattr(self, '_eleicao'):
            self._eleicao = get_object_or_404(self.config.eleicao_model,
                                              pk=self.kwargs['pk'])
        return self._eleicao

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['mesas'] = self.config.mesas_para_substituir(self.get_eleicao())
        return kwargs

    @property
    def cancel_url(self):
        return self.config.url_eleicao(self.get_eleicao())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        eleicao = self.get_eleicao()
        context.update(self.contexto_menu(eleicao))
        context.update({
            'title': format_html('{} <small>({})</small>', eleicao,
                                 _('Proclamação')),
            'composicao_eleita': eleicao.composicao_eleita(),
            'pode_proclamar': eleicao.pode_proclamar(),
        })
        return context

    def form_valid(self, form):
        eleicao = self.get_eleicao()
        try:
            self.config.proclamar(eleicao, form.cleaned_data.get('substituir'))
        except ValidationError as erro:
            form.add_error(None, erro)
            return self.form_invalid(form)
        messages.success(self.request, _('Eleição proclamada.'))
        return HttpResponseRedirect(self.config.url_eleicao(eleicao))


def urls_da_eleicao(config, prefixo):
    """As urls das ações, com os nomes que ``contexto_eleicao`` usa."""
    from django.conf.urls import url

    def view(classe):
        return type(classe.__name__, (classe,), {'config': config}).as_view()

    eleicao = config.eleicao_model._meta.model_name
    rodada = config.rodada_model._meta.model_name
    return [
        url(r'^%s%s/(?P<pk>\d+)/abrir$' % (prefixo, eleicao),
            view(AbrirRodadaView), name='%s_abrir' % eleicao),
        url(r'^%s%s/(?P<pk>\d+)/aclamar$' % (prefixo, eleicao),
            view(AclamarView), name='%s_aclamar' % eleicao),
        url(r'^%s%s/(?P<pk>\d+)/proclamar$' % (prefixo, eleicao),
            view(ProclamarView), name='%s_proclamar' % eleicao),
        url(r'^%s%s/(?P<pk>\d+)/votos$' % (prefixo, rodada),
            view(VotosNominaisView), name='%s_votos' % rodada),
        url(r'^%s%s/(?P<pk>\d+)/contagem$' % (prefixo, rodada),
            view(ContagemView), name='%s_contagem' % rodada),
        url(r'^%s%s/(?P<pk>\d+)/encerrar$' % (prefixo, rodada),
            view(EncerrarRodadaView), name='%s_encerrar' % rodada),
        url(r'^%s%s/(?P<pk>\d+)/cancelar$' % (prefixo, rodada),
            view(CancelarRodadaView), name='%s_cancelar' % rodada),
        url(r'^%s%s/(?P<pk>\d+)/desempate$' % (prefixo, rodada),
            view(DesempateView), name='%s_desempate' % rodada),
    ]

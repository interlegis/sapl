"""
Eleição dos cargos de uma comissão (Presidente, Vice etc.), numa reunião.
As views e os forms comuns estão em ``sapl.eleicao``.
"""
from django.contrib import messages
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.translation import ugettext_lazy as _

from sapl.comissoes.models import (CandidaturaComissao, EleicaoComissao,
                                   Reuniao, RodadaComissao)
from sapl.crud.base import RP_DETAIL, RP_LIST, MasterDetailCrud
from sapl.eleicao import servicos
from sapl.eleicao.forms import (CandidaturaFormBase, EleicaoFormBase,
                                fim_de_mandato_padrao)
from sapl.eleicao.models import MODALIDADE_CHOICES
from sapl.eleicao.views import (Configuracao, SwitchEleicaoMixin,
                                contexto_eleicao, urls_da_eleicao)


class EleicaoComissaoForm(EleicaoFormBase):

    class Meta(EleicaoFormBase.Meta):
        model = EleicaoComissao


class CandidaturaComissaoForm(CandidaturaFormBase):

    class Meta(CandidaturaFormBase.Meta):
        model = CandidaturaComissao


class ConfiguracaoComissao(Configuracao):
    eleicao_model = EleicaoComissao
    candidatura_model = CandidaturaComissao
    rodada_model = RodadaComissao
    namespace = 'sapl.comissoes'
    perm_operar = 'comissoes.change_eleicaocomissao'
    perms_proclamar = ('comissoes.change_participacao',)
    subnav_template_name = 'comissoes/subnav.yaml'

    @classmethod
    def root_pk(cls, eleicao):
        return eleicao.reuniao.comissao_id

    @classmethod
    def proclamar(cls, eleicao, substituir=None):
        return eleicao.proclamar()

    @classmethod
    def destino_proclamacao(cls, eleicao):
        return (reverse('sapl.comissoes:composicao_list',
                        kwargs={'pk': eleicao.reuniao.comissao_id}),
                _('Ver a composição da comissão'))


class EleicaoComissaoCrud(MasterDetailCrud):
    model = EleicaoComissao
    parent_field = 'reuniao'
    public = [RP_LIST, RP_DETAIL]

    class BaseMixin(SwitchEleicaoMixin, MasterDetailCrud.BaseMixin):
        list_field_names = ['titulo', 'modalidade', 'tipo_votacao',
                            'situacao']

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            reuniao = Reuniao.objects.get(pk=context['root_pk'])
            # O menu é o da comissão da reunião.
            context['root_pk'] = reuniao.comissao_id
            context['subnav_template_name'] = 'comissoes/subnav.yaml'
            return context

    class CreateView(MasterDetailCrud.CreateView):
        form_class = EleicaoComissaoForm
        layout_key = None

        def get_initial(self):
            reuniao = get_object_or_404(Reuniao, pk=self.kwargs['pk'])
            eleicao = EleicaoComissao(reuniao=reuniao)
            composicao = eleicao.composicao()
            fim = composicao.periodo.data_fim if composicao else None
            if fim is None and eleicao.legislatura:
                fim = fim_de_mandato_padrao(reuniao.data, eleicao.legislatura)
            return {
                'titulo': _('Eleição dos cargos da comissão'),
                'modalidade': MODALIDADE_CHOICES.cargo,
                'data_inicio_mandato': reuniao.data,
                'data_fim_mandato': fim,
            }

    class UpdateView(MasterDetailCrud.UpdateView):
        form_class = EleicaoComissaoForm
        layout_key = None

    class DetailView(MasterDetailCrud.DetailView):
        template_name = 'eleicao/eleicao_detail.html'

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            context.update(contexto_eleicao(ConfiguracaoComissao, self.object,
                                            self.request.user))
            return context


class CandidaturaComissaoCrud(MasterDetailCrud):
    model = CandidaturaComissao
    parent_field = 'eleicao'
    public = [RP_LIST, RP_DETAIL]

    class BaseMixin(SwitchEleicaoMixin, MasterDetailCrud.BaseMixin):
        list_field_names = ['numero', 'nome', 'cargo', 'parlamentar']

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            eleicao = EleicaoComissao.objects.select_related(
                'reuniao').get(pk=context['root_pk'])
            context['root_pk'] = eleicao.reuniao.comissao_id
            context['subnav_template_name'] = 'comissoes/subnav.yaml'
            context['eleicao'] = eleicao
            return context

    class CreateView(MasterDetailCrud.CreateView):
        form_class = CandidaturaComissaoForm
        layout_key = None

        def get_eleicao(self):
            return get_object_or_404(EleicaoComissao, pk=self.kwargs['pk'])

        def get_form_kwargs(self):
            kwargs = super().get_form_kwargs()
            kwargs['eleicao'] = self.get_eleicao()
            return kwargs

        def get_success_url(self):
            return ConfiguracaoComissao.url_eleicao(self.get_eleicao())

    class UpdateView(MasterDetailCrud.UpdateView):
        form_class = CandidaturaComissaoForm
        layout_key = None

        def get_success_url(self):
            return ConfiguracaoComissao.url_eleicao(self.object.eleicao)

    class DeleteView(MasterDetailCrud.DeleteView):

        def get_success_url(self):
            return ConfiguracaoComissao.url_eleicao(self.object.eleicao)

        def delete(self, request, *args, **kwargs):
            candidatura = self.get_object()
            bloqueio = servicos.candidaturas_bloqueadas(
                candidatura.eleicao, candidatura.cargo)
            if bloqueio:
                messages.error(request, bloqueio)
                return HttpResponseRedirect(
                    ConfiguracaoComissao.url_eleicao(candidatura.eleicao))
            return super().delete(request, *args, **kwargs)


urlpatterns_eleicao = urls_da_eleicao(ConfiguracaoComissao, 'comissao/')

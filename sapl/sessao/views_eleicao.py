"""
Eleição da Mesa Diretora numa sessão plenária. As views e os forms comuns
estão em ``sapl.eleicao``; aqui ficam só o que é da Mesa e as urls.
"""
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.translation import ugettext_lazy as _

from sapl.crud.base import RP_DETAIL, RP_LIST, MasterDetailCrud
from sapl.eleicao import servicos
from sapl.eleicao.forms import (CandidaturaFormBase, EleicaoFormBase,
                                fim_de_mandato_padrao)
from sapl.eleicao.models import TIPO_VOTACAO_CHOICES
from sapl.eleicao.views import (Configuracao, SwitchEleicaoMixin,
                                contexto_eleicao, eleicao_ativa,
                                urls_da_eleicao)
from sapl.sessao.models import (CandidaturaMesa, EleicaoMesa, RodadaMesa,
                                SessaoPlenaria)
from sapl.utils import get_client_ip


def subnav_da_sessao(sessao):
    if sessao.tipo.nome == 'Solene':
        return 'sessao/subnav-solene.yaml'
    return 'sessao/subnav.yaml'


class EleicaoMesaForm(EleicaoFormBase):

    class Meta(EleicaoFormBase.Meta):
        model = EleicaoMesa

    def __init__(self, *args, sessao=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.sessao = sessao if sessao is not None else \
            self.instance.sessao_plenaria

    def clean(self):
        cleaned_data = super().clean()
        legislatura = self.sessao.legislatura
        inicio = cleaned_data.get('data_inicio_mandato')
        fim = cleaned_data.get('data_fim_mandato')
        if inicio and fim and (inicio < legislatura.data_inicio or
                               fim > legislatura.data_fim):
            raise ValidationError(_(
                'O mandato da Mesa precisa estar dentro da legislatura '
                '(%(inicio)s a %(fim)s).') % {
                'inicio': legislatura.data_inicio.strftime('%d/%m/%Y'),
                'fim': legislatura.data_fim.strftime('%d/%m/%Y')})
        return cleaned_data


class CandidaturaMesaForm(CandidaturaFormBase):

    class Meta(CandidaturaFormBase.Meta):
        model = CandidaturaMesa


class ConfiguracaoMesa(Configuracao):
    eleicao_model = EleicaoMesa
    candidatura_model = CandidaturaMesa
    rodada_model = RodadaMesa
    namespace = 'sapl.sessao'
    perm_operar = 'sessao.change_eleicaomesa'
    # Proclamar cria a Mesa Diretora, que hoje é do Operador Geral.
    perms_proclamar = ('parlamentares.add_mesadiretora',
                       'parlamentares.add_composicaomesa')
    subnav_template_name = 'sessao/subnav.yaml'

    @classmethod
    def root_pk(cls, eleicao):
        return eleicao.sessao_plenaria_id

    @classmethod
    def mesas_para_substituir(cls, eleicao):
        return eleicao.mesas_no_periodo()

    @classmethod
    def proclamar(cls, eleicao, substituir=None):
        return eleicao.proclamar(substituir=substituir)

    @classmethod
    def destino_proclamacao(cls, eleicao):
        if not eleicao.mesa_diretora_id:
            return None
        return (reverse('sapl.parlamentares:composicaomesa_list',
                        kwargs={'pk': eleicao.mesa_diretora_id}),
                _('Ver a composição da %(mesa)s') % {
                    'mesa': eleicao.mesa_diretora})


class EleicaoMesaCrud(MasterDetailCrud):
    model = EleicaoMesa
    parent_field = 'sessao_plenaria'
    public = [RP_LIST, RP_DETAIL]

    class BaseMixin(SwitchEleicaoMixin, MasterDetailCrud.BaseMixin):
        list_field_names = ['titulo', 'modalidade', 'tipo_votacao',
                            'situacao']

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            sessao = SessaoPlenaria.objects.select_related('tipo').get(
                pk=context['root_pk'])
            context['subnav_template_name'] = subnav_da_sessao(sessao)
            return context

    class CreateView(MasterDetailCrud.CreateView):
        form_class = EleicaoMesaForm
        layout_key = None

        def get_sessao(self):
            return get_object_or_404(SessaoPlenaria, pk=self.kwargs['pk'])

        def get_form_kwargs(self):
            kwargs = super().get_form_kwargs()
            kwargs['sessao'] = self.get_sessao()
            return kwargs

        def get_initial(self):
            sessao = self.get_sessao()
            inicio = sessao.data_inicio
            return {
                'titulo': _('Eleição da Mesa Diretora'),
                'data_inicio_mandato': inicio,
                'data_fim_mandato': fim_de_mandato_padrao(
                    inicio, sessao.legislatura),
            }

    class UpdateView(MasterDetailCrud.UpdateView):
        form_class = EleicaoMesaForm
        layout_key = None

    class DetailView(MasterDetailCrud.DetailView):
        template_name = 'eleicao/eleicao_detail.html'

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            context.update(contexto_eleicao(ConfiguracaoMesa, self.object,
                                            self.request.user))
            return context


class CandidaturaMesaCrud(MasterDetailCrud):
    model = CandidaturaMesa
    parent_field = 'eleicao'
    public = [RP_LIST, RP_DETAIL]

    class BaseMixin(SwitchEleicaoMixin, MasterDetailCrud.BaseMixin):
        list_field_names = ['numero', 'nome', 'cargo', 'parlamentar']

        def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)
            eleicao = EleicaoMesa.objects.select_related(
                'sessao_plenaria__tipo').get(pk=context['root_pk'])
            # O menu é o da sessão da eleição.
            context['root_pk'] = eleicao.sessao_plenaria_id
            context['subnav_template_name'] = subnav_da_sessao(
                eleicao.sessao_plenaria)
            context['eleicao'] = eleicao
            return context

    class CreateView(MasterDetailCrud.CreateView):
        form_class = CandidaturaMesaForm
        layout_key = None

        def get_eleicao(self):
            return get_object_or_404(EleicaoMesa, pk=self.kwargs['pk'])

        def get_form_kwargs(self):
            kwargs = super().get_form_kwargs()
            kwargs['eleicao'] = self.get_eleicao()
            return kwargs

        def get_success_url(self):
            return ConfiguracaoMesa.url_eleicao(self.get_eleicao())

    class UpdateView(MasterDetailCrud.UpdateView):
        form_class = CandidaturaMesaForm
        layout_key = None

        def get_success_url(self):
            return ConfiguracaoMesa.url_eleicao(self.object.eleicao)

    class DeleteView(MasterDetailCrud.DeleteView):

        def get_success_url(self):
            return ConfiguracaoMesa.url_eleicao(self.object.eleicao)

        def delete(self, request, *args, **kwargs):
            candidatura = self.get_object()
            bloqueio = servicos.candidaturas_bloqueadas(
                candidatura.eleicao, candidatura.cargo)
            if bloqueio:
                messages.error(request, bloqueio)
                return HttpResponseRedirect(
                    ConfiguracaoMesa.url_eleicao(candidatura.eleicao))
            return super().delete(request, *args, **kwargs)


urlpatterns_eleicao = urls_da_eleicao(ConfiguracaoMesa, 'sessao/')


# -----------------------------------------------------------------------------
# Painel e tablet. Só a eleição da Mesa passa pelo painel do plenário.

def rodada_no_painel(sessao):
    """
    A rodada que o painel mostra: a aberta na sessão ou, sem nenhuma aberta,
    a última encerrada (o chamador decide se ela é mais recente que a
    última matéria votada).
    """
    if not eleicao_ativa():
        return None
    rodadas = RodadaMesa.objects.filter(
        eleicao__sessao_plenaria=sessao).select_related('eleicao', 'cargo')
    aberta = rodadas.filter(aberta=True).first()
    if aberta:
        return aberta
    return rodadas.filter(aberta=False).order_by(
        'data_hora_encerramento', 'id').last()


def dados_eleicao_painel(response, rodada, mostrar_voto):
    """Acrescenta a eleição aos dados que o painel consulta."""
    eleicao = rodada.eleicao
    votos = {v.parlamentar_id: v for v in rodada.votos.select_related(
        'candidatura__parlamentar')}
    for presente in response.get('presentes', []):
        voto = votos.get(presente['parlamentar_id'])
        if voto is None:
            presente['voto'] = ''
        elif rodada.aberta and not mostrar_voto:
            presente['voto'] = 'Voto Informado'
        else:
            presente['voto'] = voto.voto_rotulo

    candidaturas = []
    resultados = (rodada.resultados.select_related('candidatura__parlamentar')
                  .order_by('candidatura__numero') if rodada.aberta
                  else rodada.resultados_ordenados())
    for resultado in resultados:
        candidatura = resultado.candidatura
        candidaturas.append({
            'numero': candidatura.numero,
            'nome': candidatura.rotulo,
            'integrantes': ['%s: %s' % (i.cargo, i.parlamentar.nome_parlamentar)
                            for i in candidatura.integrantes.select_related(
                                'cargo', 'parlamentar')],
            'votos': None if rodada.aberta or rodada.aclamacao
            else resultado.votos,
            'vencedora': candidatura.pk == rodada.vencedora_id,
        })

    response.update({
        'eleicao': {
            'titulo': eleicao.titulo,
            'cargo': str(rodada.cargo) if rodada.cargo_id
            else str(_('Mesa completa (chapa)')),
            'rodada': '%sº escrutínio' % rodada.numero,
            # Um cargo de candidatura única pode ser aclamado mesmo numa
            # eleição nominal ou por cédula.
            'tipo_votacao': str(_('Aclamação')) if rodada.aclamacao
            else eleicao.get_tipo_votacao_display(),
            'nominal': eleicao.nominal,
            'aberta': rodada.aberta,
            'aclamacao': rodada.aclamacao,
            'candidaturas': candidaturas,
            'brancos': rodada.votos_brancos,
            'nulos': rodada.votos_nulos,
            'votantes': rodada.votantes,
            'votos_registrados': len(votos),
            'resultado': '' if rodada.aberta else rodada.resultado,
        },
        # O painel mostra o voto de cada presente só na votação nominal.
        'tipo_votacao': 'Nominal' if eleicao.nominal else
        eleicao.get_tipo_votacao_display(),
        'registro': not rodada.aberta,
        'msg_painel': str(_('Eleição da Mesa')),
    })
    return response


def rodada_do_tablet():
    """A rodada nominal aberta que os tablets mostram."""
    if not eleicao_ativa():
        return None
    return RodadaMesa.objects.filter(
        aberta=True, eleicao__tipo_votacao=TIPO_VOTACAO_CHOICES.nominal
    ).select_related('eleicao__sessao_plenaria', 'cargo').first()


def contexto_tablet(rodada, parlamentar):
    eleicao = rodada.eleicao
    sessao = eleicao.sessao_plenaria
    context = {
        'eleicao_rodada': rodada,
        'eleicao': eleicao,
        'sessao': sessao,
        'sessao_id': sessao.pk,
        'data': sessao.data_inicio,
        'hora': sessao.hora_inicio,
        'candidaturas': rodada.participantes(),
    }
    if not eleicao.votantes_aptos().filter(pk=parlamentar.pk).exists():
        context['error_message'] = str(_(
            'Você não está presente na sessão da eleição ou não tem mandato '
            'na legislatura.'))
        return context
    voto = rodada.votos.filter(parlamentar=parlamentar).select_related(
        'candidatura__parlamentar').first()
    if voto:
        context['voto_parlamentar'] = voto.voto_rotulo
        context['status_message'] = str(_(
            'Voto registrado. Você pode trocá-lo até o encerramento.'))
    else:
        context['status_message'] = str(_('Aguardando seu voto.'))
    return context


def votar_pelo_tablet(request, rodada, parlamentar):
    """Grava o voto que chegou do tablet. Devolve a mensagem de erro, se
    houver."""
    escolha = request.POST.get('voto_eleicao', '')
    candidatura = None
    if escolha != 'branco':
        candidatura = next((c for c in rodada.participantes()
                            if str(c.pk) == escolha), None)
        if candidatura is None:
            return str(_('Voto inválido.'))
    try:
        servicos.registrar_voto(rodada, parlamentar, candidatura,
                                request.user, get_client_ip(request))
    except ValidationError as erro:
        return ' '.join(erro.messages)
    return ''


def get_eleicoes_mesa(sessao_plenaria):
    """Bloco "Eleição da Mesa" do resumo, do extrato e dos relatórios.
    Só mostra rodadas encerradas."""
    eleicoes = []
    for eleicao in EleicaoMesa.objects.filter(
            sessao_plenaria=sessao_plenaria).order_by('id'):
        rodadas = []
        for rodada in eleicao.rodadas.filter(aberta=False).select_related(
                'cargo').order_by('id'):
            rodadas.append({
                'descricao': rodada.descricao,
                'aclamacao': rodada.aclamacao,
                'resultados': [(str(r.candidatura), r.votos)
                               for r in rodada.resultados_ordenados()],
                'brancos': rodada.votos_brancos,
                'nulos': rodada.votos_nulos,
                'votantes': rodada.votantes,
                'resultado': rodada.resultado,
            })
        eleicoes.append({
            'eleicao': eleicao,
            'rodadas': rodadas,
            'composicao': eleicao.composicao_eleita(),
        })
    return {'eleicoes_mesa': eleicoes}

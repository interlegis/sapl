
from django.apps.registry import apps
from rest_framework.decorators import action
from rest_framework.response import Response

from drfautoapi.drfautoapi import ApiViewSetConstrutor, \
    customize, wrapper_queryset_response_for_drf_action
from sapl.api.serializers import ChoiceSerializer,\
    SessaoPlenariaECidadaniaSerializer
from sapl.base.models import AppConfig, DOC_ADM_OSTENSIVO
from sapl.sessao.models import SessaoPlenaria, ExpedienteSessao,\
    Correspondencia, VotoParlamentar, restringe_sessoes_visiveis,\
    restringe_registros_de_sessoes_visiveis
from sapl.utils import choice_anos_com_sessaoplenaria


ApiViewSetConstrutor.build_class(
    [
        apps.get_app_config('sessao')
    ]
)


@customize(SessaoPlenaria)
class _SessaoPlenariaViewSet:

    def get_queryset(self):
        qs = super().get_queryset()
        # actions com wrapper_queryset_response_for_drf_action trocam o model
        if qs.model is SessaoPlenaria:
            qs = restringe_sessoes_visiveis(qs, self.request.user)
        return qs

    @action(detail=False)
    def years(self, request, *args, **kwargs):
        years = choice_anos_com_sessaoplenaria()

        serializer = ChoiceSerializer(years, many=True)
        return Response(serializer.data)

    @action(detail=True)
    def expedientes(self, request, *args, **kwargs):
        self.get_object()
        return self.get_expedientes()

    @wrapper_queryset_response_for_drf_action(model=ExpedienteSessao)
    def get_expedientes(self):
        return self.get_queryset().filter(sessao_plenaria_id=self.kwargs['pk'])

    @action(detail=True)
    def ecidadania(self, request, *args, **kwargs):
        self.serializer_class = SessaoPlenariaECidadaniaSerializer
        return self.retrieve(request, *args, **kwargs)

    @action(detail=False, url_path='ecidadania')
    def ecidadania_list(self, request, *args, **kwargs):
        self.serializer_class = SessaoPlenariaECidadaniaSerializer
        return self.list(request, *args, **kwargs)


class _RestringeSessoesVisiveisMixin:

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.user.is_authenticated:
            return qs
        return qs.filter(sessao_plenaria__in=restringe_sessoes_visiveis(
            SessaoPlenaria.objects.all(), self.request.user))


class _RestringeRegistrosDeSessoesVisiveisMixin:
    """
    Para votações, votos e leituras, que chegam à sessão pela ordem do dia
    ou pelo expediente.
    """

    def get_queryset(self):
        return restringe_registros_de_sessoes_visiveis(
            super().get_queryset(), self.request.user)


for _model in apps.get_app_config('sessao').get_models():
    if _model is SessaoPlenaria:
        continue
    _campos = {f.name for f in _model._meta.fields}
    if 'sessao_plenaria' in _campos:
        _mixin = _RestringeSessoesVisiveisMixin
    elif {'ordem', 'expediente'} <= _campos:
        _mixin = _RestringeRegistrosDeSessoesVisiveisMixin
    else:
        continue
    customize(_model)(type('_%sViewSet' % _model.__name__, (_mixin,), {}))


@customize(VotoParlamentar)
class _VotoParlamentarViewSet:

    def get_queryset(self):
        """
        Na votação nominal, o voto dado pelo tablet fica sem votacao até a
        Mesa encerrar a votação. Como no painel (sapl.painel.views.get_votos),
        esse voto só aparece se a Casa exibe o voto antes do encerramento
        (AppConfig.mostrar_voto). Quem pode alterar votos vê todos.
        """
        qs = super().get_queryset()
        if self.request.user.has_perm('sessao.change_votoparlamentar') or \
                AppConfig.attr('mostrar_voto'):
            return qs
        return qs.filter(votacao__isnull=False)


@customize(Correspondencia)
class _CorrespondenciaViewSet:

    def get_queryset(self):
        """
        O super() já restringe às sessões visíveis (laço acima). Sem login,
        valem também as regras de CorrespondenciaCrud e do resumo da sessão:
        no modo restritivo de documentos administrativos, nenhuma
        correspondência; no ostensivo, só as de documento não restrito.
        """
        qs = super().get_queryset()
        if self.request.user.is_authenticated:
            return qs

        comportamento = AppConfig.attr('documentos_administrativos')
        if comportamento != DOC_ADM_OSTENSIVO:
            return qs.none()
        return qs.filter(documento__restrito=False)

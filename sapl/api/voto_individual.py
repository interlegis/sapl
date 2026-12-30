"""
API do voto individual (tablet do SAPL ou de terceiros), v1.

    GET  /api/sessao/votante/estado/   o que o tablet deve mostrar
    POST /api/sessao/votante/voto/     {rodada_id, voto, request_id, seq}
    GET  /api/sessao/votante/voto/?rodada_id=&request_id=
                                       confirmação depois de perder a
                                       resposta do POST

Autenticação por token (Authorization: Token ...) ou sessão (com
X-CSRFToken). A conta precisa de parlamentares.can_vote e de um cadastro
de Votante: o parlamentar do voto é sempre o da conta, nunca um campo do
pedido. As recusas voltam com status HTTP e um código estável
(sapl.votacao.servicos.Codigo). Documentação: docs/api-voto-individual.md.
"""
from django.core.exceptions import PermissionDenied
from drf_spectacular.utils import (OpenApiParameter, extend_schema,
                                   inline_serializer)
from rest_framework import permissions, serializers, status
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from sapl.painel.views import (VOTOS_REAIS, _resolve_votante_context,
                               _save_voto_individual)
from sapl.painel.voto import voto_na_rodada
from sapl.parlamentares.models import Votante
from sapl.sessao.models import RodadaVotacao
from sapl.utils import get_client_ip
from sapl.votacao.models import Canal
from sapl.votacao.servicos import Codigo, ErroVotacao, uuid_ou_erro


RECIBO = inline_serializer('ReciboVoto', {
    'evento_id': serializers.IntegerField(),
    'rodada_id': serializers.UUIDField(),
    'rodada_situacao': serializers.CharField(),
    'parlamentar_id': serializers.IntegerField(),
    'voto': serializers.CharField(),
    'tipo': serializers.CharField(),
    'request_id': serializers.UUIDField(allow_null=True),
    'seq': serializers.IntegerField(allow_null=True),
    'registrado_em': serializers.DateTimeField(),
    'reenvio': serializers.BooleanField(required=False),
})
ERRO = inline_serializer('ErroVoto', {
    'codigo': serializers.CharField(), 'mensagem': serializers.CharField()})
PEDIDO = inline_serializer('PedidoVoto', {
    'rodada_id': serializers.UUIDField(),
    'voto': serializers.ChoiceField(choices=VOTOS_REAIS),
    'request_id': serializers.UUIDField(
        required=False, help_text='Gerado pelo cliente por voto; repetido '
                                  'nas novas tentativas do mesmo voto.'),
    'seq': serializers.IntegerField(
        required=False, min_value=0, help_text='Crescente por rodada no '
                                               'aparelho.'),
})
ESTADO = inline_serializer('EstadoVotante', {
    'versao': serializers.IntegerField(),
    'tipo': serializers.CharField(),
    'parlamentar_id': serializers.IntegerField(),
    'sessao_id': serializers.IntegerField(allow_null=True),
    'materia': serializers.DictField(allow_null=True),
    'item': serializers.DictField(allow_null=True),
    'rodada_id': serializers.UUIDField(allow_null=True),
    'rodada_numero': serializers.IntegerField(allow_null=True),
    'opcoes': serializers.ListField(child=serializers.CharField()),
    'pode_votar': serializers.BooleanField(),
    'motivo': serializers.CharField(allow_null=True),
    'mensagem': serializers.CharField(allow_null=True),
    'voto': serializers.CharField(allow_null=True),
    'recibo': RECIBO,
})


def _erro(e):
    return Response({'codigo': e.codigo, 'mensagem': str(e.message)},
                    status=e.status)


class PodeVotar(permissions.BasePermission):
    message = 'A conta não tem permissão de voto ou cadastro de Votante.'

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and
                    user.has_perm('parlamentares.can_vote') and
                    Votante.objects.filter(user=user).exists())


class _VotanteAPIView(APIView):
    permission_classes = (PodeVotar,)
    throttle_classes = (ScopedRateThrottle,)


class EstadoVotanteView(_VotanteAPIView):
    """
    Estado do votante: a sessão e a matéria em votação, a rodada (que o
    voto precisa informar), se pode votar agora e, se já votou nesta
    rodada, o recibo do último voto gravado.
    """
    throttle_scope = 'voto_individual_estado'

    @extend_schema(tags=['voto individual'], responses={200: ESTADO, 403: ERRO})
    def get(self, request):
        try:
            context, context_vars = _resolve_votante_context(request)
        except PermissionDenied:
            return Response({'codigo': Codigo.SEM_VOTANTE,
                             'mensagem': PodeVotar.message}, status=403)
        materia = context.get('materia')
        item = context_vars.get('ordem_dia') or context_vars.get('expediente')
        motivo = context.get('error_message')
        return Response({
            'versao': 1,
            'tipo': 'materia',
            'parlamentar_id': context_vars['votante'].parlamentar_id,
            'sessao_id': context.get('sessao_id'),
            'materia': {'id': materia.id, 'texto': str(materia),
                        'ementa': materia.ementa} if materia else None,
            'item': {'id': item.pk,
                     'etapa': 'ordemdia' if context_vars.get('ordem_dia')
                     else 'expediente'} if item else None,
            'rodada_id': context.get('rodada_id'),
            'rodada_numero': context.get('rodada_numero'),
            'opcoes': list(VOTOS_REAIS),
            'pode_votar': bool(context.get('rodada_id')) and not motivo,
            'motivo': str(motivo) if motivo else None,
            'mensagem': context.get('status_message'),
            'voto': context.get('voto_parlamentar'),
            'recibo': context.get('recibo'),
        })


class VotoVotanteView(_VotanteAPIView):
    throttle_scope = 'voto_individual'

    def get_throttles(self):
        # A confirmação (GET) não consome a cota do voto.
        if self.request.method == 'GET':
            self.throttle_scope = 'voto_individual_estado'
        return super().get_throttles()

    @extend_schema(tags=['voto individual'], request=PEDIDO, responses={
        201: RECIBO, 200: RECIBO, 400: ERRO, 403: ERRO, 404: ERRO,
        409: ERRO, 429: ERRO})
    def post(self, request):
        try:
            _, context_vars = _resolve_votante_context(request)
        except PermissionDenied:
            return Response({'codigo': Codigo.SEM_VOTANTE,
                             'mensagem': PodeVotar.message}, status=403)
        dados = request.data
        try:
            recibo = _save_voto_individual(
                request._request, context_vars,
                voto_valor=dados.get('voto') or '',
                ip=get_client_ip(request),
                rodada_id=dados.get('rodada_id') or '',
                request_id=dados.get('request_id') or '',
                seq=dados.get('seq') if dados.get('seq') is not None else '',
                canal=Canal.TABLET_API)
        except ErroVotacao as e:
            return _erro(e)
        return Response(recibo, status=status.HTTP_200_OK if recibo['reenvio']
                        else status.HTTP_201_CREATED)

    @extend_schema(tags=['voto individual'], parameters=[
        OpenApiParameter('rodada_id', str, required=True),
        OpenApiParameter('request_id', str)],
        responses={200: RECIBO, 400: ERRO, 404: ERRO})
    def get(self, request):
        votante = Votante.objects.select_related('parlamentar').get(
            user=request.user)
        try:
            rodada_uuid = uuid_ou_erro(request.query_params.get('rodada_id'),
                                       'rodada_id')
            pedido = uuid_ou_erro(request.query_params.get('request_id'),
                                  'request_id')
            if rodada_uuid is None:
                raise ErroVotacao('Informe rodada_id.', status=400,
                                  codigo=Codigo.PEDIDO_INVALIDO)
            rodada = RodadaVotacao.objects.filter(uuid=rodada_uuid).first()
            if rodada is None:
                raise ErroVotacao('Rodada de votação não encontrada.',
                                  status=404,
                                  codigo=Codigo.RODADA_INEXISTENTE)
        except ErroVotacao as e:
            return _erro(e)
        recibo = voto_na_rodada(rodada, votante.parlamentar, pedido)
        if recibo is None:
            return Response({'codigo': 'sem_voto',
                             'mensagem': 'Nenhum voto gravado para este '
                                         'pedido nesta rodada.',
                             'rodada_situacao': rodada.situacao},
                            status=404)
        return Response(recibo)

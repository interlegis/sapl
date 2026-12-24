"""
Rodadas e eventos de votação na API automática: só leitura. As rodadas
abertas ficam de fora para anônimos (a votação ainda não terminou), e os
eventos exigem a permissão de listagem (Operador de Sessão Plenária).
"""
from drfautoapi.drfautoapi import customize
from sapl.sessao.models import EventoVotacao, RodadaVotacao
from sapl.votacao.models import SituacaoRodada

SOMENTE_LEITURA = ['get', 'head', 'options']


@customize(RodadaVotacao)
class _RodadaVotacaoViewSet:
    http_method_names = SOMENTE_LEITURA

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.user.is_authenticated:
            return qs
        return qs.exclude(situacao=SituacaoRodada.ABERTA)


@customize(EventoVotacao)
class _EventoVotacaoViewSet:
    http_method_names = SOMENTE_LEITURA

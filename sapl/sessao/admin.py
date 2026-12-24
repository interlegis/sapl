from django.contrib import admin

from sapl.sessao.models import (EventoVotacao, ExpedienteMateria, OrdemDia,
                                RodadaVotacao)
from sapl.utils import register_all_models_in_admin


class NoAdminAccessModelAdmin(admin.ModelAdmin):
    """
    SAPL não usa as páginas de admin e desencoraja seu uso — e votacao_aberta/
    registro_aberto só podem ser alterados com segurança através do fluxo de
    abrir_votacao()/VotacaoNominalAbstract (sapl/sessao/views.py), que
    garante a invariante de no máximo uma matéria aberta por vez. Em vez de
    apenas tornar os campos somente-leitura, o acesso ao admin é desabilitado
    por completo para estes dois modelos.
    """

    def has_view_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.register(OrdemDia, NoAdminAccessModelAdmin)
admin.site.register(ExpedienteMateria, NoAdminAccessModelAdmin)


class SomenteLeituraModelAdmin(admin.ModelAdmin):
    """
    Rodadas e eventos só mudam pelo fluxo de votação: no admin, só consulta
    (auditoria).
    """

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RodadaVotacao)
class RodadaVotacaoAdmin(SomenteLeituraModelAdmin):
    list_display = ('uuid', 'sessao_plenaria', 'materia', 'etapa', 'numero',
                    'situacao', 'aberta_em', 'encerrada_em')
    list_filter = ('situacao', 'etapa')
    search_fields = ('uuid',)


@admin.register(EventoVotacao)
class EventoVotacaoAdmin(SomenteLeituraModelAdmin):
    list_display = ('data_hora', 'rodada', 'tipo', 'canal', 'parlamentar',
                    'voto', 'user', 'ip', 'request_id', 'seq', 'codigo')
    list_filter = ('tipo', 'canal', 'codigo')
    search_fields = ('rodada__uuid', 'request_id')

# register_all_models_in_admin já pula modelos já registrados acima
register_all_models_in_admin(__name__)

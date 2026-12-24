from django.contrib import admin
from django.shortcuts import redirect
from django.utils.translation import ugettext_lazy as _
from ratelimit.decorators import ratelimit

from sapl.base.models import AuditLog
from sapl.settings import LOGIN_RATE
from sapl.utils import ratelimit_ip, register_all_models_in_admin

register_all_models_in_admin(__name__)

admin.site.site_title = 'Administração - SAPL'
admin.site.site_header = 'Administração - SAPL'

# O mesmo limite de requisições por endereço do /login/ (LoginSapl).
admin.site.login = ratelimit(key=ratelimit_ip,
                             rate=LOGIN_RATE,
                             method=ratelimit.UNSAFE,
                             block=True)(admin.site.login)


class AuditLogAdmin(admin.ModelAdmin):
    pass

    def has_add_permission(self, request):
        return False

    # def has_change_permission(self, request, obj=None):
    #     return False
    #
    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        pass

    def delete_model(self, request, obj):
        pass

    def save_related(self, request, form, formsets, change):
        pass


# Na linha acima register_all_models_in_admin registrou AuditLog
admin.site.unregister(AuditLog)
admin.site.register(AuditLog, AuditLogAdmin)

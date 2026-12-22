import django
from django.utils.translation import ugettext_lazy as _


class AppConfig(django.apps.AppConfig):
    name = 'sapl.base'
    label = 'base'
    verbose_name = _('Dados Básicos')

    def ready(self):
        from sapl.base import receivers
        # sapl.relatorios não é um app instalado; a configuração do ReportLab
        # é feita aqui para não depender da ordem dos imports.
        from sapl.relatorios.rml import configura_reportlab
        configura_reportlab()

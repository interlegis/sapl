"""Preparação de dados para os relatórios em RML (trml2pdf).

Os geradores em sapl.relatorios.templates concatenam os valores recebidos
direto no XML do RML. Por isso, todo texto vindo do banco é escapado antes
de chegar a eles (escapa_rml): é o escape que impede a injeção de marcação
RML, inclusive de <image file="..."/>.
"""
from xml.sax.saxutils import escape

from django.utils.functional import Promise

_ENTIDADES = {'"': '&quot;'}


def configura_reportlab():
    """Recusa URLs em imagens citadas no RML.

    O open_for_read do ReportLab tenta primeiro abrir o nome como caminho
    local (é assim que o logotipo entra) e só depois confere trustedSchemes
    e trustedHosts, que aqui barram http, ftp e file:. Chamada no ready()
    de sapl.base, antes da primeira leitura do rl_config.
    """
    from reportlab import rl_config
    rl_config.trustedHosts = ['localhost.invalid']
    rl_config.trustedSchemes = ['data']


def escapa_rml(valor, exceto=()):
    """Escapa recursivamente strings em listas, tuplas e dicts. As chaves de
    dict em `exceto` são mantidas como estão."""
    if isinstance(valor, (str, Promise)):
        return escape(str(valor), _ENTIDADES)
    if isinstance(valor, dict):
        return {k: v if k in exceto else escapa_rml(v, exceto)
                for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return type(valor)(escapa_rml(v, exceto) for v in valor)
    return valor

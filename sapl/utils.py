import csv
import string
from functools import wraps
import hashlib
import io
from itertools import groupby, chain
import logging
from operator import itemgetter
import os
import platform
import re
import sys
import tempfile
from time import time
from unicodedata import normalize as unicodedata_normalize
import unicodedata

from crispy_forms.helper import FormHelper
from crispy_forms.layout import Button, HTML, Fieldset, Div
from django import forms
from django.apps import apps
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.contenttypes.fields import (GenericForeignKey, GenericRel,
                                                GenericRelation)
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile, InMemoryUploadedFile, \
    TemporaryUploadedFile
from django.core.mail import get_connection
from django.db import models, transaction
from django.db.models import Q
from django.db.models.fields.related import ForeignKey
from django.forms import BaseForm
from django.forms.widgets import SplitDateTimeWidget, ClearableFileInput
from django.shortcuts import redirect
from django.http.response import JsonResponse, HttpResponse
from django.utils import six, timezone
from django.utils.safestring import mark_safe
from django.utils.translation import ugettext_lazy as _
import django_filters
from easy_thumbnails import source_generators
import magic
import mimetypes
import requests
from unipath.path import Path
from xlsxwriter.workbook import Workbook

from sapl.crispy_layout_mixin import (form_actions, SaplFormHelper,
                                      SaplFormLayout, to_row)
from sapl.armazenamento import ArmazenamentoArquivos
from sapl.settings import MAX_DOC_UPLOAD_SIZE

# (26/10/2018): O separador foi mudador de '/' para 'K'
# por conta dos leitores de códigos de barra, que trocavam
# a '/' por '&' ou ';'
SEPARADOR_HASH_PROPOSICAO = 'K'

TIME_PATTERN = '^([0-1]?[0-9]|2[0-3]):[0-5][0-9]$'

MIN_PASSWORD_LENGTH = 8


def is_weak_password(password):
    pwd_has_lowercase = False
    pwd_has_uppercase = False
    pwd_has_number = False
    pwd_has_special_char = False

    for c in password:
        if c.isdigit():
            pwd_has_number = True
        elif c.islower():
            pwd_has_lowercase = True
        elif c.isupper():
            pwd_has_uppercase = True
        elif c in list(string.punctuation):
            pwd_has_special_char = True

    return len(password) < MIN_PASSWORD_LENGTH or not (pwd_has_lowercase and pwd_has_uppercase
                                                       and pwd_has_number and pwd_has_special_char)

def groups_remove_user(user, groups_name):
    from django.contrib.auth.models import Group

    if not isinstance(groups_name, list):
        groups_name = [groups_name, ]
    for group_name in groups_name:
        if not group_name or not user.groups.filter(
                name=group_name).exists():
            continue
        g = Group.objects.get_or_create(name=group_name)[0]
        user.groups.remove(g)


def groups_add_user(user, groups_name):
    from django.contrib.auth.models import Group

    if not isinstance(groups_name, list):
        groups_name = [groups_name, ]
    for group_name in groups_name:
        if not group_name or user.groups.filter(
                name=group_name).exists():
            continue
        g = Group.objects.get_or_create(name=group_name)[0]
        user.groups.add(g)


def num_materias_por_tipo(qs, attr_tipo='tipo'):
    """
        :argument um QuerySet em MateriaLegislativa
        :return um dict com o mapeamento {tipo: <quantidade de materias>},
                se não existir o matéria para o tipo informado então não
                haverá entrada no dicionário.
    """
    qtdes = {}

    if attr_tipo == 'tipo':
        def sort_function(m):
            return m.tipo
    else:
        def sort_function(m):
            return m.materia.tipo

    # select_related eh importante por questoes de desempenho, pois caso
    # contrario ele realizara uma consulta ao banco para cada iteracao,
    # na key do groupby (uma alternativa é só usar tipo_id, na chave).
    qs2 = qs.select_related(attr_tipo).order_by(attr_tipo + '_id')

    for key, values in groupby(qs2, key=sort_function):
        # poderia usar qtdes[key] = len(list(values)) aqui, mas
        # desse modo economiza memória RAM
        qtdes[key] = sum(1 for x in values)
    return qtdes


def validar_arquivo(arquivo, nome_campo):
    rejeita_conteudo_ativo(arquivo)
    if len(arquivo.name) > 200:
        raise ValidationError(
            "Certifique-se de que o nome do arquivo no "
            "campo '" + nome_campo + "' tenha no máximo 200 caracteres "
                                     "(ele possui {})".format(len(arquivo.name))
        )
    if arquivo.size > MAX_DOC_UPLOAD_SIZE:
        raise ValidationError(
            "O arquivo " + nome_campo + " deve ser menor que "
                                        "{0:.1f} mb, o tamanho atual desse arquivo é {1:.1f} mb".format(
                (MAX_DOC_UPLOAD_SIZE / 1024) / 1024,
                (arquivo.size / 1024) / 1024
            )
        )


def pil_image(source, exif_orientation=False, **options):
    return source_generators.pil_image(source, exif_orientation, **options)


def dont_break_out(value, max_part=50):
    _safe = value.split()

    def chunkstring(string):
        return re.findall('.{%d}' % max_part, string)

    def __map(a):
        if len(a) <= max_part:
            return a
        return '<br>' + '<br>'.join(chunkstring(a))

    _safe = map(__map, _safe)
    _safe = ' '.join(_safe)

    _safe = mark_safe(_safe)
    return value


def clear_thumbnails_cache(queryset, field):
    for r in queryset:
        assert hasattr(r, field), _(
            'Objeto da listagem não possui o campo informado')

        if not getattr(r, field):
            continue

        path = Path(getattr(r, field).path)

        if not path.exists():
            continue

        cache_files = path.parent.walk()

        for cf in cache_files:
            if cf != path:
                cf.remove()


def normalize(txt):
    return unicodedata_normalize(
        'NFKD', txt).encode('ASCII', 'ignore').decode('ASCII')


def get_settings_auth_user_model():
    return getattr(settings, 'AUTH_USER_MODEL', 'auth.User')


autor_label = '''
    <div class="col-xs-12">
       Autor: <span id="nome_autor" name="nome_autor">
                {% if form.autor.value %}
                    {{form.autor.value}}
                {% endif %}
              </span>
    </div>
'''

autor_modal = '''
   <div id="modal_autor" title="Selecione o Autor" align="center">
       <form>
           <input id="q" type="text" />
           <input id="pesquisar" type="submit" value="Pesquisar"
               class="btn btn-primary btn-sm"/>
       </form>
       <div id="div-resultado"></div>
       <input type="submit" id="selecionar" value="Selecionar"
              hidden="true" />
   </div>
'''


def montar_row_autor(name):
    autor_row = to_row(
        [(name, 0),
         (Button('pesquisar',
                 'Pesquisar Autor',
                 css_class='btn btn-primary btn-sm'), 2),
         (Button('limpar',
                 'Limpar Autor',
                 css_class='btn btn-primary btn-sm'), 10)])

    return autor_row


# TODO: Esta função é utilizada?


def montar_helper_autor(self):
    autor_row = montar_row_autor('nome')
    self.helper = SaplFormHelper()
    self.helper.layout = SaplFormLayout(*self.get_layout())

    # Adiciona o novo campo 'autor' e mecanismo de busca
    self.helper.layout[0][0].append(HTML(autor_label))
    self.helper.layout[0][0].append(HTML(autor_modal))
    self.helper.layout[0][1] = autor_row

    # Adiciona espaço entre o novo campo e os botões
    # self.helper.layout[0][4][1].append(HTML('<br /><br />'))

    # Remove botões que estão fora do form
    self.helper.layout[1].pop()

    # Adiciona novos botões dentro do form
    self.helper.layout[0][4][0].insert(2, form_actions(more=[
        HTML('<a href="{{ view.cancel_url }}"'
             ' class="btn btn-dark">Cancelar</a>')]))


class SelectSubmitChangeWidget(forms.Select):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.attrs.update({'onchange': 'this.form.submit();'})


class SaplGenericForeignKey(GenericForeignKey):

    def __init__(
            self,
            ct_field='content_type',
            fk_field='object_id',
            for_concrete_model=True,
            verbose_name=''):
        super().__init__(ct_field, fk_field, for_concrete_model)
        self.verbose_name = verbose_name


class SaplGenericRelation(GenericRelation):
    """
    Extenção da class GenericRelation para implmentar o atributo fields_search

    fields_search é uma tupla de tuplas de dois strings no padrão de construção
        de campos porém com [Field Lookups][ref_1]

        exemplo:
            [No Model Parlamentar em][ref_2] existe a implementação dessa
            classe no atributo autor. Parlamentar possui três informações
            relevantes para buscas realacionadas a Autor:

                - nome_completo;
                - nome_parlamentar; e
                - filiacao__partido__sigla

            que devem ser pesquisados, coincidentemente
            pelo FieldLookup __icontains

            portanto a estrutura de fields_search seria:
                fields_search=(
                    ('nome_completo', '__icontains'),
                    ('nome_parlamentar', '__icontains'),
                    ('filiacao__partido__sigla', '__icontains'),
                )


    [ref_1]: https://docs.djangoproject.com/el/1.10/topics/db/queries/
             #field-lookups
    [ref_2]: https://github.com/interlegis/sapl/blob/master/sapl/
             parlamentares/models.py
    """

    def __init__(self, to, fields_search=(), **kwargs):
        assert 'related_query_name' in kwargs, _(
            'SaplGenericRelation não pode ser instanciada sem '
            'related_query_name.')

        assert fields_search, _(
            'SaplGenericRelation não pode ser instanciada sem fields_search.')

        for field in fields_search:
            # descomente para ver todas os campos que são elementos de busca
            # print(kwargs['related_query_name'], field)

            assert isinstance(field, (tuple, list)), _(
                'fields_search deve ser um array de tuplas ou listas.')

            assert len(field) <= 3, _(
                'cada tupla de fields_search deve possuir até 3 strings')

            # TODO implementar assert para validar campos do Model e lookups

        self.fields_search = fields_search
        super().__init__(to, **kwargs)


class ImageThumbnailFileInput(ClearableFileInput):
    template_name = 'widgets/image_thumbnail.html'


class RangeWidgetOverride(forms.MultiWidget):

    def __init__(self, attrs=None):
        widgets = (forms.DateInput(format='%d/%m/%Y',
                                   attrs={'class': 'dateinput form-control',
                                          'placeholder': 'Inicial'}),
                   forms.DateInput(format='%d/%m/%Y',
                                   attrs={'class': 'dateinput form-control',
                                          'placeholder': 'Final'}))
        super(RangeWidgetOverride, self).__init__(widgets, attrs)

    def decompress(self, value):
        if value:
            return [value.start, value.stop]
        return []

    def render(self, name, value, attrs=None, renderer=None):
        rendered_widgets = []
        for i, x in enumerate(self.widgets):
            rendered_widgets.append(
                x.render(
                    '%s_%d' % (name, i), value[i] if value else ''
                )
            )

        html = '<div class="col-sm-6">%s</div><div class="col-sm-6">%s</div>' \
               % tuple(rendered_widgets)
        return '<div class="row">%s</div>' % html


class CustomSplitDateTimeWidget(SplitDateTimeWidget):

    def render(self, name, value, attrs=None, renderer=None):
        rendered_widgets = []
        for i, x in enumerate(self.widgets):
            x.attrs['class'] += ' form-control'
            rendered_widgets.append(
                x.render(
                    '%s_%d' % (name, i), self.decompress(
                        value)[i] if value else ''
                )
            )

        html = '<div class="col-6">%s</div><div class="col-6">%s</div>' \
               % tuple(rendered_widgets)
        return '<div class="row">%s</div>' % html


def register_all_models_in_admin(module_name, exclude_list=[]):
    appname = module_name.split('.')
    appname = appname[1] if appname[0] == 'sapl' else appname[0]
    app = apps.get_app_config(appname)
    for model in app.get_models():

        class CustomModelAdmin(admin.ModelAdmin):
            list_display = [f.name for f in model._meta.fields
                            if f.name != 'id' and f.name not in exclude_list]

        if not admin.site.is_registered(model):
            admin.site.register(model, CustomModelAdmin)


def xstr(s):
    return '' if s is None else str(s)


def get_client_ip(request):
    """Endereço do cliente pela mesma regra da API (NUM_PROXIES do DRF):
    conta-se API_NUM_PROXIES a partir do fim do X-Forwarded-For, nunca o
    primeiro item, que o cliente escolhe. Valor que não seja IP (cabeçalho
    malformado ou NUM_PROXIES vazio) cai no REMOTE_ADDR."""
    import ipaddress

    from ratelimit.core import ip_mask
    from rest_framework.throttling import BaseThrottle

    ip = BaseThrottle().get_ident(request)
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        ip = request.META.get('REMOTE_ADDR') or '0.0.0.0'
    return ip_mask(ip)


def ratelimit_ip(group, request):
    """
        Ignore group param in django-ratelimit==3.0.1
    """
    return get_client_ip(request)


def _arquivo_local_para_pdf(caminho_url):
    """Arquivo em disco correspondente a uma URL de /static/ ou de /media/
    pública, ou None. De media só entra o que sapl.base.media entregaria a
    quem não tem login (livre_para_anonimo)."""
    from django.contrib.staticfiles import finders
    from sapl.base.media import livre_para_anonimo

    if caminho_url.startswith(settings.STATIC_URL):
        relativo = caminho_url[len(settings.STATIC_URL):]
        raiz = settings.STATIC_ROOT
        caminho = os.path.join(raiz, relativo)
        if not os.path.isfile(caminho):
            encontrado = finders.find(relativo)
            if not encontrado:
                return None
            return os.path.realpath(encontrado)
    elif caminho_url.startswith(settings.MEDIA_URL):
        relativo = caminho_url[len(settings.MEDIA_URL):]
        if not livre_para_anonimo(relativo):
            return None
        raiz = settings.MEDIA_ROOT
        caminho = os.path.join(raiz, relativo)
    else:
        return None

    raiz = os.path.realpath(raiz)
    caminho = os.path.realpath(caminho)
    if not caminho.startswith(raiz + os.sep) or not os.path.isfile(caminho):
        return None
    return caminho


def pdf_url_fetcher(url, *args, **kwargs):
    """url_fetcher do WeasyPrint que não faz requisições de rede.

    Só são carregados URIs data: e arquivos de /static/ e da parte pública de
    /media/, lidos do disco qualquer que seja o host da URL. O resto é
    recusado, e o WeasyPrint gera o PDF sem o recurso. Em DEBUG, o servidor
    de desenvolvimento do frontend (localhost) continua acessível.
    """
    import mimetypes
    from urllib.parse import unquote, urlparse

    from weasyprint import default_url_fetcher

    if url.startswith('data:'):
        return default_url_fetcher(url, *args, **kwargs)

    partes = urlparse(url)
    if settings.DEBUG and partes.scheme in ('http', 'https') and \
            partes.hostname in ('localhost', '127.0.0.1'):
        return default_url_fetcher(url, *args, **kwargs)

    caminho = None
    if partes.scheme in ('http', 'https'):
        caminho = _arquivo_local_para_pdf(unquote(partes.path))
    if caminho is None:
        raise ValueError('Recurso externo não permitido no PDF: %s' % url)

    return {
        'file_obj': open(caminho, 'rb'),
        'mime_type': mimetypes.guess_type(caminho)[0],
        'redirected_url': url,
    }


def endereco_publico_configurado():
    """Se os links enviados por e-mail não dependem de um Host escolhido
    pelo cliente: SAPL_BASE_URL definido ou ALLOWED_HOSTS sem '*'."""
    return bool(settings.SAPL_BASE_URL) or '*' not in settings.ALLOWED_HOSTS


class EnderecoPublicoObrigatorioMixin:
    """Desativa a tela que envia por e-mail links montados com
    get_base_url quando, sem endereço público configurado, o Host dos
    links seria o escolhido por quem faz a requisição."""
    servico_indisponivel = _('Serviço indisponível')

    def dispatch(self, request, *args, **kwargs):
        if endereco_publico_configurado():
            return super().dispatch(request, *args, **kwargs)
        logging.getLogger(__name__).warning(
            '%s bloqueado: defina SAPL_BASE_URL ou ALLOWED_HOSTS.',
            type(self).__name__)
        messages.error(request, _(
            '{}: o endereço público do SAPL não foi configurado. Procure o '
            'administrador do sistema.').format(self.servico_indisponivel))
        return redirect(request.META.get('HTTP_REFERER', '/'))


def get_base_url(request):
    if settings.SAPL_BASE_URL:
        return settings.SAPL_BASE_URL

    current_domain = request.get_host()
    protocol = 'https' if request.is_secure() else 'http'
    return "{0}://{1}".format(protocol, current_domain)


def create_barcode(value, width=170, height=50, dpi=72):
    """
    creates a base64 encoded barcode PNG image
    """
    from base64 import b64encode
    from reportlab.graphics.barcode import createBarcodeDrawing

    value_bytes = bytes(value, "ascii")
    barcode = createBarcodeDrawing(
        'Code128',
        value=value_bytes,
        barWidth=width,
        height=height,
        fontSize=2,
        humanReadable=True
    )
    # Lower DPI prevents Cairo surface from blowing up
    png_bytes = barcode.asString("png", dpi=dpi)
    return b64encode(png_bytes).decode("utf-8")


YES_NO_CHOICES = [(True, _('Sim')), (False, _('Não'))]


def listify(function):
    @wraps(function)
    def f(*args, **kwargs):
        return list(function(*args, **kwargs))

    return f


LISTA_DE_UFS = [
    ('AC', 'Acre'),
    ('AL', 'Alagoas'),
    ('AP', 'Amapá'),
    ('AM', 'Amazonas'),
    ('BA', 'Bahia'),
    ('CE', 'Ceará'),
    ('DF', 'Distrito Federal'),
    ('ES', 'Espírito Santo'),
    ('GO', 'Goiás'),
    ('MA', 'Maranhão'),
    ('MT', 'Mato Grosso'),
    ('MS', 'Mato Grosso do Sul'),
    ('MG', 'Minas Gerais'),
    ('PR', 'Paraná'),
    ('PB', 'Paraíba'),
    ('PA', 'Pará'),
    ('PE', 'Pernambuco'),
    ('PI', 'Piauí'),
    ('RJ', 'Rio de Janeiro'),
    ('RN', 'Rio Grande do Norte'),
    ('RS', 'Rio Grande do Sul'),
    ('RO', 'Rondônia'),
    ('RR', 'Roraima'),
    ('SC', 'Santa Catarina'),
    ('SE', 'Sergipe'),
    ('SP', 'São Paulo'),
    ('TO', 'Tocantins'),
    ('EX', 'Exterior'),
]

RANGE_ANOS = [(year, year) for year in range(timezone.now().year + 1,
                                             1889, -1)]

RANGE_MESES = [
    (1, 'Janeiro'),
    (2, 'Fevereiro'),
    (3, 'Março'),
    (4, 'Abril'),
    (5, 'Maio'),
    (6, 'Junho'),
    (7, 'Julho'),
    (8, 'Agosto'),
    (9, 'Setembro'),
    (10, 'Outubro'),
    (11, 'Novembro'),
    (12, 'Dezembro'),
]

RANGE_DIAS_MES = [(n, n) for n in range(1, 32)]


def ANO_CHOICES():
    return [('', '---------')] + RANGE_ANOS


def choice_anos(model):
    try:
        anos_list = model.objects.all().distinct(
            'ano').order_by('-ano').values_list('ano', 'ano')
        return list(anos_list)
    except Exception:
        return []


def choice_anos_com_materias():
    from sapl.materia.models import MateriaLegislativa
    return choice_anos(MateriaLegislativa)


def choice_anos_com_normas():
    from sapl.norma.models import NormaJuridica
    return choice_anos(NormaJuridica)


def choice_tipos_normas():
    from sapl.norma.models import TipoNormaJuridica
    return [(id, descricao) for (id, descricao) in
            TipoNormaJuridica.objects.all().values_list('id', 'descricao')]


def choice_anos_com_protocolo():
    from sapl.protocoloadm.models import Protocolo
    return choice_anos(Protocolo)


def choice_anos_com_documentoadministrativo():
    from sapl.protocoloadm.models import DocumentoAdministrativo
    return choice_anos(DocumentoAdministrativo)


def choice_anos_com_sessaoplenaria():
    try:
        from sapl.sessao.models import SessaoPlenaria
        anos_list = SessaoPlenaria.objects.all().dates('data_inicio', 'year')
        # a listagem deve ser em ordem descrescente, mas por algum motivo
        # a adicao de .order_by acima depois do all() nao surte efeito
        # apos a adicao do .dates(), por isso o reversed() abaixo
        anos = [(k.year, k.year) for k in reversed(anos_list)]
        return anos
    except Exception:
        return []


def choice_force_optional(callable):
    """ Django-filter faz algo que tenha o mesmo sentido em ChoiceFilter,
        no entanto, as funções choice_anos_... podem ser usadas em formulários
        comuns de adição e/ou edição, com a particularidade de terem
        required=False.
        Neste caso para ser possível contar com a otimização de apenas mostrar anos
        que estejam na base de dados e ainda colocar o item opcional '---------',
        é necessário encapsular então, as funções choice_anos_... com a
        esta função choice_force_optional... isso ocorre e foi aplicado
        inicialmente no cadastro de documentos administrativos onde tem-se
        opcionalmente a possibilidade de colocar o ano do protocolo.
        Em ChoiceFilter choice_force_optional não deve ser usado pois duplicaria
        o item opcional '---------' já que ChoiceFilter já o adiciona, como dito
        anteriormente.
    """

    def _func():
        return [('', '---------')] + callable()

    return _func


FILTER_OVERRIDES_DATEFIELD = {
    'filter_class': django_filters.DateFromToRangeFilter,
    'extra': lambda f: {
        'label': '%s (%s)' % (f.verbose_name, _('Inicial - Final')),
        'widget': RangeWidgetOverride
    }
}


class FilterOverridesMetaMixin:
    filter_overrides = {
        models.DateField: FILTER_OVERRIDES_DATEFIELD,
        models.DateTimeField: FILTER_OVERRIDES_DATEFIELD
    }


# Extensões que o navegador pode executar como página na origem do SAPL.
# Não depender só de mimetypes: sem /etc/mime.types (imagem slim) várias
# destas não são reconhecidas. Manter em sincronia com sapl.conf.
EXTENSOES_ATIVAS = {
    '.html', '.htm', '.xhtml', '.xht', '.shtml', '.svg', '.svgz', '.xml',
    '.xsl', '.xslt', '.rdf', '.js', '.mjs', '.mht', '.mhtml', '.rss', '.atom',
    '.mml', '.kml', '.xspf',
}

MIMES_ATIVOS = {
    'text/html', 'application/xhtml+xml', 'image/svg+xml', 'text/xml',
    'application/xml', 'application/javascript', 'text/javascript',
}


def tipo_ativo(mime):
    """MIME que o navegador renderiza como documento capaz de rodar script."""
    if not mime:
        return False
    mime = mime.lower()
    return (mime in MIMES_ATIVOS or 'html' in mime or 'javascript' in mime
            or mime.endswith('/xml') or mime.endswith('+xml'))


def rejeita_conteudo_ativo(arquivo):
    """Recusa uploads que o navegador executaria como página, pela extensão
    ou pelo conteúdo. Arquivos já gravados não são checados, para não impedir
    a edição de registros antigos."""
    if not isinstance(arquivo, UploadedFile):
        return
    if os.path.splitext(arquivo.name)[1].lower() in EXTENSOES_ATIVAS or \
            tipo_ativo(mimetypes.guess_type(arquivo.name)[0]):
        raise ValidationError(_('Tipo de arquivo não permitido.'))
    arquivo.seek(0)
    mime = magic.from_buffer(arquivo.read(2048), mime=True)
    arquivo.seek(0)
    if tipo_ativo(mime):
        raise ValidationError(_('Tipo de arquivo não permitido.'))

TIPOS_TEXTO_PERMITIDOS = (
    'application/vnd.oasis.opendocument.text',
    'application/x-vnd.oasis.opendocument.text',
    'application/pdf',
    'application/x-pdf',
    'application/acrobat',
    'applications/vnd.pdf',
    'text/pdf',
    'text/x-pdf',
    'text/plain',
    'text/csv',
    'application/vnd.ms-excel',
    'application/csv',
    'application/txt',
    'browser/internal',
    'text/anytext',
    'widetext/plain',
    'widetext/paragraph',
    'application/msword',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    # Formatos editáveis de planilha/CSV (atende à gravação de relatórios do PNTP).
    'text/csv',
    'application/csv',
    'text/comma-separated-values',
    'application/vnd.ms-excel',  # .xls
    'application/x-ole-storage',  # .xls (detecção OLE2 legada do libmagic)
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',  # .xlsx
    'application/vnd.oasis.opendocument.spreadsheet',  # .ods / calc
    'application/x-vnd.oasis.opendocument.spreadsheet',
)

TIPOS_IMG_PERMITIDOS = (
    'image/jpeg',
    'image/jpg',
    'image/jpe_',
    'image/pjpeg',
    'image/vnd.swiftview-jpeg',
    'application/jpg',
    'application/x-jpg',
    'image/pjpeg',
    'image/pipeg',
    'image/vnd.swiftview-jpeg',
    'image/x-xbitmap',
    'image/bmp',
    'image/x-bmp',
    'image/x-bitmap',
    'image/png',
    'application/png',
    'application/x-png',
)


def fabrica_validador_de_tipos_de_arquivo(lista, nome):
    def restringe_tipos_de_arquivo(value):
        rejeita_conteudo_ativo(value)

        filename = value.name if type(value) in (
            InMemoryUploadedFile, TemporaryUploadedFile
        ) else value.path

        if not os.path.splitext(filename)[1][:1]:
            raise ValidationError(_(
                'Não é possível fazer upload de arquivos sem extensão.'))
        try:
            mime = magic.from_buffer(value.read(), mime=True)
            if mime not in lista:
                raise ValidationError(_('Tipo de arquivo não suportado'))
        except FileNotFoundError:
            raise ValidationError(_('Arquivo não encontrado'))

    # o nome é importante para as migrations
    restringe_tipos_de_arquivo.__name__ = nome
    return restringe_tipos_de_arquivo


restringe_tipos_de_arquivo_txt = fabrica_validador_de_tipos_de_arquivo(
    TIPOS_TEXTO_PERMITIDOS, 'restringe_tipos_de_arquivo_txt')

restringe_tipos_de_arquivo_img = fabrica_validador_de_tipos_de_arquivo(
    TIPOS_IMG_PERMITIDOS, 'restringe_tipos_de_arquivo_img')


def intervalos_tem_intersecao(a_inicio, a_fim, b_inicio, b_fim):
    maior_inicio = max(a_inicio, b_inicio)
    menor_fim = min(a_fim, b_fim)
    return maior_inicio <= menor_fim


class MateriaPesquisaOrderingFilter(django_filters.OrderingFilter):
    choices = (
        ('', 'Selecione'),
        ('dataC', 'Data, Tipo, Ano, Numero - Ordem Crescente'),
        ('dataD', 'Data, Tipo, Ano, Numero - Ordem Decrescente'),
        ('tipoC', 'Tipo, Ano, Numero, Data - Ordem Crescente'),
        ('tipoD', 'Tipo, Ano, Numero, Data - Ordem Decrescente')
    )
    order_by_mapping = {
        '': [],
        'dataC': ['data_apresentacao', 'tipo__sigla', 'ano', 'numero'],
        'dataD': ['-data_apresentacao', '-tipo__sigla', '-ano', '-numero'],
        'tipoC': ['tipo__sigla', 'ano', 'numero', 'data_apresentacao'],
        'tipoD': ['-tipo__sigla', '-ano', '-numero', '-data_apresentacao'],
    }

    def __init__(self, *args, **kwargs):
        kwargs['choices'] = self.choices
        super(MateriaPesquisaOrderingFilter, self).__init__(*args, **kwargs)

    def filter(self, qs, value):
        _value = self.order_by_mapping[value[0]] if value else value
        return super().filter(qs, _value)


class NormaPesquisaOrderingFilter(django_filters.OrderingFilter):
    choices = (
        ('', 'Selecione'),
        ('dataC', 'Data, Tipo, Ano, Numero - Ordem Crescente'),
        ('dataD', 'Data, Tipo, Ano, Numero - Ordem Decrescente'),
        ('tipoC', 'Tipo, Ano, Numero, Data - Ordem Crescente'),
        ('tipoD', 'Tipo, Ano, Numero, Data - Ordem Decrescente')
    )
    order_by_mapping = {
        '': [],
        'dataC': ['data', 'tipo', 'ano', 'numero'],
        'dataD': ['-data', '-tipo', '-ano', '-numero'],
        'tipoC': ['tipo', 'ano', 'numero', 'data'],
        'tipoD': ['-tipo', '-ano', '-numero', '-data'],
    }

    def __init__(self, *args, **kwargs):
        kwargs['choices'] = self.choices
        super(NormaPesquisaOrderingFilter, self).__init__(*args, **kwargs)

    def filter(self, qs, value):
        _value = self.order_by_mapping[value[0]] if value else value
        return super().filter(qs, _value)


class FileFieldCheckMixin(BaseForm):

    def _check(self):
        cleaned_data = super(FileFieldCheckMixin, self).clean()
        errors = []
        for name, campo in self.fields.items():
            if isinstance(campo, forms.fields.FileField):
                error = self.errors.get(name)
                if error:
                    msgs = [e.replace('Certifique-se de que o arquivo',
                                      "Certifique-se de que o nome do "
                                      "arquivo no campo '{}'".format(
                                          campo.label))
                            for e in error]
                    for msg in msgs:
                        errors.append(msg)

                arquivo = self.cleaned_data.get(name)
                if arquivo and not isinstance(arquivo, UploadedFile):
                    if not os.path.exists(arquivo.path):
                        errors.append("Arquivo referenciado no campo "
                                      " '%s' inexistente! Marque a "
                                      "opção Limpar e Salve." % campo.label)
        if errors:
            raise ValidationError(errors)
        return cleaned_data

    def clean(self):
        """ Alias for _check() """
        return self._check()


class AnoNumeroOrderingFilter(django_filters.OrderingFilter):
    choices = (('DEC', 'Ordem Decrescente'),
               ('CRE', 'Ordem Crescente'),)
    order_by_mapping = {
        'DEC': ['-ano', '-numero'],
        'CRE': ['ano', 'numero'],
    }

    def __init__(self, *args, **kwargs):
        kwargs['choices'] = self.choices
        super(AnoNumeroOrderingFilter, self).__init__(*args, **kwargs)

    def filter(self, qs, value):
        _value = self.order_by_mapping[value[0]] if value else value
        return super().filter(qs, _value)


def gerar_hash_arquivo(arquivo, pk, block_size=2 ** 20):
    md5 = hashlib.md5()
    arq = open(arquivo, 'rb')
    while True:
        data = arq.read(block_size)
        if not data:
            break
        md5.update(data)
    return 'P' + md5.hexdigest() + SEPARADOR_HASH_PROPOSICAO + pk


class ChoiceWithoutValidationField(forms.ChoiceField):

    def validate(self, value):
        if self.required and not value:
            raise ValidationError(
                self.error_messages['required'], code='required')


def models_with_gr_for_model(model):
    return list(map(
        lambda x: x.related_model,
        filter(
            lambda obj: obj.is_relation and
                        hasattr(obj, 'field') and
                        isinstance(obj, GenericRel),

            model._meta.get_fields(include_hidden=True))
    ))


def generic_relations_for_model(model):
    """
    Esta função retorna uma lista de tuplas de dois elementos, onde o primeiro
    elemento é um model qualquer que implementa SaplGenericRelation (SGR), o
    segundo elemento é uma lista de todas as SGR's que pode haver dentro do
    model retornado na primeira posição da tupla.

    Exemplo: No Sapl, o model Parlamentar tem apenas uma SGR para Autor.
                Se no Sapl existisse apenas essa SGR, o resultado dessa função
                seria:
                    [   #Uma Lista de tuplas
                        (   # cada tupla com dois elementos
                            sapl.parlamentares.models.Parlamentar,
                            [<sapl.utils.SaplGenericRelation: autor>]
                        ),
                    ]
    """
    return list(map(
        lambda x: (x,
                   list(filter(
                       lambda field: (
                               isinstance(
                                   field, SaplGenericRelation) and
                               field.related_model == model),
                       x._meta.get_fields(include_hidden=True)))),
        models_with_gr_for_model(model)
    ))


def texto_upload_path(instance, filename, subpath='', pk_first=False):
    """
    O path gerado por essa função leva em conta a pk de instance.
    isso não é possível naturalmente em uma inclusão pois a implementação
    do django framework chama essa função antes do metodo save

    Por outro lado a forma como vinha sendo formada os paths para os arquivos
    são improdutivas e inconsistentes. Exemplo: usava se o valor de __str__
    do model Proposicao que retornava a descrição da proposição, não retorna
    mais, para uma pasta formar o path do texto_original.
    Ora, o resultado do __str__ citado é totalmente impróprio para ser o nome
    de uma pasta.

    Para colocar a pk no path, a solução encontrada foi implementar o método
    save nas classes que possuem atributo do tipo FileField, implementação esta
    que guarda o FileField em uma variável independente e temporária para savar
    o object sem o arquivo e, logo em seguida, salvá-lo novamente com o arquivo
    Ou seja, nas inclusões que já acomparem um arquivo, haverá dois saves,
    um para armazenar toda a informação e recuperar o pk, e outro logo em
    seguida para armazenar o arquivo. Os dois saves são feitos por
    salva_com_arquivos.
    """

    filename = re.sub(r'\s', '_', normalize(filename.strip()).lower())

    from sapl.materia.models import Proposicao
    from sapl.protocoloadm.models import DocumentoAdministrativo
    if isinstance(instance, (DocumentoAdministrativo, Proposicao)):
        prefix = 'private'
    else:
        prefix = 'public'

    str_path = ('./sapl/%(prefix)s/%(model_name)s/'
                '%(subpath)s/%(pk)s/%(filename)s')

    if pk_first:
        str_path = ('./sapl/%(prefix)s/%(model_name)s/'
                    '%(pk)s/%(subpath)s/%(filename)s')

    if subpath is None:
        subpath = '_'

    path = str_path % \
           {
               'prefix': prefix,
               'model_name': instance._meta.model_name,
               'pk': instance.pk,
               'subpath': subpath,
               'filename': filename
           }

    return path


def salva_com_arquivos(instance, campos_arquivo, force_insert=False,
                       force_update=False, using=None, update_fields=None):
    """
    Implementa o save dos models cujo caminho de arquivo leva a pk (ver
    texto_upload_path). Na inclusão com arquivo, grava primeiro sem os
    arquivos de campos_arquivo, para obter a pk, e depois com eles.

    As duas gravações ficam na mesma transação: se a do arquivo falhar (disco
    cheio, por exemplo), não fica no banco um registro sem o arquivo. A
    segunda gravação é sempre uma atualização, porque repetir o force_insert
    que o QuerySet.create() (usado pela API) passa inseriria a mesma pk duas
    vezes.
    """
    arquivos = {campo: getattr(instance, campo) for campo in campos_arquivo}

    if instance.pk or not any(arquivos.values()):
        return models.Model.save(instance, force_insert=force_insert,
                                 force_update=force_update,
                                 using=using,
                                 update_fields=update_fields)

    try:
        with transaction.atomic(using=using):
            for campo in arquivos:
                setattr(instance, campo, None)
            models.Model.save(instance, force_insert=force_insert,
                              force_update=force_update,
                              using=using,
                              update_fields=update_fields)
            for campo, arquivo in arquivos.items():
                setattr(instance, campo, arquivo)
            return models.Model.save(instance, using=using)
    except Exception:
        # a inclusão foi desfeita: a instância volta a ser nova
        instance.pk = None
        instance._state.adding = True
        for campo, arquivo in arquivos.items():
            setattr(instance, campo, arquivo)
        raise


def qs_override_django_filter(self):
    if not hasattr(self, '_qs'):
        valid = self.is_bound and self.form.is_valid()

        if self.is_bound and not valid:
            """if self.strict == STRICTNESS.RAISE_VALIDATION_ERROR:
                raise forms.ValidationError(self.form.errors)
            elif bool(self.strict) == STRICTNESS.RETURN_NO_RESULTS:"""
            self._qs = self.queryset.none()
            return self._qs
            # else STRICTNESS.IGNORE...  ignoring

        # start with all the results and filter from there
        qs = self.queryset.all()
        for name, filter_ in six.iteritems(self.filters):
            value = None
            if valid:
                value = self.form.cleaned_data[name]
            else:
                raw_value = self.form[name].value()
                try:
                    value = self.form.fields[name].clean(raw_value)
                except forms.ValidationError:
                    """if self.strict == STRICTNESS.RAISE_VALIDATION_ERROR:
                        raise
                    elif bool(self.strict) == STRICTNESS.RETURN_NO_RESULTS:"""
                    self._qs = self.queryset.none()
                    return self._qs
                    # else STRICTNESS.IGNORE...  ignoring

            if value is not None:  # valid & clean data
                qs = qs._next_is_sticky()
                qs = filter_.filter(qs, value)

        self._qs = qs

    return self._qs


def filiacao_data(parlamentar, data_inicio, data_fim=None):
    from sapl.parlamentares.models import Filiacao

    filiacoes = _filiacoes_prefetchadas(parlamentar, data_inicio, data_fim)

    if filiacoes is None:
        filiacoes_parlamentar = Filiacao.objects.filter(
            parlamentar=parlamentar)

        filiacoes = filiacoes_parlamentar.filter(Q(
            data__lte=data_inicio,
            data_desfiliacao__isnull=True) | Q(
            data__lte=data_inicio,
            data_desfiliacao__gte=data_inicio))

        if data_fim:
            filiacoes = filiacoes | filiacoes_parlamentar.filter(
                data__gte=data_inicio,
                data__lte=data_fim)

    return ' | '.join([f.partido.sigla for f in filiacoes])


def _filiacoes_prefetchadas(parlamentar, data_inicio, data_fim=None):
    """Aplica em memória o mesmo predicado de `filiacao_data`, quando
    `filiacao_set` já veio prefetchado.

    O resumo/ata da sessão chama `filiacao_data_filter` duas vezes por
    parlamentar exibido; sem isso cada chamada custa 1+N queries. Retorna
    `None` quando não há prefetch, para que o chamador use o caminho SQL.

    O queryset do prefetch deve replicar `Filiacao.Meta.ordering` para que a
    sequência de siglas saia idêntica à da consulta ao banco.
    """
    if not data_inicio:
        return None

    cache = getattr(parlamentar, '_prefetched_objects_cache', None)
    if not cache:
        return None

    cache_name = parlamentar.filiacao_set.field.remote_field.get_cache_name()
    if cache_name not in cache:
        return None

    def selecionada(f):
        if f.data <= data_inicio and (f.data_desfiliacao is None
                                      or f.data_desfiliacao >= data_inicio):
            return True
        if data_fim:
            return data_inicio <= f.data <= data_fim
        return False

    return [f for f in cache[cache_name] if selecionada(f)]


def parlamentares_ativos(data_inicio, data_fim=None):
    from sapl.parlamentares.models import Mandato, Parlamentar
    '''
    :param data_inicio: define a data de inicial do período desejado
    :param data_fim: define a data final do período desejado
    :return: queryset dos parlamentares ativos naquele período
    '''
    mandatos_ativos = Mandato.objects.filter(Q(
        data_inicio_mandato__lte=data_inicio,
        data_fim_mandato__isnull=True) | Q(
        data_inicio_mandato__lte=data_inicio,
        data_fim_mandato__gte=data_inicio))
    if data_fim:
        mandatos_ativos = mandatos_ativos | Mandato.objects.filter(
            data_inicio_mandato__gte=data_inicio,
            data_inicio_mandato__lte=data_fim)
    else:
        mandatos_ativos = mandatos_ativos | Mandato.objects.filter(
            data_inicio_mandato__gte=data_inicio)

    parlamentares_id = mandatos_ativos.values_list(
        'parlamentar_id',
        flat=True).distinct('parlamentar_id').order_by('parlamentar_id')

    return Parlamentar.objects.filter(id__in=parlamentares_id)


def filter_url_sem_pagina(query_dict):
    """
    Monta o sufixo '&campo=valor...' que o template paginacao.html coloca
    depois de '?page=N', preservando os filtros da pesquisa.

    Todas as ocorrências de 'page' são removidas. Se a página atual fosse
    junto, o link teria 'page' duas vezes e, como o Django usa o último valor
    repetido, a navegação ficaria presa na página atual, com a URL crescendo
    a cada clique.
    """
    qr = query_dict.copy()
    qr.pop('page', None)
    return ('&' + qr.urlencode()) if qr else ''


def show_results_filter_set(qr):
    query_params = set(qr.keys())
    if ((len(query_params) == 1 and 'iframe' in query_params) or
            len(query_params) == 0):
        return False

    return True


def sort_lista_chave(lista, chave):
    """
    :param lista: Uma list a ser ordenada .
    :param chave: Algum atributo (chave) que está presente na lista e qual
    deve ser usado para a ordenação da nova
    lista.
    :return: A lista ordenada pela chave passada.
    """
    lista_ordenada = sorted(lista, key=itemgetter(chave))
    return lista_ordenada


def get_mime_type_from_file_extension(filename):
    ext = filename.split('.')[-1]
    if ext == 'odt':
        mime = 'application/vnd.oasis.opendocument.text'
    else:
        mime = "application/%s" % (ext,)
    return mime


def ExtraiTag(texto, posicao):
    for i in range(posicao, len(texto)):
        if (texto[i] == '>'):
            return i + 1


def RemoveTag(texto):
    textoSaida = ''
    i = 0

    while (i < len(texto)):

        if (texto[i] == '<'):
            i = ExtraiTag(texto, i)

        else:
            textoSaida += texto[i]
            i += 1

    return textoSaida


def remover_acentos(string):
    return unicodedata.normalize('NFKD', string).encode('ASCII', 'ignore').decode()


def mail_service_configured(request=None):
    logger = logging.getLogger(__name__)

    if settings.EMAIL_RUNNING is None:
        result = True
        try:
            connection = get_connection()
            connection.open()
        except Exception as e:
            logger.error(str(e))
            result = False
        finally:
            connection.close()
        settings.EMAIL_RUNNING = result

    return settings.EMAIL_RUNNING


def google_recaptcha_configured():
    from sapl.base.models import AppConfig

    return not AppConfig.attr('google_recaptcha_site_key') == ''


def sapn_is_enabled():
    import waffle
    return waffle.switch_is_active('SAPLN_SWITCH')


def timing(f):
    @wraps(f)
    def wrap(*args, **kw):
        logger = logging.getLogger(__name__)
        ts = time()
        result = f(*args, **kw)
        te = time()
        logger.info('function:%r args:[%r, %r] took: %2.4f sec' %
                    (f.__name__, args, kw, te - ts))
        return result

    return wrap


def cached_call(key, timeout=300):
    def cache_decorator(f):
        @wraps(f)
        def wrap(*args, **kw):
            result = cache.get(key)
            if not result:
                result = f(*args, **kw)
                cache.set(key, result, timeout)
            return result

        return wrap
    return cache_decorator


def delete_cached_entry(key):
    cache.delete(key)


@timing
def lista_anexados(principal):
    from sapl.materia.models import MateriaLegislativa
    from sapl.materia.models import Anexada
    from sapl.protocoloadm.models import Anexado

    if isinstance(principal, MateriaLegislativa):
        anexados = {a.materia_anexada for a in Anexada.objects.select_related(
            'materia_anexada').filter(materia_principal=principal)}
    else:
        anexados = {a.documento_anexado for a in Anexado.objects.select_related(
            'documento_anexado').filter(documento_principal=principal)}

    anexados_total = set()
    while anexados:
        if isinstance(principal, MateriaLegislativa):
            novos_anexados = {a.materia_anexada for a in
                              Anexada.objects.filter(
                                  materia_principal__in=anexados)
                              if a.materia_anexada not in anexados_total}
        else:
            novos_anexados = {a.documento_anexado for a in
                              Anexado.objects.filter(
                                  documento_principal__in=anexados)
                              if a.documento_anexado not in anexados_total}
        anexados_total.update(anexados)
        anexados = novos_anexados

    if principal in anexados_total:
        anexados_total.remove(principal)

    return list(anexados_total)


def from_date_to_datetime_utc(data):
    """

    :param data: datetime.date
    :return: datetime.timestamp com UTC
    """
    import pytz
    from datetime import datetime

    # from date to datetime
    dt_unware = datetime.combine(data, datetime.min.time())
    dt_utc = pytz.utc.localize(dt_unware)
    return dt_utc


class OverwriteStorage(ArmazenamentoArquivos):
    """
    Solução derivada do gist: https://gist.github.com/fabiomontefuscolo/1584462

    Muda o comportamento padrão do Django e o faz sobrescrever arquivos de
    mesmo nome que foram carregados pelo usuário ao invés de renomeá-los.
    """

    def get_available_name(self, name, max_length=None):
        if self.exists(name):
            os.remove(os.path.join(settings.MEDIA_ROOT, name))
        return name


def get_tempfile_dir():
    return '/tmp' if platform.system() == 'Darwin' else tempfile.gettempdir()


class GoogleRecapthaMixin:
    logger = logging.getLogger(__name__)

    def __init__(self, *args, **kwargs):

        from sapl.base.models import AppConfig

        title_label = kwargs.pop('title_label')
        action_label = kwargs.pop('action_label')

        row1 = to_row(
            [
                (Div(
                    css_class="g-recaptcha float-right",  # if not settings.DEBUG else '',
                    data_sitekey=AppConfig.attr('google_recaptcha_site_key')
                ), 5),
                ('email', 7),

            ]
        )

        self.helper = FormHelper()
        self.helper.layout = SaplFormLayout(
            Fieldset(
                title_label,
                row1
            ),
            actions=form_actions(label=action_label)
        )

        super().__init__(*args, **kwargs)

    def clean(self):

        super().clean()

        cd = self.cleaned_data

        recaptcha = self.data.get('g-recaptcha-response', '')
        if not recaptcha:
            raise ValidationError(
                _('Verificação do reCAPTCHA não efetuada.'))

        from sapl.base.models import AppConfig

        url = ('https://www.google.com/recaptcha/api/siteverify?'
               'secret=%s'
               '&response=%s' % (AppConfig.attr('google_recaptcha_secret_key'),
                                 recaptcha))

        try:
            r = requests.post(url)
            if r.ok:
                jdata = r.json()
            else:
                raise ValidationError(
                    _('Ocorreu um erro na validação do reCAPTCHA.'))
        except Exception as e:
            logging.error(e)
            raise ValidationError(
                _('Ocorreu um erro na validação do reCAPTCHA.'))

        if jdata['success']:
            return cd
        else:
            raise ValidationError(
                _('Ocorreu um erro na validação do reCAPTCHA.'))

        return cd


# TODO: cache this map and invalidate on each update
def get_report_urls_map():
    from django.urls import get_resolver
    from django.urls.base import reverse

    # TODO: avoid URLs with params now, but need to incorporate in the future
    SKIPLIST = ['relatorio_sessao_plenaria',
                'relatorio_etiqueta_protocolo',
                'resumo_ata_pdf',
                'resumo_ata_pdf',
                'relatorio_sessao_plenaria_pdf',
                'etiqueta_materia_legislativa',
                'relatorio_materia_tramitacao']

    NAMESPACE = 'sapl.relatorios:'
    URL_PATTERN = 'sapl.relatorios.urls'

    url_map = {}
    for url in get_resolver(URL_PATTERN).url_patterns:
        if url.name in SKIPLIST:
            continue
        dst_url = reverse(f"{NAMESPACE}{url.name}")
        url_map[dst_url] = {"name": url.name,
                            "public": True,
                            "internal": True}  # TODO: get permissions from AppConfig and fine grained permissions
    return url_map


def is_report_allowed(request, url_path=None):
    from sapl.utils import get_report_urls_map  # TODO: import global
    url_map = get_report_urls_map()  # TODO: cache this!!! Globally

    path = url_path if url_path else request.path
    authenticated = True if request.user.is_authenticated else False

    if path in url_map.keys():
        path_metadata = url_map[path]
        if not authenticated and path_metadata['public']:
            return True
        elif authenticated and path_metadata['internal']:
            return True
        else:
            return False
    # default
    return True


def get_path_to_name_report_map():
    return {'/sistema/relatorios/': '',
            '/sistema/relatorios/materia-por-autor': 'Matérias por Autor',
            '/sistema/relatorios/relatorio-por-mes': 'Normas por mês',
            '/sistema/relatorios/relatorio-por-vigencia': 'Normas por vigência',
            '/sistema/relatorios/estatisticas-acesso': '',
            '/sistema/relatorios/materia-por-ano-autor-tipo': 'Matérias por Ano, Autor e Tipo',
            '/sistema/relatorios/materia-por-tramitacao': 'Matérias em tramitação',
            '/sistema/relatorios/materia-por-assunto': 'Matérias por Ano, Assunto',
            '/sistema/relatorios/historico-tramitacoes': 'Histórico de tramitações de Matérias',
            '/sistema/relatorios/data-fim-prazo-tramitacoes': 'Matérias por prazos de Tramitação',
            '/sistema/relatorios/presenca': 'Presença nas sessões',
            '/sistema/relatorios/atas': 'Atas',
            '/sistema/relatorios/reuniao': 'Reunião de Comissão',
            '/sistema/relatorios/audiencia': 'Audiência Pública',
            '/sistema/relatorios/historico-tramitacoesadm': 'Histórico de tramitações de documentos',
            '/sistema/relatorios/documentos_acessorios': 'Documentos Acessórios de Matérias Legislativas',
            '/sistema/relatorios/normas-por-autor': 'Normas Por Autor'
            }


class Row:
    def __init__(self, cols, is_header = False):
        self.cols = cols
        self.is_header = is_header

    def __repr__(self):
        return f"Row(columns={self.cols}, is_header={self.is_header})"


class Table:
    def __init__(self, header = [], rows = []):
        self.header = header
        self.rows = rows

    def add_header(self, header):
        if header.is_header:
            self.header = header
        else:
            raise Exception(f"Row {header} is not header!")

    def append(self, row):
        if not row.is_header:
            self.rows.append(row)
        else:
            raise Exception(f"Row {row} is header!")

    def to_list(self):
        return [self.header.cols] + [r.cols for r in self.rows]

    def size(self):
        return len(self.rows)

    def __repr__(self):
        return f"Table(Header={self.header}, Rows={self.rows})"


class MultiFormatOutputMixin:
    formats_impl = ['csv', 'xlsx', 'json']

    queryset_values_for_formats = True

    export_fields = ()
    fields_by_format = None

    def get_export_fields(self):
        names = getattr(self, "export_fields", []) or []
        return names

    def get_fields_by_format(self):
        provided = getattr(self, "fields_by_format", None)
        if provided:
            return {fmt: v for fmt, v in provided.items()}
        fields = self.get_export_fields()
        return {fmt: fields for fmt in self.formats_impl}

    def render_to_response(self, context, **response_kwargs):
        # HEAD shares query params with GET; Django has no request.HEAD attribute.
        _method = 'GET' if self.request.method == 'HEAD' else self.request.method
        format_result = getattr(self.request, _method).get('format', None)

        if format_result:
            if format_result not in self.formats_impl:
                raise ValidationError(
                    'Formato Inválido e/ou não implementado!')

            if 'object_list' in context:
                object_list = context['object_list']
                object_list.query.low_mark = 0
                object_list.query.high_mark = 0

            return getattr(self, f'render_to_{format_result}')(context)

        return super().render_to_response(context, **response_kwargs)

    def render_to_json(self, context):
        object_list = context['object_list']

        fmt_map = self.get_fields_by_format()
        export_fields = fmt_map['json']
        rows = [Row(cols=self._extract_row(obj, export_fields)) for obj in object_list]
        table = Table(header=Row(export_fields, is_header=True), rows=rows)

        headers = self._headers(export_fields)
        if isinstance(export_fields, tuple):
            export_fields = [f[0] for f in export_fields]

        json_metadata = {
            'headers': dict(zip(export_fields, headers)),
            'results': [dict(zip(export_fields, row.cols)) for row in table.rows],
        }
        response = self._set_response_params(JsonResponse(json_metadata), 'json')
        return response

    def render_to_csv(self, context):
        object_list = context['object_list']

        fmt_map = self.get_fields_by_format()
        export_fields = fmt_map['csv']
        rows = [Row(self._extract_row(obj, export_fields)) for obj in object_list]
        table = Table(header=Row(self._headers(export_fields), is_header=True), rows=rows)

        response = self._set_response_params(HttpResponse(content_type='text/csv'), 'csv')
        writer = csv.writer(response,
                            delimiter=";",
                            quoting=csv.QUOTE_NONNUMERIC)
        writer.writerows(table.to_list())
        return response

    def render_to_xlsx(self, context):
        object_list = context['object_list']

        fmt_map = self.get_fields_by_format()
        field_names = fmt_map['xlsx']
        rows = [Row(self._extract_row(obj, field_names)) for obj in object_list]
        table = Table(header=Row(self._headers(field_names), is_header=True), rows=rows)

        output = io.BytesIO()
        wb = Workbook(output, {'in_memory': True})
        ws = wb.add_worksheet()

        for row_idx, row in enumerate(table.to_list()):
            for cell_idx, cell in enumerate(row):
                ws.write(row_idx, cell_idx, cell)

        ws.autofit()
        wb.close()
        output.seek(0)

        response = self._set_response_params(
            HttpResponse(output.read(),
                         content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            'xlsx'
        )
        output.close()
        return response

    def _extract_row(self, obj, columns):
        """Versão mais simples que não chama métodos"""
        for col_name in columns:
            if isinstance(col_name, tuple):
                col_name = col_name[0]

            # Hook personalizado
            if hasattr(self, f'hook_{col_name}'):
                value = getattr(self, f'hook_{col_name}')(obj)
                yield value
                continue

            # Dicionário
            if isinstance(obj, dict):
                yield obj.get(col_name, '')
                continue

            # Navegação SEM chamar callables
            try:
                field_parts = col_name.split('__')
                value = obj
                for part in field_parts:
                    if value is None:
                        value = ''
                        break
                    value = getattr(value, part)
                    # NÃO chamamos callables - apenas pegamos o atributo

                # Tratamento para relacionamentos
                if hasattr(value, 'all'):
                    items = value.all()
                    value = ' - '.join(str(item) for item in items) if items.exists() else ''

                yield str(value) if value is not None else ''

            except AttributeError:
                # Variações para relacionamentos reversos
                base_field = col_name.split('__')[0]
                variations = [f'{base_field}_set', f'{base_field}s']

                found = False
                for variation in variations:
                    try:
                        new_field = col_name.replace(base_field, variation, 1)
                        field_parts = new_field.split('__')
                        value = obj
                        for part in field_parts:
                            value = getattr(value, part)

                        if hasattr(value, 'all'):
                            items = value.all()
                            value = ' - '.join(str(item) for item in items) if items.exists() else ''

                        yield str(value) if value is not None else ''
                        found = True
                        break
                    except AttributeError:
                        continue

                if not found:
                    yield ''

    def _set_response_params(self, response, extension):
        response[
            'Content-Disposition'] = f'attachment; filename="sapl_{self.request.resolver_match.url_name}.{extension}"'
        response['Cache-Control'] = 'no-cache'
        response['Pragma'] = 'no-cache'
        response['Expires'] = 0
        return response

    def _headers(self, field_names):

        for fname in field_names:

            verbose_name = []

            if hasattr(self, f'hook_header_{fname}'): # suporta extensao de funcionalidade
                h = getattr(self, f'hook_header_{fname}')()
                yield h
                continue

            if type(fname) is tuple:
                verbose_name.append(fname[1])  # suporta (field_name, alias)
            else:

                fname = fname.split('__')

                # nem sempre isso vai funcionar, pois o model base
                # pode ser diferente. Exemplo: pauta usa SessaoPlenaria,
                # mas retornamos campos de MateriaLegislativa
                m = self.model
                for fp in fname:

                    f = m._meta.get_field(fp)

                    vn = str(f.verbose_name) if hasattr(f, 'verbose_name') else fp
                    if f.is_relation:
                        m = f.related_model
                        if m == self.model:
                            m = f.field.model

                        if vn == fp:
                            vn = str(m._meta.verbose_name_plural)
                    verbose_name.append(vn.strip())

            verbose_name = '/'.join(verbose_name).strip()
            yield f'{verbose_name}'


class PautaMultiFormatOutputMixin(MultiFormatOutputMixin):

    def __mutate_context(self, context):
        context_materias = {
            'object_list': context.get('materias_ordem', []) + context.get('materia_expediente', [])
        }
        return context_materias

    def render_to_csv(self, context):
        return super().render_to_csv(self.__mutate_context(context))

    def render_to_json(self, context):
        return super().render_to_json(self.__mutate_context(context))

    def render_to_xlsx(self, context):
        return super().render_to_xlsx(self.__mutate_context(context))

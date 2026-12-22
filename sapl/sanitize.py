"""Sanitização de HTML/JavaScript nos campos de texto livre do SAPL.

Módulo sem dependências internas do SAPL de propósito: é importado por
``sapl.crispy_layout_mixin``, ``sapl.base.receivers`` e pelos templatetags,
e ``sapl.utils`` já importa ``sapl.crispy_layout_mixin``.

Políticas de texto:

* ``plain`` — remove toda a marcação e guarda texto puro, com as entidades
  já decodificadas: o escape fica por conta da renderização. É o padrão para
  qualquer ``TextField``.
* ``links`` — somente links HTTP(S) no texto das tramitações legislativas.
* ``rich`` — allowlist para os campos editados via TinyMCE, que contêm HTML
  legítimo (negrito, listas, tabelas e links).

As duas são idempotentes, o que permite aplicá-las tanto no ``pre_save``
quanto na renderização. Na ``plain``, HTML codificado em entidades
(``&lt;b&gt;``) é decodificado e removido na mesma chamada, até
``_PLAIN_MAX_PASSADAS`` níveis de codificação; acima disso o resultado sai
como texto escapado, sem marcação. Na renderização, campos ``plain`` são
escapados em vez de re-sanitizados.
"""

import html
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

import nh3
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator

SANITIZE_RICH_TAGS = {
    'p', 'br', 'hr', 'div', 'span',
    'b', 'strong', 'i', 'em', 'u', 's', 'strike', 'sub', 'sup',
    'ul', 'ol', 'li', 'dl', 'dt', 'dd', 'blockquote', 'pre', 'code',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption',
    'col', 'colgroup',
    'a', 'img',
}

# 'style' mantém o alinhamento produzido pelos botões do TinyMCE;
# 'target' mantém o "abrir em nova aba" dos links já cadastrados.
# 'rel' não pode entrar aqui: o nh3 aborta se a tag 'a' declarar 'rel'
# ao mesmo tempo em que link_rel está definido — ele mesmo escreve o atributo.
SANITIZE_RICH_ATTRS = {
    '*': {'style', 'class', 'align', 'title', 'dir', 'lang'},
    'a': {'href', 'target', 'name'},
    'img': {'src', 'alt', 'width', 'height'},
    'td': {'colspan', 'rowspan', 'headers'},
    'th': {'colspan', 'rowspan', 'scope', 'headers'},
    'col': {'span'},
    'colgroup': {'span'},
    'table': {'border', 'cellpadding', 'cellspacing', 'summary'},
}

SANITIZE_URL_SCHEMES = {'http', 'https', 'mailto', 'tel'}

_PLAIN_MAX_PASSADAS = 5

# O conteúdo destas tags é descartado junto com a tag. Sem isso o texto de
# dentro de um <script> sobreviveria como texto solto.
SANITIZE_CLEAN_CONTENT_TAGS = {'script', 'style'}

# Campos que guardam HTML legítimo, indexados por '<app_label>.<Model>'.
# Os de sessao e compilacao.Dispositivo são editados no TinyMCE; os de
# compilacao.TipoDispositivo são fragmentos de template configurados por
# administradores.
RICH_TEXT_FIELDS = {
    'base.CasaLegislativa': {'informacao_geral'},
    'norma.NormaRelacionada': {'resumo'},
    'parlamentares.Legislatura': {'observacao'},
    'parlamentares.Parlamentar': {'biografia'},
    'sessao.ExpedienteSessao': {'conteudo'},
    'sessao.OcorrenciaSessao': {'conteudo'},
    'sessao.ConsideracoesFinais': {'conteudo'},
    'compilacao.Dispositivo': {'texto', 'texto_atualizador'},
    'compilacao.TipoTextoArticulado': {'rodape_global'},
    'compilacao.TipoDispositivo': {
        'rotulo_prefixo_html', 'rotulo_sufixo_html',
        'texto_prefixo_html', 'texto_sufixo_html',
        'nota_automatica_prefixo_html', 'nota_automatica_sufixo_html',
    },
}

LINK_TEXT_FIELDS = {
    'materia.Tramitacao': {'texto'},
}

# Campos que não devem ser tocados em hipótese alguma.
SANITIZE_EXEMPT_FIELDS = {
    # xml é XML fornecido pela equipe do LexML; já é escapado em pretty_xml
    'lexml.LexmlProvedor': {'xml'},
}


def model_key(model):
    return '{}.{}'.format(model._meta.app_label, model.__name__)


def sanitize_scope(model, fieldname):
    """Retorna a política de sanitização do campo."""
    key = model_key(model)
    if fieldname in SANITIZE_EXEMPT_FIELDS.get(key, ()):
        return 'exempt'
    if fieldname in LINK_TEXT_FIELDS.get(key, ()):
        return 'links'
    if fieldname in RICH_TEXT_FIELDS.get(key, ()):
        return 'rich'
    return 'plain'


def sanitize_html(value, rich=False):
    """Remove HTML/JavaScript perigoso de ``value``.

    Com ``rich=False`` toda a marcação é removida e apenas o texto sobra,
    sem escape: ``&`` continua ``&``.
    Com ``rich=True`` aplica-se a allowlist: links são preservados, mas
    esquemas de URL fora de SANITIZE_URL_SCHEMES (javascript:, data:) e
    manipuladores de evento (onclick, onerror) são descartados.
    """
    if not value:
        return value

    if not isinstance(value, str):
        value = str(value)

    if rich:
        return nh3.clean(
            value,
            tags=SANITIZE_RICH_TAGS,
            attributes=SANITIZE_RICH_ATTRS,
            url_schemes=SANITIZE_URL_SCHEMES,
            clean_content_tags=SANITIZE_CLEAN_CONTENT_TAGS,
            link_rel='noopener noreferrer',
            strip_comments=True)

    # O unescape transforma '&lt;b&gt;' em '<b>'; repete-se até o texto não
    # mudar, para que nada gravado volte a ser marcação ao ser decodificado.
    for __ in range(_PLAIN_MAX_PASSADAS):
        texto = html.unescape(_limpa_plain(value))
        if texto == value:
            return texto
        value = texto
    # Sem convergência, a última passada pode ter decodificado marcação:
    # limpa de novo e devolve sem decodificar, como texto escapado.
    return _limpa_plain(value)


def _limpa_plain(value):
    return nh3.clean(
        value,
        tags=set(),
        attributes={},
        clean_content_tags=SANITIZE_CLEAN_CONTENT_TAGS,
        link_rel=None,
        strip_comments=True)


_validar_url = URLValidator(schemes=['http', 'https'])
_REL_LINK = 'nofollow ugc noopener noreferrer'
_LINK_SEM_DESTINO = re.compile(
    rf'<a(?: rel="{_REL_LINK}"| target="_blank")*>([^<]*)</a>')


def _atributo_link(tag, nome, valor):
    # O nh3 também passa pelo filtro o rel que ele próprio acrescentou.
    if nome == 'rel' and valor == _REL_LINK:
        return valor
    if nome == 'target' and valor.lower() == '_blank':
        return '_blank'
    if nome == 'href':
        # O navegador ignora tabulações e quebras de linha no endereço.
        valor = valor.translate({9: None, 10: None, 13: None})
        valor = valor.strip().replace(' ', '%20')
        # O URLValidator do Django 2.2 não limita o tamanho da entrada.
        if '\\' in valor or len(valor) > 2048:
            return None
        try:
            _validar_url(valor)
            url = urlsplit(valor)
            if url.username is None and url.port != 0:
                return valor
        except (ValidationError, ValueError):
            return None
    return None


def _sanitizar_links(valor):
    """Produz HTML para exibição, inclusive de tramitações anteriores."""
    limpo = nh3.clean(
        str(valor or ''), tags={'a'}, attributes={'a': {'href'}},
        # Recusar outros alvos antes de gerar rel mantém a ordem dos
        # atributos estável mesmo quando target vem antes de href.
        tag_attribute_values={'a': {'target': {'_blank'}}},
        attribute_filter=_atributo_link, url_schemes={'http', 'https'},
        clean_content_tags=SANITIZE_CLEAN_CONTENT_TAGS,
        link_rel=_REL_LINK, strip_comments=True)
    # Sem href só resta o rótulo. Regravar não pode mudar a ordem dos
    # atributos e diferenciar o texto da matéria daquele das anexadas.
    return _LINK_SEM_DESTINO.sub(r'\1', limpo)


class _PartesTextoAcao(HTMLParser):
    """Separa texto e links já sanitizados para o quadro da sessão."""

    def __init__(self):
        super().__init__()
        self.partes = []
        self.link = None

    def handle_starttag(self, tag, attrs):
        self.link = dict(attrs, texto='')
        self.partes.append(self.link)

    def handle_data(self, data):
        if self.link is None:
            self.partes.append(data)
        else:
            self.link['texto'] += data

    def handle_endtag(self, tag):
        self.link = None


class TextWithLinks:
    """Representações do texto de uma tramitação legislativa."""

    def __init__(self, value):
        self._value = value

    def _normalizar(self):
        """Devolve o texto estável e indica se há links válidos."""
        limpo = self.as_html()
        # Apenas as âncoras têm '<' literal na saída deste filtro.
        if '<' in limpo:
            return limpo, True

        # Não transformar uma marcação escrita como texto em um link
        # na próxima gravação, nem decodificá-la de novo na sessão.
        if '&' in limpo:
            texto = html.unescape(limpo)
            if _sanitizar_links(texto) == limpo:
                return texto, False
        return limpo, False

    def for_storage(self):
        """Mantém texto puro no banco e na API sempre que possível."""
        if not self._value:
            return self._value
        texto, _ = self._normalizar()
        return texto

    def as_html(self):
        """HTML restrito a links, inclusive para registros antigos."""
        return _sanitizar_links(self._value)

    def as_text(self):
        """Texto sem marcação para os dois modelos de e-mail."""
        return sanitize_html(self._value)

    def as_parts(self):
        """Trechos de texto e links em ordem, prontos para a sessão."""
        texto, tem_links = self._normalizar()
        if not tem_links:
            return [texto]

        leitor = _PartesTextoAcao()
        leitor.feed(texto)
        leitor.close()
        return leitor.partes


def sanitize_field(model, fieldname, value):
    """Sanitiza ``value`` conforme a política do campo.

    Campos isentos atravessam sem modificação.
    """
    scope = sanitize_scope(model, fieldname)
    if scope == 'exempt':
        return value
    if scope == 'links':
        return TextWithLinks(value).for_storage()
    return sanitize_html(value, rich=(scope == 'rich'))


_VOID_TAGS = {
    'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link',
    'meta', 'param', 'source', 'track', 'wbr',
}


class _BalanceChecker(HTMLParser):

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.balanced = True

    def handle_starttag(self, tag, attrs):
        if tag not in _VOID_TAGS:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        if tag in _VOID_TAGS:
            return
        if not self.stack or self.stack.pop() != tag:
            self.balanced = False


def html_fragment_is_balanced(value):
    """Indica se toda tag aberta em ``value`` é fechada nele mesmo.

    Fragmentos desbalanceados (``<span>`` num campo, ``</span>`` em outro)
    são reescritos pela sanitização ``rich``, que fecha ou descarta as tags.
    """
    checker = _BalanceChecker()
    checker.feed(value)
    checker.close()
    return checker.balanced and not checker.stack

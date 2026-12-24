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
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urlsplit

import nh3
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.utils.functional import cached_property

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
# Como no nh3, em atributos entre aspas duplas, < e > são literais.
_ESCAPE_ATRIBUTO = str.maketrans({
    '&': '&amp;', '"': '&quot;', '\xa0': '&nbsp;'})


def _escapar(texto):
    # Mesmo escape do nh3, que também codifica o espaço não separável.
    return html.escape(texto, quote=False).replace('\xa0', '&nbsp;')


@dataclass(frozen=True)
class Link:
    """Um link recusado conserva apenas o rótulo."""

    text: str
    attrs: tuple = ()

    @property
    def valid(self):
        return bool(self.attrs)

    @staticmethod
    def _normalizar_href(href):
        """Devolve o endereço normalizado, ou '' se o destino for recusado."""
        # O navegador ignora tabulações e quebras de linha no endereço.
        href = (href or '').translate({9: None, 10: None, 13: None})
        href = href.strip().replace(' ', '%20')
        # O URLValidator do Django 2.2 não limita o tamanho da entrada.
        if '\\' in href or len(href) > 2048:
            return ''
        try:
            _validar_url(href)
            url = urlsplit(href)
            if url.username is None and url.port != 0:
                return href
        except (ValidationError, ValueError):
            pass
        return ''

    @classmethod
    def parse(cls, attrs, text):
        # A comparação com as anexadas é literal. Preservar a ordem dos
        # atributos aceitos evita mudar o texto ao regravar só a principal.
        aceitos = {}
        for nome, valor in attrs:
            if nome == 'href':
                href = cls._normalizar_href(valor)
                if href:
                    aceitos['href'] = href
            elif nome == 'target' and (valor or '').lower() == '_blank':
                aceitos['target'] = '_blank'
        if 'href' not in aceitos:
            return cls(text)
        return cls(text, tuple(aceitos.items()))

    @property
    def href(self):
        return dict(self.attrs).get('href', '')

    def as_text_with_url(self):
        """Insere o destino antes dos espaços finais do rótulo."""
        label = self.text.rstrip()
        if not self.valid or label.lstrip() == self.href:
            return self.text
        if not label:
            return self.href
        return f'{label} ({self.href}){self.text[len(label):]}'

    def as_html(self, *, use_href_if_empty=False):
        if not self.valid:
            return _escapar(self.text)
        label = self.text
        if use_href_if_empty and not label.strip():
            label = self.href
        attrs = ' '.join(f'{nome}="{valor.translate(_ESCAPE_ATRIBUTO)}"'
                         for nome, valor in self.attrs)
        return f'<a {attrs} rel="{_REL_LINK}">{_escapar(label)}</a>'

    def as_dict(self):
        return dict(self.attrs, texto=self.text, rel=_REL_LINK)


class _LinkParser(HTMLParser):
    """Separa texto e links. Use ``parse``, que sanitiza antes de separar."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self._attrs = None
        self._text = ''

    @classmethod
    def parse(cls, value):
        parser = cls()
        parser.feed(cls.clean(value))
        parser.close()
        return parser.parts

    @staticmethod
    def clean(value):
        """Remove toda a marcação, exceto <a> com href e target."""
        return nh3.clean(
            str(value or ''), tags={'a'}, attributes={'a': {'href', 'target'}},
            url_schemes={'http', 'https'},
            clean_content_tags=SANITIZE_CLEAN_CONTENT_TAGS,
            link_rel=None, strip_comments=True)

    def handle_starttag(self, tag, attrs):
        # O nh3 pode manter links aninhados quando há uma célula de tabela
        # entre eles. Nesse caso, o segundo link encerra o primeiro.
        self.handle_endtag(tag)
        self._attrs, self._text = attrs, ''

    def handle_data(self, data):
        if self._attrs is None:
            self.parts.append(data)
        else:
            self._text += data

    def handle_endtag(self, tag):
        if self._attrs is not None:
            self.parts.append(Link.parse(self._attrs, self._text))
            self._attrs = None


class TextWithLinks:
    """Texto de uma tramitação legislativa e suas representações.

    ``value`` é o original; ``parts``, a sequência de textos (sem escape) e
    ``Link``. O nh3 precisa rodar antes da separação: dividir HTML ainda não
    sanitizado produziria trechos diferentes dos que o navegador enxerga.
    """

    def __init__(self, value):
        self.value = value

    @cached_property
    def parts(self):
        """Separa uma vez, somente quando a saída precisa dos links."""
        return _LinkParser.parse(self.value)

    def as_html(self, *, use_href_if_empty=False):
        """HTML restrito a links, inclusive para registros antigos."""
        return ''.join(p.as_html(use_href_if_empty=use_href_if_empty)
                       if isinstance(p, Link) else _escapar(p)
                       for p in self.parts)

    def as_parts(self):
        """Texto e links em ordem, prontos para o JSON da sessão."""
        saida = ['']
        for p in self.parts:
            if isinstance(p, Link) and p.valid:
                saida += [p.as_dict(), '']
            else:
                # Junta ao texto anterior o rótulo de um link recusado.
                saida[-1] += p.text if isinstance(p, Link) else p
        return [p for p in saida if p] or ['']

    def as_text(self):
        """Texto sem marcação, para e-mails.

        Parte de ``value``: em ``parts``, marcação codificada em entidades
        já foi decodificada e apareceria como texto.
        """
        return sanitize_html(self.value)

    def as_text_with_urls(self):
        """Acrescenta os destinos aceitos ao texto simples da notificação."""
        texto = self.as_text()
        rotulos = ''.join(p.text if isinstance(p, Link) else p
                          for p in self.parts)
        # A decodificação de entidades pode revelar marcação. Nesse caso,
        # preservar o texto limpo do original e listar os destinos à parte.
        if rotulos != texto:
            urls = [p.href for p in self.parts
                    if isinstance(p, Link) and p.valid]
            return '\n'.join(([texto] if texto else []) + urls)

        saida = []
        separar = False
        for p in self.parts:
            trecho = p.as_text_with_url() if isinstance(p, Link) else p
            if not trecho:
                continue
            link = isinstance(p, Link) and p.valid
            if separar and link and not trecho[0].isspace():
                saida.append(' ')
            saida.append(trecho)
            separar = link and not trecho[-1].isspace()
        return ''.join(saida)

    def for_storage(self):
        """Mantém texto puro no banco e na API sempre que possível."""
        if not self.value:
            return self.value
        if any(isinstance(p, Link) and p.valid for p in self.parts):
            return self.as_html()
        # Sem link válido, há um único trecho de texto. Só marcação ou
        # entidades podem ganhar outro sentido na próxima gravação.
        texto, = self.as_parts()
        if '<' in texto or '&' in texto:
            escapado = _escapar(texto)
            if _LinkParser.clean(texto) != escapado:
                return escapado
        return texto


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

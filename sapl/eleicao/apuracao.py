"""
Apuração de uma rodada (escrutínio) da eleição.

Só lógica, sem banco: recebe os votos de cada candidatura e devolve quem
venceu, quem vai ao 2º escrutínio ou o empate que o critério não resolve.
O critério de desempate chega como uma função ``chave(candidatura)``, que
devolve uma tupla em que o menor valor vence. Um componente ``None`` na tupla
quer dizer "não se sabe" (por exemplo, a data de nascimento não cadastrada):
um empate que dependa dele não é decidido pelo sistema.
"""
from dataclasses import dataclass, field

from django.utils.translation import ugettext as _


MAIORIA_ABSOLUTA_MEMBROS = 1
MAIORIA_ABSOLUTA_VOTANTES = 2
MAIORIA_SIMPLES = 3


@dataclass
class Apuracao:
    vencedora: object = None
    segundo_escrutinio: list = field(default_factory=list)
    empate: list = field(default_factory=list)
    desempate: str = ''
    descricao: str = ''
    maioria_necessaria: int = None


def comparar_chaves(ka, kb):
    """-1 se ka vence kb, 1 se kb vence ka, 0 se empatam, None se não dá
    para saber (algum componente decisivo é desconhecido)."""
    for x, y in zip(ka, kb):
        if x is None or y is None:
            return None
        if x < y:
            return -1
        if x > y:
            return 1
    return 0


def escolher_pelo_criterio(candidaturas, quantidade, chave):
    """
    Escolhe ``quantidade`` candidaturas entre as empatadas, pelo critério.
    Devolve ``(escolhidas, decidido)``. Só é decidido quando cada escolhida
    vence, pelo critério, cada uma das que ficaram de fora.
    """
    chaves = {c: chave(c) for c in candidaturas}

    def ordenavel(c):
        return tuple((1, None) if x is None else (0, x) for x in chaves[c])

    ordenadas = sorted(candidaturas, key=ordenavel)
    escolhidas = ordenadas[:quantidade]
    de_fora = ordenadas[quantidade:]
    decidido = all(comparar_chaves(chaves[a], chaves[b]) == -1
                   for a in escolhidas for b in de_fora)
    return escolhidas, decidido


def _nomes(candidaturas, rotulo):
    nomes = [rotulo(c) for c in candidaturas]
    if len(nomes) <= 1:
        return ''.join(nomes)
    return _('%(lista)s e %(ultimo)s') % {
        'lista': ', '.join(nomes[:-1]), 'ultimo': nomes[-1]}


def apurar(numero, maioria, votos, membros, votantes, chave,
           criterio='', rotulo=str):
    """
    Apura uma rodada.

    - ``numero``: 1 ou 2 (escrutínio);
    - ``maioria``: um dos ``MAIORIA_*``;
    - ``votos``: lista de ``(candidatura, votos)``;
    - ``membros`` e ``votantes``: bases da maioria absoluta;
    - ``chave``: critério de desempate (ver o docstring do módulo);
    - ``criterio``: o nome do critério, para a descrição;
    - ``rotulo``: como mostrar uma candidatura na descrição.
    """
    ap = Apuracao()
    if not votos:
        ap.descricao = _('Não há candidaturas nesta rodada.')
        return ap

    ordenados = sorted(votos, key=lambda cv: -cv[1])
    maior = ordenados[0][1]
    escrutinio_unico = maioria == MAIORIA_SIMPLES or numero >= 2

    if not escrutinio_unico:
        base = (membros if maioria == MAIORIA_ABSOLUTA_MEMBROS
                else votantes) or 0
        ap.maioria_necessaria = base // 2 + 1
        if maior >= ap.maioria_necessaria:
            ap.vencedora = ordenados[0][0]
            ap.descricao = _(
                '%(nome)s venceu com %(votos)s votos. A maioria absoluta '
                'era de %(necessario)s votos.') % {
                'nome': rotulo(ap.vencedora), 'votos': maior,
                'necessario': ap.maioria_necessaria}
            return ap

        ap.segundo_escrutinio, ap.desempate = _dois_mais_votados(
            ordenados, chave, criterio)
        ap.descricao = _(
            'Nenhuma candidatura atingiu a maioria absoluta '
            '(%(necessario)s votos). Vão ao 2º escrutínio: %(nomes)s.') % {
            'necessario': ap.maioria_necessaria,
            'nomes': _nomes(ap.segundo_escrutinio, rotulo)}
        if ap.desempate:
            ap.descricao += ' ' + ap.desempate
        return ap

    if maior == 0:
        ap.empate = [c for c, _v in ordenados]
        ap.descricao = _('Nenhuma candidatura recebeu votos. A decisão fica '
                         'com quem preside.')
        return ap

    empatadas = [c for c, v in ordenados if v == maior]
    if len(empatadas) == 1:
        ap.vencedora = empatadas[0]
        ap.descricao = _('%(nome)s venceu com %(votos)s votos.') % {
            'nome': rotulo(ap.vencedora), 'votos': maior}
        return ap

    escolhidas, decidido = escolher_pelo_criterio(empatadas, 1, chave)
    if decidido:
        ap.vencedora = escolhidas[0]
        ap.desempate = _('Desempate pelo critério: %(criterio)s.') % {
            'criterio': criterio}
        ap.descricao = _(
            'Empate com %(votos)s votos entre %(nomes)s. %(desempate)s '
            '%(nome)s venceu.') % {
            'votos': maior, 'nomes': _nomes(empatadas, rotulo),
            'desempate': ap.desempate, 'nome': rotulo(ap.vencedora)}
        return ap

    ap.empate = empatadas
    ap.descricao = _(
        'Empate com %(votos)s votos entre %(nomes)s, que o critério '
        '(%(criterio)s) não resolve. A decisão fica com quem preside.') % {
        'votos': maior, 'nomes': _nomes(empatadas, rotulo),
        'criterio': criterio}
    return ap


def _dois_mais_votados(ordenados, chave, criterio):
    """
    Quem vai ao 2º escrutínio: ``(lista, desempate)``. Os dois mais
    votados; num empate na fronteira, o critério escolhe. Se o critério não
    decidir, todas as empatadas vão ao 2º escrutínio, para ninguém ficar de
    fora por um sorteio do sistema.
    """
    if len(ordenados) == 1:
        return [ordenados[0][0]], ''

    maior = ordenados[0][1]
    primeiras = [c for c, v in ordenados if v == maior]
    if len(primeiras) >= 2:
        fixas, empatadas, vagas = [], primeiras, 2
    else:
        segundo = ordenados[1][1]
        fixas = primeiras
        empatadas = [c for c, v in ordenados if v == segundo]
        vagas = 1

    if len(empatadas) == vagas:
        return fixas + empatadas, ''

    escolhidas, decidido = escolher_pelo_criterio(empatadas, vagas, chave)
    if decidido:
        return fixas + escolhidas, _(
            'Desempate pelo critério: %(criterio)s.') % {
            'criterio': criterio}
    return fixas + empatadas, _(
        'O critério de desempate (%(criterio)s) não resolve o empate, e '
        'todas as empatadas vão ao 2º escrutínio.') % {'criterio': criterio}

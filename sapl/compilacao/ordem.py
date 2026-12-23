"""Chaves fracionárias para Dispositivo.ordem.

Porte de https://observablehq.com/@dgreensp/implementing-fractional-indexing
(na forma do pacote rocicorp/fractional-indexing, CC0), com dígitos base 62 e
só inteiros positivos: as cabeças negativas (A-Z) da referência não existem,
porque a ordem migrada só tem inteiros >= 0.

A ordem de um dispositivo é uma string comparada byte a byte (a coluna usa
COLLATE "C"). Entre duas chaves quaisquer sempre existe outra, então uma
inserção grava apenas a linha nova e nunca desloca as seguintes.

Formato: [cabeça][parte inteira][parte fracionária]

- cabeça: 'a'..'z' ('a' = 1 dígito, 'b' = 2, ..., 'z' = 26). Inserir no fim
  incrementa a parte inteira, o que mantém as chaves curtas quando o texto é
  digitado ou importado em sequência.
- 'a0' é o menor inteiro e, como o SMALLEST_INTEGER da referência, não é uma
  chave válida: abaixo dele não haveria espaço. Chaves com essa parte inteira
  sempre têm fração ('a0V').
- parte fracionária (opcional): lida como 0.d1d2d3... em base 62, nunca
  termina em '0' ("x" e "x0" seriam o mesmo número com strings diferentes).
"""

DIGITOS = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
CABECAS = 'abcdefghijklmnopqrstuvwxyz'
# Mesma largura das chaves migradas; deixa toda a faixa 'a'..'e' para
# inserções antes do primeiro dispositivo ("Inserir Antes") sem frações.
CHAVE_INICIAL = 'f000000'

_ZERO = DIGITOS[0]
_ULTIMO = DIGITOS[-1]
_VALOR = {c: i for i, c in enumerate(DIGITOS)}
_VALOR_CABECA = {c: i for i, c in enumerate(CABECAS)}
_MENOR_INTEIRO = CABECAS[0] + _ZERO

# Codificação da migração 0020 (sapl_ordem_key): cabeça 'f', 6 dígitos.
_CABECA_MIGRADA = 'f'
_LARGURA_MIGRADA = 6


def _meio(a, b):
    """Fração estritamente entre a e b ('' = 0, None = 1). (midpoint)"""
    if b is not None and a >= b:
        raise ValueError(f'{a!r} >= {b!r}')
    if a.endswith(_ZERO) or (b and b.endswith(_ZERO)):
        raise ValueError('zero à direita')
    if b:
        # remove o maior prefixo comum, completando `a` com zeros
        n = 0
        while (a[n] if n < len(a) else _ZERO) == b[n]:
            n += 1
        if n:
            return b[:n] + _meio(a[n:], b[n:])
    da = _VALOR[a[0]] if a else 0
    db = _VALOR[b[0]] if b is not None else len(DIGITOS)
    if db - da > 1:
        # Math.round(0.5 * (da + db)): arredonda a metade para cima
        return DIGITOS[(da + db + 1) // 2]
    if b and len(b) > 1:
        return b[0]
    return DIGITOS[da] + _meio(a[1:], None)


def _largura_inteiro(cabeca):
    """Tamanho da parte inteira, cabeça incluída. (getIntegerLength)"""
    i = _VALOR_CABECA.get(cabeca)
    if i is None:
        raise ValueError(f'cabeça inválida: {cabeca!r}')
    return i + 2


def _parte_inteira(chave):
    """(getIntegerPart)"""
    if not chave:
        raise ValueError(f'chave inválida: {chave!r}')
    n = _largura_inteiro(chave[0])
    if n > len(chave):
        raise ValueError(f'chave inválida: {chave!r}')
    return chave[:n]


def _validar_chave(chave):
    """(validateOrderKey)"""
    if chave == _MENOR_INTEIRO:
        raise ValueError(f'chave inválida: {chave!r}')
    inteiro = _parte_inteira(chave)
    if chave[len(inteiro):].endswith(_ZERO):
        raise ValueError(f'chave inválida: {chave!r}')
    if any(c not in _VALOR for c in chave[1:]):
        raise ValueError(f'chave inválida: {chave!r}')


def _validar_inteiro(inteiro):
    if len(inteiro) != _largura_inteiro(inteiro[0]):
        raise ValueError(f'parte inteira inválida: {inteiro!r}')


def _incrementar(inteiro):
    """Próximo inteiro, ou None se já é o maior. (incrementInteger)"""
    _validar_inteiro(inteiro)
    cabeca = inteiro[0]
    zeros = ''
    for i in range(len(inteiro) - 1, 0, -1):
        d = _VALOR[inteiro[i]] + 1
        if d == len(DIGITOS):
            zeros = _ZERO + zeros
        else:
            return cabeca + inteiro[1:i] + DIGITOS[d] + zeros
    i = _VALOR_CABECA[cabeca]
    if i == len(CABECAS) - 1:
        return None
    # a próxima cabeça tem um dígito a mais: 'az' -> 'b00'
    return CABECAS[i + 1] + zeros + _ZERO


def _decrementar(inteiro):
    """Inteiro anterior, ou None se já é o menor. (decrementInteger)"""
    _validar_inteiro(inteiro)
    cabeca = inteiro[0]
    maximos = ''
    for i in range(len(inteiro) - 1, 0, -1):
        d = _VALOR[inteiro[i]] - 1
        if d == -1:
            maximos = _ULTIMO + maximos
        else:
            return cabeca + inteiro[1:i] + DIGITOS[d] + maximos
    i = _VALOR_CABECA[cabeca]
    if i == 0:
        return None
    # a cabeça anterior tem um dígito a menos: 'b00' -> 'az'
    return CABECAS[i - 1] + maximos[1:]


def chave_entre(a, b):
    """Chave estritamente entre a e b. None em a = início; em b = fim.

    (generateKeyBetween; diferente do pacote, a >= b é erro em vez de troca.)
    """
    if a is not None:
        _validar_chave(a)
    if b is not None:
        _validar_chave(b)
    if a is not None and b is not None and a >= b:
        raise ValueError(f'{a!r} >= {b!r}')

    if a is None:
        if b is None:
            return CHAVE_INICIAL
        ib = _parte_inteira(b)
        fb = b[len(ib):]
        if ib == _MENOR_INTEIRO:
            return ib + _meio('', fb)
        if ib < b:
            return ib
        res = _decrementar(ib)
        if res == _MENOR_INTEIRO:
            # 'a0' não é chave: fica com o meio da fração acima de 0
            return res + _meio('', None)
        return res

    ia = _parte_inteira(a)
    fa = a[len(ia):]
    if b is None:
        i = _incrementar(ia)
        return ia + _meio(fa, None) if i is None else i

    ib = _parte_inteira(b)
    fb = b[len(ib):]
    if ia == ib:
        return ia + _meio(fa, fb)
    i = _incrementar(ia)
    if i is None:
        raise OverflowError('não é possível incrementar')
    if i < b:
        return i
    return ia + _meio(fa, None)


def chaves_entre(a, b, n):
    """n chaves crescentes, todas estritamente entre a e b.

    (generateNKeysBetween: com os dois limites, divide o intervalo ao meio
    recursivamente, o que mantém as chaves curtas.)
    """
    if n < 0:
        raise ValueError(f'n deve ser >= 0: {n}')
    if n == 0:
        return []
    if n == 1:
        return [chave_entre(a, b)]
    if b is None:
        chaves = [chave_entre(a, None)]
        for _ in range(n - 1):
            chaves.append(chave_entre(chaves[-1], None))
        return chaves
    if a is None:
        chaves = [chave_entre(None, b)]
        for _ in range(n - 1):
            chaves.append(chave_entre(None, chaves[-1]))
        return chaves[::-1]
    meio = n // 2
    c = chave_entre(a, b)
    return chaves_entre(a, c, meio) + [c] + chaves_entre(c, b, n - meio - 1)


def chave_de_inteiro(n):
    """Codifica um inteiro como 'f' + 6 dígitos base 62.

    É a mesma codificação da migração que converteu a coluna de inteiro para
    texto (sapl_ordem_key): preserva a ordem numérica e, como a cabeça 'f'
    indica 6 dígitos, gera chaves válidas neste formato.
    """
    if not 0 <= n < len(DIGITOS) ** _LARGURA_MIGRADA:
        raise ValueError(f'fora do intervalo: {n}')
    s = ''
    for _ in range(_LARGURA_MIGRADA):
        n, r = divmod(n, len(DIGITOS))
        s = DIGITOS[r] + s
    return _CABECA_MIGRADA + s

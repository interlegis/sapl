import random

import pytest

from sapl.compilacao.ordem import (CHAVE_INICIAL, _meio, _validar_chave,
                                   chave_de_inteiro, chave_entre, chaves_entre)


@pytest.mark.parametrize('a, b, esperado', [
    ('', None, 'V'),
    ('V', None, 'l'),
    ('', 'V', 'G'),
    ('V', 'W', 'VV'),
    ('V', 'VV', 'VG'),
    ('V', 'WF', 'W'),
])
def test_meio(a, b, esperado):
    assert _meio(a, b) == esperado


@pytest.mark.parametrize('n, esperado', [
    (0, 'f000000'),
    (1000, 'f0000G8'),
    (2000, 'f0000WG'),
    (3000000, 'f00CaR6'),
    (2 ** 31 - 1, 'f2LKcb1'),
])
def test_chave_de_inteiro(n, esperado):
    assert chave_de_inteiro(n) == esperado


def test_chave_de_inteiro_preserva_a_ordem_numerica():
    numeros = sorted(random.Random(1).sample(range(2 ** 31), 2000))
    chaves = [chave_de_inteiro(n) for n in numeros]
    assert chaves == sorted(chaves)


# Casos de teste do pacote rocicorp/fractional-indexing que só usam inteiros
# positivos, mais os limites do menor inteiro ('a0'), que aqui não é chave.
@pytest.mark.parametrize('a, b, esperado', [
    ('a1', None, 'a2'),
    ('a1', 'a2', 'a1V'),
    ('a0V', 'a1', 'a0l'),
    ('bzz', None, 'c000'),
    ('a0V', 'a0l', 'a0d'),
    ('b125', 'b129', 'b127'),
    ('a1', 'a2V', 'a2'),
    (None, 'b999', 'b99'),
    ('zzzzzzzzzzzzzzzzzzzzzzzzzzy', None, 'zzzzzzzzzzzzzzzzzzzzzzzzzzz'),
    ('zzzzzzzzzzzzzzzzzzzzzzzzzzz', None, 'zzzzzzzzzzzzzzzzzzzzzzzzzzzV'),
    ('az', None, 'b00'),
    (None, 'b00', 'az'),
    (None, 'a1', 'a0V'),
    (None, 'a0V', 'a0G'),
    (None, 'a01', 'a00V'),
    ('a0V', None, 'a1'),
])
def test_chave_entre_casos_da_referencia(a, b, esperado):
    assert chave_entre(a, b) == esperado


@pytest.mark.parametrize('a, b, esperado', [
    (None, None, CHAVE_INICIAL),
    ('f0000mO', None, 'f0000mP'),
    (None, 'f0000G8', 'f0000G7'),
    ('f0000G8', 'f0000WG', 'f0000G9'),
    ('f000001', 'f000002', 'f000001V'),
    ('f00000z', None, 'f000010'),
    (None, 'f000000', 'ezzzzz'),
])
def test_chave_entre(a, b, esperado):
    assert chave_entre(a, b) == esperado


def test_chave_entre_rejeita_intervalo_vazio():
    with pytest.raises(ValueError):
        chave_entre('f0000G8', 'f0000G8')
    with pytest.raises(ValueError):
        chave_entre('f0000WG', 'f0000G8')


def test_chave_entre_rejeita_chave_invalida():
    for chave in ('', '0', 'A0', 'Zz', 'f00', 'f0000G80', 'a00', 'a0-',
                  'a0'):
        with pytest.raises(ValueError):
            chave_entre(chave, None)


def test_insercoes_repetidas_no_mesmo_ponto():
    a, b = 'f000001', 'f000002'
    chaves = []
    for _ in range(300):
        b = chave_entre(a, b)
        chaves.append(b)
    assert chaves[:4] == ['f000001V', 'f000001G', 'f0000018', 'f0000014']
    assert chaves == sorted(chaves, reverse=True)
    assert len(set(chaves)) == len(chaves)
    assert all('f000001' < c < 'f000002' for c in chaves)
    # cada caractere da fração comporta ~5 bisseções
    assert len(chaves[-1]) <= 7 + 300 // 5 + 1


def test_insercoes_no_fim_e_no_inicio_mantem_chaves_curtas():
    fim = inicio = CHAVE_INICIAL
    for _ in range(3000):
        fim = chave_entre(fim, None)
        inicio = chave_entre(None, inicio)
    assert len(fim) == len(CHAVE_INICIAL)
    assert len(inicio) <= len(CHAVE_INICIAL)
    assert inicio < CHAVE_INICIAL < fim


def test_chaves_entre():
    chaves = chaves_entre('f0000G8', 'f0000G9', 5)
    assert len(chaves) == 5
    assert chaves == sorted(chaves)
    assert all('f0000G8' < c < 'f0000G9' for c in chaves)
    assert chaves_entre('f0000G8', None, 3) == ['f0000G9', 'f0000GA',
                                                'f0000GB']
    assert chaves_entre(None, 'a1', 3) == ['a08', 'a0G', 'a0V']
    assert chaves_entre(None, None, 3) == ['f000000', 'f000001', 'f000002']
    assert chaves_entre('a0', 'a1', 0) == []
    # dividir ao meio mantém as chaves curtas
    assert max(map(len, chaves_entre('a1', 'a2', 100))) <= 5


@pytest.mark.parametrize('semente', range(50))
def test_insercoes_aleatorias(semente):
    rnd = random.Random(semente)
    # parte das chaves vem de inteiros migrados, como num banco existente
    lista = [chave_de_inteiro(n * 1000) for n in range(1, rnd.randint(0, 5))]
    for _ in range(300):
        i = rnd.randint(0, len(lista))
        a = lista[i - 1] if i > 0 else None
        b = lista[i] if i < len(lista) else None
        nova = chave_entre(a, b)
        _validar_chave(nova)
        lista.insert(i, nova)
    assert lista == sorted(lista)
    assert len(set(lista)) == len(lista)


def test_insercoes_antes_do_primeiro_ate_o_menor_inteiro():
    """Esgota os inteiros abaixo de uma chave curta e segue por frações."""
    chave = 'b10'
    chaves = [chave]
    for _ in range(200):
        chave = chave_entre(None, chave)
        _validar_chave(chave)
        chaves.append(chave)
    assert chaves == sorted(chaves, reverse=True)
    assert len(set(chaves)) == len(chaves)
    assert 'a0V' in chaves
    assert all(c > 'a0' for c in chaves)

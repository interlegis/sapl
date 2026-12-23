import itertools
from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from model_bakery import baker

from sapl.compilacao.models import (Dispositivo, TextoArticulado,
                                    TipoDispositivo)
from sapl.compilacao.ordem import chave_de_inteiro as k


@pytest.fixture
def texto():
    ta = baker.make(TextoArticulado)
    tipo = baker.make(TipoDispositivo, contagem_continua=False)
    return ta, tipo


_numeracao = itertools.count(1)


def _dispositivo(ta, tipo, ordem, nivel=0, **kwargs):
    kwargs.setdefault('dispositivo_pai', None)
    return baker.make(
        Dispositivo, ta=ta, tipo_dispositivo=tipo, ordem=ordem, nivel=nivel,
        dispositivo0=next(_numeracao), **kwargs)


def _ordens(ta):
    return list(Dispositivo.objects.filter(
        ta=ta).order_by('ordem').values_list('ordem', flat=True))


def _pks(ta):
    return list(Dispositivo.objects.filter(
        ta=ta).order_by('ordem').values_list('pk', flat=True))


def _sem_escrita(queries):
    return not [q for q in queries
                if q['sql'].lstrip().upper().startswith(('UPDATE', 'INSERT'))]


@pytest.mark.django_db(transaction=False)
def test_ordem_usa_collation_c():
    """Com a collation pt_BR, 'B' e 'b' não seguem a ordem dos bytes e as
    chaves deixariam de ordenar. No macOS a collation do sistema já ordena
    por byte, então só o catálogo prova que a migração aplicou "C"."""
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT c.collname
              FROM pg_attribute a
              JOIN pg_collation c ON c.oid = a.attcollation
             WHERE a.attrelid = 'compilacao_dispositivo'::regclass
               AND a.attname = 'ordem'""")
        assert cursor.fetchone() == ('C',)


@pytest.mark.django_db(transaction=False)
def test_ordem_compara_por_byte(texto):
    ta, tipo = texto
    for ordem in ('f0000a0', 'f0000B0', 'f0000Z0', 'f0000b0', 'f00009z'):
        _dispositivo(ta, tipo, ordem)
    assert _ordens(ta) == ['f00009z', 'f0000B0', 'f0000Z0', 'f0000a0',
                           'f0000b0']


@pytest.mark.django_db(transaction=False)
def test_criar_espaco_nao_regrava_nenhum_dispositivo(texto):
    ta, tipo = texto
    d1 = _dispositivo(ta, tipo, k(1000))
    _dispositivo(ta, tipo, k(1001))
    _dispositivo(ta, tipo, k(2000))

    for local in ('json_add_next', 'json_add_in', 'json_add_in_with_auto'):
        with CaptureQueriesContext(connection) as ctx:
            ordem, = d1.criar_espaco(espaco_a_criar=1, local=local)
        assert k(1000) < ordem < k(1001)
        assert _sem_escrita(ctx.captured_queries)
        assert _ordens(ta) == [k(1000), k(1001), k(2000)]


@pytest.mark.django_db(transaction=False)
def test_criar_espaco_usa_inteiros_livres_da_lacuna(texto):
    ta, tipo = texto
    d1 = _dispositivo(ta, tipo, k(1000))
    _dispositivo(ta, tipo, k(2000))

    assert d1.criar_espaco(espaco_a_criar=1, local='json_add_next') == [
        k(1001)]


@pytest.mark.django_db(transaction=False)
def test_criar_espaco_antes_do_primeiro(texto):
    ta, tipo = texto
    d1 = _dispositivo(ta, tipo, k(1000))
    _dispositivo(ta, tipo, k(2000))

    ordem, = d1.criar_espaco(espaco_a_criar=1)
    assert ordem < k(1000)


@pytest.mark.django_db(transaction=False)
def test_criar_espaco_para_varios(texto):
    ta, tipo = texto
    d1 = _dispositivo(ta, tipo, k(1000))
    _dispositivo(ta, tipo, k(1001))

    with CaptureQueriesContext(connection) as ctx:
        ordens = d1.criar_espaco(espaco_a_criar=3, local='json_add_next')
    assert _sem_escrita(ctx.captured_queries)
    assert len(set(ordens)) == 3
    assert ordens == sorted(ordens)
    assert all(k(1000) < o < k(1001) for o in ordens)


@pytest.mark.django_db(transaction=False)
def test_criar_espaco_no_fim_do_texto(texto):
    ta, tipo = texto
    _dispositivo(ta, tipo, k(1000))
    d2 = _dispositivo(ta, tipo, k(2000))

    assert d2.criar_espaco(espaco_a_criar=2, local='json_add_next') == [
        k(2001), k(2002)]


@pytest.mark.django_db(transaction=False)
def test_criar_espaco_fica_antes_do_proximo_bloco(texto):
    """Filhos auto-inseridos entre o dispositivo e o próximo bloco ficam
    antes dos novos dispositivos em json_add_in."""
    ta, tipo = texto
    d1 = _dispositivo(ta, tipo, k(1000))
    auto = _dispositivo(ta, tipo, k(1500), nivel=1, auto_inserido=True)
    d2 = _dispositivo(ta, tipo, k(2000))

    ordem, = d1.criar_espaco(espaco_a_criar=1, local='json_add_in')
    assert auto.ordem < ordem < d2.ordem


@pytest.mark.django_db(transaction=False)
def test_criar_espaco_insercoes_repetidas_no_mesmo_ponto(texto):
    ta, tipo = texto
    d1 = _dispositivo(ta, tipo, k(1000))
    d2 = _dispositivo(ta, tipo, k(1001))
    d3 = _dispositivo(ta, tipo, k(2000))

    novos = []
    for i in range(100):
        ordem, = d2.criar_espaco(espaco_a_criar=1)
        novos.append(_dispositivo(ta, tipo, ordem))

    assert _pks(ta) == [d1.pk] + [n.pk for n in novos] + [d2.pk, d3.pk]
    assert _ordens(ta)[-2:] == [k(1001), k(2000)]


@pytest.mark.django_db(transaction=False)
def test_save_chama_clean_so_quando_pedido(texto):
    ta, tipo = texto
    d1 = _dispositivo(ta, tipo, k(1000))

    with mock.patch.object(Dispositivo, 'clean') as clean:
        d1.save()
        assert clean.call_count == 1
        d1.save(clean=False)
        assert clean.call_count == 1


@pytest.fixture
def bloco(texto):
    ta, tipo = texto
    tipo_bloco = baker.make(TipoDispositivo, contagem_continua=False,
                            dispositivo_de_articulacao=True,
                            dispositivo_de_alteracao=True)
    return _dispositivo(ta, tipo_bloco, k(1000))


def _filho(bloco, chave):
    return _dispositivo(bloco.ta, bloco.tipo_dispositivo, k(5000 + next(
        _numeracao)), nivel=1, dispositivo_pai=bloco,
        ordem_bloco_atualizador=chave)


def _ordem_no_bloco(bloco):
    return list(bloco.filhos_do_bloco().values_list('pk', flat=True))


def _chaves_no_bloco(bloco):
    return list(bloco.filhos_do_bloco().values_list(
        'ordem_bloco_atualizador', flat=True))


@pytest.mark.django_db(transaction=False)
def test_ordenar_bloco_so_regrava_sem_chave_e_empatados(bloco):
    sem_chave = _filho(bloco, '')
    a = _filho(bloco, k(1000))
    empatado = _filho(bloco, k(1000))
    b = _filho(bloco, k(2000))

    with CaptureQueriesContext(connection) as ctx:
        bloco.ordenar_bloco_alteracao()
    escritas = [q for q in ctx.captured_queries
                if q['sql'].lstrip().upper().startswith('UPDATE')]
    assert len(escritas) == 1  # um bulk_update, só com as duas linhas

    assert _ordem_no_bloco(bloco) == [sem_chave.pk, a.pk, empatado.pk, b.pk]
    chaves = _chaves_no_bloco(bloco)
    assert '' not in chaves and chaves == sorted(set(chaves))
    a.refresh_from_db()
    b.refresh_from_db()
    assert (a.ordem_bloco_atualizador, b.ordem_bloco_atualizador) == (
        k(1000), k(2000))


@pytest.mark.django_db(transaction=False)
def test_ordenar_bloco_sem_pendencias_nao_escreve(bloco):
    _filho(bloco, k(1000))
    _filho(bloco, k(2000))
    with CaptureQueriesContext(connection) as ctx:
        bloco.ordenar_bloco_alteracao()
    assert _sem_escrita(ctx.captured_queries)


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('posicao, esperado', [
    (0, ['novo', 'a', 'b', 'c']),
    (1, ['a', 'novo', 'b', 'c']),
    (3, ['a', 'b', 'c', 'novo']),
    (None, ['a', 'b', 'c', 'novo']),
    (99, ['a', 'b', 'c', 'novo']),
])
def test_chave_no_bloco_por_posicao(bloco, posicao, esperado):
    filhos = {n: _filho(bloco, k(i * 1000)) for i, n in enumerate('abc', 1)}
    novo = _filho(bloco, '')
    novo.ordem_bloco_atualizador = bloco.chave_no_bloco(
        posicao=posicao, exceto_pk=novo.pk)
    novo.save(clean=False)
    filhos['novo'] = novo
    nomes = {d.pk: n for n, d in filhos.items()}
    assert [nomes[pk] for pk in _ordem_no_bloco(bloco)] == esperado


@pytest.mark.django_db(transaction=False)
def test_chave_no_bloco_depois_de_e_entre_vizinhos_adjacentes(bloco):
    a = _filho(bloco, k(1000))
    b = _filho(bloco, k(1001))
    chave = bloco.chave_no_bloco(depois_de=a.pk)
    assert k(1000) < chave < k(1001)
    assert bloco.chave_no_bloco(depois_de=b.pk) == k(1002)


@pytest.mark.django_db(transaction=False)
def test_exibicao_do_bloco_desempata_por_pk(bloco):
    """Blocos antigos têm empates herdados: a tela deve mostrá-los na mesma
    ordem em que ordenar_bloco_alteracao os gravará (por pk)."""
    from sapl.compilacao.templatetags.compilacao_filters import \
        get_bloco_atualizador

    a = _filho(bloco, k(1000))
    b = _filho(bloco, k(1000))
    c = _filho(bloco, k(1000))
    # Regravar a e b os põe no fim do heap: sem desempate, o banco tende a
    # devolvê-los depois de c.
    for d in (a, b):
        Dispositivo.objects.filter(pk=d.pk).update(rotulo='x')

    esperado = [a.pk, b.pk, c.pk]
    assert _ordem_no_bloco(bloco) == esperado
    assert [d.pk for d in get_bloco_atualizador(bloco.pk)] == esperado

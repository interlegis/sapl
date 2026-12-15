import datetime

from sapl.eleicao.apuracao import (MAIORIA_ABSOLUTA_MEMBROS,
                                   MAIORIA_ABSOLUTA_VOTANTES,
                                   MAIORIA_SIMPLES, apurar, comparar_chaves,
                                   escolher_pelo_criterio)

# Nas funções puras, a candidatura pode ser qualquer objeto.
NASCIMENTO = {
    'Ana': datetime.date(1960, 1, 1),
    'Bia': datetime.date(1970, 1, 1),
    'Caio': datetime.date(1980, 1, 1),
    'Davi': None,
}


def pela_idade(candidatura):
    return (NASCIMENTO[candidatura],)


def apura(votos, numero=1, maioria=MAIORIA_ABSOLUTA_MEMBROS, membros=9,
          votantes=9, chave=pela_idade):
    return apurar(numero=numero, maioria=maioria, votos=votos,
                  membros=membros, votantes=votantes, chave=chave,
                  criterio='o mais idoso')


def test_maioria_absoluta_dos_membros_elege_no_primeiro_escrutinio():
    ap = apura([('Ana', 5), ('Bia', 4)], membros=9)
    assert ap.maioria_necessaria == 5
    assert ap.vencedora == 'Ana'
    assert not ap.segundo_escrutinio


def test_sem_maioria_absoluta_vai_ao_segundo_escrutinio():
    ap = apura([('Ana', 4), ('Bia', 3), ('Caio', 2)], membros=11)
    assert ap.vencedora is None
    assert ap.maioria_necessaria == 6
    assert ap.segundo_escrutinio == ['Ana', 'Bia']


def test_maioria_absoluta_dos_votantes_usa_a_base_de_votantes():
    ap = apura([('Ana', 4), ('Bia', 3)], membros=15, votantes=7,
               maioria=MAIORIA_ABSOLUTA_VOTANTES)
    assert ap.maioria_necessaria == 4
    assert ap.vencedora == 'Ana'


def test_empate_no_segundo_lugar_escolhe_pelo_criterio():
    ap = apura([('Ana', 4), ('Caio', 3), ('Bia', 3)], membros=11)
    assert ap.segundo_escrutinio == ['Ana', 'Bia']
    assert 'critério' in ap.desempate


def test_empate_que_o_criterio_nao_resolve_leva_todas_ao_segundo():
    ap = apura([('Ana', 4), ('Davi', 3), ('Bia', 3)], membros=11)
    assert ap.segundo_escrutinio == ['Ana', 'Davi', 'Bia']
    assert 'não resolve' in ap.desempate


def test_segundo_escrutinio_por_maioria_simples():
    ap = apura([('Ana', 3), ('Bia', 4)], numero=2, membros=11)
    assert ap.vencedora == 'Bia'


def test_empate_no_segundo_escrutinio_vence_o_mais_idoso():
    ap = apura([('Bia', 4), ('Ana', 4)], numero=2)
    assert ap.vencedora == 'Ana'
    assert ap.desempate


def test_empate_sem_data_de_nascimento_fica_com_quem_preside():
    ap = apura([('Bia', 4), ('Davi', 4)], numero=2)
    assert ap.vencedora is None
    assert set(ap.empate) == {'Bia', 'Davi'}


def test_maioria_simples_em_escrutinio_unico():
    ap = apura([('Ana', 2), ('Bia', 3), ('Caio', 1)],
               maioria=MAIORIA_SIMPLES)
    assert ap.vencedora == 'Bia'
    assert ap.maioria_necessaria is None


def test_maioria_simples_sem_votos_nao_elege():
    ap = apura([('Ana', 0), ('Bia', 0)], maioria=MAIORIA_SIMPLES)
    assert ap.vencedora is None
    assert ap.empate == ['Ana', 'Bia']


def test_candidatura_unica_sem_maioria_vai_sozinha_ao_segundo():
    ap = apura([('Ana', 3)], membros=9)
    assert ap.segundo_escrutinio == ['Ana']


def test_sem_candidaturas():
    ap = apura([])
    assert ap.vencedora is None
    assert ap.descricao


def test_comparar_chaves_com_componente_desconhecido():
    assert comparar_chaves((1, None), (2, None)) == -1
    assert comparar_chaves((1, None), (1, datetime.date(1970, 1, 1))) is None
    assert comparar_chaves((1,), (1,)) == 0


def test_escolher_pelo_criterio_com_legislaturas_e_idade():
    chaves = {'Ana': (-1, datetime.date(1960, 1, 1)),
              'Bia': (-3, datetime.date(1970, 1, 1)),
              'Caio': (-3, None)}
    escolhidas, decidido = escolher_pelo_criterio(
        ['Ana', 'Bia', 'Caio'], 1, lambda c: chaves[c])
    assert escolhidas == ['Bia']
    assert not decidido
    escolhidas, decidido = escolher_pelo_criterio(
        ['Ana', 'Bia'], 1, lambda c: chaves[c])
    assert escolhidas == ['Bia'] and decidido

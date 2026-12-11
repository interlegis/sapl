"""
Inclusão e exclusão de uma articulação (dispositivo raiz) no meio de um
texto, pelas ações do editor dinâmico.

Ao ser incluída, a articulação adota como filhos os dispositivos que vêm
depois dela. Ao ser excluída sem bloco, ela os devolve à articulação anterior.
Depois da exclusão, o texto tem de voltar a ser o que era: os mesmos
dispositivos, com a mesma numeração e os mesmos pais.
"""
import datetime

import pytest
from django.urls import reverse
from model_bakery import baker

from sapl.compilacao.models import (STATUS_TA_EDITION, Dispositivo,
                                    PerfilEstruturalTextoArticulado,
                                    TextoArticulado, TipoDispositivo,
                                    TipoTextoArticulado)

ARTICULACAO = 1
BLOCO_ALTERACAO = 3
TITULO = 114
CAPITULO = 115
ARTIGO = 119
CAPUT = 120
INCISO = 122

VIGENCIA = datetime.date(2020, 1, 1)


def _ta():
    tipo_ta = baker.make(TipoTextoArticulado)
    tipo_ta.perfis.add(
        PerfilEstruturalTextoArticulado.objects.get(padrao=True))
    return baker.make(TextoArticulado, tipo_ta=tipo_ta,
                      privacidade=STATUS_TA_EDITION,
                      editing_locked=False, editable_only_by_owners=False,
                      data=VIGENCIA, ano=2020)


def _dispositivo(ta, tipo, pai, numero, ordem, auto_inserido=False,
                 vigencia=VIGENCIA):
    d = Dispositivo(
        ta=ta, tipo_dispositivo=TipoDispositivo.objects.get(pk=tipo),
        dispositivo_pai=pai, nivel=pai.nivel + 1 if pai else 0,
        ordem=ordem, texto='texto {}'.format(ordem),
        auto_inserido=auto_inserido,
        inicio_vigencia=vigencia, inicio_eficacia=vigencia)
    d.set_numero_completo([numero, 0, 0, 0, 0, 0])
    d.rotulo = d.rotulo_padrao()
    d.save()
    return d


@pytest.fixture
def lei():
    """
    Articulação
      TÍTULO I
        CAPÍTULO I
          Art. 1º (caput com os incisos I e II)
          Art. 2º
      TÍTULO II
        CAPÍTULO I
          Art. 3º (caput com o inciso I)
        CAPÍTULO II
          Art. 4º
      TÍTULO III
        Art. 5º (caput com o inciso I)
    """
    ta = _ta()
    o = iter(range(1000, 100000, 1000))
    raiz = _dispositivo(ta, ARTICULACAO, None, 1, next(o))
    t1 = _dispositivo(ta, TITULO, raiz, 1, next(o))
    t1c1 = _dispositivo(ta, CAPITULO, t1, 1, next(o))
    art1 = _dispositivo(ta, ARTIGO, t1c1, 1, next(o))
    caput1 = _dispositivo(ta, CAPUT, art1, 1, next(o), auto_inserido=True)
    _dispositivo(ta, INCISO, caput1, 1, next(o))
    _dispositivo(ta, INCISO, caput1, 2, next(o))
    _dispositivo(ta, ARTIGO, t1c1, 2, next(o))
    t2 = _dispositivo(ta, TITULO, raiz, 2, next(o))
    t2c1 = _dispositivo(ta, CAPITULO, t2, 1, next(o))
    art3 = _dispositivo(ta, ARTIGO, t2c1, 3, next(o))
    caput3 = _dispositivo(ta, CAPUT, art3, 1, next(o), auto_inserido=True)
    _dispositivo(ta, INCISO, caput3, 1, next(o))
    t2c2 = _dispositivo(ta, CAPITULO, t2, 2, next(o))
    _dispositivo(ta, ARTIGO, t2c2, 4, next(o))
    t3 = _dispositivo(ta, TITULO, raiz, 3, next(o))
    art5 = _dispositivo(ta, ARTIGO, t3, 5, next(o))
    caput5 = _dispositivo(ta, CAPUT, art5, 1, next(o), auto_inserido=True)
    _dispositivo(ta, INCISO, caput5, 1, next(o))
    return ta, art1


@pytest.fixture
def emenda():
    """Texto que altera a lei: Articulação > Art. 1º > Bloco de Alteração."""
    ta = _ta()
    raiz = _dispositivo(ta, ARTICULACAO, None, 1, 1000)
    art1 = _dispositivo(ta, ARTIGO, raiz, 1, 2000)
    bloco = _dispositivo(ta, BLOCO_ALTERACAO, art1, 1, 3000)
    return ta, bloco


def _estado(ta):
    return {
        d.pk: (d.get_numero_completo(), d.rotulo, d.dispositivo_pai_id,
               d.nivel)
        for d in Dispositivo.objects.filter(ta=ta)}


def _acao(client, ta, dispositivo, action, **params):
    url = reverse('sapl.compilacao:dispositivo_refresh', kwargs={
        'ta_id': ta.pk, 'dispositivo_id': dispositivo.pk})
    params['action'] = action
    response = client.get(url, params)
    assert response.status_code == 200
    return response.json()


def _confere_texto_restaurado(ta, antes):
    depois = _estado(ta)

    assert sorted(depois) == sorted(antes), 'dispositivos excluídos'
    for pk in antes:
        assert depois[pk] == antes[pk], Dispositivo.objects.get(pk=pk)

    raiz = Dispositivo.objects.get(ta=ta, nivel=0)
    assert not Dispositivo.objects.filter(
        ta=ta).exclude(pk=raiz.pk).exclude(dispositivo_raiz=raiz).exists()


@pytest.mark.django_db(transaction=False)
def test_excluir_articulacao_incluida_pelo_editor_restaura_o_texto(
        admin_client, lei):
    ta, art1 = lei
    antes = _estado(ta)

    _acao(admin_client, ta, art1, 'json_add_next',
          tipo_pk=ARTICULACAO, variacao=0)
    nova = Dispositivo.objects.get(ta=ta, nivel=0, dispositivo0=2)

    # a nova articulação recomeça a contagem dos artigos
    art2 = Dispositivo.objects.get(ta=ta, dispositivo_pai=nova,
                                   tipo_dispositivo_id=ARTIGO)
    assert art2.rotulo == 'Art. 1º.'

    data = _acao(admin_client, ta, nova, 'json_delete_item_dispositivo')
    assert data['message']['type'] == 'success', data['message']

    _confere_texto_restaurado(ta, antes)


@pytest.mark.django_db(transaction=False)
def test_excluir_bloco_com_inclusao_de_articulacao_restaura_o_texto(
        admin_client, lei, emenda):
    ta, art1 = lei
    ta_emenda, bloco = emenda
    antes = _estado(ta)

    _acao(admin_client, ta_emenda, art1, 'json_add_next_registra_inclusao',
          tipo_pk=ARTICULACAO, variacao=0, pk_bloco=bloco.pk)
    nova = Dispositivo.objects.get(ta=ta, nivel=0, dispositivo0=2)
    assert nova.dispositivo_atualizador == bloco

    # o registro de inclusão não renumera os artigos do texto alterado
    art2 = Dispositivo.objects.get(ta=ta, dispositivo_pai=nova,
                                   tipo_dispositivo_id=ARTIGO)
    assert art2.rotulo == 'Art. 2º.'

    data = _acao(admin_client, ta_emenda, bloco,
                 'json_delete_item_dispositivo')
    assert data['message']['type'] == 'success', data['message']

    assert not Dispositivo.objects.filter(pk__in=(nova.pk, bloco.pk)).exists()
    _confere_texto_restaurado(ta, antes)

"""
Exclusão de um texto articulado que registrou alterações em outro texto.

Ao registrar, pelo bloco de alteração de uma emenda, a alteração ou a
revogação de um dispositivo de uma lei, o editor cria na lei uma versão nova
do dispositivo, publicada pela emenda (ta_publicado), e passa para ela os
filhos da versão anterior. Excluir o texto da emenda, ou a norma dona dele,
tem de desfazer o registro: os filhos voltam para a versão anterior, que volta
a ser a vigente, e a lei fica como era antes dele.
"""
import datetime
from types import SimpleNamespace

import pytest
from django.urls import reverse
from model_bakery import baker

from sapl.compilacao.models import (STATUS_TA_EDITION, Dispositivo,
                                    PerfilEstruturalTextoArticulado,
                                    TextoArticulado, TipoDispositivo,
                                    TipoTextoArticulado)
from sapl.materia.models import MateriaLegislativa, Proposicao
from sapl.norma.models import NormaJuridica

ARTICULACAO = 1
BLOCO_ALTERACAO = 3
ARTIGO = 119
CAPUT = 120
INCISO = 122
ALINEA = 123

VIGENCIA_LEI = datetime.date(2020, 1, 1)
VIGENCIA_EMENDA_1 = datetime.date(2021, 1, 1)
VIGENCIA_EMENDA_2 = datetime.date(2022, 1, 1)

CAMPOS = ('dispositivo_pai_id', 'dispositivo_raiz_id', 'nivel', 'rotulo',
          'texto', 'dispositivo_substituido_id', 'dispositivo_subsequente_id',
          'inicio_vigencia', 'fim_vigencia', 'inicio_eficacia',
          'fim_eficacia')


def _ta(vigencia, norma=None):
    tipo_ta = baker.make(TipoTextoArticulado)
    tipo_ta.perfis.add(
        PerfilEstruturalTextoArticulado.objects.get(padrao=True))
    ta = baker.make(TextoArticulado, tipo_ta=tipo_ta,
                    privacidade=STATUS_TA_EDITION,
                    editing_locked=False, editable_only_by_owners=False,
                    data=vigencia, ano=vigencia.year)
    if norma:
        ta.content_object = norma
        ta.save()
    return ta


def _dispositivo(ta, tipo, pai, numero, ordem, vigencia,
                 auto_inserido=False):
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
      Art. 1º (caput com os incisos I, com as alíneas a e b, e II)
      Art. 2º
    """
    ta = _ta(VIGENCIA_LEI)
    o = iter(range(1000, 100000, 1000))
    raiz = _dispositivo(ta, ARTICULACAO, None, 1, next(o), VIGENCIA_LEI)
    art1 = _dispositivo(ta, ARTIGO, raiz, 1, next(o), VIGENCIA_LEI)
    caput = _dispositivo(ta, CAPUT, art1, 1, next(o), VIGENCIA_LEI,
                         auto_inserido=True)
    inciso1 = _dispositivo(ta, INCISO, caput, 1, next(o), VIGENCIA_LEI)
    _dispositivo(ta, ALINEA, inciso1, 1, next(o), VIGENCIA_LEI)
    _dispositivo(ta, ALINEA, inciso1, 2, next(o), VIGENCIA_LEI)
    inciso2 = _dispositivo(ta, INCISO, caput, 2, next(o), VIGENCIA_LEI)
    art2 = _dispositivo(ta, ARTIGO, raiz, 2, next(o), VIGENCIA_LEI)
    _dispositivo(ta, CAPUT, art2, 1, next(o), VIGENCIA_LEI,
                 auto_inserido=True)
    return SimpleNamespace(ta=ta, caput=caput, inciso1=inciso1,
                           inciso2=inciso2)


def _emenda(vigencia):
    """Norma com texto: Articulação > Art. 1º > Bloco de Alteração."""
    norma = baker.make(NormaJuridica, data=vigencia, ano=vigencia.year)
    ta = _ta(vigencia, norma)
    raiz = _dispositivo(ta, ARTICULACAO, None, 1, 1000, vigencia)
    art1 = _dispositivo(ta, ARTIGO, raiz, 1, 2000, vigencia)
    bloco = _dispositivo(ta, BLOCO_ALTERACAO, art1, 1, 3000, vigencia)
    return SimpleNamespace(norma=norma, ta=ta, bloco=bloco)


def _registra(client, emenda, formtype, dispositivos, **params):
    """Registro de alteração ou de revogação pelo bloco da emenda."""
    url = reverse('sapl.compilacao:dispositivo_refresh', kwargs={
        'ta_id': emenda.ta.pk, 'dispositivo_id': emenda.bloco.pk})
    campo = {'get_form_alteracao': 'dispositivo_alterado[]',
             'get_form_revogacao': 'dispositivo_revogado[]'}[formtype]
    params.update({'formtype': formtype,
                   campo: [d.pk for d in dispositivos]})
    response = client.post(url, params)
    assert response.status_code == 200
    data = response.json()
    assert data['message']['type'] == 'success', data['message']


def _exclui_texto(client, emenda):
    response = client.post(reverse('sapl.compilacao:ta_delete',
                                   kwargs={'pk': emenda.ta.pk}))
    assert response.status_code == 302
    # só o texto é excluído: a norma continua
    assert NormaJuridica.objects.filter(pk=emenda.norma.pk).exists()


def _exclui_norma(client, emenda):
    response = client.post(reverse('sapl.norma:normajuridica_delete',
                                   kwargs={'pk': emenda.norma.pk}))
    assert response.status_code == 302
    assert not NormaJuridica.objects.filter(pk=emenda.norma.pk).exists()


def _estado(ta):
    """Os dispositivos do texto, na ordem, com a estrutura e a vigência."""
    return list(Dispositivo.objects.filter(
        ta=ta).order_by('ordem').values('pk', *CAMPOS))


def _confere_texto_restaurado(ta, antes):
    depois = {d['pk']: d for d in _estado(ta)}

    assert sorted(depois) == sorted(d['pk'] for d in antes), \
        'dispositivos excluídos ou que sobraram'
    for d in antes:
        assert depois[d['pk']] == d
    assert [d['pk'] for d in _estado(ta)] == [d['pk'] for d in antes]


def _filhos(dispositivo):
    return set(dispositivo.dispositivos_filhos_set.values_list(
        'pk', flat=True))


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('excluir', [_exclui_texto, _exclui_norma],
                         ids=['texto', 'norma'])
def test_excluir_emenda_devolve_os_incisos_ao_caput_alterado(
        admin_client, lei, excluir):
    antes = _estado(lei.ta)
    emenda = _emenda(VIGENCIA_EMENDA_1)

    _registra(admin_client, emenda, 'get_form_alteracao', [lei.caput])

    # o registro cria a versão nova do caput e passa para ela os incisos
    lei.caput.refresh_from_db()
    nova = lei.caput.dispositivo_subsequente
    assert nova.ta_publicado == emenda.ta
    assert _filhos(nova) == {lei.inciso1.pk, lei.inciso2.pk}
    assert lei.caput.fim_vigencia == datetime.date(2020, 12, 31)

    excluir(admin_client, emenda)

    assert not TextoArticulado.objects.filter(pk=emenda.ta.pk).exists()
    assert not Dispositivo.objects.filter(pk=nova.pk).exists()

    # os incisos voltam para o caput original, que volta a ser o vigente
    lei.caput.refresh_from_db()
    assert _filhos(lei.caput) == {lei.inciso1.pk, lei.inciso2.pk}
    assert lei.caput.dispositivo_subsequente is None
    assert lei.caput.fim_vigencia is None
    assert lei.caput.fim_eficacia is None
    _confere_texto_restaurado(lei.ta, antes)


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('modelo', [MateriaLegislativa, Proposicao],
                         ids=['materia', 'proposicao'])
def test_excluir_outro_dono_do_texto_devolve_os_incisos(
        admin_client, lei, modelo):
    """Matérias e proposições também têm textos articulados."""
    antes = _estado(lei.ta)
    emenda = _emenda(VIGENCIA_EMENDA_1)
    dono = baker.make(modelo)
    emenda.ta.content_object = dono
    emenda.ta.save()

    _registra(admin_client, emenda, 'get_form_alteracao', [lei.caput])
    dono.delete()

    assert not TextoArticulado.objects.filter(pk=emenda.ta.pk).exists()
    _confere_texto_restaurado(lei.ta, antes)


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('primeira', [0, 1],
                         ids=['emenda-1-antes', 'emenda-2-antes'])
def test_excluir_emendas_com_alteracoes_encadeadas(
        admin_client, lei, primeira):
    antes = _estado(lei.ta)
    emendas = [_emenda(VIGENCIA_EMENDA_1), _emenda(VIGENCIA_EMENDA_2)]

    # o caput passa a ter três versões: lei, emenda 1 e emenda 2
    for emenda in emendas:
        _registra(admin_client, emenda, 'get_form_alteracao', [lei.caput])
    lei.caput.refresh_from_db()
    versoes = list(lei.caput.history())
    assert [v.ta_publicado for v in versoes] == [
        emendas[1].ta, emendas[0].ta, None]

    excluida = emendas[primeira]
    restante = versoes[primeira]  # a versão da outra emenda
    _exclui_texto(admin_client, excluida)

    # a versão que sobra fica ligada à original e com os incisos
    lei.caput.refresh_from_db()
    restante.refresh_from_db()
    assert lei.caput.dispositivo_subsequente == restante
    assert restante.dispositivo_substituido == lei.caput
    assert restante.dispositivo_subsequente is None
    assert restante.fim_vigencia is None
    assert lei.caput.fim_vigencia == \
        restante.inicio_vigencia - datetime.timedelta(days=1)
    assert _filhos(restante) == {lei.inciso1.pk, lei.inciso2.pk}

    _exclui_texto(admin_client, emendas[1 - primeira])

    _confere_texto_restaurado(lei.ta, antes)


@pytest.mark.django_db(transaction=False)
def test_excluir_emenda_com_revogacao_em_bloco(admin_client, lei):
    antes = _estado(lei.ta)
    emenda = _emenda(VIGENCIA_EMENDA_1)

    # revoga o caput, os incisos e as alíneas: cada um ganha uma versão
    # nova, e as versões novas ficam umas dentro das outras
    _registra(admin_client, emenda, 'get_form_revogacao', [lei.caput],
              revogacao_em_bloco='True')
    assert Dispositivo.objects.filter(ta_publicado=emenda.ta).count() == 5

    _exclui_texto(admin_client, emenda)

    _confere_texto_restaurado(lei.ta, antes)


@pytest.mark.django_db(transaction=False)
def test_excluir_bloco_pelo_editor_devolve_os_incisos(admin_client, lei):
    antes = _estado(lei.ta)
    emenda = _emenda(VIGENCIA_EMENDA_1)
    _registra(admin_client, emenda, 'get_form_alteracao',
              [lei.caput, lei.inciso1])

    url = reverse('sapl.compilacao:dispositivo_refresh', kwargs={
        'ta_id': emenda.ta.pk, 'dispositivo_id': emenda.bloco.pk})
    response = admin_client.get(
        url, {'action': 'json_delete_item_dispositivo'})
    assert response.status_code == 200
    data = response.json()
    assert data['message']['type'] == 'success', data['message']

    assert not Dispositivo.objects.filter(ta_publicado=emenda.ta).exists()
    _confere_texto_restaurado(lei.ta, antes)

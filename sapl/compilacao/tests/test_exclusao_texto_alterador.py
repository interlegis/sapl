"""
Exclusão de um texto articulado que registrou alterações em outro texto.

Ao registrar, pelo bloco de alteração de uma emenda, a alteração ou a
revogação de um dispositivo de uma lei, o editor cria na lei uma versão nova
do dispositivo, publicada pela emenda (ta_publicado), e passa para ela os
filhos da versão anterior. Ao registrar uma inclusão, cria na lei um
dispositivo novo, também publicado pela emenda. Excluir o texto da emenda, ou
a norma dona dele, tem de desfazer os registros, como o editor faz ao excluir
o bloco de alteração: os filhos voltam para a versão anterior, que volta a ser
a vigente, o dispositivo incluído sai inteiro e devolve os que adotou, e a lei
fica como era antes deles.
"""
import datetime
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from django.db.models.signals import post_save
from django.urls import reverse
from model_bakery import baker

from sapl.compilacao.models import (STATUS_TA_EDITION, Dispositivo,
                                    PerfilEstruturalTextoArticulado,
                                    Publicacao, TextoArticulado,
                                    TipoDispositivo, TipoTextoArticulado)
from sapl.materia.models import MateriaLegislativa, Proposicao
from sapl.norma.models import NormaJuridica

ARTICULACAO = 1
BLOCO_ALTERACAO = 3
TITULO = 114
CAPITULO = 115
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
    return SimpleNamespace(ta=ta, art1=art1, caput=caput, inciso1=inciso1,
                           inciso2=inciso2, art2=art2)


@pytest.fixture
def lei_com_titulos():
    """
    Articulação
      TÍTULO I
        CAPÍTULO I
          Art. 1º (caput com os incisos I e II)
          Art. 2º (caput com o inciso I)
        CAPÍTULO II
          Art. 3º
      TÍTULO II
        Art. 4º (caput com o inciso I)
    """
    ta = _ta(VIGENCIA_LEI)
    o = iter(range(1000, 100000, 1000))

    def d(tipo, pai, numero, auto_inserido=False):
        return _dispositivo(ta, tipo, pai, numero, next(o), VIGENCIA_LEI,
                            auto_inserido=auto_inserido)

    raiz = d(ARTICULACAO, None, 1)
    t1 = d(TITULO, raiz, 1)
    t1c1 = d(CAPITULO, t1, 1)
    art1 = d(ARTIGO, t1c1, 1)
    caput1 = d(CAPUT, art1, 1, auto_inserido=True)
    d(INCISO, caput1, 1)
    d(INCISO, caput1, 2)
    art2 = d(ARTIGO, t1c1, 2)
    caput2 = d(CAPUT, art2, 1, auto_inserido=True)
    d(INCISO, caput2, 1)
    t1c2 = d(CAPITULO, t1, 2)
    art3 = d(ARTIGO, t1c2, 3)
    d(CAPUT, art3, 1, auto_inserido=True)
    t2 = d(TITULO, raiz, 2)
    art4 = d(ARTIGO, t2, 4)
    caput4 = d(CAPUT, art4, 1, auto_inserido=True)
    d(INCISO, caput4, 1)
    return SimpleNamespace(ta=ta, art1=art1, art2=art2, capitulo2=t1c2,
                           titulo2=t2)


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


def _inclui(client, emenda, base, tipo, variacao=0,
            action='json_add_next_registra_inclusao'):
    """
    Registro de inclusão pelo bloco da emenda, depois de base (ou dentro
    dele, com json_add_in_registra_inclusao). Devolve o dispositivo
    registrado.
    """
    url = reverse('sapl.compilacao:dispositivo_refresh', kwargs={
        'ta_id': emenda.ta.pk, 'dispositivo_id': base.pk})
    response = client.get(url, {'action': action, 'tipo_pk': tipo,
                                'variacao': variacao,
                                'pk_bloco': emenda.bloco.pk})
    assert response.status_code == 200
    data = response.json()
    assert 'message' not in data, data['message']
    registrado = Dispositivo.objects.get(pk=data['pk'])
    assert registrado.ta_publicado == emenda.ta
    assert registrado.dispositivo_atualizador == emenda.bloco
    return registrado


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


def _exclui_bloco(client, emenda):
    """Exclusão do bloco de alteração pelo editor (exclusão de item)."""
    url = reverse('sapl.compilacao:dispositivo_refresh', kwargs={
        'ta_id': emenda.ta.pk, 'dispositivo_id': emenda.bloco.pk})
    response = client.get(url, {'action': 'json_delete_item_dispositivo'})
    assert response.status_code == 200
    data = response.json()
    assert data['message']['type'] == 'success', data['message']
    assert not Dispositivo.objects.filter(ta_publicado=emenda.ta).exists()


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


def _artigos(ta):
    return list(Dispositivo.objects.filter(
        ta=ta, tipo_dispositivo_id=ARTIGO).order_by('ordem').values_list(
        'rotulo', flat=True))


def _filhos(dispositivo):
    return set(dispositivo.dispositivos_filhos_set.values_list(
        'pk', flat=True))


@contextmanager
def _gravacoes():
    """Os dispositivos regravados (save) dentro do bloco with."""
    gravados = []

    def registra(instance, **kwargs):
        gravados.append(instance.pk)

    post_save.connect(registra, sender=Dispositivo, weak=False)
    try:
        yield gravados
    finally:
        post_save.disconnect(registra, sender=Dispositivo)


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

    _exclui_bloco(admin_client, emenda)

    _confere_texto_restaurado(lei.ta, antes)


def _inclui_artigo(client, emenda, lei):
    """
    Inclui o Art. 1º-A e, no caput dele, os incisos I e II. Devolve o caput,
    que é o dispositivo registrado.
    """
    caput = _inclui(client, emenda, lei.art1, ARTIGO, variacao=1)
    inciso1 = _inclui(client, emenda, caput, INCISO,
                      action='json_add_in_registra_inclusao')
    _inclui(client, emenda, inciso1, INCISO)
    return caput


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('excluir', [_exclui_texto, _exclui_norma],
                         ids=['texto', 'norma'])
def test_excluir_emenda_que_incluiu_artigo(admin_client, lei, excluir):
    antes = _estado(lei.ta)
    emenda = _emenda(VIGENCIA_EMENDA_1)

    caput = _inclui_artigo(admin_client, emenda, lei)

    # o registrado é o caput, criado junto com o artigo, que fica sem
    # ta_publicado
    artigo = caput.dispositivo_pai
    assert caput.tipo_dispositivo_id == CAPUT
    assert artigo.rotulo == 'Art. 1º-A.'
    assert artigo.ta_publicado is None
    assert len(_filhos(caput)) == 2

    with _gravacoes() as gravados:
        excluir(admin_client, emenda)

    # os incisos incluídos saem antes do caput, e o artigo sai com o caput:
    # nenhum dispositivo é regravado no caminho
    assert gravados == []
    _confere_texto_restaurado(lei.ta, antes)


@pytest.mark.django_db(transaction=False)
def test_excluir_bloco_pelo_editor_desfaz_a_inclusao_do_artigo(
        admin_client, lei):
    antes = _estado(lei.ta)
    emenda = _emenda(VIGENCIA_EMENDA_1)
    _inclui_artigo(admin_client, emenda, lei)

    _exclui_bloco(admin_client, emenda)

    _confere_texto_restaurado(lei.ta, antes)


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('tipo, variacao, adotados', [
    (CAPITULO, 1, ['art2']),
    (ARTICULACAO, 0, ['art2', 'capitulo2', 'titulo2']),
], ids=['capitulo', 'articulacao'])
def test_excluir_emenda_que_incluiu_dispositivo_estrutural(
        admin_client, lei_com_titulos, tipo, variacao, adotados):
    lei = lei_com_titulos
    antes = _estado(lei.ta)
    emenda = _emenda(VIGENCIA_EMENDA_1)

    # incluído depois do Art. 1º, ele adota os dispositivos seguintes
    incluido = _inclui(admin_client, emenda, lei.art1, tipo, variacao)
    assert _filhos(incluido) == {getattr(lei, a).pk for a in adotados}

    _exclui_texto(admin_client, emenda)

    _confere_texto_restaurado(lei.ta, antes)


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('inclui_antes', [True, False],
                         ids=['inclui-e-altera', 'altera-e-inclui'])
def test_excluir_emenda_que_incluiu_e_alterou(admin_client, lei,
                                              inclui_antes):
    """
    Inclusão e alteração no mesmo bloco: o inciso incluído no caput fica
    com a versão nova do caput, seja qual for a ordem dos registros.
    """
    antes = _estado(lei.ta)
    emenda = _emenda(VIGENCIA_EMENDA_1)

    if inclui_antes:
        inciso3 = _inclui(admin_client, emenda, lei.inciso2, INCISO)
        _registra(admin_client, emenda, 'get_form_alteracao', [lei.caput])
    else:
        _registra(admin_client, emenda, 'get_form_alteracao', [lei.caput])
        inciso3 = _inclui(admin_client, emenda, lei.inciso2, INCISO)

    lei.caput.refresh_from_db()
    nova = lei.caput.dispositivo_subsequente
    assert _filhos(nova) == {lei.inciso1.pk, lei.inciso2.pk, inciso3.pk}

    _exclui_texto(admin_client, emenda)

    _confere_texto_restaurado(lei.ta, antes)


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('excluir', [_exclui_texto, _exclui_bloco],
                         ids=['texto', 'bloco-pelo-editor'])
def test_desfazer_inclusao_nao_renumera_os_seguintes(admin_client, lei,
                                                    excluir):
    """
    O registro de inclusão não renumera os dispositivos seguintes, e
    desfazê-lo também não: o Art. 1º-B, incluído por outra emenda, continua
    sendo o 1º-B.
    """
    emenda = _emenda(VIGENCIA_EMENDA_1)
    outra = _emenda(VIGENCIA_EMENDA_2)
    caput = _inclui(admin_client, emenda, lei.art1, ARTIGO, variacao=1)
    _inclui(admin_client, outra, caput.dispositivo_pai, ARTIGO)
    assert _artigos(lei.ta) == [
        'Art. 1º.', 'Art. 1º-A.', 'Art. 1º-B.', 'Art. 2º.']

    excluir(admin_client, emenda)

    assert _artigos(lei.ta) == ['Art. 1º.', 'Art. 1º-B.', 'Art. 2º.']


@pytest.mark.django_db(transaction=False)
def test_desfazer_inclusao_nao_renumera_artigo_de_outra_publicacao(
        admin_client, lei):
    """
    A renumeração dos seguintes parava no primeiro que colidisse com um
    número existente, mas a checagem de unicidade compara também a
    publicação. Com o Art. 2º numa publicação e o Art. 1º sem nenhuma, o
    Art. 2º virava um segundo Art. 1º.
    """
    publicacao = baker.make(Publicacao, ta=lei.ta)
    Dispositivo.objects.filter(
        ta=lei.ta, ordem__gte=lei.art2.ordem).update(publicacao=publicacao)
    antes = _estado(lei.ta)
    emenda = _emenda(VIGENCIA_EMENDA_1)
    _inclui(admin_client, emenda, lei.art1, ARTIGO, variacao=1)

    _exclui_texto(admin_client, emenda)

    _confere_texto_restaurado(lei.ta, antes)

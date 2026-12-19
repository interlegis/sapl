import itertools
from datetime import date
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from model_bakery import baker

from sapl.compilacao.models import (STATUS_TA_PUBLIC, Dispositivo, Publicacao,
                                    TextoArticulado, TipoDispositivo,
                                    TipoTextoArticulado)
from sapl.compilacao.ordem import chave_de_inteiro as k
from sapl.compilacao.views import ActionsCommonsMixin

MENSAGEM_DE_FALHA = ('Não é possível incluir seu Registro de Inclusão, '
                     'verifique a opção escolhida e as variações possíveis!')

_ordem = itertools.count(1000)


def _texto(data, **kwargs):
    return baker.make(TextoArticulado, data=data,
                      tipo_ta=baker.make(TipoTextoArticulado),
                      privacidade=STATUS_TA_PUBLIC,
                      editable_only_by_owners=False, **kwargs)


def _dispositivo(ta, tipo, pai=None, numero=1, **kwargs):
    # Os tipos vêm da carga inicial da compilação (compilacao_data_tables.sql)
    kwargs.setdefault('inicio_vigencia', ta.data)
    kwargs.setdefault('inicio_eficacia', ta.data)
    return baker.make(
        Dispositivo, ta=ta, tipo_dispositivo=TipoDispositivo.objects.get(
            nome=tipo), dispositivo_pai=pai,
        nivel=pai.nivel + 1 if pai else 0, dispositivo0=numero,
        ordem=k(next(_ordem)), **kwargs)


def _alterar(bloco, dispositivo):
    """Grava a alteração do dispositivo pelo bloco, como registra_alteracao."""
    alterado = _dispositivo(
        dispositivo.ta, dispositivo.tipo_dispositivo.nome,
        dispositivo.dispositivo_pai, numero=dispositivo.dispositivo0,
        dispositivo_substituido=dispositivo, dispositivo_atualizador=bloco,
        ta_publicado=bloco.ta, publicacao=bloco.publicacao,
        inicio_vigencia=bloco.inicio_vigencia,
        inicio_eficacia=bloco.inicio_eficacia,
        ordem_bloco_atualizador=k(1))
    dispositivo.dispositivo_subsequente = alterado
    dispositivo.save()
    return alterado


@pytest.fixture
def cenario(client, django_user_model):
    """O texto A, em edição, tem um bloco de alteração do texto B, publicado,
    cujo art. 1º tem os incisos I a VIII."""
    texto_b = _texto(date(2020, 1, 1), editing_locked=True)
    articulacao = _dispositivo(texto_b, 'Articulação')
    artigo = _dispositivo(texto_b, 'Artigo', articulacao)
    caput = _dispositivo(texto_b, 'Caput', artigo, auto_inserido=True)
    incisos = {n: _dispositivo(texto_b, 'Inciso', caput, numero=n)
               for n in range(1, 9)}

    texto_a = _texto(date(2024, 1, 1), editing_locked=False)
    articulacao = _dispositivo(texto_a, 'Articulação')
    artigo = _dispositivo(texto_a, 'Artigo', articulacao)
    bloco = _dispositivo(texto_a, 'Bloco Alteração', artigo)

    # As permissões do grupo Operador de Norma Jurídica para o editor
    # dinâmico e os registros de compilação. O username aleatório do baker
    # não cabe em AuditLog.username.
    operador = baker.make(django_user_model, username='operador')
    operador.user_permissions.add(*Permission.objects.filter(
        content_type__app_label='compilacao',
        codename__in=('change_dispositivo_edicao_dinamica',
                      'change_dispositivo_registros_compilacao')))
    client.force_login(operador)

    return SimpleNamespace(client=client, texto_a=texto_a, texto_b=texto_b,
                           incisos=incisos, bloco=bloco)


def _incluir_inciso_depois_de(cenario, base):
    """Pede, no bloco, a inclusão de um inciso depois de base, como faz o
    editor dinâmico do texto A."""
    url = reverse('sapl.compilacao:dispositivo_refresh', kwargs={
        'ta_id': cenario.texto_a.pk, 'dispositivo_id': base.pk})
    return cenario.client.get(url, {
        'action': 'json_add_next_registra_inclusao',
        'tipo_pk': base.tipo_dispositivo_id,
        'variacao': 0,
        'pk_bloco': cenario.bloco.pk})


@pytest.mark.django_db(transaction=False)
def test_registro_de_inclusao_liga_o_novo_dispositivo_ao_bloco(cenario):
    resposta = _incluir_inciso_depois_de(cenario, cenario.incisos[7])

    assert resposta.status_code == 200
    dados = resposta.json()
    assert 'message' not in dados
    assert dados['pai'] == [cenario.bloco.pk]
    novo = Dispositivo.objects.get(pk=dados['pk'])
    assert (novo.ta, novo.dispositivo0, novo.dispositivo_atualizador,
            novo.ta_publicado) == (
        cenario.texto_b, 8, cenario.bloco, cenario.texto_a)


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize('com_publicacao', [False, True])
def test_registro_de_inclusao_com_numero_ja_alterado_no_bloco(
        cenario, com_publicacao):
    """O bloco já alterou o inciso VIII, e a inclusão depois do VII geraria
    outro VIII no bloco. Sem publicação no bloco, a repetição é barrada por
    Dispositivo.clean; com publicação, pelo índice único do banco."""
    if com_publicacao:
        cenario.bloco.publicacao = baker.make(Publicacao, ta=cenario.texto_a)
        cenario.bloco.save()
    _alterar(cenario.bloco, cenario.incisos[8])
    dispositivos = set(Dispositivo.objects.values_list('pk', flat=True))

    resposta = _incluir_inciso_depois_de(cenario, cenario.incisos[7])

    assert resposta.status_code == 200
    dados = resposta.json()
    assert dados['message']['type'] == 'danger'
    assert dados['message']['value'] == MENSAGEM_DE_FALHA
    assert (dados['pk'], dados['pai']) == (
        cenario.bloco.pk, [cenario.bloco.pk])
    # Nada fica gravado: nem o inciso vazio no texto B, fora do bloco
    assert set(Dispositivo.objects.values_list(
        'pk', flat=True)) == dispositivos


@pytest.mark.django_db(transaction=False)
def test_registro_de_inclusao_que_falha_em_json_add_next_nao_grava_nada(
        cenario, monkeypatch):
    """json_add_next captura o erro e responde sem pk, mas o novo
    dispositivo já estava gravado."""
    def falhar(*args, **kwargs):
        raise RuntimeError('falha depois de gravar o dispositivo')

    monkeypatch.setattr(ActionsCommonsMixin, 'get_json_for_refresh', falhar)
    dispositivos = set(Dispositivo.objects.values_list('pk', flat=True))

    resposta = _incluir_inciso_depois_de(cenario, cenario.incisos[7])

    assert resposta.status_code == 200
    assert resposta.json()['message']['value'] == MENSAGEM_DE_FALHA
    assert set(Dispositivo.objects.values_list(
        'pk', flat=True)) == dispositivos

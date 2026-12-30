import uuid

import pytest
from django.urls import reverse
from model_bakery import baker

from sapl.base.models import AppConfig as ConfiguracoesAplicacao
from sapl.painel.views import (VoteError, _cast_vote, _toggle_registro,
                               build_dados_painel)
from sapl.painel.voto import registrar_voto, voto_na_rodada
from sapl.sessao.models import EventoVotacao, RodadaVotacao, VotoParlamentar
from sapl.sessao.rodada import rodada_aberta
from sapl.sessao.tests import rodada_utils as f
from sapl.sessao.views import fechar_votacao_materia
from sapl.votacao.models import Canal, SituacaoRodada, TipoEvento
from sapl.votacao.servicos import Codigo


def _votar(rodada, parlamentar, voto='Sim', **kwargs):
    kwargs.setdefault('pelo_parlamentar', True)
    return registrar_voto(rodada_id=str(rodada.uuid), parlamentar=parlamentar,
                          voto=voto, user=None, ip='10.0.0.1',
                          canal=Canal.TABLET_API, **kwargs)


def _recusa(rodada_ou_none=None):
    return EventoVotacao.objects.filter(
        tipo=TipoEvento.VOTO_RECUSADO).order_by('-id').first()


@pytest.fixture
def aberta():
    item = f.abrir(f.ordem())
    return item, rodada_aberta(item), f.presente(item)


@pytest.mark.django_db
def test_voto_gera_recibo_e_evento(aberta):
    item, rodada, parlamentar = aberta
    pedido = str(uuid.uuid4())
    recibo = _votar(rodada, parlamentar, request_id=pedido, seq=1)

    assert recibo['reenvio'] is False
    assert recibo['rodada_id'] == str(rodada.uuid)
    assert recibo['voto'] == 'Sim'
    assert recibo['tipo'] == TipoEvento.VOTO_ACEITO
    voto = VotoParlamentar.objects.get(ordem=item, parlamentar=parlamentar)
    assert voto.rodada == rodada and voto.votado_pelo_parlamentar
    assert voto_na_rodada(rodada, parlamentar, pedido)['evento_id'] == \
        recibo['evento_id']


@pytest.mark.django_db
def test_voto_atrasado_da_rodada_anulada_nao_entra_na_reaberta(aberta):
    """O caso de Careaçu: anular e reabrir a mesma matéria."""
    item, rodada1, parlamentar = aberta
    fechar_votacao_materia(item)
    item.refresh_from_db()
    f.abrir(item)
    rodada2 = rodada_aberta(item)
    assert rodada2.numero == 2

    with pytest.raises(VoteError) as erro:
        _votar(rodada1, parlamentar)

    assert erro.value.codigo == Codigo.RODADA_ENCERRADA
    assert erro.value.status == 409
    assert not VotoParlamentar.objects.filter(ordem=item).exists()
    recusa = _recusa()
    assert recusa.rodada == rodada1
    assert recusa.codigo == Codigo.RODADA_ENCERRADA
    assert recusa.parlamentar == parlamentar


@pytest.mark.django_db
def test_reenvio_devolve_o_mesmo_recibo_mesmo_depois_de_encerrada(aberta):
    item, rodada, parlamentar = aberta
    pedido = str(uuid.uuid4())
    primeiro = _votar(rodada, parlamentar, request_id=pedido)
    fechar_votacao_materia(item)

    reenvio = _votar(rodada, parlamentar, request_id=pedido)

    assert reenvio['reenvio'] is True
    assert reenvio['evento_id'] == primeiro['evento_id']
    assert reenvio['rodada_situacao'] == SituacaoRodada.CANCELADA
    assert EventoVotacao.objects.filter(
        tipo__in=TipoEvento.VOTO_GRAVADO).count() == 1


@pytest.mark.django_db
def test_pedido_mais_antigo_nao_sobrescreve_o_mais_novo(aberta):
    item, rodada, parlamentar = aberta
    _votar(rodada, parlamentar, voto='Não', seq=2)
    with pytest.raises(VoteError) as erro:
        _votar(rodada, parlamentar, voto='Sim', seq=1)
    assert erro.value.codigo == Codigo.FORA_DE_ORDEM
    assert VotoParlamentar.objects.get(ordem=item).voto == 'Não'
    assert _votar(rodada, parlamentar, voto='Sim', seq=3)['tipo'] == \
        TipoEvento.VOTO_ALTERADO


@pytest.mark.django_db
@pytest.mark.parametrize('caso, codigo', [
    ('inativo', Codigo.INATIVO),
    ('ausente', Codigo.NAO_PRESENTE),
    ('bloqueado', Codigo.REGISTRO_BLOQUEADO),
    ('voto_invalido', Codigo.VOTO_INVALIDO),
])
def test_recusas_viram_evento_com_codigo(aberta, caso, codigo):
    item, rodada, parlamentar = aberta
    voto = 'Sim'
    if caso == 'inativo':
        parlamentar.ativo = False
        parlamentar.save()
    elif caso == 'ausente':
        parlamentar = baker.make('parlamentares.Parlamentar', ativo=True)
    elif caso == 'bloqueado':
        type(item).objects.filter(pk=item.pk).update(registro_aberto=True)
    else:
        voto = 'Não Votou'

    with pytest.raises(VoteError) as erro:
        _votar(rodada, parlamentar, voto=voto)

    assert erro.value.codigo == codigo
    assert _recusa().codigo == codigo
    assert not VotoParlamentar.objects.filter(ordem=item).exists()


@pytest.mark.django_db
def test_rodada_inexistente_registra_o_identificador_recebido(aberta):
    _, _, parlamentar = aberta
    falso = uuid.uuid4()
    with pytest.raises(VoteError) as erro:
        registrar_voto(rodada_id=str(falso), parlamentar=parlamentar,
                       voto='Sim', user=None, ip='', canal=Canal.TABLET_API,
                       pelo_parlamentar=True)
    assert erro.value.status == 404
    recusa = _recusa()
    assert recusa.rodada is None
    assert recusa.rodada_informada == falso


@pytest.mark.django_db
def test_mesa_nao_altera_voto_do_parlamentar(aberta):
    item, rodada, parlamentar = aberta
    _votar(rodada, parlamentar, voto='Sim')
    with pytest.raises(VoteError) as erro:
        _votar(rodada, parlamentar, voto='Não', pelo_parlamentar=False)
    assert erro.value.codigo == Codigo.VOTO_DO_PARLAMENTAR


@pytest.mark.django_db
def test_tela_da_mesa_de_rodada_anterior_e_recusada(aberta, admin_user):
    item, rodada1, parlamentar = aberta
    fechar_votacao_materia(item)
    item.refresh_from_db()
    f.abrir(item)
    with pytest.raises(VoteError) as erro:
        _cast_vote(admin_user, item.sessao_plenaria_id, parlamentar.pk, 'Sim',
                   item_id=item.pk, item_etapa='ordemdia',
                   rodada_id=str(rodada1.uuid))
    assert erro.value.codigo == Codigo.RODADA_ENCERRADA


@pytest.mark.django_db
def test_encerrar_pela_tela_antiga_e_recusado(aberta, admin_client):
    item, rodada1, parlamentar = aberta
    fechar_votacao_materia(item)
    item.refresh_from_db()
    f.abrir(item)
    resp = admin_client.post(
        reverse('sapl.painel:close_voting',
                kwargs={'controller_id': item.sessao_plenaria_id}),
        {'resultado_id': f.tipo_resultado().pk, 'item_id': item.pk,
         'item_etapa': 'ordemdia', 'rodada_id': str(rodada1.uuid)})
    assert resp.status_code == 409
    item.refresh_from_db()
    assert item.votacao_aberta


@pytest.mark.django_db
def test_bloquear_e_reabrir_registro_viram_evento(aberta, admin_user):
    item, rodada, _ = aberta
    tela = {'item_id': item.pk, 'item_etapa': 'ordemdia',
            'rodada_id': str(rodada.uuid)}
    _toggle_registro(admin_user, item.sessao_plenaria_id, True, **tela)
    _toggle_registro(admin_user, item.sessao_plenaria_id, False, **tela)
    tipos = list(rodada.eventos.values_list('tipo', flat=True))
    assert tipos[-2:] == [TipoEvento.REGISTRO_BLOQUEADO,
                          TipoEvento.REGISTRO_REABERTO]


@pytest.mark.django_db
def test_snapshot_leva_a_rodada(aberta):
    baker.make(ConfiguracoesAplicacao, mostrar_voto=False,
               mostrar_brasao_painel=False)
    item, rodada, _ = aberta
    dados = build_dados_painel(None, item.sessao_plenaria_id)
    assert dados['item_aberto'] == {'id': item.pk, 'etapa': 'ordemdia',
                                    'rodada_id': str(rodada.uuid),
                                    'rodada_numero': 1}
    assert RodadaVotacao.objects.count() == 1


@pytest.mark.django_db
def test_situacao_da_votacao_no_painel(aberta):
    baker.make(ConfiguracoesAplicacao, mostrar_voto=False,
               mostrar_brasao_painel=False)
    item, rodada, parlamentar = aberta

    def situacao():
        return build_dados_painel(None, item.sessao_plenaria_id)['tipo_resultado']

    assert situacao() == 'Não iniciada'
    _votar(rodada, parlamentar)
    assert situacao() == 'Em votação'
    type(item).objects.filter(pk=item.pk).update(registro_aberto=True)
    assert situacao() == 'Votação Pausada'
    item.refresh_from_db()
    fechar_votacao_materia(item)
    assert situacao() == 'Votação cancelada'

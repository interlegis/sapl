import pytest
from model_bakery import baker

from sapl.sessao.models import (RegistroLeitura, RegistroVotacao,
                                RodadaVotacao, VotoParlamentar)
from sapl.sessao.rodada import rodada_vigente
from sapl.sessao.tests import rodada_utils as f
from sapl.sessao.views import fechar_votacao_materia
from sapl.votacao.models import SituacaoRodada, TipoEvento


def _situacoes(item):
    return list(RodadaVotacao.objects.filter(**_filtro(item)).order_by(
        'numero').values_list('numero', 'situacao'))


def _filtro(item):
    from sapl.sessao.rodada import filtro_item
    return filtro_item(item)


def _registro(item):
    return baker.make(RegistroVotacao, materia=item.materia,
                      tipo_resultado_votacao=f.tipo_resultado(),
                      numero_votos_sim=1, numero_votos_nao=0,
                      numero_abstencoes=0, **_filtro(item))


def _fechar(item):
    item.votacao_aberta = False
    item.save()


@pytest.fixture(params=['ordem', 'expediente'])
def item(request):
    return getattr(f, request.param)()


@pytest.mark.django_db
def test_abrir_cria_rodada_com_evento(item):
    f.abrir(item)
    rodada = RodadaVotacao.objects.get(**_filtro(item))
    assert rodada.situacao == SituacaoRodada.ABERTA
    assert rodada.numero == 1
    assert rodada.sessao_plenaria == item.sessao_plenaria
    assert list(rodada.eventos.values_list('tipo', flat=True)) == [
        TipoEvento.ABERTURA]
    # Salvar de novo não abre outra
    item.save()
    assert _situacoes(item) == [(1, SituacaoRodada.ABERTA)]


@pytest.mark.django_db
def test_fechar_sem_resultado_cancela_e_reabrir_cria_outra(item):
    f.abrir(item)
    _fechar(item)
    f.abrir(item)
    assert _situacoes(item) == [(1, SituacaoRodada.CANCELADA),
                                (2, SituacaoRodada.ABERTA)]


@pytest.mark.django_db
def test_fechar_com_resultado_registra_e_vincula(item):
    f.abrir(item)
    registro = _registro(item)
    _fechar(item)
    rodada = RodadaVotacao.objects.get(**_filtro(item))
    assert rodada.situacao == SituacaoRodada.REGISTRADA
    registro.refresh_from_db()
    assert registro.rodada == rodada


@pytest.mark.django_db
def test_leitura_registrada_tambem_registra(item):
    item.tipo_votacao = f.LEITURA
    f.abrir(item)
    baker.make(RegistroLeitura, materia=item.materia, **_filtro(item))
    _fechar(item)
    assert _situacoes(item) == [(1, SituacaoRodada.REGISTRADA)]


@pytest.mark.django_db
def test_voto_fica_com_a_rodada_aberta(item):
    f.abrir(item)
    voto = baker.make(VotoParlamentar, parlamentar=f.presente(item),
                      voto='Sim', **_filtro(item))
    assert voto.rodada == RodadaVotacao.objects.get(**_filtro(item))


@pytest.mark.django_db
def test_cancelar_e_anular_pelas_telas(item, admin_user):
    f.abrir(item)
    fechar_votacao_materia(item, user=admin_user)
    rodada1 = RodadaVotacao.objects.get(numero=1, **_filtro(item))
    assert rodada1.situacao == SituacaoRodada.CANCELADA
    assert rodada1.encerrada_por == admin_user

    f.abrir(item)
    _registro(item)
    _fechar(item)
    item.refresh_from_db()
    fechar_votacao_materia(item, user=admin_user)
    assert _situacoes(item) == [(1, SituacaoRodada.CANCELADA),
                                (2, SituacaoRodada.ANULADA)]
    # A trilha fica, mesmo com votos e registro apagados.
    rodada2 = RodadaVotacao.objects.get(numero=2, **_filtro(item))
    assert list(rodada2.eventos.values_list('tipo', flat=True)) == [
        TipoEvento.ABERTURA, TipoEvento.ENCERRAMENTO, TipoEvento.ANULACAO]


@pytest.mark.django_db
def test_apagar_o_registro_anula_a_rodada(item):
    f.abrir(item)
    registro = _registro(item)
    _fechar(item)
    registro.delete()
    assert _situacoes(item) == [(1, SituacaoRodada.ANULADA)]


@pytest.mark.django_db
def test_registro_sem_votacao_aberta_ganha_rodada_registrada(item):
    """Votação em bloco e o lote do #3866 registram sem abrir a votação."""
    registro = _registro(item)
    rodada = RodadaVotacao.objects.get(**_filtro(item))
    assert registro.rodada == rodada
    assert rodada.situacao == SituacaoRodada.REGISTRADA


@pytest.mark.django_db
def test_votacao_aberta_por_update_ganha_rodada_sob_demanda(item):
    type(item).objects.filter(pk=item.pk).update(votacao_aberta=True)
    item.refresh_from_db()
    assert not RodadaVotacao.objects.filter(**_filtro(item)).exists()
    rodada = rodada_vigente(item)
    assert rodada.situacao == SituacaoRodada.ABERTA
    assert rodada_vigente(item) == rodada


@pytest.mark.django_db
def test_apagar_item_cancela_a_rodada_e_guarda_a_trilha(item):
    f.abrir(item)
    rodada = RodadaVotacao.objects.get(**_filtro(item))
    item.delete()
    rodada.refresh_from_db()
    assert rodada.situacao == SituacaoRodada.CANCELADA
    assert rodada.eventos.count() == 2

from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from model_bakery import baker

from sapl.sessao.models import (RegistroVotacao, RodadaVotacao,
                                VotoParlamentar)
from sapl.sessao.rodada import rodada_aberta
from sapl.sessao.tests import rodada_utils as f
from sapl.votacao.models import SituacaoRodada, TipoEvento


def _rodar(*args):
    saida = StringIO()
    call_command('rodadas_votacao', *args, stdout=saida)
    return saida.getvalue()


def _registrada(item):
    rodada = rodada_aberta(item)
    VotoParlamentar.objects.create(ordem=item, parlamentar=f.presente(item),
                                   voto='Sim')
    baker.make(RegistroVotacao, ordem=item, materia=item.materia,
               tipo_resultado_votacao=f.tipo_resultado(), numero_votos_sim=1,
               numero_votos_nao=0, numero_abstencoes=0)
    item.votacao_aberta = False
    item.save()
    rodada.refresh_from_db()
    assert rodada.situacao == SituacaoRodada.REGISTRADA
    return rodada


def _resultado_sem_rodada(sessao):
    """Resultado gravado antes das rodadas (bulk_create não chama save)."""
    antigo = f.ordem(sessao=sessao)
    RegistroVotacao.objects.bulk_create([baker.prepare(
        RegistroVotacao, ordem=antigo, materia=antigo.materia,
        tipo_resultado_votacao=f.tipo_resultado(), rodada=None)])
    assert not RodadaVotacao.objects.filter(ordem=antigo).exists()
    return antigo, RegistroVotacao.objects.get(ordem=antigo)


@pytest.mark.django_db
def test_lista_rodadas_e_resultados_sem_rodada():
    item = f.abrir(f.ordem())
    rodada = _registrada(item)
    antigo, registro = _resultado_sem_rodada(item.sessao_plenaria)

    saida = _rodar('--sessao', str(item.sessao_plenaria_id))

    assert str(rodada.uuid) in saida and 'registrada' in saida
    assert f'registro={registro.pk}' in saida


@pytest.mark.django_db
def test_marcar_ensaio_sem_confirmar_nao_altera_nada():
    item = f.abrir(f.ordem())
    rodada = _registrada(item)
    saida = _rodar('--sessao', str(item.sessao_plenaria_id),
                   '--marcar-ensaio', str(rodada.uuid))
    assert '--confirmar' in saida
    rodada.refresh_from_db()
    assert rodada.situacao == SituacaoRodada.REGISTRADA
    assert RegistroVotacao.objects.filter(ordem=item).exists()


@pytest.mark.django_db
def test_marcar_ensaio_anula_e_guarda_a_trilha():
    item = f.abrir(f.ordem())
    rodada = _registrada(item)
    eventos_antes = rodada.eventos.count()

    _rodar('--sessao', str(item.sessao_plenaria_id),
           '--marcar-ensaio', str(rodada.uuid), '--confirmar')

    rodada.refresh_from_db()
    assert rodada.situacao == SituacaoRodada.ANULADA
    assert rodada.motivo_encerramento == 'Ensaio'
    assert not RegistroVotacao.objects.filter(ordem=item).exists()
    assert not VotoParlamentar.objects.filter(ordem=item).exists()
    assert rodada.eventos.count() == eventos_antes + 1
    assert rodada.eventos.last().tipo == TipoEvento.ANULACAO


@pytest.mark.django_db
def test_marcar_todas_inclui_resultado_anterior_as_rodadas():
    item = f.abrir(f.ordem())
    aberta = rodada_aberta(item)
    antigo, registro = _resultado_sem_rodada(item.sessao_plenaria)

    _rodar('--sessao', str(item.sessao_plenaria_id), '--marcar-ensaio',
           'todas', '--confirmar')

    aberta.refresh_from_db()
    assert aberta.situacao == SituacaoRodada.CANCELADA
    item.refresh_from_db()
    assert not item.votacao_aberta
    assert not RegistroVotacao.objects.filter(pk=registro.pk).exists()
    retroativa = RodadaVotacao.objects.get(ordem=antigo)
    assert retroativa.situacao == SituacaoRodada.ANULADA
    assert list(retroativa.eventos.values_list('tipo', flat=True)) == [
        TipoEvento.ABERTURA, TipoEvento.ENCERRAMENTO, TipoEvento.ANULACAO]


@pytest.mark.django_db
def test_rodada_de_outra_sessao_e_recusada():
    item = f.abrir(f.ordem())
    outra = f.sessao_plenaria()
    with pytest.raises(CommandError):
        _rodar('--sessao', str(outra.pk), '--marcar-ensaio',
               str(rodada_aberta(item).uuid))

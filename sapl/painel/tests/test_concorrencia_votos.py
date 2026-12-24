"""
Tablets votando em paralelo, e enquanto a Mesa encerra: cada voto ou
entra antes do encerramento (e tem recibo) ou é recusado; nenhum é
gravado depois.
"""
import threading
import time

import pytest
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import Client
from django.urls import reverse

from sapl.painel.voto import registrar_voto
from sapl.sessao.models import (EventoVotacao, OrdemDia, RodadaVotacao,
                                VotoParlamentar)
from sapl.sessao.rodada import rodada_aberta
from sapl.sessao.tests import rodada_utils as f
from sapl.votacao.models import Canal, SituacaoRodada, TipoEvento
from sapl.votacao.servicos import Codigo, ErroVotacao


def _tablets(rodada, parlamentares, recibos, recusas, falhas):
    def tablet(parlamentar):
        try:
            recibos[parlamentar.pk] = registrar_voto(
                rodada_id=str(rodada.uuid), parlamentar=parlamentar,
                voto='Sim', user=None, ip='', canal=Canal.TABLET_API,
                pelo_parlamentar=True)
        except ErroVotacao as e:
            recusas[parlamentar.pk] = e.codigo
        except Exception as e:  # pragma: no cover
            falhas.append(repr(e))
        finally:
            connection.close()
    threads = [threading.Thread(target=tablet, args=(p,))
               for p in parlamentares]
    for t in threads:
        t.start()
    return threads


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_votos_em_paralelo_e_durante_o_encerramento():
    item = f.abrir(f.ordem())
    rodada = rodada_aberta(item)
    antes = [f.presente(item) for _ in range(4)]
    durante = [f.presente(item) for _ in range(5)]
    tipo = f.tipo_resultado()
    admin = get_user_model().objects.create_superuser('mesa', 'm@m.m', 'x')
    mesa = Client()
    mesa.force_login(admin)
    recibos, recusas, falhas = {}, {}, []

    # 4 tablets ao mesmo tempo, com a votação aberta: todos entram.
    for t in _tablets(rodada, antes, recibos, recusas, falhas):
        t.join(30)
    assert set(recibos) == {p.pk for p in antes} and not recusas

    # A Mesa encerra enquanto outros 5 votam: eles esperam a trava do
    # item e, liberada, encontram a rodada encerrada.
    with transaction.atomic():
        OrdemDia.objects.select_for_update().get(pk=item.pk)
        threads = _tablets(rodada, durante, recibos, recusas, falhas)
        time.sleep(0.5)
        assert not recusas and len(recibos) == len(antes), \
            'os votos deveriam estar esperando a trava'
        resp = mesa.post(
            reverse('sapl.painel:close_voting',
                    kwargs={'controller_id': item.sessao_plenaria_id}),
            {'resultado_id': tipo.pk, 'item_id': item.pk,
             'item_etapa': 'ordemdia', 'rodada_id': str(rodada.uuid)})
        assert resp.status_code in (200, 202), resp.content
    for t in threads:
        t.join(30)

    assert not falhas
    assert set(recusas) == {p.pk for p in durante}
    assert set(recusas.values()) <= {Codigo.RODADA_ENCERRADA,
                                      Codigo.VOTACAO_FECHADA}

    rodada = RodadaVotacao.objects.get(pk=rodada.pk)
    assert rodada.situacao == SituacaoRodada.REGISTRADA
    encerramento = rodada.eventos.get(tipo=TipoEvento.ENCERRAMENTO)
    aceitos = rodada.eventos.filter(tipo=TipoEvento.VOTO_ACEITO)
    assert aceitos.count() == len(antes)
    assert all(e.pk < encerramento.pk for e in aceitos)

    votos = dict(VotoParlamentar.objects.filter(ordem=item).values_list(
        'parlamentar_id', 'voto'))
    assert all(votos[p.pk] == 'Sim' for p in antes)
    assert all(votos[p.pk] == 'Não Votou' for p in durante)
    assert EventoVotacao.objects.filter(
        tipo=TipoEvento.VOTO_RECUSADO, rodada=rodada).count() == len(durante)

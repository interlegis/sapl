from datetime import date

import pytest
from django.utils.translation import ugettext as _
from model_bakery import baker

from sapl.materia.models import (MateriaLegislativa, StatusTramitacao,
                                 Tramitacao)


def consultar_historico(client, materia):
    resposta = client.get('/sessao/recuperar-tramitacao/', {
        'tipo_materia': materia.tipo_id,
        'numero_materia': materia.numero,
        'ano_materia': materia.ano,
    })
    assert resposta.status_code == 200
    return resposta.json()


@pytest.mark.django_db
def test_tramitacao_sem_status_preserva_historico(client):
    materia = baker.make(MateriaLegislativa)
    antiga = baker.make(Tramitacao, materia=materia, status=None,
                        data_tramitacao=date(2026, 1, 5))
    status = baker.make(StatusTramitacao, descricao='Recebida')
    atual = baker.make(Tramitacao, materia=materia, status=status,
                       data_tramitacao=date(2026, 1, 6))

    historico = consultar_historico(client, materia)

    assert list(historico) == [str(atual.pk), str(antiga.pk)]
    assert historico[str(atual.pk)]['status'] == 'Recebida'
    assert historico[str(antiga.pk)]['status'] == _('Status não informado')
    antiga.refresh_from_db()
    assert antiga.status_id is None


@pytest.mark.django_db
def test_materia_sem_tramitacoes(client):
    materia = baker.make(MateriaLegislativa)

    assert consultar_historico(client, materia) == {}

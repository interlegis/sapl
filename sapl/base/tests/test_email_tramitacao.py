import pytest
from django.urls import reverse
from model_bakery import baker

from sapl.base.email_utils import criar_email_tramitacao
from sapl.base.models import CasaLegislativa
from sapl.materia.models import Tramitacao
from sapl.protocoloadm.models import TramitacaoAdministrativo


@pytest.mark.django_db
@pytest.mark.parametrize('tipo', ['materia', 'documento'])
def test_email_de_tramitacao_inclui_links_de_consulta_e_cancelamento(tipo):
    if tipo == 'materia':
        acao = baker.make(Tramitacao, texto='Encaminhada')
        item = acao.materia
        consulta = 'sapl.materia:tramitacao_list'
        excluir = 'sapl.materia:acompanhar_excluir'
    else:
        acao = baker.make(TramitacaoAdministrativo, texto='Encaminhado')
        item = acao.documento
        consulta = 'sapl.protocoloadm:tramitacaoadministrativo_list'
        excluir = 'sapl.protocoloadm:acompanhar_excluir'

    base_url = 'https://sapl.example.org'
    texto, html = criar_email_tramitacao(
        base_url, baker.make(CasaLegislativa), tipo, item, acao.status,
        acao.unidade_tramitacao_destino, hash_txt='abc123')

    historico = base_url + reverse(consulta, args=[item.pk])
    cancelamento = base_url + reverse(excluir, args=[item.pk])
    for url in (historico, f'{cancelamento}?hash_txt=abc123'):
        assert url in texto.splitlines()
        assert f'href="{url}"' in html

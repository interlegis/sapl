import datetime
from types import SimpleNamespace

import pytest
from django.urls import reverse
from model_bakery import baker
from waffle.models import Switch

from sapl.comissoes.models import (CandidaturaComissao, CargoComissao,
                                   Comissao, Composicao, EleicaoComissao,
                                   Participacao, Periodo, Reuniao,
                                   TipoComissao)
from sapl.eleicao import servicos
from sapl.eleicao.models import (MAIORIA_CHOICES, MODALIDADE_CHOICES,
                                 SITUACAO_CHOICES, TIPO_VOTACAO_CHOICES)
from sapl.parlamentares.models import Legislatura, Parlamentar

data = datetime.date


@pytest.fixture
def comissao(db):
    switch, _criado = Switch.objects.update_or_create(
        name='eleicao_mesa', defaults={'active': True})
    switch.flush()
    baker.make(Legislatura, numero=20, data_inicio=data(2025, 1, 1),
               data_fim=data(2028, 12, 31), data_eleicao=data(2024, 10, 6))
    tipo = baker.make(TipoComissao, nome='Permanente', sigla='P',
                      natureza='P', dispositivo_regimental='')
    comissao = baker.make(Comissao, tipo=tipo, nome='Comissão de Finanças',
                          sigla='CF', data_criacao=data(2025, 1, 1),
                          ativa=True)
    periodo = baker.make(Periodo, data_inicio=data(2025, 1, 1),
                         data_fim=data(2026, 12, 31))
    composicao = baker.make(Composicao, comissao=comissao, periodo=periodo)
    presidente = baker.make(CargoComissao, nome='Presidente', unico=True,
                            id_ordenacao=1)
    vice = baker.make(CargoComissao, nome='Vice-Presidente', unico=True,
                      id_ordenacao=2)
    membro = baker.make(CargoComissao, nome='Membro', unico=False,
                        id_ordenacao=3)
    membros = []
    for i, nome in enumerate(['Ana', 'Bia', 'Caio']):
        p = baker.make(Parlamentar, nome_parlamentar=nome,
                       nome_completo=nome + ' Silva', ativo=True,
                       data_nascimento=data(1960 + i, 1, 1))
        membros.append(baker.make(
            Participacao, composicao=composicao, parlamentar=p,
            cargo=presidente if i == 2 else membro, titular=True,
            data_designacao=data(2025, 1, 1)))
    reuniao = baker.make(Reuniao, comissao=comissao, periodo=periodo,
                         numero=1, nome='1ª Reunião', data=data(2025, 2, 3))
    return SimpleNamespace(comissao=comissao, reuniao=reuniao,
                           presidente=presidente, vice=vice, membro=membro,
                           participacoes=membros)


@pytest.mark.django_db(transaction=False)
def test_reuniao_oferece_a_eleicao(admin_client, comissao):
    pagina = admin_client.get(reverse('sapl.comissoes:reuniao_detail',
                                      kwargs={'pk': comissao.reuniao.pk}))
    assert pagina.status_code == 200
    assert 'Nova eleição' in pagina.content.decode()


@pytest.mark.django_db(transaction=False)
def test_fluxo_da_comissao_grava_os_cargos_na_participacao(
        admin_client, comissao):
    c = comissao
    resposta = admin_client.post(
        reverse('sapl.comissoes:eleicaocomissao_create',
                kwargs={'pk': c.reuniao.pk}), {
            'titulo': 'Eleição dos cargos da comissão',
            'modalidade': MODALIDADE_CHOICES.cargo,
            'tipo_votacao': TIPO_VOTACAO_CHOICES.nominal,
            'maioria_exigida': MAIORIA_CHOICES.simples,
            'criterio_desempate': 1,
            'permite_mais_de_um_cargo': 'False',
            'data_inicio_mandato': '03/02/2025',
            'data_fim_mandato': '31/12/2026',
            'observacao': '',
        })
    assert resposta.status_code == 302
    eleicao = EleicaoComissao.objects.get()
    assert {p.pk for p in eleicao.votantes_aptos()} == {
        part.parlamentar_id for part in c.participacoes}

    ana, bia, caio = [p.parlamentar for p in c.participacoes]
    resposta = admin_client.post(
        reverse('sapl.comissoes:candidaturacomissao_create',
                kwargs={'pk': eleicao.pk}),
        {'numero': 1, 'cargo': c.presidente.pk, 'parlamentar': ana.pk,
         'nome': ''})
    assert resposta.status_code == 302
    cand_bia = CandidaturaComissao.objects.create(
        eleicao=eleicao, numero=2, cargo=c.presidente, parlamentar=bia)
    CandidaturaComissao.objects.create(eleicao=eleicao, numero=3,
                                       cargo=c.vice, parlamentar=caio)

    admin_client.post(reverse('sapl.comissoes:eleicaocomissao_abrir',
                              kwargs={'pk': eleicao.pk}),
                      {'cargo': c.presidente.pk})
    rodada = eleicao.rodadas.get()
    for parlamentar in (bia, caio):
        servicos.registrar_voto(rodada, parlamentar, cand_bia)
    servicos.registrar_voto(rodada, ana, None)
    admin_client.post(reverse('sapl.comissoes:rodadacomissao_encerrar',
                              kwargs={'pk': rodada.pk}), {'membros': 3})
    rodada.refresh_from_db()
    assert rodada.vencedora == cand_bia

    admin_client.post(reverse('sapl.comissoes:eleicaocomissao_aclamar',
                              kwargs={'pk': eleicao.pk}),
                      {'cargo': c.vice.pk})
    resposta = admin_client.post(
        reverse('sapl.comissoes:eleicaocomissao_proclamar',
                kwargs={'pk': eleicao.pk}), {})
    assert resposta.status_code == 302

    eleicao.refresh_from_db()
    assert eleicao.situacao == SITUACAO_CHOICES.proclamada
    cargos = {p.parlamentar_id: p.cargo_id
              for p in Participacao.objects.all()}
    # Caio presidia; com a eleição, Bia preside e Caio fica com o cargo de
    # Vice, para o qual foi aclamado.
    assert cargos == {ana.pk: c.membro.pk, bia.pk: c.presidente.pk,
                      caio.pk: c.vice.pk}


@pytest.mark.django_db(transaction=False)
def test_so_membro_da_comissao_e_candidato(comissao):
    c = comissao
    eleicao = EleicaoComissao.objects.create(
        reuniao=c.reuniao, titulo='Eleição',
        modalidade=MODALIDADE_CHOICES.cargo,
        data_inicio_mandato=data(2025, 2, 3),
        data_fim_mandato=data(2026, 12, 31))
    de_fora = baker.make(Parlamentar, nome_parlamentar='Davi', ativo=True)
    erros = servicos.conflitos_de_candidatura(
        eleicao, [(c.presidente, de_fora)])
    assert erros and 'não pode ser candidato' in erros[0]

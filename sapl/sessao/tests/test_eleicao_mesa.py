import datetime
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.urls import reverse
from model_bakery import baker
from waffle.models import Switch

from sapl.base.models import AppConfig
from sapl.eleicao import servicos
from sapl.eleicao.models import (DESEMPATE_CHOICES, MAIORIA_CHOICES,
                                 MODALIDADE_CHOICES, SITUACAO_CHOICES,
                                 TIPO_VOTACAO_CHOICES)
from sapl.materia.models import MateriaLegislativa, TipoMateriaLegislativa
from sapl.parlamentares.models import (CargoMesa, ComposicaoMesa, Legislatura,
                                       Mandato, MesaDiretora, Parlamentar,
                                       SessaoLegislativa, Votante)
from sapl.sessao.models import (CandidaturaMesa, EleicaoMesa, OrdemDia,
                                PresencaOrdemDia, SessaoPlenaria,
                                SessaoPlenariaPresenca, TipoSessaoPlenaria,
                                VotoEleicaoMesa)

data = datetime.date


@pytest.fixture
def cenario(db):
    switch, _criado = Switch.objects.update_or_create(
        name='eleicao_mesa', defaults={'active': True})
    # O waffle só limpa o cache depois do commit, que o teste não faz.
    switch.flush()
    leg = baker.make(Legislatura, numero=20, data_inicio=data(2025, 1, 1),
                     data_fim=data(2028, 12, 31),
                     data_eleicao=data(2024, 10, 6))
    sl = baker.make(SessaoLegislativa, legislatura=leg, numero=1,
                    data_inicio=data(2025, 1, 1), data_fim=data(2025, 12, 31))
    tipo = baker.make(TipoSessaoPlenaria, nome='Ordinária')
    sessao = baker.make(SessaoPlenaria, legislatura=leg, sessao_legislativa=sl,
                        tipo=tipo, numero=1, data_inicio=data(2025, 1, 1),
                        hora_inicio='09:00', iniciada=True, finalizada=False)
    cargos = [baker.make(CargoMesa, descricao=d, unico=True, id_ordenacao=i)
              for i, d in enumerate(['Presidente', 'Vice-Presidente',
                                     'Secretário'], start=1)]
    parlamentares = []
    for i, nome in enumerate(['Ana', 'Bia', 'Caio', 'Davi', 'Eva']):
        p = baker.make(Parlamentar, nome_parlamentar=nome,
                       nome_completo=nome + ' Silva', ativo=True,
                       data_nascimento=data(1950 + 5 * i, 1, 1))
        baker.make(Mandato, parlamentar=p, legislatura=leg, titular=True,
                   data_inicio_mandato=leg.data_inicio,
                   data_fim_mandato=leg.data_fim, votos_recebidos=1000 - i)
        baker.make(SessaoPlenariaPresenca, sessao_plenaria=sessao,
                   parlamentar=p)
        parlamentares.append(p)
    return SimpleNamespace(leg=leg, sessao=sessao, cargos=cargos,
                           p=parlamentares)


def _eleicao(c, **kwargs):
    campos = dict(sessao_plenaria=c.sessao, titulo='Eleição da Mesa',
                  modalidade=MODALIDADE_CHOICES.cargo,
                  tipo_votacao=TIPO_VOTACAO_CHOICES.nominal,
                  maioria_exigida=MAIORIA_CHOICES.absoluta_membros,
                  criterio_desempate=DESEMPATE_CHOICES.idade,
                  data_inicio_mandato=data(2025, 1, 1),
                  data_fim_mandato=data(2026, 12, 31))
    campos.update(kwargs)
    return EleicaoMesa.objects.create(**campos)


def _candidato(eleicao, numero, cargo, parlamentar):
    return CandidaturaMesa.objects.create(eleicao=eleicao, numero=numero,
                                          cargo=cargo,
                                          parlamentar=parlamentar)


def _url(nome, pk):
    return reverse('sapl.sessao:%s' % nome, kwargs={'pk': pk})


@pytest.mark.django_db(transaction=False)
def test_fluxo_por_chapa_pelas_telas_cria_a_mesa(admin_client, cenario):
    c = cenario
    resposta = admin_client.post(_url('eleicaomesa_create', c.sessao.pk), {
        'titulo': 'Eleição da Mesa 2025-2026',
        'modalidade': MODALIDADE_CHOICES.chapa,
        'tipo_votacao': TIPO_VOTACAO_CHOICES.nominal,
        'maioria_exigida': MAIORIA_CHOICES.absoluta_membros,
        'criterio_desempate': DESEMPATE_CHOICES.idade,
        'permite_mais_de_um_cargo': 'False',
        'data_inicio_mandato': '01/01/2025',
        'data_fim_mandato': '31/12/2026',
        'observacao': '',
    })
    assert resposta.status_code == 302
    eleicao = EleicaoMesa.objects.get()

    presidente, vice, secretario = c.cargos
    for numero, nome, integrantes in (
            (1, 'Chapa Unidade', c.p[0:3]),
            (2, 'Chapa Renovação', c.p[3:5])):
        dados = {'numero': numero, 'nome': nome}
        for cargo, parlamentar in zip(c.cargos, integrantes):
            dados['integrante_%s' % cargo.pk] = parlamentar.pk
        resposta = admin_client.post(
            _url('candidaturamesa_create', eleicao.pk), dados)
        assert resposta.status_code == 302, resposta.content
    assert eleicao.candidaturas.count() == 2

    pagina = admin_client.get(_url('eleicaomesa_detail', eleicao.pk))
    assert pagina.status_code == 200
    chapa_1 = eleicao.candidaturas.get(numero=1)
    assert _url('candidaturamesa_update', chapa_1.pk) in pagina.content.decode()

    resposta = admin_client.post(_url('eleicaomesa_abrir', eleicao.pk),
                                 {'cargo': ''})
    assert resposta.status_code == 302
    rodada = eleicao.rodadas.get()
    assert rodada.aberta

    chapa_a, chapa_b = eleicao.candidaturas.order_by('numero')
    votos = {'voto_%s' % p.pk: chapa_a.pk for p in c.p[0:3]}
    votos.update({'voto_%s' % p.pk: chapa_b.pk for p in c.p[3:5]})
    resposta = admin_client.post(_url('rodadamesa_votos', rodada.pk), votos)
    assert resposta.status_code == 302
    assert VotoEleicaoMesa.objects.filter(rodada=rodada).count() == 5

    resposta = admin_client.post(_url('rodadamesa_encerrar', rodada.pk),
                                 {'membros': 5})
    assert resposta.status_code == 302
    rodada.refresh_from_db()
    assert not rodada.aberta
    assert rodada.vencedora == chapa_a
    assert rodada.membros == 5

    pagina = admin_client.get(_url('eleicaomesa_detail', eleicao.pk))
    assert pagina.status_code == 200
    assert 'Proclamar o resultado' in pagina.content.decode()
    assert (_url('candidaturamesa_update', chapa_1.pk)
            not in pagina.content.decode())

    resposta = admin_client.post(_url('eleicaomesa_proclamar', eleicao.pk),
                                 {})
    assert resposta.status_code == 302
    eleicao.refresh_from_db()
    assert eleicao.situacao == SITUACAO_CHOICES.proclamada
    mesa = eleicao.mesa_diretora
    assert mesa.legislatura == c.leg
    assert (mesa.data_inicio, mesa.data_fim) == (data(2025, 1, 1),
                                                 data(2026, 12, 31))
    composicao = {(m.cargo_id, m.parlamentar_id)
                  for m in ComposicaoMesa.objects.filter(mesa_diretora=mesa)}
    assert composicao == {(presidente.pk, c.p[0].pk), (vice.pk, c.p[1].pk),
                          (secretario.pk, c.p[2].pk)}


@pytest.mark.django_db(transaction=False)
def test_cargo_a_cargo_segundo_escrutinio_desempate_e_aclamacao(cenario):
    c = cenario
    presidente, vice, secretario = c.cargos
    eleicao = _eleicao(c)
    ana = _candidato(eleicao, 1, presidente, c.p[0])
    bia = _candidato(eleicao, 2, presidente, c.p[1])
    _candidato(eleicao, 3, presidente, c.p[2])

    rodada = servicos.abrir_rodada(eleicao, presidente)
    for parlamentar, escolha in zip(c.p, [ana, ana, bia, bia, None]):
        servicos.registrar_voto(rodada, parlamentar, escolha)
    rodada, apuracao = servicos.encerrar_rodada(rodada)
    assert rodada.vencedora is None
    assert apuracao.maioria_necessaria == 3
    assert set(apuracao.segundo_escrutinio) == {ana, bia}

    segunda = servicos.abrir_rodada(eleicao, presidente)
    assert segunda.numero == 2
    assert set(segunda.participantes()) == {ana, bia}
    for parlamentar, escolha in zip(c.p, [ana, bia, ana, bia, None]):
        servicos.registrar_voto(segunda, parlamentar, escolha)
    segunda, apuracao = servicos.encerrar_rodada(segunda)
    # Empate: vence a mais idosa.
    assert segunda.vencedora == ana
    assert segunda.desempate_aplicado

    davi = _candidato(eleicao, 4, vice, c.p[3])
    servicos.aclamar(eleicao, vice)
    assert eleicao.eleita(vice) == davi

    eva = _candidato(eleicao, 5, secretario, c.p[4])
    servicos.aclamar(eleicao, secretario)
    assert eleicao.pode_proclamar()

    mesa = eleicao.proclamar()
    assert {(m.cargo_id, m.parlamentar_id)
            for m in mesa.composicaomesa_set.all()} == {
        (presidente.pk, ana.parlamentar_id), (vice.pk, davi.parlamentar_id),
        (secretario.pk, eva.parlamentar_id)}


@pytest.mark.django_db(transaction=False)
def test_cargo_a_cargo_trava_so_o_cargo_que_ja_votou(admin_client, cenario):
    c = cenario
    presidente, vice, _ = c.cargos
    eleicao = _eleicao(c)
    ana = _candidato(eleicao, 1, presidente, c.p[0])
    _candidato(eleicao, 2, presidente, c.p[1])
    davi = _candidato(eleicao, 3, vice, c.p[3])
    servicos.abrir_rodada(eleicao, presidente)

    pagina = admin_client.get(_url('eleicaomesa_detail', eleicao.pk))
    assert pagina.status_code == 200
    html = pagina.content.decode()
    assert _url('candidaturamesa_update', ana.pk) not in html
    assert _url('candidaturamesa_update', davi.pk) in html


@pytest.mark.django_db(transaction=False)
def test_uma_candidatura_por_parlamentar_salvo_a_opcao(cenario):
    c = cenario
    presidente, vice, _secretario = c.cargos
    eleicao = _eleicao(c)
    _candidato(eleicao, 1, presidente, c.p[0])

    erros = servicos.conflitos_de_candidatura(eleicao, [(vice, c.p[0])])
    assert erros and 'outra candidatura' in erros[0]

    eleicao.permite_mais_de_um_cargo = True
    eleicao.save()
    assert servicos.conflitos_de_candidatura(eleicao, [(vice, c.p[0])]) == []
    # Nem com a opção alguém concorre duas vezes ao mesmo cargo.
    assert servicos.conflitos_de_candidatura(eleicao,
                                             [(presidente, c.p[0])])


@pytest.mark.django_db(transaction=False)
def test_quem_ja_foi_eleito_nao_concorre_a_outro_cargo(cenario):
    c = cenario
    presidente, vice, _secretario = c.cargos
    eleicao = _eleicao(c, permite_mais_de_um_cargo=True)
    ana = _candidato(eleicao, 1, presidente, c.p[0])
    ana_vice = _candidato(eleicao, 2, vice, c.p[0])
    bia = _candidato(eleicao, 3, vice, c.p[1])
    servicos.aclamar(eleicao, presidente)
    assert eleicao.eleita(presidente) == ana
    assert list(eleicao.candidaturas_do_cargo(vice)) == [bia]
    item_vice = next(i for i in eleicao.situacao_cargos()
                     if i['cargo'] == vice)
    assert item_vice['fora_da_disputa'] == [ana_vice]
    assert item_vice['proxima'] == (1, [bia])


@pytest.mark.django_db(transaction=False)
def test_secreta_contagem_precisa_bater_com_os_votantes(cenario):
    c = cenario
    eleicao = _eleicao(c, modalidade=MODALIDADE_CHOICES.chapa,
                       tipo_votacao=TIPO_VOTACAO_CHOICES.secreta)
    chapa = CandidaturaMesa.objects.create(eleicao=eleicao, numero=1,
                                           nome='Chapa Única')
    chapa.integrantes.create(cargo=c.cargos[0], parlamentar=c.p[0])
    rodada = servicos.abrir_rodada(eleicao, None)

    with pytest.raises(ValidationError):
        servicos.registrar_voto(rodada, c.p[0], chapa)
    with pytest.raises(ValidationError):
        servicos.lancar_contagem(rodada, {chapa.pk: 3}, 1, 0, 5)

    servicos.lancar_contagem(rodada, {chapa.pk: 3}, 1, 1, 5)
    rodada, _apuracao = servicos.encerrar_rodada(rodada)
    assert rodada.vencedora == chapa
    assert (rodada.votos_brancos, rodada.votos_nulos,
            rodada.votantes) == (1, 1, 5)


@pytest.mark.django_db(transaction=False)
def test_escrutinio_e_materia_nao_ficam_abertos_juntos(admin_client,
                                                       cenario):
    c = cenario
    presidente = c.cargos[0]
    eleicao = _eleicao(c)
    _candidato(eleicao, 1, presidente, c.p[0])
    _candidato(eleicao, 2, presidente, c.p[1])
    materia = baker.make(MateriaLegislativa,
                         tipo=baker.make(TipoMateriaLegislativa))
    ordem = baker.make(OrdemDia, sessao_plenaria=c.sessao, materia=materia,
                       tipo_votacao=2, votacao_aberta=True)
    with pytest.raises(ValidationError):
        servicos.abrir_rodada(eleicao, presidente)

    ordem.votacao_aberta = False
    ordem.save()
    servicos.abrir_rodada(eleicao, presidente)
    for parlamentar in c.p:
        PresencaOrdemDia.objects.create(sessao_plenaria=c.sessao,
                                        parlamentar=parlamentar)
    url_abrir_votacao = reverse('sapl.sessao:abrir_votacao', kwargs={
        'pk': ordem.pk, 'spk': c.sessao.pk}) + '?tipo_materia=ordem'
    resposta = admin_client.get(url_abrir_votacao, follow=True)
    ordem.refresh_from_db()
    assert not ordem.votacao_aberta
    assert [str(m) for m in resposta.context['messages']] == [
        'Há um escrutínio da eleição da Mesa aberto na %s. Encerre-o antes '
        'de abrir a votação.' % c.sessao]

    # Com o switch desligado, o painel ignora a eleição, e ela não trava a
    # votação da matéria.
    switch = Switch.objects.get(name='eleicao_mesa')
    switch.active = False
    switch.save()
    switch.flush()
    admin_client.get(url_abrir_votacao)
    ordem.refresh_from_db()
    assert ordem.votacao_aberta


@pytest.mark.django_db(transaction=False)
def test_proclamar_com_mesa_cadastrada_no_periodo(cenario):
    c = cenario
    presidente = c.cargos[0]
    eleicao = _eleicao(c)
    _candidato(eleicao, 1, presidente, c.p[0])
    servicos.aclamar(eleicao, presidente)
    manual = MesaDiretora.objects.create(
        legislatura=c.leg, data_inicio=data(2025, 1, 1),
        data_fim=data(2026, 12, 31), titulo='Cadastrada à mão')
    ComposicaoMesa.objects.create(mesa_diretora=manual, cargo=presidente,
                                  parlamentar=c.p[4])

    with pytest.raises(ValidationError):
        eleicao.proclamar()
    assert list(eleicao.mesas_no_periodo()) == [manual]

    mesa = eleicao.proclamar(substituir=manual)
    assert mesa == manual
    assert [m.parlamentar for m in manual.composicaomesa_set.all()] == [
        c.p[0]]


@pytest.mark.django_db(transaction=False)
def test_switch_desligado_esconde_a_eleicao(admin_client, cenario):
    switch = Switch.objects.get(name='eleicao_mesa')
    switch.active = False
    switch.save()
    switch.flush()
    resposta = admin_client.get(reverse(
        'sapl.sessao:eleicaomesa_list', kwargs={'pk': cenario.sessao.pk}))
    assert resposta.status_code == 404


@pytest.mark.django_db(transaction=False)
def test_tablet_vota_no_escrutinio_nominal(client, cenario):
    c = cenario
    presidente = c.cargos[0]
    eleicao = _eleicao(c)
    ana = _candidato(eleicao, 1, presidente, c.p[0])
    _candidato(eleicao, 2, presidente, c.p[1])
    rodada = servicos.abrir_rodada(eleicao, presidente)

    usuario = baker.make('auth.User', username='vot_caio')
    usuario.user_permissions.add(Permission.objects.get(
        codename='can_vote', content_type__app_label='parlamentares'))
    Votante.objects.create(parlamentar=c.p[2], user=usuario)
    client.force_login(usuario)

    tela = client.get(reverse('sapl.painel:voto_individual'))
    assert tela.status_code == 200
    assert str(ana) in tela.content.decode()

    status = client.get(reverse('sapl.painel:voto_individual_status')).json()
    assert status['rodada_id'] == rodada.pk

    client.post(reverse('sapl.painel:voto_individual'),
                {'voto_eleicao': ana.pk})
    voto = VotoEleicaoMesa.objects.get(rodada=rodada, parlamentar=c.p[2])
    assert voto.candidatura == ana
    assert voto.user == usuario

    client.post(reverse('sapl.painel:voto_individual'),
                {'voto_eleicao': 'branco'})
    voto.refresh_from_db()
    assert voto.candidatura is None


@pytest.mark.django_db(transaction=False)
def test_painel_mostra_o_escrutinio_e_o_resultado(admin_client, cenario):
    c = cenario
    baker.make(AppConfig)
    presidente = c.cargos[0]
    eleicao = _eleicao(c)
    ana = _candidato(eleicao, 1, presidente, c.p[0])
    _candidato(eleicao, 2, presidente, c.p[1])
    rodada = servicos.abrir_rodada(eleicao, presidente)
    servicos.registrar_voto(rodada, c.p[0], ana)

    url = reverse('sapl.painel:dados_painel', kwargs={'pk': c.sessao.pk})
    dados = admin_client.get(url).json()
    assert dados['eleicao']['aberta'] is True
    assert dados['eleicao']['votos_registrados'] == 1
    assert {cand['votos'] for cand in dados['eleicao']['candidaturas']} == {
        None}

    for parlamentar in c.p[1:3]:
        servicos.registrar_voto(rodada, parlamentar, ana)
    servicos.encerrar_rodada(rodada)
    dados = admin_client.get(url).json()
    assert dados['eleicao']['aberta'] is False
    vencedora = [cand for cand in dados['eleicao']['candidaturas']
                 if cand['vencedora']]
    assert vencedora and vencedora[0]['votos'] == 3
    assert dados['eleicao']['resultado']
    assert dados['eleicao']['tipo_votacao'] == 'Nominal'

    # Aclamação numa eleição nominal: o painel diz como o cargo foi eleito.
    vice = c.cargos[1]
    _candidato(eleicao, 3, vice, c.p[3])
    servicos.aclamar(eleicao, vice)
    dados = admin_client.get(url).json()
    assert dados['eleicao']['aclamacao'] is True
    assert dados['eleicao']['tipo_votacao'] == 'Aclamação'


@pytest.mark.django_db(transaction=False)
def test_resumo_da_sessao_mostra_a_eleicao(client, cenario):
    c = cenario
    presidente = c.cargos[0]
    eleicao = _eleicao(c)
    _candidato(eleicao, 1, presidente, c.p[0])
    servicos.aclamar(eleicao, presidente)
    resumo = client.get(reverse('sapl.sessao:resumo',
                                kwargs={'pk': c.sessao.pk}))
    texto = resumo.content.decode()
    assert resumo.status_code == 200
    assert 'Eleição da Mesa' in texto
    assert 'aclamação' in texto


@pytest.mark.django_db(transaction=False)
def test_api_segue_a_visibilidade_da_sessao(client, cenario):
    c = cenario
    presidente = c.cargos[0]
    eleicao = _eleicao(c)
    _candidato(eleicao, 1, presidente, c.p[0])

    lista = client.get('/api/sessao/candidaturamesa/').json()
    assert lista['pagination']['total_entries'] == 1

    # Sessão cadastrada com antecedência: o público não a vê.
    SessaoPlenaria.objects.filter(pk=c.sessao.pk).update(
        iniciada=False, publicar_pauta=False,
        data_inicio=datetime.date.today() + datetime.timedelta(days=30))
    lista = client.get('/api/sessao/candidaturamesa/').json()
    assert lista['pagination']['total_entries'] == 0
    lista = client.get('/api/sessao/eleicaomesa/').json()
    assert lista['pagination']['total_entries'] == 0

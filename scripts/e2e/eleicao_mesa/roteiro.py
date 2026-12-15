"""
Roteiro de testes da eleição da Mesa Diretora e dos cargos de comissão,
gravado em vídeo com o Playwright.

Quatro telas ao mesmo tempo, cada uma num contexto do navegador: a Mesa
(operador), o telão (painel) e os tablets de dois vereadores. Cada tela grava
o seu vídeo; ``compor_video.py`` junta tudo numa grade 2x2 com legendas.

Cada legenda entra antes da ação que descreve e fica na tela o tempo de ser
lida. Cada passo confere o que a tela mostra. Se algo não bater, o roteiro
para, com a legenda "FALHA DO ROTEIRO" no vídeo e o erro no terminal.

Uso, num container com o Playwright na mesma rede do SAPL (ver o README):

    BASE=http://sapl-eleicao-web SESSOES=/e2e/sessoes.json \\
    SEED=/e2e/seed.out OUT=/e2e/video/raw python roteiro.py

``GRAVAR=0`` roda sem gravar; ``PAUSA`` multiplica as pausas (0 para rodar
o mais rápido possível, como teste).
"""
import json
import os
import time
import traceback

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get('BASE', 'http://sapl-eleicao-web')
SESS = json.load(open(os.environ.get('SESSOES', '/e2e/sessoes.json')))
SEED = json.loads(open(os.environ.get('SEED', '/e2e/seed.out')).read()
                  .split('SEED=', 1)[1])
OUT = os.environ.get('OUT', '/e2e/video/raw')
GRAVAR = os.environ.get('GRAVAR', '1') == '1'
PAUSA = float(os.environ.get('PAUSA', '1'))
CSRF = 'a' * 64
# O telão é uma TV: tela maior que a do operador e a dos tablets.
TELAS = {'mesa': ('mesa', {'width': 1280, 'height': 667}),
         'telao': ('telao', {'width': 1600, 'height': 834}),
         'ana': ('vot_ana', {'width': 1280, 'height': 667}),
         'bruno': ('vot_bruno', {'width': 1280, 'height': 667})}

CARGO = SEED['cargos']
CARGO_COMISSAO = SEED['cargos_comissao']
VEREADOR = SEED['vereadores']
CHAPA_1, CHAPA_2 = '1 - Chapa Vale Unido', '2 - Chapa Renovação'
MAIORIA_EM_DOIS = ('Absoluta dos membros no 1º escrutínio; simples no 2º, '
                   'entre os dois mais votados')


def espera(segundos):
    time.sleep(segundos * PAUSA)


class Roteiro:
    """Legendas com o instante em que entram no vídeo."""

    def __init__(self):
        self.t0 = time.monotonic()
        self.legendas = []

    def t(self):
        return time.monotonic() - self.t0

    def cap(self, texto, tipo='passo'):
        # Antes da próxima, a legenda anterior fica o tempo de ser lida.
        if self.legendas and self.legendas[-1]['tipo'] == 'passo':
            anterior = self.legendas[-1]
            minimo = max(4.0, len(anterior['texto']) / 14.0)
            espera(max(0.0, anterior['t'] + minimo - self.t()))
        self.legendas.append({'t': round(self.t(), 2), 'tipo': tipo,
                              'texto': texto})
        print('[%6.1f] %-8s %s' % (self.t(), tipo, texto), flush=True)

    def capitulo(self, texto):
        self.cap(texto, 'capitulo')


R = Roteiro()


def mostra(loc):
    # No meio da tela: o rodapé fixo do SAPL cobre o fim da página.
    loc.evaluate("e => e.scrollIntoView({block: 'center'})")


def destaca(loc):
    mostra(loc)
    loc.evaluate("e => { e.style.outline = '5px solid #ffd400';"
                 " e.style.outlineOffset = '2px'; }")


def clica(loc, pausa=0.8):
    destaca(loc)
    espera(pausa)
    try:
        loc.click(timeout=3000)
    except Exception:
        # Página curta: o rodapé fixo ainda cobre o botão.
        loc.evaluate('e => e.click()')


def preenche(pg, seletor, valor):
    loc = pg.locator(seletor)
    destaca(loc)
    loc.fill(str(valor))
    loc.press('Escape')
    espera(0.3)


def escolhe(pg, seletor, rotulo):
    loc = pg.locator(seletor)
    destaca(loc)
    loc.select_option(label=rotulo)
    espera(0.3)


def confere(loc, texto, legenda, timeout=15000):
    try:
        expect(loc).to_contain_text(texto, timeout=timeout)
    except AssertionError:
        R.cap(legenda, 'erro')
        raise


def carrega(pg):
    pg.wait_for_load_state('networkidle')


def salvar(pg):
    clica(pg.locator('input[type=submit][name=salvar]').first)
    carrega(pg)
    espera(1)


def card(pg, cargo=None):
    if cargo is None:
        return pg.locator('#cargo-chapa')
    return pg.locator('#cargo-%s' % cargo)


def ve_card(pg, cargo=None, pausa=1.5):
    """De volta à página da eleição, mostra o card do cargo."""
    carrega(pg)
    mostra(card(pg, cargo))
    espera(pausa)


def abre_rodada(pg, cargo=None, numero=1):
    clica(card(pg, cargo).get_by_role(
        'button', name='Abrir %sº escrutínio' % numero))
    ve_card(pg, cargo)
    confere(card(pg, cargo), 'Concorrem', 'a rodada não abriu')


def encerra_rodada(pg, cargo=None, membros=None):
    clica(card(pg, cargo).get_by_role('link', name='Encerrar e apurar'))
    carrega(pg)
    espera(2)
    if membros is not None:
        preenche(pg, 'input[name=membros]', membros)
    salvar(pg)
    ve_card(pg, cargo)


def aclama(pg, cargo):
    clica(card(pg, cargo).get_by_role('button', name='Eleger por aclamação'))
    ve_card(pg, cargo)
    confere(card(pg, cargo), 'aclamação', 'a aclamação não foi registrada')


def lanca_votos(pg, cargo, votos):
    clica(card(pg, cargo).get_by_role('link',
                                      name='Votos dos parlamentares'))
    carrega(pg)
    espera(1)
    for nome, opcao in votos:
        escolhe(pg, 'select[name=voto_%s]' % VEREADOR[nome], opcao)
    espera(0.8)
    clica(pg.locator('#form-votos input[type=submit]'))
    ve_card(pg, cargo)


def lanca_contagem(pg, cargo, votos, brancos=0, nulos=0, votantes=9):
    clica(card(pg, cargo).get_by_role('link',
                                      name='Lançar contagem das cédulas'))
    carrega(pg)
    espera(1)
    for rotulo, n in votos:
        # O rótulo tem o asterisco de obrigatório: busca sem exact.
        loc = pg.get_by_label(rotulo)
        destaca(loc)
        loc.fill(str(n))
        espera(0.3)
    preenche(pg, 'input[name=votos_brancos]', brancos)
    preenche(pg, 'input[name=votos_nulos]', nulos)
    preenche(pg, 'input[name=votantes]', votantes)
    salvar(pg)
    ve_card(pg, cargo)


def nova_candidatura(pg, numero, cargo, parlamentar):
    clica(pg.locator('#nova-candidatura'), pausa=0.4)
    carrega(pg)
    preenche(pg, 'input[name=numero]', numero)
    escolhe(pg, 'select[name=cargo]', cargo)
    escolhe(pg, 'select[name=parlamentar]', parlamentar)
    salvar(pg)


def nova_eleicao(pg, titulo, modalidade, tipo, maioria, desempate,
                 inicio=None, fim=None, mais_de_um_cargo=False):
    preenche(pg, 'input[name=titulo]', titulo)
    escolhe(pg, 'select[name=modalidade]', modalidade)
    escolhe(pg, 'select[name=tipo_votacao]', tipo)
    escolhe(pg, 'select[name=maioria_exigida]', maioria)
    escolhe(pg, 'select[name=criterio_desempate]', desempate)
    escolhe(pg, 'select[name=permite_mais_de_um_cargo]',
            'Sim' if mais_de_um_cargo else 'Não')
    if inicio:
        preenche(pg, 'input[name=data_inicio_mandato]', inicio)
    if fim:
        preenche(pg, 'input[name=data_fim_mandato]', fim)
    espera(1)
    salvar(pg)


def tablet_mostra(pg, numero):
    """O tablet consulta o estado a cada 5 s e recarrega sozinho."""
    pg.wait_for_selector('#votos-eleicao', timeout=20000)
    confere(pg.locator('body'), '%sº escrutínio' % numero,
            'o tablet não mostrou o %sº escrutínio' % numero, timeout=20000)


def vota_no_tablet(pg, rotulo):
    clica(pg.get_by_role('button', name=rotulo, exact=True))
    carrega(pg)
    espera(1)
    confere(pg.locator('#voto-eleicao'), rotulo.split(' - ', 1)[-1],
            'o tablet não mostrou o voto')


def capitulo_chapa(mesa, telao, ana, bruno):
    s = SEED['sessao_chapa']
    R.capitulo('1. Eleição da Mesa por chapa, voto nominal no tablet')
    mesa.goto('%s/sessao/%s' % (BASE, s))
    espera(1)
    R.cap('Com o switch eleicao_mesa ligado, a Ordem do Dia da sessão ganha '
          'o item Eleição da Mesa, sem matéria por trás')
    clica(mesa.locator('a.dropdown-toggle', has_text='Ordem do Dia'))
    espera(1.2)
    clica(mesa.locator('.dropdown-menu a', has_text='Eleição da Mesa'))
    carrega(mesa)
    espera(1.5)
    clica(mesa.get_by_role('link', name='Adicionar Eleição da Mesa'))
    carrega(mesa)

    R.cap('A eleição guarda as regras do regimento: chapa, voto nominal, '
          'maioria absoluta dos membros e desempate pelo mais idoso')
    nova_eleicao(mesa, 'Eleição da Mesa Diretora, biênio 2027-2028',
                 'Chapa completa', 'Nominal', MAIORIA_EM_DOIS,
                 'O mais idoso', '01/01/2027', '31/12/2028')
    confere(mesa.locator('h1.page-header'), 'biênio 2027-2028',
            'a eleição não foi criada')
    url_eleicao = mesa.url

    R.cap('Duas chapas, uma por cargo da Mesa, com os vereadores da '
          'legislatura')
    for nome, integrantes in (
            ('Chapa Vale Unido', ['Ana Souza', 'Bruno Lima', 'Carla Mendes',
                                  'Daniel Rocha']),
            ('Chapa Renovação', ['Elisa Prado', 'Fábio Nunes',
                                 'Gabriela Torres', 'Hugo Martins'])):
        clica(mesa.locator('#nova-candidatura'), pausa=0.4)
        carrega(mesa)
        preenche(mesa, 'input[name=nome]', nome)
        for cargo, vereador in zip(['Presidente', 'Vice-Presidente',
                                    'Primeiro-Secretário',
                                    'Segundo-Secretário'], integrantes):
            escolhe(mesa, 'select[name=integrante_%s]' % CARGO[cargo],
                    vereador)
        salvar(mesa)
    confere(mesa.locator('#candidaturas'), 'Chapa Renovação',
            'as chapas não foram cadastradas')
    mostra(mesa.locator('#candidaturas'))
    espera(1.5)

    R.cap('Regra: cada vereador entra em uma só candidatura. A Ana já está '
          'na Chapa Vale Unido, e o SAPL barra a terceira chapa')
    clica(mesa.locator('#nova-candidatura'))
    carrega(mesa)
    preenche(mesa, 'input[name=nome]', 'Chapa Avulsa')
    escolhe(mesa, 'select[name=integrante_%s]' % CARGO['Presidente'],
            'Ana Souza')
    salvar(mesa)
    erro = mesa.get_by_text('já está em outra candidatura').first
    confere(erro, 'já está em outra candidatura',
            'a regra de uma candidatura por vereador não barrou')
    destaca(erro)
    espera(2)
    mesa.goto(url_eleicao)
    ve_card(mesa, pausa=1)

    R.cap('O operador abre o 1º escrutínio. O telão mostra as chapas, e os '
          'tablets trocam Sim, Não e Abstenção pelas candidaturas')
    abre_rodada(mesa)
    confere(telao.locator('#mat_em_votacao'), 'Eleição em votação',
            'o telão não mostrou a eleição')
    tablet_mostra(ana, 1)
    tablet_mostra(bruno, 1)
    espera(1.5)

    R.cap('A vereadora Ana e o vereador Bruno votam pelo tablet. O voto '
          'aparece no telão na hora')
    vota_no_tablet(ana, CHAPA_1)
    vota_no_tablet(bruno, CHAPA_1)
    espera(2)

    R.cap('Quem está sem tablet tem o voto lançado pelo operador, inclusive '
          'o voto em branco')
    lanca_votos(mesa, None, [
        ('Carla Mendes', CHAPA_1), ('Daniel Rocha', CHAPA_1),
        ('Elisa Prado', CHAPA_2), ('Fábio Nunes', CHAPA_2),
        ('Gabriela Torres', CHAPA_2), ('Hugo Martins', CHAPA_2),
        ('Irene Castro', 'Em branco')])
    confere(card(mesa), 'Votos registrados: 9',
            'os votos lançados não foram gravados')
    R.cap('Com o voto aberto na configuração do painel, o telão mostra o '
          'voto de cada presente')
    espera(2)

    R.cap('Ao encerrar, o operador confere os membros da Câmara: 9. A '
          'maioria absoluta é 5 votos')
    encerra_rodada(mesa, None, membros=9)
    confere(card(mesa), 'Vão ao 2º escrutínio',
            'a apuração não pediu o 2º escrutínio')
    confere(telao.locator('#mat_em_votacao'), 'Eleição apurada',
            'o telão não mostrou a apuração')
    R.cap('Deu 4 a 4 e um voto em branco. Ninguém chegou a 5 votos, e as '
          'duas chapas vão ao 2º escrutínio')
    espera(2)

    R.cap('No 2º escrutínio basta a maioria simples')
    abre_rodada(mesa, None, numero=2)
    tablet_mostra(ana, 2)
    tablet_mostra(bruno, 2)
    vota_no_tablet(ana, CHAPA_1)
    vota_no_tablet(bruno, CHAPA_1)
    lanca_votos(mesa, None, [
        ('Carla Mendes', CHAPA_1), ('Daniel Rocha', CHAPA_1),
        ('Elisa Prado', CHAPA_2), ('Fábio Nunes', CHAPA_2),
        ('Gabriela Torres', CHAPA_2), ('Hugo Martins', CHAPA_2),
        ('Irene Castro', CHAPA_1)])
    encerra_rodada(mesa, None)
    confere(card(mesa), 'Chapa Vale Unido venceu com 5',
            'a chapa vencedora não apareceu')
    confere(telao.locator('#votacao'), 'Chapa Vale Unido venceu',
            'o telão não mostrou o resultado')
    R.cap('A Chapa Vale Unido vence por 5 a 4. O resultado aparece na Mesa '
          'e no telão')
    espera(2)

    R.cap('A proclamação cria a Mesa Diretora 2027-2028 com a composição '
          'eleita, sem recadastro')
    clica(mesa.locator('#proclamar'))
    carrega(mesa)
    espera(2)
    salvar(mesa)
    confere(mesa.locator('#proclamada'), 'Proclamada',
            'a eleição não foi proclamada')
    destaca(mesa.locator('#proclamada'))
    espera(1.5)
    clica(mesa.locator('#proclamada a'))
    carrega(mesa)
    confere(mesa.locator('body'), 'Ana Souza',
            'a Mesa Diretora não tem a composição eleita')
    R.cap('A Mesa Diretora 2027-2028 já está no módulo Mesa Diretora')
    espera(2)


def capitulo_resumo(mesa):
    s = SEED['sessao_chapa']
    R.capitulo('2. Resumo da sessão')
    R.cap('O resumo e o extrato ganham o bloco "Eleição da Mesa", com cada '
          'escrutínio e a Mesa proclamada')
    mesa.goto('%s/sessao/%s/resumo' % (BASE, s))
    carrega(mesa)
    destaca(mesa.locator('legend', has_text='Eleição da Mesa'))
    confere(mesa.locator('body'), 'Chapa Vale Unido venceu',
            'o resumo não mostrou a eleição')
    espera(2)
    R.cap('Na ordenação do resumo, a eleição entra como 17º bloco')
    mesa.goto('%s/sistema/resumo-ordenacao/' % BASE)
    carrega(mesa)
    destaca(mesa.locator('select[name=decimo_setimo]'))
    espera(2)


def capitulo_cargo_a_cargo(mesa, telao):
    s = SEED['sessao_cargo']
    R.capitulo('3. Cargo a cargo, cédula, aclamação e desempate')
    telao.goto('%s/painel-principal/%s' % (BASE, s))
    mesa.goto('%s/sessao/%s/eleicaomesa/create' % (BASE, s))
    carrega(mesa)
    R.cap('Na outra sessão, uma eleição cargo a cargo, com voto secreto por '
          'cédula e candidatura a mais de um cargo liberada')
    nova_eleicao(mesa, 'Eleição da Mesa 2025-2026 (cargo a cargo)',
                 'Cargo a cargo', 'Secreta, por cédula', MAIORIA_EM_DOIS,
                 'O mais idoso', '01/01/2025', '31/12/2026',
                 mais_de_um_cargo=True)
    R.cap('A Gabriela e o Fábio concorrem a dois cargos, porque a opção '
          'está ligada')
    for numero, cargo, vereador in (
            (1, 'Presidente', 'Fábio Nunes'),
            (2, 'Presidente', 'Gabriela Torres'),
            (3, 'Vice-Presidente', 'Hugo Martins'),
            (4, 'Primeiro-Secretário', 'Irene Castro'),
            (5, 'Primeiro-Secretário', 'Gabriela Torres'),
            (6, 'Segundo-Secretário', 'Elisa Prado'),
            (7, 'Segundo-Secretário', 'Fábio Nunes')):
        nova_candidatura(mesa, numero, cargo, vereador)
    mostra(mesa.locator('#candidaturas'))
    espera(2)

    presidente = CARGO['Presidente']
    R.cap('Na cédula, os tablets ficam de fora. O operador lança só a '
          'contagem, e o SAPL confere a soma com os votantes')
    mostra(card(mesa, presidente))
    abre_rodada(mesa, presidente)
    confere(telao.locator('#mat_em_votacao'), 'Eleição em votação',
            'o telão não mostrou a eleição por cédula')
    lanca_contagem(mesa, presidente, [('1 - Fábio Nunes', 5),
                                      ('2 - Gabriela Torres', 4)])
    encerra_rodada(mesa, presidente)
    confere(card(mesa, presidente), 'Fábio Nunes venceu',
            'o Presidente não foi eleito')
    R.cap('O Fábio vence a Presidência com 5 votos')
    espera(1)

    vice = CARGO['Vice-Presidente']
    R.cap('Vice-Presidente com candidato único: eleição por aclamação')
    mostra(card(mesa, vice))
    espera(1.5)
    aclama(mesa, vice)

    secretario = CARGO['Primeiro-Secretário']
    R.cap('Primeiro-Secretário: 4 a 4 e um voto nulo. Sem maioria absoluta, '
          'as duas vão ao 2º escrutínio')
    mostra(card(mesa, secretario))
    abre_rodada(mesa, secretario)
    lanca_contagem(mesa, secretario, [('4 - Irene Castro', 4),
                                      ('5 - Gabriela Torres', 4)], nulos=1)
    encerra_rodada(mesa, secretario)
    confere(card(mesa, secretario), 'Vão ao 2º escrutínio',
            'o empate no 1º escrutínio não levou ao 2º')

    R.cap('Novo empate no 2º escrutínio, e a Irene não tem data de '
          'nascimento no cadastro: o SAPL não decide pela idade')
    abre_rodada(mesa, secretario, numero=2)
    lanca_contagem(mesa, secretario, [('4 - Irene Castro', 4),
                                      ('5 - Gabriela Torres', 4)], brancos=1)
    encerra_rodada(mesa, secretario)
    confere(card(mesa, secretario), 'Decidir o empate',
            'o empate sem critério não ficou para quem preside')
    espera(1.5)

    R.cap('Quem preside decide o empate, e a decisão fica registrada no '
          'resultado do escrutínio')
    clica(card(mesa, secretario).get_by_role('link',
                                             name='Decidir o empate'))
    carrega(mesa)
    espera(1)
    escolhe(mesa, 'select[name=candidatura]', '5 - Gabriela Torres')
    salvar(mesa)
    ve_card(mesa, secretario)
    confere(card(mesa, secretario), 'Quem preside decidiu o empate',
            'a decisão de quem preside não ficou registrada')

    segundo = CARGO['Segundo-Secretário']
    R.cap('O Fábio, eleito Presidente, sai da disputa de 2º Secretário. A '
          'Elisa fica sozinha e é aclamada')
    destaca(card(mesa, segundo))
    confere(card(mesa, segundo), 'Saiu da disputa ao vencer outro cargo',
            'o eleito Presidente continuou na disputa do 2º Secretário')
    espera(3)
    aclama(mesa, segundo)

    R.cap('Já há uma Mesa cadastrada à mão no período. A proclamação '
          'oferece substituir a composição dela')
    clica(mesa.locator('#proclamar'))
    carrega(mesa)
    espera(1.5)
    escolhe(mesa, 'select[name=substituir]', 'Mesa Diretora 2025-2026')
    espera(1.5)
    salvar(mesa)
    confere(mesa.locator('#proclamada'), 'Proclamada',
            'a eleição cargo a cargo não foi proclamada')
    clica(mesa.locator('#proclamada a'))
    carrega(mesa)
    confere(mesa.locator('body'), 'Fábio Nunes',
            'a Mesa 2025-2026 não recebeu a composição eleita')
    R.cap('A Mesa 2025-2026 fica com a composição eleita')
    espera(2)


def capitulo_comissao(mesa):
    R.capitulo('4. Eleição dos cargos de uma comissão')
    mesa.goto('%s/comissao/reuniao/%s' % (BASE, SEED['reuniao']))
    carrega(mesa)
    R.cap('Na comissão, a eleição fica na reunião, e votam os membros da '
          'composição')
    clica(mesa.locator('#nova-eleicao-comissao'))
    carrega(mesa)
    escolhe(mesa, 'select[name=tipo_votacao]', 'Nominal')
    escolhe(mesa, 'select[name=maioria_exigida]',
            'Simples, em escrutínio único')
    escolhe(mesa, 'select[name=criterio_desempate]', 'O mais idoso')
    salvar(mesa)
    nova_candidatura(mesa, 1, 'Presidente', 'Bruno Lima')
    nova_candidatura(mesa, 2, 'Presidente', 'Carla Mendes')
    nova_candidatura(mesa, 3, 'Vice-Presidente', 'Daniel Rocha')

    presidente = CARGO_COMISSAO['Presidente']
    R.cap('O operador lança o voto de cada membro: dá 2 a 2')
    mostra(card(mesa, presidente))
    abre_rodada(mesa, presidente)
    lanca_votos(mesa, presidente, [
        ('Bruno Lima', '1 - Bruno Lima'),
        ('Carla Mendes', '2 - Carla Mendes'),
        ('Daniel Rocha', '1 - Bruno Lima'),
        ('Elisa Prado', '2 - Carla Mendes'),
        ('Fábio Nunes', 'Em branco')])
    R.cap('No empate, pelo critério escolhido, a Presidência fica com a '
          'mais idosa, a Carla')
    encerra_rodada(mesa, presidente)
    confere(card(mesa, presidente), 'Carla Mendes venceu',
            'o desempate da comissão não escolheu a mais idosa')
    espera(1.5)

    R.cap('O Daniel é aclamado Vice-Presidente, e a proclamação grava os '
          'cargos na composição da comissão')
    aclama(mesa, CARGO_COMISSAO['Vice-Presidente'])
    clica(mesa.locator('#proclamar'))
    carrega(mesa)
    espera(1.5)
    salvar(mesa)
    clica(mesa.locator('#proclamada a'))
    carrega(mesa)
    confere(mesa.locator('body'), 'Carla Mendes',
            'a composição da comissão não mostra a eleita')
    espera(2)


def capitulo_api(telao):
    R.capitulo('5. API pública')
    # Sem login: a leitura da API é pública.
    telao.context.clear_cookies()
    R.cap('Eleição, candidaturas, escrutínios, resultados e votos nominais '
          'ficam na API pública, com a visibilidade da sessão')
    telao.goto('%s/api/sessao/rodadamesa/?eleicao=1' % BASE)
    carrega(telao)
    confere(telao.locator('body'), 'Chapa Vale Unido venceu',
            'a API não trouxe os escrutínios')
    # O navegador mostra o JSON cru, em letra miúda: só para o vídeo, a
    # mesma resposta vai indentada e em letra maior.
    telao.evaluate("""async () => {
        const dados = await (await fetch(location.href)).json();
        const pre = document.createElement('pre');
        pre.style.cssText = 'font-size: 21px; white-space: pre-wrap;' +
                            ' margin: 24px; color: #222;';
        pre.textContent = JSON.stringify(dados, null, 2);
        document.body.replaceChildren(pre);
    }""")
    espera(3)
    telao.evaluate("window.scrollTo({top: document.body.scrollHeight,"
                   " behavior: 'smooth'})")
    espera(3)


def main():
    os.makedirs(OUT, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()

        def contexto(nome):
            usuario, viewport = TELAS[nome]
            kwargs = dict(viewport=viewport, locale='pt-BR',
                          timezone_id='America/Sao_Paulo')
            if GRAVAR:
                kwargs.update(record_video_dir='%s/%s' % (OUT, nome),
                              record_video_size=viewport)
            ctx = browser.new_context(**kwargs)
            ctx.add_cookies([
                {'name': 'sessionid', 'value': SESS[usuario], 'url': BASE},
                {'name': 'csrftoken', 'value': CSRF, 'url': BASE}])
            return ctx

        telas, inicios = {}, {}
        for nome in ('mesa', 'telao', 'ana', 'bruno'):
            ctx = contexto(nome)
            telas[nome] = (ctx, ctx.new_page())
            inicios[nome] = time.monotonic()
        R.t0 = max(inicios.values())
        mesa, telao, ana, bruno = (telas[n][1] for n in
                                   ('mesa', 'telao', 'ana', 'bruno'))
        telao.goto('%s/painel-principal/%s' % (BASE, SEED['sessao_chapa']))
        ana.goto('%s/voto-individual/' % BASE)
        bruno.goto('%s/voto-individual/' % BASE)

        ok = False
        try:
            capitulo_chapa(mesa, telao, ana, bruno)
            capitulo_resumo(mesa)
            capitulo_cargo_a_cargo(mesa, telao)
            capitulo_comissao(mesa)
            capitulo_api(telao)
            R.cap('Fim do roteiro')
            espera(3)
            ok = True
        except Exception:
            traceback.print_exc()
            R.cap('Roteiro interrompido: ver o terminal', 'erro')
            espera(3)
        finally:
            videos = {}
            for nome, (ctx, pg) in telas.items():
                video = pg.video
                ctx.close()
                if video:
                    videos[nome] = str(video.path())
            browser.close()
            with open('%s/roteiro.json' % OUT, 'w') as f:
                json.dump({
                    'videos': videos,
                    'inicios': {n: round(inicios[n] - R.t0, 3)
                                for n in inicios},
                    'legendas': R.legendas,
                }, f, ensure_ascii=False, indent=1)
        print('ROTEIRO OK' if ok else 'ROTEIRO FALHOU', flush=True)
        if not ok:
            raise SystemExit(1)


if __name__ == '__main__':
    main()

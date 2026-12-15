"""
Dados fictícios para o roteiro de testes da eleição da Mesa e da comissão.
A casa, os vereadores e os usuários são inventados, para o vídeo poder ser
público.

Rodar num banco vazio já migrado, pelo ``manage.py shell -c`` (o comando
completo está no README). Imprime ``SEED={...}`` com os ids que o roteiro
usa.
"""
import datetime as dt
import json

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction
from waffle.models import Switch

from sapl.base.models import AppConfig, CasaLegislativa
from sapl.comissoes.models import (CargoComissao, Comissao, Composicao,
                                   Participacao, Periodo, Reuniao,
                                   TipoComissao)
from sapl.parlamentares.models import (CargoMesa, ComposicaoMesa, Filiacao,
                                       Legislatura, Mandato, MesaDiretora,
                                       Parlamentar, Partido,
                                       SessaoLegislativa, Votante)
from sapl.rules import (SAPL_GROUP_COMISSOES, SAPL_GROUP_GERAL,
                        SAPL_GROUP_PAINEL, SAPL_GROUP_SESSAO,
                        SAPL_GROUP_VOTANTE)
from sapl.sessao.models import (PresencaOrdemDia, SessaoPlenaria,
                                SessaoPlenariaPresenca, TipoSessaoPlenaria)

User = get_user_model()
hoje = dt.date.today()

# nome, sexo, nascimento, votos na eleição municipal
VEREADORES = [
    ('Ana Souza', 'F', dt.date(1958, 3, 2), 2410),
    ('Bruno Lima', 'M', dt.date(1971, 7, 9), 1980),
    ('Carla Mendes', 'F', dt.date(1966, 1, 30), 1875),
    ('Daniel Rocha', 'M', dt.date(1980, 11, 5), 1650),
    ('Elisa Prado', 'F', dt.date(1975, 5, 21), 1540),
    ('Fábio Nunes', 'M', dt.date(1962, 9, 14), 1490),
    ('Gabriela Torres', 'F', dt.date(1985, 2, 8), 1320),
    ('Hugo Martins', 'M', dt.date(1969, 12, 1), 1210),
    # Sem data de nascimento no cadastro, como acontece em muitas casas:
    # o roteiro mostra que o SAPL não decide pela idade um empate assim.
    ('Irene Castro', 'F', None, 1105),
]


def login(nome):
    primeiro = nome.split()[0].lower()
    return 'vot_' + primeiro.replace('á', 'a').replace('é', 'e')


@transaction.atomic
def main():
    casa = CasaLegislativa.objects.first() or CasaLegislativa()
    casa.nome = 'Câmara Municipal de Vale Verde'
    casa.sigla = 'CMVV'
    casa.endereco = 'Praça Central, 1'
    casa.municipio = 'Vale Verde'
    casa.uf = 'MG'
    casa.save()

    app = AppConfig.objects.first() or AppConfig()
    app.mostrar_voto = True
    app.mostrar_brasao_painel = False
    app.save()

    switch, _ = Switch.objects.get_or_create(name='eleicao_mesa')
    switch.active = True
    switch.save()

    leg = Legislatura.objects.create(
        numero=20, data_inicio=dt.date(2025, 1, 1),
        data_fim=dt.date(2028, 12, 31), data_eleicao=dt.date(2024, 10, 6))
    sl = SessaoLegislativa.objects.create(
        legislatura=leg, numero=2, tipo='O',
        data_inicio=dt.date(hoje.year, 1, 1),
        data_fim=dt.date(hoje.year, 12, 31))

    partidos = [Partido.objects.create(sigla=s, nome=n) for s, n in [
        ('PAV', 'Partido da Avenida'), ('PRV', 'Partido do Rio Verde'),
        ('PCM', 'Partido Comunitário')]]

    vereadores = []
    for i, (nome, sexo, nascimento, votos) in enumerate(VEREADORES):
        p = Parlamentar.objects.create(
            nome_completo=nome + ' da Silva', nome_parlamentar=nome,
            sexo=sexo, data_nascimento=nascimento, ativo=True)
        Mandato.objects.create(
            parlamentar=p, legislatura=leg, titular=True,
            data_inicio_mandato=leg.data_inicio,
            data_fim_mandato=leg.data_fim, votos_recebidos=votos)
        Filiacao.objects.create(parlamentar=p, partido=partidos[i % 3],
                                data=dt.date(2024, 4, 1))
        vereadores.append(p)

    # Os cargos padrão vêm das migrations; a eleição precisa da ordem deles.
    cargos = []
    for i, descricao in enumerate(['Presidente', 'Vice-Presidente',
                                   'Primeiro-Secretário',
                                   'Segundo-Secretário'], start=1):
        cargo, _ = CargoMesa.objects.get_or_create(descricao=descricao)
        cargo.unico = True
        cargo.id_ordenacao = i
        cargo.save()
        cargos.append(cargo)

    # A Mesa do primeiro biênio, cadastrada à mão, como as casas fazem hoje.
    mesa = MesaDiretora.objects.create(
        legislatura=leg, data_inicio=dt.date(2025, 1, 1),
        data_fim=dt.date(2026, 12, 31), titulo='Mesa Diretora 2025-2026')
    for cargo, parlamentar in zip(cargos, vereadores[4:8]):
        ComposicaoMesa.objects.create(mesa_diretora=mesa, cargo=cargo,
                                      parlamentar=parlamentar)

    grupos = {nome: Group.objects.get(name=nome) for nome in (
        SAPL_GROUP_VOTANTE, SAPL_GROUP_SESSAO, SAPL_GROUP_PAINEL,
        SAPL_GROUP_GERAL, SAPL_GROUP_COMISSOES)}

    def cria_user(username, nomes_grupos, first_name=''):
        u = User.objects.create(username=username, first_name=first_name,
                                email='%s@example.invalid' % username)
        u.set_unusable_password()
        u.save()
        u.groups.set([grupos[n] for n in nomes_grupos])
        return u

    for p in vereadores:
        u = cria_user(login(p.nome_parlamentar), [SAPL_GROUP_VOTANTE],
                      p.nome_parlamentar)
        Votante.objects.create(parlamentar=p, user=u)
    cria_user('mesa', [SAPL_GROUP_SESSAO, SAPL_GROUP_PAINEL,
                       SAPL_GROUP_GERAL, SAPL_GROUP_COMISSOES],
              'Operador da Mesa')
    cria_user('telao', [SAPL_GROUP_PAINEL], 'Telão do plenário')

    extraordinaria, _ = TipoSessaoPlenaria.objects.get_or_create(
        nome='Extraordinária', defaults={'quorum_minimo': 5})

    def sessao(numero):
        s = SessaoPlenaria.objects.create(
            tipo=extraordinaria, sessao_legislativa=sl, legislatura=leg,
            data_inicio=hoje, hora_inicio='09:00', numero=numero,
            iniciada=True, finalizada=False, painel_aberto=True,
            publicar_pauta=True)
        for p in vereadores:
            SessaoPlenariaPresenca.objects.create(
                sessao_plenaria=s, parlamentar=p, data_sessao=hoje)
            PresencaOrdemDia.objects.create(sessao_plenaria=s, parlamentar=p)
        return s

    sessao_chapa = sessao(1)
    sessao_cargo = sessao(2)

    tipo = TipoComissao.objects.create(
        nome='Permanente', natureza='P', sigla='PERM',
        dispositivo_regimental='')
    comissao = Comissao.objects.create(
        tipo=tipo, nome='Comissão de Finanças e Orçamento', sigla='CFO',
        data_criacao=dt.date(2025, 1, 1), ativa=True)
    periodo = Periodo.objects.create(data_inicio=dt.date(2025, 1, 1),
                                     data_fim=dt.date(2028, 12, 31))
    composicao = Composicao.objects.create(comissao=comissao,
                                           periodo=periodo)
    cargo_presidente = CargoComissao.objects.create(
        nome='Presidente', unico=True, id_ordenacao=1)
    cargo_vice = CargoComissao.objects.create(
        nome='Vice-Presidente', unico=True, id_ordenacao=2)
    cargo_membro = CargoComissao.objects.create(
        nome='Membro', unico=False, id_ordenacao=3)
    for p in vereadores[1:6]:
        Participacao.objects.create(
            composicao=composicao, parlamentar=p, cargo=cargo_membro,
            titular=True, data_designacao=dt.date(2025, 1, 1))
    reuniao = Reuniao.objects.create(
        comissao=comissao, periodo=periodo, numero=1,
        nome='1ª Reunião Ordinária', data=hoje, hora_inicio='14:00')

    print('SEED=' + json.dumps({
        'sessao_chapa': sessao_chapa.pk,
        'sessao_cargo': sessao_cargo.pk,
        'comissao': comissao.pk,
        'reuniao': reuniao.pk,
        'mesa_2025': mesa.pk,
        'cargos': {c.descricao: c.pk for c in cargos},
        'cargos_comissao': {c.nome: c.pk for c in (
            cargo_presidente, cargo_vice, cargo_membro)},
        'vereadores': {p.nome_parlamentar: p.pk for p in vereadores},
    }))


main()

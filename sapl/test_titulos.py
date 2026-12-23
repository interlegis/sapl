import re

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from model_bakery import baker

from sapl.compilacao.models import Publicacao
from sapl.materia.models import MateriaLegislativa, TipoMateriaLegislativa
from sapl.parlamentares.models import Mandato, Parlamentar
from sapl.sessao.models import SessaoPlenaria


pytestmark = pytest.mark.django_db

NOME = 'Nome <b>marcado</b> & cia'
NOME_ESCAPADO = 'Nome &lt;b&gt;marcado&lt;/b&gt; &amp; cia'


def titulo(response):
    assert response.status_code == 200
    html = response.content.decode('utf-8')
    achado = re.search(r'<h1 class="page-header">(.*?)</h1>', html, re.S)
    assert achado, 'página sem título'
    return ' '.join(achado.group(1).split())


def test_titulo_do_crud_master_detail_escapa_o_objeto(admin_client):
    parlamentar = baker.make(Parlamentar, nome_parlamentar=NOME)
    mandato = baker.make(Mandato, parlamentar=parlamentar)

    for url in (
            reverse('sapl.parlamentares:mandato_create',
                    kwargs={'pk': parlamentar.pk}),
            reverse('sapl.parlamentares:mandato_list',
                    kwargs={'pk': parlamentar.pk}),
            reverse('sapl.parlamentares:mandato_detail',
                    kwargs={'pk': mandato.pk})):
        texto = titulo(admin_client.get(url))
        assert '<small>({})</small>'.format(NOME_ESCAPADO) in texto, url
        assert NOME not in texto, url


def test_titulo_sem_title_escapa_o_objeto(admin_client):
    tipo = baker.make(TipoMateriaLegislativa, descricao=NOME)

    texto = titulo(admin_client.get(reverse(
        'sapl.materia:tipomaterialegislativa_detail',
        kwargs={'pk': tipo.pk})))

    assert texto == NOME_ESCAPADO


def test_confirmacao_de_exclusao_escapa_o_objeto(admin_client):
    tipo = baker.make(TipoMateriaLegislativa, descricao=NOME)

    response = admin_client.get(reverse(
        'sapl.materia:tipomaterialegislativa_delete',
        kwargs={'pk': tipo.pk}))

    html = response.content.decode('utf-8')
    assert '"{}"?'.format(NOME_ESCAPADO) in html
    assert NOME not in html


def test_titulo_de_varias_autorias_escapa_a_materia(admin_client):
    materia = baker.make(MateriaLegislativa, tipo__descricao=NOME,
                         numero=1, ano=2026)

    texto = titulo(admin_client.get(reverse(
        'sapl.materia:autoria_multicreate', kwargs={'pk': materia.pk})))

    assert texto == (
        'Adicionar Várias Autorias '
        '<small>({} nº 1 de 2026)</small>'.format(NOME_ESCAPADO))


def test_titulo_da_sessao_escapa_a_sessao(admin_client):
    sessao = baker.make(SessaoPlenaria, tipo__nome=NOME)

    texto = titulo(admin_client.get(reverse(
        'sapl.sessao:mesa', kwargs={'pk': sessao.pk})))

    assert texto.startswith('Mesa Diretora <small>(')
    assert NOME_ESCAPADO in texto
    assert NOME not in texto


def test_titulo_do_usuario_escapa_o_nome(admin_client):
    usuario = baker.make(get_user_model(), username='titulo',
                         first_name=NOME, last_name='',
                         email='titulo@example.invalid')

    texto = titulo(admin_client.get(reverse(
        'sapl.base:user_detail', kwargs={'pk': usuario.pk})))

    assert texto == (
        '{} <i>(titulo)</i><br><small>titulo@example.invalid</small>'.format(
            NOME_ESCAPADO))


def test_publicacao_escapa_os_valores_e_mantem_o_small():
    publicacao = baker.make(Publicacao, tipo_publicacao__nome=NOME)

    texto = str(publicacao)

    assert texto.startswith(NOME_ESCAPADO + ' realizada em ')
    assert '\n <small>' in texto
    assert texto.endswith('</small>')

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from model_bakery import baker

from sapl.base.models import Autor
from sapl.comissoes.models import Participacao
from sapl.crispy_layout_mixin import get_field_display
from sapl.lexml.models import LexmlProvedor
from sapl.materia.models import (Autoria, MateriaLegislativa,
                                 TipoMateriaLegislativa)
from sapl.parlamentares.models import Parlamentar


pytestmark = pytest.mark.django_db

NOME = 'Nome <b>marcado</b> & cia'
NOME_ESCAPADO = 'Nome &lt;b&gt;marcado&lt;/b&gt; &amp; cia'


def html(response):
    assert response.status_code == 200
    return response.content.decode('utf-8')


def test_get_field_display_escapa_texto_e_chave_estrangeira():
    materia = baker.make(MateriaLegislativa, tipo__descricao=NOME)

    assert get_field_display(materia.tipo, 'descricao')[1] == NOME_ESCAPADO
    assert get_field_display(materia, 'tipo')[1] == NOME_ESCAPADO


def test_get_field_display_escapa_os_itens_de_muitos_para_muitos():
    materia = baker.make(MateriaLegislativa)
    autor = baker.make(Autor, nome=NOME, cargo='')
    baker.make(Autoria, materia=materia, autor=autor)

    assert get_field_display(materia, 'autores')[1] == (
        '<ul><li>{}</li></ul>'.format(NOME_ESCAPADO))


def test_get_field_display_nao_escapa_de_novo_o_que_ja_e_html():
    provedor = baker.make(LexmlProvedor, xml='<a b="1"/>')

    assert get_field_display(provedor, 'pretty_xml')[1] == (
        '&lt;a&nbsp;b=&quot;1&quot;/&gt;')


def test_detalhe_do_crud_escapa_os_valores(admin_client):
    tipo = baker.make(TipoMateriaLegislativa, descricao=NOME)

    pagina = html(admin_client.get(reverse(
        'sapl.materia:tipomaterialegislativa_detail',
        kwargs={'pk': tipo.pk})))

    assert NOME_ESCAPADO in pagina
    assert NOME not in pagina


def test_listagem_do_crud_escapa_os_valores(admin_client):
    tipo = baker.make(TipoMateriaLegislativa, sigla='<b>&', descricao=NOME)

    pagina = html(admin_client.get(reverse(
        'sapl.materia:tipomaterialegislativa_list')))

    assert 'pk="{}">&lt;b&gt;&amp;</a>'.format(tipo.pk) in pagina
    assert NOME_ESCAPADO in pagina
    assert NOME not in pagina


def test_listagem_de_autores_escapa_os_operadores(admin_client):
    autor = baker.make(Autor, nome='Autor', cargo='')
    autor.operadores.add(baker.make(get_user_model(), username='operador',
                                    first_name=NOME))

    pagina = html(admin_client.get(reverse('sapl.base:autor_list')))

    assert '<li>{} - <i>(operador)</i></li>'.format(NOME_ESCAPADO) in pagina
    assert NOME not in pagina


def test_comissoes_do_parlamentar_escapam_os_nomes(admin_client):
    parlamentar = baker.make(Parlamentar)
    baker.make(Participacao, parlamentar=parlamentar,
               composicao__comissao__nome=NOME, cargo__nome='Cargo <i>')

    pagina = html(admin_client.get(reverse(
        'sapl.parlamentares:participacao_parlamentar_list',
        kwargs={'pk': parlamentar.pk})))

    assert NOME_ESCAPADO in pagina
    assert 'Cargo &lt;i&gt;' in pagina
    assert NOME not in pagina


def test_exclusao_bloqueada_escapa_os_registros(admin_client):
    materia = baker.make(MateriaLegislativa, tipo__descricao=NOME,
                         numero=1, ano=2026)

    pagina = html(admin_client.post(reverse(
        'sapl.materia:tipomaterialegislativa_delete',
        kwargs={'pk': materia.tipo.pk})))

    assert '<li>{} - {} nº 1 de 2026</li>'.format(
        MateriaLegislativa._meta.verbose_name, NOME_ESCAPADO) in pagina
    assert NOME not in pagina

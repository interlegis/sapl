import pytest
from django.template import Context, Template
from django.urls import reverse
from model_bakery import baker

from sapl.compilacao.models import (STATUS_TA_PUBLIC, TextoArticulado,
                                    TipoTextoArticulado)
from sapl.materia.models import MateriaLegislativa


def render_dont_break_out(valor):
    t = Template('{% load common_tags %}{{ v|dont_break_out }}')
    return t.render(Context({'v': valor}))


def test_dont_break_out_escapa_marcacao():
    assert render_dont_break_out('<img src=x onerror=alert(1)>') == \
        '<div class="dont-break-out">' \
        '&lt;img src=x onerror=alert(1)&gt;</div>'


def test_dont_break_out_nao_decodifica_entidades():
    assert render_dont_break_out('&lt;img src=x onerror=alert(1)&gt;') == \
        '<div class="dont-break-out">' \
        '&amp;lt;img src=x onerror=alert(1)&amp;gt;</div>'


def test_dont_break_out_preserva_texto_puro():
    assert render_dont_break_out('Dispõe sobre "x" & y') == \
        '<div class="dont-break-out">' \
        'Dispõe sobre &quot;x&quot; &amp; y</div>'


@pytest.mark.django_db(transaction=False)
def test_pesquisa_materia_escapa_ementa_legada(app):
    materia = baker.make(MateriaLegislativa, ementa='x')
    # update() não passa pelo pre_save: simula linha gravada antes da
    # sanitização.
    MateriaLegislativa.objects.filter(pk=materia.pk).update(
        ementa='<img src=x onerror=alert(1)>')

    res = app.get(reverse('sapl.materia:pesquisar_materia'),
                  {'tipo': materia.tipo_id})

    assert '<img src=x onerror=alert(1)>' not in res.text
    assert '&lt;img src=x onerror=alert(1)&gt;' in res.text


RODAPE = ('<p>Este texto não substitui o publicado no '
          '<strong>Diário Oficial</strong>.</p>'
          '<img src=x onerror=alert(1)>')


@pytest.mark.django_db(transaction=False)
def test_rodape_global_mantem_formatacao_e_remove_script(admin_client):
    tipo = baker.make(TipoTextoArticulado)
    # update() não passa pelo pre_save: simula rodapé gravado antes da
    # sanitização.
    TipoTextoArticulado.objects.filter(pk=tipo.pk).update(
        rodape_global=RODAPE)
    ta = baker.make(TextoArticulado, tipo_ta=tipo, content_object=None,
                    privacidade=STATUS_TA_PUBLIC)

    res = admin_client.get(reverse('sapl.compilacao:ta_text',
                                   kwargs={'ta_id': ta.pk}))

    conteudo = res.content.decode()
    assert res.status_code == 200
    assert '<div class="dont-break-out"><p>Este texto não substitui o ' \
        'publicado no <strong>Diário Oficial</strong>.</p>' in conteudo
    assert 'onerror' not in conteudo


@pytest.mark.django_db
def test_rodape_global_e_sanitizado_ao_gravar():
    tipo = baker.make(TipoTextoArticulado, rodape_global=RODAPE)
    tipo.refresh_from_db()
    assert '<strong>Diário Oficial</strong>' in tipo.rodape_global
    assert 'onerror' not in tipo.rodape_global

"""Visibilidade dos documentos administrativos nas telas que os mostram:
pesquisa (página, exportação e relatório impresso), acessórios, tramitações,
anexados, vínculos, matéria, sessão, API, relatórios e acompanhamento por
e-mail. Valem as regras de pode_ver_documento_adm."""
from datetime import date
import io
import zipfile

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Permission
from django.contrib.contenttypes.models import ContentType
from django.core import mail
from django.core.cache import cache
from django.urls import reverse
from model_bakery import baker
import pytest

from sapl.base.email_utils import do_envia_email_tramitacao
from sapl.base.models import AppConfig, CasaLegislativa
from sapl.materia.models import (MateriaLegislativa, Orgao,
                                 TipoMateriaLegislativa, UnidadeTramitacao)
from sapl.protocoloadm.models import (AcompanhamentoDocumento, Anexado,
                                      DocumentoAcessorioAdministrativo,
                                      DocumentoAdministrativo,
                                      StatusTramitacaoAdministrativo,
                                      TipoDocumentoAdministrativo,
                                      TramitacaoAdministrativo,
                                      VinculoDocAdminMateria,
                                      restringe_documentos_adm_visiveis)
from sapl.sessao.models import Correspondencia

PERFIS = ('anonimo', 'sem_permissao', 'com_permissao')

PERMISSOES = {
    DocumentoAdministrativo: ('list_documentoadministrativo',
                              'detail_documentoadministrativo'),
    DocumentoAcessorioAdministrativo: (
        'list_documentoacessorioadministrativo',
        'detail_documentoacessorioadministrativo'),
    TramitacaoAdministrativo: ('list_tramitacaoadministrativo',
                               'detail_tramitacaoadministrativo'),
}


def pode_ver(comportamento, restrito, perfil):
    if comportamento == 'O':
        return not restrito or perfil != 'anonimo'
    return perfil == 'com_permissao'


ACESSO = [(c, r, p, pode_ver(c, r, p))
          for c in 'OR' for r in (False, True) for p in PERFIS]


@pytest.fixture(autouse=True)
def limpa_cache_appconfig():
    # o cache em arquivo sobrevive ao rollback do teste
    cache.clear()
    yield
    cache.clear()


def _config(comportamento):
    cache.clear()
    AppConfig.objects.all().delete()
    baker.make(AppConfig, documentos_administrativos=comportamento)


def _permissao(model, codename):
    ct = ContentType.objects.get_for_model(model)
    perm, _ = Permission.objects.get_or_create(
        codename=codename, content_type=ct, defaults={'name': codename})
    return perm


def _usuario(perfil, ativo=True, permissoes=()):
    """Usuário com o e-mail <perfil>@example.com. O perfil com_permissao
    recebe as permissões de PERMISSOES; `permissoes` são pares (model,
    codename) a mais."""
    user = baker.make(get_user_model(), username=perfil, is_active=ativo,
                      email=f'{perfil}@example.com')
    pares = list(permissoes)
    if perfil == 'com_permissao':
        pares += [(model, codename)
                  for model, codenames in PERMISSOES.items()
                  for codename in codenames]
    for model, codename in pares:
        user.user_permissions.add(_permissao(model, codename))
    return user


def _client(client, perfil):
    if perfil != 'anonimo':
        client.force_login(_usuario(perfil))
    return client


def _texto(response):
    if response['Content-Type'].startswith(
            'application/vnd.openxmlformats'):
        with zipfile.ZipFile(io.BytesIO(response.content)) as z:
            return ''.join(z.read(n).decode() for n in z.namelist()
                           if n.endswith('.xml'))
    return response.content.decode()


@pytest.fixture
def pdf_html(monkeypatch):
    """HTML que vira o PDF dos relatórios."""
    capturado = {}

    def make_pdf(base_url, main_template, header_template, **kwargs):
        capturado['html'] = main_template
        return b'%PDF-1.4'
    monkeypatch.setattr('sapl.relatorios.views.make_pdf', make_pdf)
    return capturado


@pytest.fixture
def docs(db):
    baker.make(CasaLegislativa, nome='Casa', logotipo=None)
    tipo = baker.make(TipoDocumentoAdministrativo, sigla='OF',
                      descricao='Oficio')
    unidade = baker.make(UnidadeTramitacao,
                         orgao=baker.make(Orgao, nome='Orgao'))
    status = baker.make(StatusTramitacaoAdministrativo, sigla='ST',
                        descricao='Status')
    materia = baker.make(
        MateriaLegislativa, numero=1, ano=2026,
        tipo=baker.make(TipoMateriaLegislativa, sigla='PL'))

    def documento(nome, restrito, numero):
        doc = baker.make(
            DocumentoAdministrativo, tipo=tipo, numero=numero, ano=2026,
            restrito=restrito, tramitacao=True,
            assunto=f'Assunto {nome}', interessado=f'Interessado {nome}',
            observacao=f'Observacao {nome}')
        # bulk_create: o post_save da tramitação procura um `request` na
        # pilha, e o do pytest não serve
        TramitacaoAdministrativo.objects.bulk_create([
            TramitacaoAdministrativo(
                documento=doc, status=status, texto=f'Tramitacao {nome}',
                unidade_tramitacao_local=unidade,
                unidade_tramitacao_destino=unidade,
                data_tramitacao=date(2026, 3, 10))])
        doc.tram = doc.tramitacaoadministrativo_set.get()
        doc.acessorio = baker.make(
            DocumentoAcessorioAdministrativo, documento=doc, tipo=tipo,
            nome=f'Acessorio {nome}', assunto=f'Acessorio {nome}',
            arquivo=None)
        doc.vinculo = baker.make(VinculoDocAdminMateria, documento=doc,
                                 materia=materia,
                                 data_anexacao=date(2026, 3, 7))
        return doc

    publico = documento('publico', False, 1)
    restrito = documento('restrito', True, 2)
    # um anexado de cada documento, para listar e detalhar
    for doc, numero in ((publico, 3), (restrito, 4)):
        anexado = baker.make(DocumentoAdministrativo, tipo=tipo,
                             numero=numero, ano=2026, restrito=False)
        doc.anexado = baker.make(Anexado, documento_principal=doc,
                                 documento_anexado=anexado,
                                 data_anexacao=date(2026, 3, 5))
    return {False: publico, True: restrito}


@pytest.mark.parametrize('comportamento,restrito,perfil,esperado', ACESSO)
def test_restringe_documentos_adm_visiveis(docs, comportamento, restrito,
                                           perfil, esperado):
    _config(comportamento)
    user = _usuario(perfil) if perfil != 'anonimo' else AnonymousUser()
    doc = docs[restrito]
    qs = restringe_documentos_adm_visiveis(
        DocumentoAdministrativo.objects.filter(pk=doc.pk), user)
    assert qs.exists() == esperado
    # o mesmo filtro a partir de outro model, pelo prefixo
    tramitacoes = restringe_documentos_adm_visiveis(
        TramitacaoAdministrativo.objects.filter(documento=doc), user,
        'documento__')
    assert tramitacoes.exists() == esperado


# Pesquisa --------------------------------------------------------------------

@pytest.mark.parametrize('formato', ['html', 'json', 'csv', 'xlsx',
                                     'relatorio'])
@pytest.mark.parametrize('comportamento', ['O', 'R'])
@pytest.mark.parametrize('perfil', PERFIS)
def test_pesquisa_mostra_so_os_visiveis(client, docs, pdf_html, formato,
                                        comportamento, perfil):
    _config(comportamento)
    params = {'tipo': docs[False].tipo.pk, 'pesquisar': 'Pesquisar'}
    if formato == 'relatorio':
        params['relatorio'] = 'on'
    elif formato != 'html':
        params['format'] = formato
    response = _client(client, perfil).get(
        reverse('sapl.protocoloadm:pesq_doc_adm'), params)

    if comportamento == 'R' and perfil != 'com_permissao':
        assert response.status_code in (302, 403)
        return

    assert response.status_code == 200
    texto = pdf_html['html'] if formato == 'relatorio' else _texto(response)
    for restrito, doc in docs.items():
        assert (doc.assunto in texto) == pode_ver(comportamento, restrito,
                                                  perfil)
    if formato == 'html':
        visiveis = sum(pode_ver(comportamento, d.restrito, perfil)
                       for d in DocumentoAdministrativo.objects.all())
        assert response.context['numero_res'] == visiveis
        assert len(response.context['page_obj']) == visiveis


def test_pesquisa_filtro_nao_revela_restrito(client, docs):
    """Um filtro que só o documento restrito atende dá o mesmo resultado
    de um filtro que nenhum documento atende."""
    _config('O')
    url = reverse('sapl.protocoloadm:pesq_doc_adm')
    for interessado in ('Interessado restrito', 'Interessado inexistente'):
        html = client.get(url, {'interessado': interessado,
                                'pesquisar': 'Pesquisar'})
        assert 'Nenhum documento encontrado' in _texto(html)
        json = client.get(url, {'interessado': interessado,
                                'format': 'json'})
        assert json.json()['results'] == []


# Telas de acessórios, tramitações, anexados e vínculos -----------------------

TELAS = [
    # (url_name, atributo do documento cuja pk vai na URL; None = documento)
    ('documentoacessorioadministrativo_list', None),
    ('documentoacessorioadministrativo_detail', 'acessorio'),
    ('tramitacaoadministrativo_list', None),
    ('tramitacaoadministrativo_detail', 'tram'),
    ('anexado_list', None),
    ('anexado_detail', 'anexado'),
    ('vinculodocadminmateria_list', None),
    ('vinculodocadminmateria_detail', 'vinculo'),
]


@pytest.mark.parametrize('url_name,atributo', TELAS)
@pytest.mark.parametrize('comportamento,restrito,perfil,esperado', ACESSO)
def test_telas_do_documento_seguem_o_documento(client, docs, url_name,
                                               atributo, comportamento,
                                               restrito, perfil, esperado):
    _config(comportamento)
    doc = docs[restrito]
    obj = getattr(doc, atributo) if atributo else doc
    response = _client(client, perfil).get(
        reverse('sapl.protocoloadm:' + url_name, kwargs={'pk': obj.pk}))

    if esperado:
        assert response.status_code == 200
        assert str(doc) in _texto(response)
    else:
        assert response.status_code in (302, 403)
        assert str(doc) not in _texto(response)


def test_lista_de_anexados_omite_o_anexado_restrito(client, docs):
    _config('O')
    publico, restrito = docs[False], docs[True]
    restrito_anexado = baker.make(Anexado, documento_principal=publico,
                                  documento_anexado=restrito,
                                  data_anexacao=date(2026, 3, 6))
    lista = client.get(reverse('sapl.protocoloadm:anexado_list',
                               kwargs={'pk': publico.pk}))
    assert lista.status_code == 200
    assert str(publico.anexado.documento_anexado) in _texto(lista)
    assert str(restrito) not in _texto(lista)

    detalhe = client.get(reverse('sapl.protocoloadm:anexado_detail',
                                 kwargs={'pk': restrito_anexado.pk}))
    assert detalhe.status_code == 302

    client.force_login(_usuario('sem_permissao'))
    lista = client.get(reverse('sapl.protocoloadm:anexado_list',
                               kwargs={'pk': publico.pk}))
    assert str(restrito) in _texto(lista)


@pytest.mark.parametrize('pkk', ['{pk}', ' {pk}', '+{pk}', '0{pk}'])
def test_pkk_nao_troca_o_documento_da_listagem(client, docs, pkk):
    """O título usa o pkk convertido pelo ORM, que aceita espaço, sinal e
    zeros à esquerda."""
    _config('O')
    response = client.get(
        reverse('sapl.protocoloadm:anexado_list',
                kwargs={'pk': docs[False].pk}),
        {'pkk': pkk.format(pk=docs[True].pk)})
    assert response.status_code == 302
    assert str(docs[True]) not in _texto(response)


@pytest.mark.parametrize('pkk', ['abc', '\u00b2', ''])
def test_pkk_invalido_da_404(client, docs, pkk):
    _config('O')
    response = client.get(
        reverse('sapl.protocoloadm:anexado_list',
                kwargs={'pk': docs[False].pk}),
        {'pkk': pkk})
    assert response.status_code == 404


GESTAO = [
    # (url_name, atributo do documento; None = documento, model, codename)
    ('documentoacessorioadministrativo_create', None,
     DocumentoAcessorioAdministrativo, 'add_documentoacessorioadministrativo'),
    ('documentoacessorioadministrativo_update', 'acessorio',
     DocumentoAcessorioAdministrativo,
     'change_documentoacessorioadministrativo'),
    ('documentoacessorioadministrativo_delete', 'acessorio',
     DocumentoAcessorioAdministrativo,
     'delete_documentoacessorioadministrativo'),
    ('tramitacaoadministrativo_create', None,
     TramitacaoAdministrativo, 'add_tramitacaoadministrativo'),
    ('tramitacaoadministrativo_update', 'tram',
     TramitacaoAdministrativo, 'change_tramitacaoadministrativo'),
    ('tramitacaoadministrativo_delete', 'tram',
     TramitacaoAdministrativo, 'delete_tramitacaoadministrativo'),
    ('anexado_create', None, Anexado, 'add_anexado'),
    ('anexado_update', 'anexado', Anexado, 'change_anexado'),
    ('anexado_delete', 'anexado', Anexado, 'delete_anexado'),
    ('vinculodocadminmateria_create', None,
     VinculoDocAdminMateria, 'add_vinculodocadminmateria'),
    ('vinculodocadminmateria_update', 'vinculo',
     VinculoDocAdminMateria, 'change_vinculodocadminmateria'),
    ('vinculodocadminmateria_delete', 'vinculo',
     VinculoDocAdminMateria, 'delete_vinculodocadminmateria'),
]


@pytest.mark.parametrize('url_name,atributo,model,codename', GESTAO)
@pytest.mark.parametrize('ve_documento', [False, True])
def test_telas_de_gestao_exigem_ver_o_documento(client, docs, url_name,
                                                atributo, model, codename,
                                                ve_documento):
    """No modo restritivo, a permissão do model não basta para criar,
    alterar ou excluir objetos de um documento que o usuário não vê."""
    _config('R')
    permissoes = [(model, codename)]
    if ve_documento:
        permissoes.append(
            (DocumentoAdministrativo, 'detail_documentoadministrativo'))
    client.force_login(_usuario('gestor', permissoes=permissoes))
    doc = docs[True]
    obj = getattr(doc, atributo) if atributo else doc
    response = client.get(
        reverse('sapl.protocoloadm:' + url_name, kwargs={'pk': obj.pk}))
    assert response.status_code == (200 if ve_documento else 403)


# Histórico de tramitações de documentos --------------------------------------

@pytest.mark.parametrize('pdf', [False, True])
@pytest.mark.parametrize('comportamento', ['O', 'R'])
@pytest.mark.parametrize('perfil', PERFIS)
def test_historico_de_tramitacoes_mostra_so_os_visiveis(
        client, docs, pdf_html, pdf, comportamento, perfil):
    _config(comportamento)
    params = {
        'tramitacaoadministrativo__data_tramitacao_0': '01/01/2026',
        'tramitacaoadministrativo__data_tramitacao_1': '31/12/2026',
        'tipo': '', 'tramitacaoadministrativo__status': '',
        'tramitacaoadministrativo__unidade_tramitacao_local': '',
        'tramitacaoadministrativo__unidade_tramitacao_destino': '',
        'pesquisar': 'Pesquisar'}
    if pdf:
        params['relatorio'] = 'on'
    response = _client(client, perfil).get(
        reverse('sapl.relatorios:historico_tramitacoes_adm'), params)

    assert response.status_code == 200
    texto = pdf_html['html'] if pdf else _texto(response)
    for restrito, doc in docs.items():
        assert (doc.observacao in texto) == pode_ver(comportamento, restrito,
                                                     perfil)


# Acompanhamento por e-mail ---------------------------------------------------

@pytest.fixture
def email_configurado(monkeypatch, settings):
    settings.SAPL_BASE_URL = 'https://sapl.casa.leg.br'
    for modulo in ('sapl.protocoloadm.views', 'sapl.base.email_utils'):
        monkeypatch.setattr(modulo + '.mail_service_configured',
                            lambda *args, **kwargs: True)
    monkeypatch.setattr(
        'sapl.protocoloadm.views.google_recaptcha_configured', lambda: True)

    class RespostaDoGoogle:
        ok = True

        def json(self):
            return {'success': True}
    monkeypatch.setattr('sapl.utils.requests.post',
                        lambda *args, **kwargs: RespostaDoGoogle())


@pytest.mark.parametrize('comportamento,restrito,perfil,esperado', ACESSO)
def test_acompanhar_documento_segue_o_documento(
        client, docs, email_configurado, comportamento, restrito, perfil,
        esperado):
    _config(comportamento)
    doc = docs[restrito]
    client = _client(client, perfil)
    url = reverse('sapl.protocoloadm:acompanhar_documento',
                  kwargs={'pk': doc.pk})

    pagina = client.get(url)
    # quem tem login se inscreve no e-mail do cadastro
    inscricao = client.post(url, {'email': f'{perfil}@example.com',
                                  'g-recaptcha-response': 'ok'})

    inscrito = AcompanhamentoDocumento.objects.filter(documento=doc).exists()
    if esperado:
        assert pagina.status_code == 200
        assert doc.assunto in _texto(pagina)
        assert inscricao.status_code == 302 and inscrito
    else:
        assert pagina.status_code == inscricao.status_code == 404
        assert not inscrito


@pytest.mark.parametrize('comportamento,restrito,perfil,esperado',
                         [a for a in ACESSO if a[3] and a[2] != 'anonimo'])
def test_acompanhar_documento_nao_publico_so_no_email_do_cadastro(
        client, docs, email_configurado, comportamento, restrito, perfil,
        esperado):
    _config(comportamento)
    doc = docs[restrito]
    client = _client(client, perfil)
    url = reverse('sapl.protocoloadm:acompanhar_documento',
                  kwargs={'pk': doc.pk})

    response = client.post(url, {'email': 'outro@example.com',
                                 'g-recaptcha-response': 'ok'})

    publico = pode_ver(comportamento, restrito, 'anonimo')
    inscrito = AcompanhamentoDocumento.objects.filter(
        documento=doc, email='outro@example.com').exists()
    assert inscrito == publico
    if not publico:
        assert response.status_code == 200
        assert 'e-mail do seu cadastro' in _texto(response)


@pytest.mark.parametrize('comportamento,restrito,perfil,esperado', ACESSO)
def test_email_de_tramitacao_so_para_quem_pode_receber(
        docs, email_configurado, comportamento, restrito, perfil, esperado):
    _config(comportamento)
    doc = docs[restrito]
    publico = pode_ver(comportamento, restrito, 'anonimo')
    usuario = _usuario(perfil).username if perfil != 'anonimo' else ''
    _usuario('inativo', ativo=False)
    inscricoes = {
        # e-mail: (quem fez a inscrição, recebe?)
        f'{perfil}@example.com': (usuario, esperado),
        # outro e-mail só recebe documento público
        'outro@example.com': (usuario, publico),
        # usuário inativo vale como o público
        'inativo@example.com': ('inativo', publico),
    }
    for email, (inscrito_por, _) in inscricoes.items():
        baker.make(AcompanhamentoDocumento, documento=doc, confirmado=True,
                   email=email, usuario=inscrito_por, hash='abc123')

    do_envia_email_tramitacao('http://testserver', 'documento', doc,
                              doc.tram.status,
                              doc.tram.unidade_tramitacao_destino)

    destinatarios = {to for m in mail.outbox for to in m.to}
    for email, (_, recebe) in inscricoes.items():
        assert (email in destinatarios) == recebe, email


# Matéria, sessão e API -------------------------------------------------------

@pytest.mark.parametrize('comportamento,restrito,perfil,esperado', ACESSO)
def test_materia_mostra_so_os_documentos_vinculados_visiveis(
        client, docs, comportamento, restrito, perfil, esperado):
    _config(comportamento)
    doc = docs[restrito]
    response = _client(client, perfil).get(
        reverse('sapl.materia:materialegislativa_detail',
                kwargs={'pk': doc.vinculo.materia.pk}))
    assert response.status_code == 200
    assert (doc.assunto in _texto(response)) == esperado


@pytest.mark.parametrize(
    'comportamento,restrito,perfil,esperado',
    ACESSO + [(c, r, 'operador_sessao', True)
              for c in 'OR' for r in (False, True)])
def test_busca_de_documento_da_correspondencia(client, docs, comportamento,
                                               restrito, perfil, esperado):
    """A busca do formulário de correspondência vale para quem pode ver o
    documento e para quem cadastra correspondências."""
    _config(comportamento)
    doc = docs[restrito]
    if perfil == 'operador_sessao':
        client.force_login(_usuario(perfil, permissoes=[
            (Correspondencia, 'add_correspondencia')]))
    else:
        client = _client(client, perfil)
    response = client.get('/sessao/recuperar-documento/', {
        'tipo_documento': doc.tipo.pk, 'numero_documento': doc.numero,
        'ano_documento': doc.ano})
    assert response.status_code == 200
    assert (response.json().get('assunto') == doc.assunto) == esperado


API = [
    # (url, atributo do documento; None = documento)
    ('/api/protocoloadm/documentoadministrativo/', None),
    ('/api/protocoloadm/documentoacessorioadministrativo/', 'acessorio'),
    ('/api/protocoloadm/tramitacaoadministrativo/', 'tram'),
    ('/api/protocoloadm/anexado/', 'anexado'),
    ('/api/protocoloadm/vinculodocadminmateria/', 'vinculo'),
]

PERMISSOES_API = [
    (model, f'{acao}_{model._meta.model_name}')
    for model in (DocumentoAdministrativo, DocumentoAcessorioAdministrativo,
                  TramitacaoAdministrativo, Anexado, VinculoDocAdminMateria)
    for acao in ('list', 'detail')]


def _ids(response):
    assert response.status_code == 200
    return {r['id'] for r in response.json()['results']}


@pytest.mark.parametrize('url,atributo', API)
@pytest.mark.parametrize('ve_documento', [False, True])
def test_api_no_modo_restritivo_segue_o_documento(client, docs, url,
                                                  atributo, ve_documento):
    """A permissão de leitura do model não basta: é preciso poder ver o
    documento."""
    _config('R')
    permissoes = [p for p in PERMISSOES_API if ve_documento or
                  p[1] != 'detail_documentoadministrativo']
    client.force_login(_usuario('leitor_api', permissoes=permissoes))
    doc = docs[True]
    obj = getattr(doc, atributo) if atributo else doc
    response = client.get(url)
    if ve_documento:
        assert obj.pk in _ids(response)
    else:
        # o GET exige list_ e detail_ do model: sem detail_, o endpoint de
        # documentos já responde 403
        assert response.status_code == 403 or obj.pk not in _ids(response)


@pytest.mark.parametrize('url,atributo', API[:4])
def test_api_sem_login_no_modo_ostensivo(client, docs, url, atributo):
    _config('O')
    ids = _ids(client.get(url))
    for restrito, doc in docs.items():
        obj = getattr(doc, atributo) if atributo else doc
        assert (obj.pk in ids) == (not restrito)

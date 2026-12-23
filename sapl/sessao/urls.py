from django.conf.urls import include, url

from sapl.sessao.views import (AdicionarVariasMateriasExpediente,
                               AdicionarVariasMateriasOrdemDia, BancadaCrud,
                               CargoBancadaCrud, ExpedienteMateriaCrud,
                               ExpedienteView, JustificativaAusenciaCrud,
                               OcorrenciaSessaoView, ConsideracoesFinaisView, MateriaOrdemDiaCrud, OradorOrdemDiaCrud,
                               MesaView, OradorCrud,
                               OradorExpedienteCrud, PainelView,
                               PautaSessaoDetailView, PautaSessaoView,
                               PesquisarPautaSessaoView,
                               PesquisarSessaoPlenariaView,
                               PresencaOrdemDiaView, PresencaView,
                               ResumoOrdenacaoView, ResumoView, ResumoAtaView, RetiradaPautaCrud, SessaoCrud,
                               TipoJustificativaCrud, TipoExpedienteCrud, TipoResultadoVotacaoCrud,
                               TipoExpedienteCrud, TipoResultadoVotacaoCrud, TipoRetiradaPautaCrud,
                               TipoSessaoCrud, VotacaoEditView,
                               VotacaoExpedienteEditView,
                               VotacaoExpedienteView, VotacaoNominalEditView,
                               VotacaoNominalExpedienteDetailView,
                               VotacaoNominalExpedienteEditView,
                               VotacaoNominalTransparenciaDetailView,
                               VotacaoSimbolicaTransparenciaDetailView,
                               VotacaoView, abrir_votacao,
                               atualizar_mesa, insere_parlamentar_composicao,
                               mudar_ordem_materia_sessao, recuperar_materia,
                               recuperar_numero_sessao_view,
                               remove_parlamentar_composicao,
                               reordena_materias,
                               sessao_legislativa_legislatura_ajax,
                               VotacaoEmBlocoOrdemDia, VotacaoEmBlocoExpediente,
                               VotacaoEmBlocoSimbolicaView, VotacaoEmBlocoNominalView,
                               LeituraEmBlocoExpediente, LeituraEmBlocoOrdemDia,
                               recuperar_nome_tipo_sessao,
                               ExpedienteLeituraView,
                               OrdemDiaLeituraView,
                               retirar_leitura,
                               TransferenciaMateriasExpediente, TransferenciaMateriasOrdemDia,
                               filtra_materias_copia_sessao_ajax, verifica_materia_sessao_plenaria_ajax,
                               recuperar_tramitacao, CorrespondenciaEmLoteView,
                               CorrespondenciaCrud, recuperar_documento,
                               votacao_nominal_v2_view, votacao_simbolica_v2_view,
                               leitura_v2_view, leitura_v2_action)


from django.views.generic import RedirectView, TemplateView

from .apps import AppConfig

app_name = AppConfig.name


urlpatterns = [
    url(r'^sessao/', include(SessaoCrud.get_urls() + OradorCrud.get_urls() +
                             OradorExpedienteCrud.get_urls() +
                             ExpedienteMateriaCrud.get_urls() +
                             JustificativaAusenciaCrud.get_urls() +
                             MateriaOrdemDiaCrud.get_urls() +
                             OradorOrdemDiaCrud.get_urls() +
                             RetiradaPautaCrud.get_urls() +
                             CorrespondenciaCrud.get_urls()
                             )),


    url(r'^sessao/(?P<pk>\d+)/correspondencia-em-lote', CorrespondenciaEmLoteView.as_view(),
        name='correspondencia_em_lote'),

    url(r'^sessao/(?P<pk>\d+)/mesa$', MesaView.as_view(), name='mesa'),

    url(r'^sessao/mesa/atualizar-mesa/$',
        atualizar_mesa,
        name='atualizar_mesa'),

    url(r'^sessao/mesa/insere-parlamentar/composicao/$',
        insere_parlamentar_composicao,
        name='insere_parlamentar_composicao'),

    url(r'^sessao/mesa/remove-parlamentar-composicao/$',
        remove_parlamentar_composicao,
        name='remove_parlamentar_composicao'),

    url(r'^sessao/recuperar-documento/', recuperar_documento),
    url(r'^sessao/recuperar-materia/', recuperar_materia),
    url(r'^sessao/recuperar-tramitacao/', recuperar_tramitacao),
    url(r'^sessao/recuperar-numero-sessao/',
        recuperar_numero_sessao_view,
        name='recuperar_numero_sessao_view'
        ),
    url(r'^sessao/recuperar-nome-tipo-sessao/',
        recuperar_nome_tipo_sessao,
        name='recuperar_nome_tipo_sessao'),
    url(r'^sessao/sessao-legislativa-legislatura-ajax/',
        sessao_legislativa_legislatura_ajax,
        name='sessao_legislativa_legislatura_ajax_view'),
    url(r'^sessao/filtra-materias-copia-sessao-ajax/',
        filtra_materias_copia_sessao_ajax,
        name='filtra_materias_copia_sessao_ajax_view'),
    url(r'^sessao/verifica-materia-sessao-plenaria-ajax/',
        verifica_materia_sessao_plenaria_ajax,
        name='verifica_materia_sessao_plenaria_ajax_view'),

    url(r'^sessao/(?P<pk>\d+)/(?P<spk>\d+)/abrir-votacao$',
        abrir_votacao,
        name="abrir_votacao"),

    url(r'^sessao/(?P<pk>\d+)/reordena/(?P<tipo>[\w\-]+)/(?P<ordenacao>\d+)/$',
        reordena_materias, name="reordena_materias"),

    url(r'^sistema/sessao-plenaria/tipo/',
        include(TipoSessaoCrud.get_urls())),
    url(r'^sistema/sessao-plenaria/tipo-resultado-votacao/',
        include(TipoResultadoVotacaoCrud.get_urls())),
    url(r'^sistema/sessao-plenaria/tipo-expediente/',
        include(TipoExpedienteCrud.get_urls())),
    url(r'^sistema/sessao-plenaria/tipo-justificativa/',
        include(TipoJustificativaCrud.get_urls())),
    url(r'^sistema/sessao-plenaria/tipo-retirada-pauta/',
        include(TipoRetiradaPautaCrud.get_urls())),
    url(r'^sistema/bancada/',
        include(BancadaCrud.get_urls())),
    url(r'^sistema/cargo-bancada/',
        include(CargoBancadaCrud.get_urls())),
    url(r'^sistema/resumo-ordenacao/',
        ResumoOrdenacaoView.as_view(),
        name='resumo_ordenacao'),
    url(r'^sessao/(?P<pk>\d+)/adicionar-varias-materias-expediente/',
        AdicionarVariasMateriasExpediente.as_view(),
        name='adicionar_varias_materias_expediente'),
    url(r'^sessao/(?P<pk>\d+)/adicionar-varias-materias-ordem-dia/',
        AdicionarVariasMateriasOrdemDia.as_view(),
        name='adicionar_varias_materias_ordem_dia'),

    # PAUTA SESSÃO
    url(r'^sessao/pauta-sessao$',
        PautaSessaoView.as_view(), name='pauta_sessao'),
    url(r'^sessao/pauta-sessao/pesquisar-pauta$',
        PesquisarPautaSessaoView.as_view(), name='pesquisar_pauta'),
    url(r'^sessao/pauta-sessao/(?P<pk>\d+)/(?:pdf)?$',
        PautaSessaoDetailView.as_view(), name='pauta_sessao_detail'),

    # Subnav sessão
    url(r'^sessao/(?P<pk>\d+)/expediente$',
        ExpedienteView.as_view(), name='expediente'),
    url(r'^sessao/(?P<pk>\d+)/ocorrencia_sessao$',
        OcorrenciaSessaoView.as_view(), name='ocorrencia_sessao'),
    url(r'^sessao/(?P<pk>\d+)/consideracoes_finais$',
        ConsideracoesFinaisView.as_view(), name='consideracoes_finais'),
    url(r'^sessao/(?P<pk>\d+)/presenca$',
        PresencaView.as_view(), name='presenca'),
    url(r'^sessao/(?P<pk>\d+)/painel$',
        PainelView.as_view(), name='painel'),
    url(r'^sessao/(?P<pk>\d+)/presencaordemdia$',
        PresencaOrdemDiaView.as_view(),
        name='presencaordemdia'),
    # VOTACAO - LEITURA
    url(r'^sessao/(?P<pk>\d+)/votacao_bloco_ordemdia$',
        VotacaoEmBlocoOrdemDia.as_view(),
        name='votacao_bloco_ordemdia'),
    url(r'^sessao/(?P<pk>\d+)/votacao_bloco/votacao/nominal$',
        VotacaoEmBlocoNominalView.as_view(), name='votacaobloconom'),
    url(r'^sessao/(?P<pk>\d+)/votacao_bloco/votacao/simbolica$',
        VotacaoEmBlocoSimbolicaView.as_view(), name='votacaoblocosimb'),
    url(r'^sessao/(?P<pk>\d+)/votacao_bloco_expediente$',
        VotacaoEmBlocoExpediente.as_view(),
        name='votacao_bloco_expediente'),
    url(r'^sessao/(?P<pk>\d+)/leitura_bloco_expediente$',
        LeituraEmBlocoExpediente.as_view(),
        name='leitura_bloco_expediente'),
    url(r'^sessao/(?P<pk>\d+)/leitura_bloco_ordem_dia$',
        LeituraEmBlocoOrdemDia.as_view(),
        name='leitura_bloco_ordem_dia'),
    url(r'^sessao/(?P<pk>\d+)/resumo$',
        ResumoView.as_view(), name='resumo'),
    url(r'^sessao/(?P<pk>\d+)/resumo_ata$',
        ResumoAtaView.as_view(), name='resumo_ata'),
    ##

    url(r'^sessao/pesquisar-sessao$',
        PesquisarSessaoPlenariaView.as_view(), name='pesquisar_sessao'),

    # VOTACAO
    url(r'^sessao/(?P<pk>\d+)/v2/votacao$',
        votacao_nominal_v2_view,
        name='votacaonominal_v2'),
    url(r'^sessao/(?P<pk>\d+)/materia/ordemdia/votacao/simbolica/v2/(?P<oid>\d+)/(?P<mid>\d+)$',
        votacao_simbolica_v2_view,
        name='votacaosimbolica_v2'),
    url(r'^sessao/(?P<pk>\d+)/materia/expediente/votacao/simbolica/v2/(?P<oid>\d+)/(?P<mid>\d+)$',
        lambda request, **kw: votacao_simbolica_v2_view(request, fase='expediente', **kw),
        name='votacaosimbolicaexp_v2'),
    url(r'^sessao/(?P<pk>\d+)/materia/ordemdia/leitura/v2/(?P<oid>\d+)/(?P<mid>\d+)$',
        leitura_v2_view,
        name='leituraod_v2'),
    url(r'^sessao/(?P<pk>\d+)/materia/ordemdia/leitura/v2/(?P<oid>\d+)/(?P<mid>\d+)/salvar$',
        leitura_v2_action,
        name='leituraod_v2_action'),
    url(r'^sessao/(?P<pk>\d+)/materia/expediente/leitura/v2/(?P<oid>\d+)/(?P<mid>\d+)$',
        lambda request, **kw: leitura_v2_view(request, fase='expediente', **kw),
        name='leituraexp_v2'),
    url(r'^sessao/(?P<pk>\d+)/materia/expediente/leitura/v2/(?P<oid>\d+)/(?P<mid>\d+)/salvar$',
        lambda request, **kw: leitura_v2_action(request, fase='expediente', **kw),
        name='leituraexp_v2_action'),
    url(r'^sessao/(?P<pk>\d+)/v2/painel$',
        TemplateView.as_view(template_name='sessao/painel_v2.html')),

    url(r'^sessao/(?P<pk>\d+)/materia/ordemdia/votacao/nominal/edit/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoNominalEditView.as_view(), name='votacaonominaledit'),
    url(r'^sessao/(?P<pk>\d+)/materia/ordemdia/votacao/secreta/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoView.as_view(), name='votacaosecreta'),
    url(r'^sessao/(?P<pk>\d+)/materia/ordemdia/votacao/secreta/view/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoEditView.as_view(), name='votacaosecretaedit'),
    url(r'^sessao/(?P<pk>\d+)/materia/ordemdia/votacao/simbolica/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoView.as_view(), name='votacaosimbolica'),

    url(r'^sessao/(?P<pk>\d+)/materia/ordemdia/votacao/simbolico/bloco/$',
        VotacaoView.as_view(), name='votacaosimbolicabloco'),

    url(r'^sessao/(?P<pk>\d+)/materia/ordemdia/votacao/simbolica/view/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoEditView.as_view(), name='votacaosimbolicaedit'),
    url(r'^sessao/(?P<pk>\d+)/materia/expediente/votacao/nominal/edit/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoNominalExpedienteEditView.as_view(),
        name='votacaonominalexpedit'),
    url(r'^sessao/(?P<pk>\d+)/materia/expediente/votacao/nominal/detail/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoNominalExpedienteDetailView.as_view(),
        name='votacaonominalexpdetail'),
    url(r'^sessao/(?P<pk>\d+)/materia/expediente/votacao/simbolica/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoExpedienteView.as_view(), name='votacaosimbolicaexp'),
    url(r'^sessao/(?P<pk>\d+)/materia/expediente/votacao/simbolica/view/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoExpedienteEditView.as_view(), name='votacaosimbolicaexpedit'),
    url(r'^sessao/(?P<pk>\d+)/materia/expediente/votacao/secreta/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoExpedienteView.as_view(), name='votacaosecretaexp'),
    url(r'^sessao/(?P<pk>\d+)/materia/expediente/votacao/secreta/view/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoExpedienteEditView.as_view(), name='votacaosecretaexpedit'),
    url(r'^sessao/(?P<pk>\d+)/votacao-nominal-transparencia/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoNominalTransparenciaDetailView.as_view(),
        name='votacao_nominal_transparencia'),
    url(r'^sessao/(?P<pk>\d+)/votacao-simbolica-transparencia/(?P<oid>\d+)/(?P<mid>\d+)$',
        VotacaoSimbolicaTransparenciaDetailView.as_view(),
        name='votacao_simbolica_transparencia'),
    url(r'^sessao/mudar-ordem-materia-sessao/',
        mudar_ordem_materia_sessao,
        name='mudar_ordem_materia_sessao'),

    url(r'^sessao/(?P<pk>\d+)/materia/expediente/leitura/(?P<oid>\d+)/(?P<mid>\d+)$',
        ExpedienteLeituraView.as_view(), name='leituraexp'),
    url(r'^sessao/(?P<pk>\d+)/materia/ordemdia/leitura/(?P<oid>\d+)/(?P<mid>\d+)$',
        OrdemDiaLeituraView.as_view(), name='leituraod'),

    url(r'^sessao/(?P<pk>\d+)/(?P<iso>\d+)/(?P<oid>\d+)/retirar-leitura$',
        retirar_leitura, name='retirar_leitura'),

    url(r'^sessao/(?P<pk>\d+)/transferencia-materia-expediente$',
        TransferenciaMateriasExpediente.as_view(),
        name="transf_mat_exp"),
    url(r'^sessao/(?P<pk>\d+)/transf-mat-ordemdia$',
        TransferenciaMateriasOrdemDia.as_view(),
        name="transf_mat_ordemdia"),
]


# Endereços da 3.1.x renomeados na v2: favoritos, links salvos e telas
# já configuradas nas Casas continuam funcionando.
_OID_MID = r'(?P<oid>\d+)/(?P<mid>\d+)$'
_OID_MID_NOVO = '%(oid)s/%(mid)s'
_URLS_LEGADAS = [
    (r'votacao_bloco/votnom$', 'votacao_bloco/votacao/nominal'),
    (r'votacao_bloco/votsimb$', 'votacao_bloco/votacao/simbolica'),
    (r'matordemdia/votnom/' + _OID_MID, 'v2/votacao'),
    (r'matexp/votnom/' + _OID_MID, 'v2/votacao'),
    (r'matordemdia/votnom/edit/' + _OID_MID,
     'materia/ordemdia/votacao/nominal/edit/' + _OID_MID_NOVO),
    (r'matexp/votnom/edit/' + _OID_MID,
     'materia/expediente/votacao/nominal/edit/' + _OID_MID_NOVO),
    (r'matexp/votnom/detail/' + _OID_MID,
     'materia/expediente/votacao/nominal/detail/' + _OID_MID_NOVO),
    (r'matordemdia/votsimbbloco/$', 'materia/ordemdia/votacao/simbolico/bloco/'),
    (r'transf-mat-exp$', 'transferencia-materia-expediente'),
]
for _fase_antiga, _fase in (('matordemdia', 'ordemdia'), ('matexp', 'expediente')):
    for _antigo, _novo in (('votsimb', 'votacao/simbolica'),
                           ('votsimb/view', 'votacao/simbolica/view'),
                           ('votsec', 'votacao/secreta'),
                           ('votsec/view', 'votacao/secreta/view'),
                           ('leitura', 'leitura')):
        _URLS_LEGADAS.append((
            '{}/{}/{}'.format(_fase_antiga, _antigo, _OID_MID),
            'materia/{}/{}/{}'.format(_fase, _novo, _OID_MID_NOVO)))

urlpatterns += [
    url(r'^sessao/(?P<pk>\d+)/' + _antigo,
        RedirectView.as_view(url='/sessao/%(pk)s/' + _novo,
                             permanent=False, query_string=True))
    for _antigo, _novo in _URLS_LEGADAS
]

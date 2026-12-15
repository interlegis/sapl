from operator import xor

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q, F
from django.utils import timezone, formats
from django.utils.translation import ugettext_lazy as _
from model_utils import Choices

from sapl.base.models import Autor
from sapl.materia.models import MateriaLegislativa
from sapl.materia.models import Tramitacao
from sapl.eleicao.models import (SITUACAO_CHOICES, AbstractCandidatura,
                                 AbstractEleicao,
                                 AbstractIntegranteCandidatura,
                                 AbstractResultadoRodada, AbstractRodada,
                                 AbstractVotoEleicao)
from sapl.parlamentares.models import (CargoMesa, ComposicaoMesa, Legislatura,
                                       Mandato, MesaDiretora, Parlamentar,
                                       Partido, SessaoLegislativa)
from sapl.protocoloadm.models import DocumentoAdministrativo
from sapl.utils import (YES_NO_CHOICES, SaplGenericRelation,
                        get_settings_auth_user_model,
                        restringe_tipos_de_arquivo_txt, texto_upload_path,
                        OverwriteStorage)


class CargoBancada(models.Model):
    nome_cargo = models.CharField(max_length=80,
                                  verbose_name=_('Cargo de Bancada'))

    cargo_unico = models.BooleanField(default=False,
                                      choices=YES_NO_CHOICES,
                                      verbose_name=_('Cargo Único ?'))

    class Meta:
        verbose_name = _('Cargo de Bancada')
        verbose_name_plural = _('Cargos de Bancada')
        ordering = ('-cargo_unico', 'nome_cargo')

    def __str__(self):
        return self.nome_cargo


class Bancada(models.Model):
    legislatura = models.ForeignKey(Legislatura,
                                    on_delete=models.PROTECT,
                                    verbose_name=_('Legislatura'))
    nome = models.CharField(
        max_length=80,
        verbose_name=_('Nome da Bancada'))
    partido = models.ForeignKey(Partido,
                                blank=True,
                                null=True,
                                on_delete=models.PROTECT,
                                verbose_name=_('Partido'))
    data_criacao = models.DateField(blank=False, null=True,
                                    verbose_name=_('Data Criação'))
    data_extincao = models.DateField(blank=True, null=True,
                                     verbose_name=_('Data Extinção'))
    descricao = models.TextField(blank=True, verbose_name=_('Descrição'))

    # campo conceitual de reversão genérica para o model Autor que dá a
    # o meio possível de localização de tipos de autores.
    autor = SaplGenericRelation(Autor, related_query_name='bancada_set',
                                fields_search=(
                                    ('nome', '__icontains'),
                                    ('descricao', '__icontains'),
                                    ('partido__sigla', '__icontains'),
                                    ('partido__nome', '__icontains'),
                                ))

    class Meta:
        verbose_name = _('Bancada Parlamentar')
        verbose_name_plural = _('Bancadas Parlamentares')
        ordering = ('-legislatura__numero', 'nome')

    def __str__(self):
        return self.nome


class TipoSessaoPlenaria(models.Model):

    TIPO_NUMERACAO_CHOICES = Choices(
        (1, 'quizenal', 'Quinzenal'),
        (2, 'mensal', 'Mensal'),
        (5, 'semestral', 'Semestral'),
        (10, 'anual', 'Anual'),
        (11, 'sessao_legislativa', 'Sessão Legislativa'),
        (12, 'legislatura', 'Legislatura'),
        (99, 'unica', 'Numeração Única'),
    )

    nome = models.CharField(max_length=30, verbose_name=_('Descrição do Tipo'))
    quorum_minimo = models.PositiveIntegerField(
        verbose_name=_('Quórum mínimo'))

    tipo_numeracao = models.PositiveIntegerField(
        verbose_name=_('Tipo de Numeração'),
        choices=TIPO_NUMERACAO_CHOICES, default=11)

    class Meta:
        verbose_name = _('Tipo de Sessão Plenária')
        verbose_name_plural = _('Tipos de Sessão Plenária')
        ordering = ['nome']

    def __str__(self):
        return self.nome

    def build_predicados_queryset(self, legislatura, sessao_legislativa, data):

        qs = Q(tipo=self)
        tnc = self.TIPO_NUMERACAO_CHOICES

        if self.tipo_numeracao == tnc.unica:
            pass
        elif self.tipo_numeracao == tnc.legislatura:
            qs &= Q(legislatura=legislatura)
        elif self.tipo_numeracao == tnc.sessao_legislativa:
            qs &= Q(sessao_legislativa=sessao_legislativa)
        elif self.tipo_numeracao == tnc.anual:
            qs &= Q(data_inicio__year=data.year)
        elif self.tipo_numeracao == tnc.semestral:
            m = data.month
            p = {
                'data_inicio__year': data.year,
                f'data_inicio__month__{"gt" if m > 6 else "lte"}': 6
            }
            qs &= Q(**p)
        elif self.tipo_numeracao in (tnc.mensal, tnc.quizenal):
            qs &= Q(data_inicio__year=data.year, data_inicio__month=data.month)

            if self.tipo_numeracao == tnc.quizenal:
                if data.day <= 15:
                    qs &= Q(data_inicio__day__lte=15)
                else:
                    qs &= Q(data_inicio__day__gt=15)
        return qs


def get_sessao_media_path(instance, subpath, filename):
    return './sapl/sessao/%s/%s/%s' % (instance.numero, subpath, filename)


def pauta_upload_path(instance, filename):
    return texto_upload_path(
        instance, filename, subpath='pauta', pk_first=True)
    # return get_sessao_media_path(instance, 'pauta', filename)


def ata_upload_path(instance, filename):
    return texto_upload_path(instance, filename, subpath='ata', pk_first=True)
    # return get_sessao_media_path(instance, 'ata', filename)


def anexo_upload_path(instance, filename):
    return texto_upload_path(
        instance, filename, subpath='anexo', pk_first=True)
    # return get_sessao_media_path(instance, 'anexo', filename)


def restringe_sessoes_visiveis(qs, user):
    """Restringe o queryset às sessões visíveis na consulta pública.

    Usuário autenticado enxerga todas. Para o público, ficam ocultas as
    sessões cadastradas com antecedência, ou seja, as de data futura
    marcadas como não iniciadas e sem pauta publicada.

    A data é o que distingue o cadastro antecipado: sessões de hoje ou de
    datas passadas ficam sempre visíveis, mesmo com `iniciada` em Não, porque
    há Casas que não marcam o campo nas sessões já realizadas.

    `iniciada` nulo conta como visível: o default do campo só surgiu na
    migração 0027, que não preencheu as linhas já existentes, então bases
    antigas têm sessões realizadas com o campo em NULL.
    """
    if user.is_authenticated:
        return qs

    return qs.filter(
        Q(publicar_pauta=True) |
        Q(iniciada=True) |
        Q(iniciada__isnull=True) |
        Q(data_inicio__lte=timezone.localdate()))


class SessaoPlenaria(models.Model):
    # TODO trash??? Seems to have been a FK in the past. Would be:
    # andamento_sessao = models.ForeignKey(
    #    AndamentoSessao, blank=True, null=True)
    # TODO analyze querying all hosted databases !
    cod_andamento_sessao = models.PositiveIntegerField(blank=True, null=True)

    painel_aberto = models.BooleanField(blank=True, default=False,
                                        verbose_name=_('Painel está aberto?'))
    tipo = models.ForeignKey(TipoSessaoPlenaria,
                             on_delete=models.PROTECT,
                             verbose_name=_('Tipo'))
    sessao_legislativa = models.ForeignKey(
        SessaoLegislativa,
        on_delete=models.CASCADE,
        verbose_name=_('Sessão Legislativa'))
    legislatura = models.ForeignKey(Legislatura,
                                    on_delete=models.PROTECT,
                                    verbose_name=_('Legislatura'))
    # XXX seems to be empty
    data_inicio = models.DateField(verbose_name=_('Abertura'))
    hora_inicio = models.CharField(
        max_length=5, verbose_name=_('Horário (hh:mm)'))
    hora_fim = models.CharField(
        max_length=5, blank=True, verbose_name=_('Horário (hh:mm)'))
    numero = models.PositiveIntegerField(verbose_name=_('Número'))
    data_fim = models.DateField(
        blank=True, null=True, verbose_name=_('Encerramento'))
    url_audio = models.URLField(
        max_length=150, blank=True,
        verbose_name=_('URL Arquivo Áudio (Formatos MP3 / AAC)'))
    url_video = models.URLField(
        max_length=150, blank=True,
        verbose_name=_('URL Arquivo Vídeo (Formatos MP4 / FLV / WebM)'))
    upload_pauta = models.FileField(
        max_length=300,
        blank=True,
        null=True,
        upload_to=pauta_upload_path,
        verbose_name=_('Pauta da Sessão'),
        storage=OverwriteStorage(),
        validators=[restringe_tipos_de_arquivo_txt])
    upload_ata = models.FileField(
        max_length=300,
        blank=True,
        null=True,
        upload_to=ata_upload_path,
        storage=OverwriteStorage(),
        verbose_name=_('Ata da Sessão'),
        validators=[restringe_tipos_de_arquivo_txt])
    upload_anexo = models.FileField(
        max_length=300,
        blank=True,
        null=True,
        storage=OverwriteStorage(),
        upload_to=anexo_upload_path,
        verbose_name=_('Anexo da Sessão'))
    iniciada = models.BooleanField(
        null=True,
        blank=True,
        default=True,
        choices=YES_NO_CHOICES,
        verbose_name=_('Sessão iniciada?')
    )
    finalizada = models.BooleanField(
        null=True,
        blank=True,
        default=False,
        choices=YES_NO_CHOICES,
        verbose_name=_('Sessão finalizada?')
    )
    interativa = models.BooleanField(
        null=True,
        blank=True,
        default=False,
        choices=YES_NO_CHOICES,
        verbose_name=_('Sessão interativa')
    )
    tema_solene = models.TextField(
        blank=True, max_length=500, verbose_name=_('Tema da Sessão Solene'))

    data_ultima_atualizacao = models.DateTimeField(
        blank=True, null=True, auto_now=True, verbose_name=_('Data'))

    publicar_pauta = models.BooleanField(
        null=True,
        blank=True,
        default=False,
        choices=YES_NO_CHOICES,
        verbose_name=_('Publicar Pauta?'))

    correspondencias = models.ManyToManyField(
        DocumentoAdministrativo,
        blank=True,
        through='Correspondencia',
        related_name='sessoesplenarias',
        through_fields=(
            'sessao_plenaria',
            'documento'
        )
    )

    class Meta:
        verbose_name = _('Sessão Plenária')
        verbose_name_plural = _('Sessões Plenárias')
        ordering = ('data_inicio', 'hora_inicio')

    def __str__(self):

        tnc = self.tipo.TIPO_NUMERACAO_CHOICES

        base = '{}ª {}'.format(self.numero, self.tipo.nome)

        if self.tipo.tipo_numeracao == tnc.quizenal:
            base += ' da {}ª Quinzena'.format(
                1 if self.data_inicio.day <= 15 else 2)

        if self.tipo.tipo_numeracao <= tnc.mensal:
            base += ' do mês de {}'.format(
                formats.date_format(self.data_inicio, 'F')
            )

        if self.tipo.tipo_numeracao == tnc.semestral:
            base += f' do {1 if self.data_inicio.month <= 6 else 2}º Semestre'

        if self.tipo.tipo_numeracao <= tnc.anual:
            base += ' de {}'.format(self.data_inicio.year)

        if self.tipo.tipo_numeracao <= tnc.sessao_legislativa:
            base += ' da {}ª Sessão Legislativa'.format(
                self.sessao_legislativa.numero)

        if self.tipo.tipo_numeracao <= tnc.legislatura:
            base += ' da {}ª Legislatura'.format(
                self.legislatura.numero)

        return base

        """return _('%(numero)sª Sessão %(tipo_nome)s'
                 ' da %(sessao_legislativa_numero)sª Sessão Legislativa'
                 ' da %(legislatura_id)sª Legislatura') % {

            'numero': self.numero,
            'tipo_nome': self.tipo.nome,
            'sessao_legislativa_numero': self.sessao_legislativa.numero,
            # XXX check if it shouldn't be legislatura.numero
            'legislatura_id': self.legislatura.numero}
        """

    def delete(self, using=None, keep_parents=False):
        upload_pauta = self.upload_pauta
        upload_ata = self.upload_ata
        upload_anexo = self.upload_anexo

        result = super().delete(using=using, keep_parents=keep_parents)

        if upload_pauta:
            upload_pauta.delete(save=False)

        if upload_ata:
            upload_ata.delete(save=False)

        if upload_anexo:
            upload_anexo.delete(save=False)

        return result

    def save(self, force_insert=False, force_update=False, using=None,
             update_fields=None):

        if not self.pk and (self.upload_pauta or self.upload_ata or
                            self.upload_anexo):
            upload_pauta = self.upload_pauta
            upload_ata = self.upload_ata
            upload_anexo = self.upload_anexo
            self.upload_pauta = None
            self.upload_ata = None
            self.upload_anexo = None
            models.Model.save(self, force_insert=force_insert,
                              force_update=force_update,
                              using=using,
                              update_fields=update_fields)

            self.upload_pauta = upload_pauta
            self.upload_ata = upload_ata
            self.upload_anexo = upload_anexo

        models.Model.save(self, force_insert=force_insert,
                          force_update=force_update,
                          using=using,
                          update_fields=update_fields)

        self.ordemdia_set.exclude(
            data_ordem=F('sessao_plenaria__data_inicio')
        ).update(data_ordem=self.data_inicio)

        self.expedientemateria_set.exclude(
            data_ordem=F('sessao_plenaria__data_inicio')
        ).update(data_ordem=self.data_inicio)


class AbstractOrdemDia(models.Model):
    TIPO_VOTACAO_CHOICES = Choices(
        (1, 'simbolica', 'Simbólica'),
        (2, 'nominal', 'Nominal'),
        (3, 'secreta', 'Secreta'),
        (4, 'leitura', 'Leitura')
    )

    sessao_plenaria = models.ForeignKey(SessaoPlenaria,
                                        on_delete=models.CASCADE)
    materia = models.ForeignKey(MateriaLegislativa,
                                on_delete=models.PROTECT,
                                verbose_name=_('Matéria'))
    tramitacao = models.ForeignKey(Tramitacao,
                                   on_delete=models.PROTECT,
                                   verbose_name=_('Situação de Pauta'),
                                   blank=True,
                                   default='',
                                   null=True)
    data_ordem = models.DateField(verbose_name=_('Data da Sessão'))
    observacao = models.TextField(
        blank=True, verbose_name=_('Observação'))
    numero_ordem = models.PositiveIntegerField(verbose_name=_('Nº Ordem'))
    resultado = models.TextField(blank=True, verbose_name=_('Resultado'))
    tipo_votacao = models.PositiveIntegerField(
        verbose_name=_('Tipo de votação'), choices=TIPO_VOTACAO_CHOICES, default=1)
    votacao_aberta = models.BooleanField(
        null=True,
        blank=True,
        default=False,
        choices=YES_NO_CHOICES,
        verbose_name=_('Votação iniciada?')
    )
    registro_aberto = models.BooleanField(
        null=True,
        blank=True,
        default=False,
        choices=YES_NO_CHOICES,
        verbose_name=_('Registro de Votação Iniciado?')
    )

    class Meta:
        abstract = True

    @property
    def ementa(self):
        return self.materia.ementa

    def __str__(self):
        return 'Ordem do Dia/Expediente: %s - %s em %s' % (
            self.numero_ordem, self.materia, self.sessao_plenaria)


class ExpedienteMateria(AbstractOrdemDia):

    class Meta:
        verbose_name = _('Matéria do Expediente')
        verbose_name_plural = _('Matérias do Expediente')
        ordering = ['numero_ordem']
        constraints = [
            # No máximo uma matéria de expediente aberta para votação por
            # vez (mesma invariante que abrir_votacao() já garante na
            # aplicação — isto é o backstop no nível do banco).
            models.UniqueConstraint(
                fields=['votacao_aberta'],
                condition=models.Q(votacao_aberta=True),
                name='sessao_expedientemateria_unique_votacao_aberta'),
        ]


class TipoExpediente(models.Model):
    nome = models.CharField(max_length=100, verbose_name=_('Tipo'))
    ordenacao = models.PositiveIntegerField(
        blank=True,
        null=True,
        verbose_name=_("Ordenação"))

    class Meta:
        verbose_name = _('Tipo de Expediente')
        verbose_name_plural = _('Tipos de Expediente')
        ordering = ['ordenacao']

    def __str__(self):
        return self.nome


class ExpedienteSessao(models.Model):  # ExpedienteSessaoPlenaria
    sessao_plenaria = models.ForeignKey(
        SessaoPlenaria,
        on_delete=models.CASCADE,
        related_name='expedientesessao_set'
    )
    tipo = models.ForeignKey(TipoExpediente, on_delete=models.PROTECT)
    conteudo = models.TextField(
        blank=True, verbose_name=_('Conteúdo do expediente'))

    class Meta:
        verbose_name = _('Expediente de Sessão Plenaria')
        verbose_name_plural = _('Expedientes de Sessão Plenaria')
        ordering = ('id',)

    def __str__(self):
        return '%s - %s' % (self.tipo, self.sessao_plenaria)


class OcorrenciaSessao(models.Model):  # OcorrenciaSessaoPlenaria
    sessao_plenaria = models.OneToOneField(SessaoPlenaria,
                                           on_delete=models.PROTECT)
    conteudo = models.TextField(
        blank=True, verbose_name=_('Ocorrências da Sessão Plenária'))

    class Meta:
        verbose_name = _('Ocorrência da Sessão Plenaria')
        verbose_name_plural = _('Ocorrências da Sessão Plenaria')
        ordering = ('id',)

    def __str__(self):
        return '%s - %s' % (self.sessao_plenaria, self.conteudo)


class ConsideracoesFinais(models.Model):  # ConsideracoesFinaisSessaoPlenaria
    sessao_plenaria = models.OneToOneField(SessaoPlenaria,
                                           on_delete=models.PROTECT)
    conteudo = models.TextField(
        blank=True, verbose_name=_('Considerações Finais da Sessão Plenária'))

    class Meta:
        verbose_name = _('Consideração Final da Sessão Plenária')
        verbose_name_plural = _('Considerações Finais da Sessão Plenária')
        ordering = ('id',)

    def __str__(self):
        return '%s - %s' % (self.sessao_plenaria, self.conteudo)


class IntegranteMesa(models.Model):  # MesaSessaoPlenaria
    sessao_plenaria = models.ForeignKey(SessaoPlenaria,
                                        on_delete=models.CASCADE)
    cargo = models.ForeignKey(CargoMesa, on_delete=models.PROTECT)
    parlamentar = models.ForeignKey(Parlamentar, on_delete=models.PROTECT)

    class Meta:
        verbose_name = _('Participação em Mesa de Sessão Plenaria')
        verbose_name_plural = _('Participações em Mesas de Sessão Plenaria')
        ordering = ('id',)

    def __str__(self):
        return '%s - %s' % (self.cargo, self.parlamentar)


class AbstractOrador(models.Model):  # Oradores
    sessao_plenaria = models.ForeignKey(SessaoPlenaria,
                                        on_delete=models.CASCADE)
    parlamentar = models.ForeignKey(Parlamentar,
                                    on_delete=models.PROTECT,
                                    verbose_name=_('Parlamentar'))
    numero_ordem = models.PositiveIntegerField(
        verbose_name=_('Ordem de pronunciamento'))
    url_discurso = models.URLField(
        max_length=150, blank=True, verbose_name=_('URL Vídeo'))
    observacao = models.CharField(
        max_length=150, blank=True, verbose_name=_('Observação'))
    upload_anexo = models.FileField(
        max_length=300,
        blank=True,
        null=True,
        storage=OverwriteStorage(),
        upload_to=anexo_upload_path,
        verbose_name=_('Anexo do Orador'))

    class Meta:
        abstract = True

    def __str__(self):
        return _('%(nome)s (%(numero)sº orador)') % {
            'nome': self.parlamentar,
            'numero': self.numero_ordem}

    def delete(self, using=None, keep_parents=False):
        upload_anexo = self.upload_anexo
        result = super().delete(using=using, keep_parents=keep_parents)

        if upload_anexo:
            upload_anexo.delete(save=False)

        return result


class Orador(AbstractOrador):  # Oradores

    class Meta:
        verbose_name = _('Orador das Explicações Pessoais')
        verbose_name_plural = _('Oradores das Explicações Pessoais')
        ordering = ('id',)


class OradorExpediente(AbstractOrador):  # OradoresExpediente

    class Meta:
        verbose_name = _('Orador do Expediente')
        verbose_name_plural = _('Oradores do Expediente')
        ordering = ('id',)


class OradorOrdemDia(AbstractOrador):  # OradoresOrdemDia

    class Meta:
        verbose_name = _('Orador da Ordem do Dia')
        verbose_name_plural = _('Oradores da Ordem do Dia')
        ordering = ('id',)


class OrdemDia(AbstractOrdemDia):

    class Meta:
        verbose_name = _('Matéria da Ordem do Dia')
        verbose_name_plural = _('Matérias da Ordem do Dia')
        ordering = ['numero_ordem']
        constraints = [
            # No máximo uma matéria de ordem do dia aberta para votação por
            # vez (mesma invariante que abrir_votacao() já garante na
            # aplicação — isto é o backstop no nível do banco).
            models.UniqueConstraint(
                fields=['votacao_aberta'],
                condition=models.Q(votacao_aberta=True),
                name='sessao_ordemdia_unique_votacao_aberta'),
        ]


class PresencaOrdemDia(models.Model):  # OrdemDiaPresenca
    sessao_plenaria = models.ForeignKey(SessaoPlenaria,
                                        on_delete=models.CASCADE)
    parlamentar = models.ForeignKey(Parlamentar, on_delete=models.PROTECT)

    class Meta:
        verbose_name = _('Presença da Ordem do Dia')
        verbose_name_plural = _('Presenças da Ordem do Dia')
        ordering = ['parlamentar__nome_parlamentar']
        # Presença é um sim/não: mais de uma linha para o mesmo parlamentar
        # na mesma sessão infla a contagem dos relatórios.
        unique_together = ('sessao_plenaria', 'parlamentar')

    def __str__(self):
        # FIXME ambigous
        return _('Sessão: %(sessao)s Parlamentar: %(parlamentar)s') % {
            'sessao': self.sessao_plenaria,
            'parlamentar': self.parlamentar}


class TipoResultadoVotacao(models.Model):
    NATUREZA_CHOICES = Choices(
        ('A', 'aprovado', 'Aprovado'),
        ('R', 'rejeitado', 'Rejeitado'))
    nome = models.CharField(max_length=100, verbose_name=_('Nome do Tipo'))
    natureza = models.CharField(max_length=1,
                                blank=True,
                                choices=NATUREZA_CHOICES,
                                verbose_name=_('Natureza do Tipo'))

    class Meta:
        verbose_name = _('Tipo de Resultado de Votação')
        verbose_name_plural = _('Tipos de Resultado de Votação')
        ordering = ('id',)

    def __str__(self):
        return self.nome


class RegistroVotacao(models.Model):
    tipo_resultado_votacao = models.ForeignKey(
        TipoResultadoVotacao,
        on_delete=models.PROTECT,
        verbose_name=_('Resultado da Votação'))
    materia = models.ForeignKey(MateriaLegislativa, on_delete=models.CASCADE)
    ordem = models.ForeignKey(OrdemDia,
                              blank=True,
                              null=True,
                              on_delete=models.CASCADE)
    expediente = models.ForeignKey(ExpedienteMateria,
                                   blank=True,
                                   null=True,
                                   on_delete=models.CASCADE)
    numero_votos_sim = models.PositiveIntegerField(verbose_name=_('Sim'))
    numero_votos_nao = models.PositiveIntegerField(verbose_name=_('Não'))
    numero_abstencoes = models.PositiveIntegerField(
        verbose_name=_('Abstenções'))
    observacao = models.TextField(
        blank=True, verbose_name=_('Observações'))
    user = models.ForeignKey(get_settings_auth_user_model(),
                             on_delete=models.PROTECT,
                             null=True,
                             blank=True)
    ip = models.CharField(verbose_name=_('IP'),
                          max_length=60,
                          blank=True,
                          default='')
    data_hora = models.DateTimeField(
        verbose_name=_('Data/Hora'),
        auto_now=True,
        blank=True,
        null=True)

    class Meta:
        verbose_name = _('Votação')
        verbose_name_plural = _('Votações')
        ordering = ('id',)

    def __str__(self):
        if self.ordem:
            return _('Ordem: %(ordem)s - Votação: %(votacao)s') % {
                         'ordem': self.ordem,
                         'votacao': self.tipo_resultado_votacao}
        else:
            return _('Expediente: %(expediente)s - Votação: %(votacao)s') % {
                         'expediente': self.expediente,
                         'votacao': self.tipo_resultado_votacao}

    def clean(self):
        """Exatamente um dos campos ordem ou expediente deve estar preenchido.
        """
        # TODO remover esse método quando OrdemDia e ExpedienteMateria
        # forem reestruturados e os campos ordem e expediente forem unificados
        if not xor(bool(self.ordem), bool(self.expediente)):
            raise ValidationError(
                'RegistroVotacao deve ter exatamente um dos campos '
                'ordem ou expediente preenchido. Ambos estão preenchidos: '
                '{}, {}'. format(self.ordem, self.expediente))


class VotoParlamentar(models.Model):  # RegistroVotacaoParlamentar
    '''
    As colunas ordem e expediente são redundantes, levando em consideração
    que RegistroVotacao já possui ordem/expediente. Entretanto, para
    viabilizar a votação interativa, uma vez que ela é feita antes de haver
    um RegistroVotacao, é preciso identificar o voto por ordem/expediente.
    '''
    votacao = models.ForeignKey(RegistroVotacao,
                                blank=True,
                                null=True, on_delete=models.CASCADE)
    parlamentar = models.ForeignKey(Parlamentar, on_delete=models.PROTECT)
    voto = models.CharField(max_length=10)

    user = models.ForeignKey(get_settings_auth_user_model(),
                             on_delete=models.PROTECT,
                             null=True,
                             blank=True)
    ip = models.CharField(verbose_name=_('IP'),
                          max_length=60,
                          blank=True,
                          default='')
    data_hora = models.DateTimeField(
        verbose_name=_('Data/Hora'),
        auto_now=True,
        blank=True,
        null=True)

    ordem = models.ForeignKey(OrdemDia,
                              blank=True,
                              null=True, on_delete=models.CASCADE)
    expediente = models.ForeignKey(ExpedienteMateria,
                                   blank=True,
                                   null=True, on_delete=models.CASCADE)

    class Meta:
        verbose_name = _('Registro de Votação de Parlamentar')
        verbose_name_plural = _('Registros de Votações de Parlamentares')
        ordering = ('id',)
        constraints = [
            # Garante, no nível do banco, no máximo um voto por parlamentar
            # por matéria — get_or_create() sozinho não protege contra duas
            # inserções concorrentes (ex.: o tablet do parlamentar e o
            # formulário em lote do operador chegando ao mesmo tempo).
            models.UniqueConstraint(
                fields=['parlamentar', 'ordem'],
                condition=models.Q(ordem__isnull=False),
                name='sessao_votoparlamentar_unique_parlamentar_ordem'),
            models.UniqueConstraint(
                fields=['parlamentar', 'expediente'],
                condition=models.Q(expediente__isnull=False),
                name='sessao_votoparlamentar_unique_parlamentar_expediente'),
        ]

    def __str__(self):
        return _('Votação: %(votacao)s - Parlamentar: %(parlamentar)s') % {
            'votacao': self.votacao, 'parlamentar': self.parlamentar}


class SessaoPlenariaPresenca(models.Model):
    sessao_plenaria = models.ForeignKey(SessaoPlenaria,
                                        on_delete=models.CASCADE)
    parlamentar = models.ForeignKey(Parlamentar, on_delete=models.PROTECT)
    data_sessao = models.DateField(blank=True, null=True)

    class Meta:
        verbose_name = _('Presença em Sessão Plenária')
        verbose_name_plural = _('Presenças em Sessões Plenárias')
        ordering = ['parlamentar__nome_parlamentar']
        # Presença é um sim/não: mais de uma linha para o mesmo parlamentar
        # na mesma sessão infla a contagem dos relatórios.
        unique_together = ('sessao_plenaria', 'parlamentar')


ORDENACAO_RESUMO = [
    ('id_basica', 'Identificação Básica'),
    ('cont_mult', 'Conteúdo Multimídia'),
    ('mesa_d', 'Mesa Diretora'),
    ('lista_p', 'Lista de Presença'),
    ('correspondencia', 'Correspondências'),
    ('exp', 'Expedientes'),
    ('mat_exp', 'Matérias do Expediente'),
    ('v_n_mat_exp', 'Votações Nominais - Matérias do Expediente'),
    ('oradores_exped', 'Oradores do Expediente'),
    ('lista_p_o_d', 'Lista de Presença Ordem do Dia'),
    ('mat_o_d', 'Matérias da Ordem do Dia'),
    ('v_n_mat_o_d', 'Votações Nominais - Matérias da Ordem do Dia'),
    ('oradores_o_d', 'Oradores da Ordem do Dia'),
    ('oradores_expli', 'Oradores das Explicações Pessoais'),
    ('ocorr_sessao', 'Ocorrências da Sessão'),
    ('cons_finais', 'Considerações Finais'),
    ('eleicao_mesa', 'Eleição da Mesa'),
]


class ResumoOrdenacao(models.Model):
    '''
        Tabela para registrar em qual ordem serão renderizados os componentes
        da tela de resumo de uma sessão
    '''
    primeiro = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[0][0]
    )
    segundo = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[1][0]
    )
    terceiro = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[2][0]
    )
    quarto = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[3][0]
    )
    quinto = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[4][0]
    )
    sexto = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[5][0]
    )
    setimo = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[6][0]
    )
    oitavo = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[7][0]
    )
    nono = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[8][0]
    )
    decimo = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[9][0]
    )
    decimo_primeiro = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[10][0]
    )
    decimo_segundo = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[11][0]
    )
    decimo_terceiro = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[12][0]
    )
    decimo_quarto = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[13][0]
    )
    decimo_quinto = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[14][0]
    )
    decimo_sexto = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[15][0]
    )
    decimo_setimo = models.CharField(
        max_length=50,
        default=ORDENACAO_RESUMO[16][0]
    )

    class Meta:
        verbose_name = _('Ordenação do Resumo de uma Sessão')
        verbose_name_plural = _('Ordenação do Resumo de uma Sessão')
        ordering = ('id',)

    def __str__(self):
        return 'Ordenação do Resumo de uma Sessão'


class TipoRetiradaPauta(models.Model):
    descricao = models.CharField(max_length=150, verbose_name=_('Descrição'))

    class Meta:
        verbose_name = _('Tipo de Retirada de Pauta')
        verbose_name_plural = _('Tipos de Retirada de Pauta')
        ordering = ['descricao']

    def __str__(self):
        return self.descricao


class TipoJustificativa(models.Model):
    descricao = models.CharField(max_length=150, verbose_name=_('Descrição'))

    class Meta:
        verbose_name = _('Tipo de Justificativa')
        verbose_name_plural = _('Tipos de Justificativa')
        ordering = ['descricao']

    def __str__(self):
        return self.descricao


class JustificativaAusencia(models.Model):
    TIPO_AUSENCIA_CHOICES = Choices(
        (1, 'materia', 'Matéria'),
        (2, 'sessao', 'Sessão'),
    )
    parlamentar = models.ForeignKey(Parlamentar, on_delete=models.PROTECT,
                                    verbose_name=_('Parlamentar'))
    sessao_plenaria = models.ForeignKey(SessaoPlenaria,
                                        on_delete=models.CASCADE,
                                        verbose_name=_('Sessão Plenária'))
    tipo_ausencia = models.ForeignKey(TipoJustificativa, on_delete=models.PROTECT,
                                      verbose_name=_('Tipo de Justificativa'))
    data = models.DateField(verbose_name=_('Data'))
    hora = models.CharField(
        max_length=5, verbose_name=_('Horário (hh:mm)'))
    observacao = models.TextField(
        max_length=150, blank=True, verbose_name=_('Observação'))
    ausencia = models.PositiveIntegerField(
        verbose_name=_('Ausente em'), choices=TIPO_AUSENCIA_CHOICES, default=1)

    materias_do_expediente = models.ManyToManyField(
        ExpedienteMateria, blank=True, verbose_name=_('Matérias do Expediente'))

    materias_da_ordem_do_dia = models.ManyToManyField(
        OrdemDia, blank=True, verbose_name=_('Matérias do Ordem do Dia'))

    upload_anexo = models.FileField(
        max_length=300,
        blank=True,
        null=True,
        storage=OverwriteStorage(),
        upload_to=anexo_upload_path,
        verbose_name=_('Anexo de Justificativa'))

    class Meta:
        verbose_name = _('Justificativa de Ausência')
        verbose_name_plural = _('Justificativas de Ausências')
        ordering = ('id',)

    def __str__(self):
        return 'Justificativa de Ausência'

    def delete(self, using=None, keep_parents=False):
        upload_anexo = self.upload_anexo
        result = super().delete(using=using, keep_parents=keep_parents)

        if upload_anexo:
            upload_anexo.delete(save=False)

        return result

    def save(self, force_insert=False, force_update=False, using=None,
             update_fields=None):

        if not self.pk and self.upload_anexo:
            upload_anexo = self.upload_anexo
            self.upload_anexo = None
            models.Model.save(self, force_insert=force_insert,
                              force_update=force_update,
                              using=using,
                              update_fields=update_fields)

            self.upload_anexo = upload_anexo

        return models.Model.save(self, force_insert=force_insert,
                                 force_update=force_update,
                                 using=using,
                                 update_fields=update_fields)


class RetiradaPauta(models.Model):
    materia = models.ForeignKey(MateriaLegislativa,
                                on_delete=models.CASCADE,
                                verbose_name=_('Matéria'))
    sessao_plenaria = models.ForeignKey(SessaoPlenaria,
                                        on_delete=models.CASCADE,
                                        verbose_name=_('Sessão Plenária'),
                                        blank=True,
                                        null=True)
    ordem = models.ForeignKey(OrdemDia,
                              blank=True,
                              null=True,
                              on_delete=models.CASCADE)
    expediente = models.ForeignKey(ExpedienteMateria,
                                   blank=True,
                                   null=True,
                                   on_delete=models.CASCADE)
    data = models.DateField(verbose_name=_('Data'),
                            default=timezone.now)
    observacao = models.TextField(blank=True,
                                  verbose_name=_('Observações'))
    parlamentar = models.ForeignKey(Parlamentar,
                                    on_delete=models.PROTECT,
                                    verbose_name=_('Requerente'),
                                    blank=True,
                                    null=True)
    tipo_de_retirada = models.ForeignKey(TipoRetiradaPauta,
                                         on_delete=models.PROTECT,
                                         verbose_name=_('Motivo de Retirada de Pauta'))

    class Meta:
        verbose_name = _('Retirada de Pauta')
        verbose_name_plural = _('Retirada de Pauta')
        ordering = ('id',)

    def __str__(self):
        return _('Ordem: %(ordem)s - Requerente: %(requerente)s - '
                 'Matéria: %(materia)s') % {
                     'ordem': self.ordem,
                     'requerente': self.parlamentar,
                     'materia': self.materia}

    def clean(self):
        """Exatamente um dos campos ordem ou expediente deve estar preenchido.
        """
        # TODO remover esse método quando OrdemDia e ExpedienteMateria
        # forem reestruturados e os campos ordem e expediente forem unificados
        if not xor(bool(self.ordem), bool(self.expediente)):
            raise ValidationError(
                'ReritadaPauta deve ter exatamente um dos campos '
                'ordem ou expediente preenchido. Ambos estão preenchidos: '
                '{}, {}'. format(self.ordem, self.expediente))


class RegistroLeitura(models.Model):
    materia = models.ForeignKey(MateriaLegislativa, on_delete=models.CASCADE)
    ordem = models.ForeignKey(OrdemDia,
                              blank=True,
                              null=True,
                              on_delete=models.CASCADE)
    expediente = models.ForeignKey(ExpedienteMateria,
                                   blank=True,
                                   null=True,
                                   on_delete=models.CASCADE)
    observacao = models.TextField(
        blank=True, verbose_name=_('Observações'))
    user = models.ForeignKey(get_settings_auth_user_model(),
                             on_delete=models.PROTECT,
                             null=True,
                             blank=True)
    ip = models.CharField(verbose_name=_('IP'),
                          max_length=60,
                          blank=True,
                          default='')
    data_hora = models.DateTimeField(
        verbose_name=_('Data/Hora'),
        auto_now=True,
        blank=True,
        null=True)

    class Meta:
        verbose_name = _('Leitura')
        verbose_name_plural = _('Leituras')
        ordering = ('id',)

    def __str__(self):
        return _('Leitura - '
                 'Matéria: %(materia)s') % {
            'materia': self.materia}

    def clean(self):
        """Exatamente um dos campos ordem ou expediente deve estar preenchido.
        """
        # TODO remover esse método quando OrdemDia e ExpedienteMateria
        # forem reestruturados e os campos ordem e expediente forem unificados
        if not xor(bool(self.ordem), bool(self.expediente)):
            raise ValidationError(
                'RegistroLeitura deve ter exatamente um dos campos '
                'ordem ou expediente preenchido. Ambos estão preenchidos: '
                '{}, {}'. format(self.ordem, self.expediente))


class Correspondencia(models.Model):
    TIPO_CHOICES = Choices(
        (1, 'recebida', 'Recebida'),
        (2, 'enviada', 'Enviada'),
        (3, 'interna', 'Interna'),
    )

    sessao_plenaria = models.ForeignKey(
        SessaoPlenaria,
        on_delete=models.CASCADE,
        related_name='correspondencia_set',
        verbose_name=_('Sessão Plenária'))
    documento = models.ForeignKey(
        DocumentoAdministrativo,
        on_delete=models.PROTECT,
        verbose_name=_('Documento Administrativo'))

    observacao = models.TextField(
        blank=True, verbose_name=_('Observação'))

    numero_ordem = models.PositiveIntegerField(verbose_name=_('Nº Ordem'))

    tipo = models.PositiveIntegerField(
        verbose_name=_('Tipo da Correspondência'),
        choices=TIPO_CHOICES, default=1)

    class Meta:
        verbose_name = _('Correspondência')
        verbose_name_plural = _('Correspondências')
        ordering = ('numero_ordem',)

    @property
    def assunto(self):
        return self.documento.assunto

    def __str__(self):
        return _('Correspondência: {}').format(self.documento)


# =============================================================================
# Eleição da Mesa Diretora. As classes abstratas e a apuração estão em
# sapl.eleicao, que a eleição dos cargos das comissões também usa.

class EleicaoMesa(AbstractEleicao):
    sessao_plenaria = models.ForeignKey(
        SessaoPlenaria, on_delete=models.CASCADE,
        related_name='eleicaomesa_set', verbose_name=_('Sessão Plenária'))
    mesa_diretora = models.ForeignKey(
        MesaDiretora, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='eleicaomesa_set',
        verbose_name=_('Mesa Diretora gerada'))

    cargo_model = CargoMesa

    class Meta(AbstractEleicao.Meta):
        verbose_name = _('Eleição da Mesa')
        verbose_name_plural = _('Eleições da Mesa')

    @property
    def legislatura(self):
        return self.sessao_plenaria.legislatura

    @property
    def data_referencia(self):
        return self.sessao_plenaria.data_inicio

    def parlamentares_aptos(self):
        """Com mandato na legislatura da sessão, a regra da Mesa Diretora."""
        return Parlamentar.objects.filter(
            ativo=True, mandato__legislatura=self.legislatura
        ).distinct().order_by('nome_parlamentar')

    def presentes(self):
        sessao = self.sessao_plenaria
        return Parlamentar.objects.filter(
            Q(sessaoplenariapresenca__sessao_plenaria=sessao) |
            Q(presencaordemdia__sessao_plenaria=sessao)).distinct()

    def votantes_aptos(self):
        return self.parlamentares_aptos().filter(
            pk__in=self.presentes().values('pk'))

    def numero_membros(self):
        """Mandatos titulares da legislatura em vigor na data da sessão."""
        data = self.data_referencia
        return Mandato.objects.filter(
            legislatura=self.legislatura, titular=True
        ).filter(
            Q(data_inicio_mandato__isnull=True) |
            Q(data_inicio_mandato__lte=data)
        ).filter(
            Q(data_fim_mandato__isnull=True) | Q(data_fim_mandato__gte=data)
        ).values('parlamentar').distinct().count()

    def votacao_aberta_no_local(self):
        """
        No máximo uma votação aberta por vez: nem matéria nem outro
        escrutínio. Os tablets procuram a votação aberta em todas as
        sessões, por isso a checagem não se limita a esta.
        """
        if (OrdemDia.objects.filter(votacao_aberta=True).exists() or
                ExpedienteMateria.objects.filter(
                    votacao_aberta=True).exists()):
            return _('Há uma matéria em votação. Encerre a votação dela '
                     'antes de abrir o escrutínio.')
        aberta = RodadaMesa.objects.filter(aberta=True).select_related(
            'eleicao__sessao_plenaria').first()
        if aberta:
            return _('Já há um escrutínio aberto na %(sessao)s.') % {
                'sessao': aberta.eleicao.sessao_plenaria}
        return ''

    def bloquear_local(self):
        SessaoPlenaria.objects.select_for_update().get(
            pk=self.sessao_plenaria_id)

    def mesas_no_periodo(self):
        """Mesas da legislatura que se sobrepõem ao mandato eleito."""
        return MesaDiretora.objects.filter(
            legislatura=self.legislatura,
            data_inicio__lte=self.data_fim_mandato,
            data_fim__gte=self.data_inicio_mandato).order_by('data_inicio')

    def proclamar(self, substituir=None):
        """
        Cria a Mesa Diretora do período com a composição eleita, numa
        transação e com as validações da Mesa Diretora. Com ``substituir``,
        troca a composição de uma Mesa já cadastrada à mão no período.
        """
        with transaction.atomic():
            eleicao = EleicaoMesa.objects.select_for_update().get(pk=self.pk)
            if not eleicao.pode_proclamar():
                raise ValidationError(_(
                    'A eleição ainda não pode ser proclamada: falta eleger '
                    'algum cargo, há rodada aberta ou ela já foi '
                    'proclamada.'))
            composicao = eleicao.composicao_eleita()
            if substituir is not None:
                mesa = substituir
                if mesa.legislatura_id != eleicao.legislatura.id:
                    raise ValidationError(_('A Mesa escolhida é de outra '
                                            'legislatura.'))
                mesa.composicaomesa_set.all().delete()
            else:
                mesa = MesaDiretora(
                    legislatura=eleicao.legislatura,
                    data_inicio=eleicao.data_inicio_mandato,
                    data_fim=eleicao.data_fim_mandato,
                    titulo=_('Mesa Diretora %(anos)s') % {
                        'anos': '-'.join(str(ano) for ano in sorted({
                            eleicao.data_inicio_mandato.year,
                            eleicao.data_fim_mandato.year}))},
                    descricao=_('Eleita na %(sessao)s.') % {
                        'sessao': eleicao.sessao_plenaria})
                mesa.full_clean()
                mesa.save()
            for cargo, parlamentar in composicao:
                integrante = ComposicaoMesa(mesa_diretora=mesa, cargo=cargo,
                                            parlamentar=parlamentar)
                integrante.full_clean()
                integrante.save()
            eleicao.mesa_diretora = mesa
            eleicao.situacao = SITUACAO_CHOICES.proclamada
            eleicao.data_proclamacao = timezone.now()
            eleicao.save()
        return mesa


class CandidaturaMesa(AbstractCandidatura):
    eleicao = models.ForeignKey(
        EleicaoMesa, on_delete=models.CASCADE, related_name='candidaturas',
        verbose_name=_('Eleição'))
    cargo = models.ForeignKey(
        CargoMesa, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name=_('Cargo'))

    class Meta(AbstractCandidatura.Meta):
        verbose_name = _('Candidatura à Mesa')
        verbose_name_plural = _('Candidaturas à Mesa')
        constraints = [
            models.UniqueConstraint(
                fields=['eleicao', 'numero'],
                name='sessao_candidaturamesa_unique_numero'),
        ]


class IntegranteCandidaturaMesa(AbstractIntegranteCandidatura):
    candidatura = models.ForeignKey(
        CandidaturaMesa, on_delete=models.CASCADE,
        related_name='integrantes', verbose_name=_('Chapa'))
    cargo = models.ForeignKey(
        CargoMesa, on_delete=models.PROTECT, verbose_name=_('Cargo'))

    class Meta(AbstractIntegranteCandidatura.Meta):
        verbose_name = _('Integrante de chapa da Mesa')
        verbose_name_plural = _('Integrantes de chapa da Mesa')
        constraints = [
            models.UniqueConstraint(
                fields=['candidatura', 'parlamentar'],
                name='sessao_integrantecandidaturamesa_unique_parlamentar'),
        ]


class RodadaMesa(AbstractRodada):
    eleicao = models.ForeignKey(
        EleicaoMesa, on_delete=models.CASCADE, related_name='rodadas',
        verbose_name=_('Eleição'))
    cargo = models.ForeignKey(
        CargoMesa, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name=_('Cargo'))
    vencedora = models.ForeignKey(
        CandidaturaMesa, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='rodadas_vencidas', verbose_name=_('Vencedora'))

    class Meta(AbstractRodada.Meta):
        verbose_name = _('Escrutínio da eleição da Mesa')
        verbose_name_plural = _('Escrutínios da eleição da Mesa')
        constraints = [
            models.UniqueConstraint(
                fields=['eleicao'], condition=Q(aberta=True),
                name='sessao_rodadamesa_unique_aberta'),
        ]


class ResultadoRodadaMesa(AbstractResultadoRodada):
    rodada = models.ForeignKey(
        RodadaMesa, on_delete=models.CASCADE, related_name='resultados',
        verbose_name=_('Escrutínio'))
    candidatura = models.ForeignKey(
        CandidaturaMesa, on_delete=models.CASCADE,
        related_name='resultados', verbose_name=_('Candidatura'))

    class Meta(AbstractResultadoRodada.Meta):
        verbose_name = _('Resultado de escrutínio da Mesa')
        verbose_name_plural = _('Resultados de escrutínio da Mesa')
        constraints = [
            models.UniqueConstraint(
                fields=['rodada', 'candidatura'],
                name='sessao_resultadorodadamesa_unique_candidatura'),
        ]


class VotoEleicaoMesa(AbstractVotoEleicao):
    rodada = models.ForeignKey(
        RodadaMesa, on_delete=models.CASCADE, related_name='votos',
        verbose_name=_('Escrutínio'))
    candidatura = models.ForeignKey(
        CandidaturaMesa, on_delete=models.CASCADE, null=True, blank=True,
        related_name='votos', verbose_name=_('Candidatura'),
        help_text=_('Vazia quando o voto é em branco.'))

    class Meta(AbstractVotoEleicao.Meta):
        verbose_name = _('Voto na eleição da Mesa')
        verbose_name_plural = _('Votos na eleição da Mesa')
        constraints = [
            models.UniqueConstraint(
                fields=['rodada', 'parlamentar'],
                name='sessao_votoeleicaomesa_unique_parlamentar'),
        ]

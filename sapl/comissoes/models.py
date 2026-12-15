from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import ugettext_lazy as _
from model_utils import Choices

from sapl.base.models import Autor
from sapl.eleicao.models import (SITUACAO_CHOICES, AbstractCandidatura,
                                 AbstractEleicao,
                                 AbstractIntegranteCandidatura,
                                 AbstractResultadoRodada, AbstractRodada,
                                 AbstractVotoEleicao)
from sapl.parlamentares.models import Legislatura, Parlamentar
from sapl.utils import (YES_NO_CHOICES, SaplGenericRelation,
                        restringe_tipos_de_arquivo_txt, texto_upload_path,
                        OverwriteStorage)


class TipoComissao(models.Model):
    NATUREZA_CHOICES = Choices(('T', 'temporaria', _('Temporária')),
                               ('P', 'permanente', _('Permanente')))
    nome = models.CharField(max_length=50, verbose_name=_('Nome'))
    natureza = models.CharField(
        max_length=1, verbose_name=_('Natureza'), choices=NATUREZA_CHOICES)
    sigla = models.CharField(max_length=10, verbose_name=_('Sigla'))
    dispositivo_regimental = models.CharField(
        max_length=50,
        blank=True,
        verbose_name=_('Dispositivo Regimental'))

    class Meta:
        verbose_name = _('Tipo de Comissão')
        verbose_name_plural = _('Tipos de Comissão')
        ordering = ('id',)

    def __str__(self):
        return self.nome


class Comissao(models.Model):
    tipo = models.ForeignKey(TipoComissao,
                             on_delete=models.PROTECT,
                             verbose_name=_('Tipo'))
    data_ultima_atualizacao = models.DateTimeField(
        blank=True, null=True, auto_now=True,
        verbose_name=_('Data da Última Atualização'))
    nome = models.CharField(max_length=100, verbose_name=_('Nome'))
    sigla = models.CharField(max_length=10, verbose_name=_('Sigla'))
    data_criacao = models.DateField(verbose_name=_('Data de Criação'))
    data_extincao = models.DateField(
        blank=True, null=True, verbose_name=_('Data de Extinção'))
    apelido_temp = models.CharField(
        max_length=100, blank=True, verbose_name=_('Apelido'))
    data_instalacao_temp = models.DateField(
        blank=True, null=True, verbose_name=_('Data Instalação'))
    data_final_prevista_temp = models.DateField(
        blank=True, null=True, verbose_name=_('Data Prevista Término'))
    data_prorrogada_temp = models.DateField(
        blank=True, null=True, verbose_name=_('Novo Prazo'))
    data_fim_comissao = models.DateField(
        blank=True, null=True, verbose_name=_('Data Término'))
    secretario = models.CharField(
        max_length=30, blank=True, verbose_name=_('Secretário'))
    telefone_reuniao = models.CharField(
        max_length=15, blank=True,
        verbose_name=_('Tel. Sala Reunião'))
    endereco_secretaria = models.CharField(
        max_length=100, blank=True,
        verbose_name=_('Endereço Secretaria'))
    telefone_secretaria = models.CharField(
        max_length=15, blank=True,
        verbose_name=_('Tel. Secretaria'))
    fax_secretaria = models.CharField(
        max_length=15, blank=True, verbose_name=_('Fax Secretaria'))
    agenda_reuniao = models.CharField(
        max_length=100, blank=True,
        verbose_name=_('Data/Hora Reunião'))
    local_reuniao = models.CharField(
        max_length=100, blank=True, verbose_name=_('Local Reunião'))
    finalidade = models.TextField(
        blank=True, verbose_name=_('Finalidade'))
    email = models.EmailField(max_length=100,
                              blank=True,
                              verbose_name=_('E-mail'))
    unidade_deliberativa = models.BooleanField(
        choices=YES_NO_CHOICES,
        verbose_name=_('Unidade Deliberativa'),
        default=False)
    ativa = models.BooleanField(
        default=False,
        choices=YES_NO_CHOICES,
        verbose_name=_('Comissão Ativa?'))
    autor = SaplGenericRelation(Autor,
                                related_query_name='comissao_set',
                                fields_search=(
                                    ('nome', '__icontains'),
                                    ('sigla', '__icontains')
                                ))

    class Meta:
        verbose_name = _('Comissão')
        verbose_name_plural = _('Comissões')
        ordering = ['nome']

    def __str__(self):
        return self.sigla + ' - ' + self.nome


class Periodo(models.Model):  # PeriodoCompComissao
    data_inicio = models.DateField(verbose_name=_('Data Início'))
    data_fim = models.DateField(
        blank=True, null=True, verbose_name=_('Data Fim'))

    class Meta:
        verbose_name = _('Período de composição de Comissão')
        verbose_name_plural = _('Períodos de composição de Comissão')
        ordering = ['-data_inicio', '-data_fim']

    def __str__(self):
        if self.data_inicio and self.data_fim:
            return '%s - %s' % (self.data_inicio.strftime("%d/%m/%Y"),
                                self.data_fim.strftime("%d/%m/%Y"))
        elif self.data_inicio and not self.data_fim:
            return '%s - ' % self.data_inicio.strftime("%d/%m/%Y")
        else:
            return '-'


class CargoComissao(models.Model):
    id_ordenacao = models.PositiveIntegerField(
        blank=True, null=True, verbose_name=_('Posição na Ordenação'),
    )
    nome = models.CharField(max_length=50, verbose_name=_('Nome do Cargo'))
    unico = models.BooleanField(
        choices=YES_NO_CHOICES, verbose_name=_('Cargo Único'), default=True
    )

    class Meta:
        verbose_name = _('Cargo de Comissão')
        verbose_name_plural = _('Cargos de Comissão')
        ordering = ['id_ordenacao']

    def __str__(self):
        return self.nome


class Composicao(models.Model):  # IGNORE
    comissao = models.ForeignKey(Comissao,
                                 on_delete=models.CASCADE,
                                 verbose_name=_('Comissão'))
    periodo = models.ForeignKey(Periodo,
                                on_delete=models.PROTECT,
                                verbose_name=_('Período'))

    class Meta:
        verbose_name = _('Composição de Comissão')
        verbose_name_plural = _('Composições de Comissão')
        ordering = ['periodo']

    def __str__(self):
        return '%s: %s' % (self.comissao.sigla, self.periodo)


class Participacao(models.Model):  # ComposicaoComissao
    composicao = models.ForeignKey(Composicao,
                                   related_name='participacao_set',
                                   on_delete=models.CASCADE,
                                   verbose_name=_('Composição'))
    parlamentar = models.ForeignKey(Parlamentar,
                                    on_delete=models.PROTECT,
                                    verbose_name='Parlamentar')
    cargo = models.ForeignKey(CargoComissao,
                              on_delete=models.PROTECT,
                              verbose_name='Cargo')
    titular = models.BooleanField(
        verbose_name=_('Titular'),
        default=False,
        choices=YES_NO_CHOICES)
    data_designacao = models.DateField(verbose_name=_('Data Designação'))
    data_desligamento = models.DateField(blank=True,
                                         null=True,
                                         verbose_name=_('Data Desligamento'))
    motivo_desligamento = models.TextField(
        blank=True, verbose_name=_('Motivo Desligamento'))
    observacao = models.TextField(
        blank=True, verbose_name=_('Observação'))

    class Meta:
        verbose_name = _('Participação em Comissão')
        verbose_name_plural = _('Participações em Comissão')
        ordering = ['-titular', 'cargo__id_ordenacao']

    def __str__(self):
        return '%s : %s' % (self.cargo, self.parlamentar)


def get_comissao_media_path(instance, subpath, filename):
    return './sapl/comissao/%s/%s/%s' % (instance.numero, subpath, filename)


def pauta_upload_path(instance, filename):

    return texto_upload_path(instance, filename, subpath='pauta', pk_first=True)


def ata_upload_path(instance, filename):
    return texto_upload_path(instance, filename, subpath='ata', pk_first=True)


def anexo_upload_path(instance, filename):
    return texto_upload_path(instance, filename, subpath='anexo', pk_first=True)


class Reuniao(models.Model):
    periodo = models. ForeignKey(
        Periodo,
        null=True,
        on_delete=models.PROTECT,
        verbose_name=_('Periodo da Composicão da Comissão'))
    comissao = models.ForeignKey(
        Comissao,
        on_delete=models.CASCADE,
        verbose_name=_('Comissão'))
    numero = models.PositiveIntegerField(verbose_name=_('Número'))
    nome = models.CharField(
        max_length=150, verbose_name=_('Nome da Reunião'))
    tema = models.CharField(
        max_length=150, blank=True, verbose_name=_('Tema da Reunião'))
    data = models.DateField(verbose_name=_('Data'))
    hora_inicio = models.TimeField(
        null=True,
        verbose_name=_('Horário de Início (hh:mm)'))
    hora_fim = models.TimeField(
        blank=True,
        null=True,
        verbose_name=_('Horário de Término (hh:mm)'))
    local_reuniao = models.CharField(
        max_length=100, blank=True, verbose_name=_('Local da Reunião'))
    observacao = models.TextField(
        blank=True, verbose_name=_('Observação'))
    url_audio = models.URLField(
        max_length=150, blank=True,
        verbose_name=_('URL do Arquivo de Áudio (Formatos MP3 / AAC)'))
    url_video = models.URLField(
        max_length=150, blank=True,
        verbose_name=_('URL do Arquivo de Vídeo (Formatos MP4 / FLV / WebM)'))
    upload_pauta = models.FileField(
        max_length=300,
        blank=True, null=True,
        upload_to=pauta_upload_path,
        verbose_name=_('Pauta da Reunião'),
        storage=OverwriteStorage(),
        validators=[restringe_tipos_de_arquivo_txt])
    upload_ata = models.FileField(
        max_length=300,
        blank=True, null=True,
        upload_to=ata_upload_path,
        verbose_name=_('Ata da Reunião'),
        storage=OverwriteStorage(),
        validators=[restringe_tipos_de_arquivo_txt])
    upload_anexo = models.FileField(
        max_length=300,
        blank=True, null=True,
        upload_to=anexo_upload_path,
        storage=OverwriteStorage(),
        verbose_name=_('Anexo da Reunião'))

    class Meta:
        verbose_name = _('Reunião de Comissão')
        verbose_name_plural = _('Reuniões de Comissão')
        ordering = ('-data', '-nome')

    def __str__(self):
        return self.nome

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

        return models.Model.save(self, force_insert=force_insert,
                                 force_update=force_update,
                                 using=using,
                                 update_fields=update_fields)


class DocumentoAcessorio(models.Model):
    reuniao = models.ForeignKey(Reuniao,
                                related_name='documentoacessorio_set',
                                on_delete=models.PROTECT)
    nome = models.CharField(max_length=50, verbose_name=_('Nome'))

    data = models.DateField(blank=True, null=True,
                            default=None, verbose_name=_('Data'))
    autor = models.CharField(
        max_length=200,  verbose_name=_('Autor'))
    ementa = models.TextField(blank=True, verbose_name=_('Ementa'))
    indexacao = models.TextField(blank=True)
    arquivo = models.FileField(
        max_length=300,
        blank=True,
        null=True,
        upload_to=anexo_upload_path,
        verbose_name=_('Texto Integral'),
        storage=OverwriteStorage(),
        validators=[restringe_tipos_de_arquivo_txt])

    data_ultima_atualizacao = models.DateTimeField(
        blank=True, null=True,
        auto_now=True,
        verbose_name=_('Data'))

    class Meta:
        verbose_name = _('Documento Acessório')
        verbose_name_plural = _('Documentos Acessórios')
        ordering = ('data', 'id')

    def __str__(self):
        return _('%(nome)s por %(autor)s') % {
            'nome': self.nome,
            'autor': self.autor}

    def delete(self, using=None, keep_parents=False):
        arquivo = self.arquivo
        result = super().delete(using=using, keep_parents=keep_parents)

        if arquivo:
            arquivo.delete(save=False)

        return result

    def save(self, force_insert=False, force_update=False, using=None,
             update_fields=None):

        if not self.pk and self.arquivo:
            arquivo = self.arquivo
            self.arquivo = None
            models.Model.save(self, force_insert=force_insert,
                              force_update=force_update,
                              using=using,
                              update_fields=update_fields)
            self.arquivo = arquivo

        return models.Model.save(self, force_insert=force_insert,
                                 force_update=force_update,
                                 using=using,
                                 update_fields=update_fields)


# =============================================================================
# Eleição dos cargos da comissão (Presidente, Vice etc.), numa reunião. As
# classes abstratas e a apuração estão em sapl.eleicao.

class EleicaoComissao(AbstractEleicao):
    reuniao = models.ForeignKey(
        Reuniao, on_delete=models.CASCADE,
        related_name='eleicaocomissao_set', verbose_name=_('Reunião'))

    cargo_model = CargoComissao

    class Meta(AbstractEleicao.Meta):
        verbose_name = _('Eleição da comissão')
        verbose_name_plural = _('Eleições da comissão')

    @property
    def data_referencia(self):
        return self.reuniao.data

    @property
    def legislatura(self):
        data = self.data_referencia
        return Legislatura.objects.filter(
            data_inicio__lte=data, data_fim__gte=data).first()

    def composicao(self):
        """A composição da comissão no período da reunião."""
        reuniao = self.reuniao
        qs = Composicao.objects.filter(comissao=reuniao.comissao)
        if reuniao.periodo_id:
            composicao = qs.filter(periodo=reuniao.periodo).first()
            if composicao:
                return composicao
        return qs.filter(periodo__data_inicio__lte=reuniao.data).filter(
            Q(periodo__data_fim__isnull=True) |
            Q(periodo__data_fim__gte=reuniao.data)
        ).order_by('-periodo__data_inicio').first()

    def participacoes(self):
        composicao = self.composicao()
        if composicao is None:
            return Participacao.objects.none()
        return composicao.participacao_set.filter(
            Q(data_desligamento__isnull=True) |
            Q(data_desligamento__gte=self.data_referencia)
        ).select_related('parlamentar', 'cargo')

    def parlamentares_aptos(self):
        """Quem compõe a comissão no período."""
        return Parlamentar.objects.filter(
            pk__in=self.participacoes().values('parlamentar')
        ).order_by('nome_parlamentar')

    def votantes_aptos(self):
        """
        Os titulares da comissão. Se a composição não marca titulares,
        votam todos os membros. A reunião não registra presença.
        """
        participacoes = self.participacoes()
        titulares = participacoes.filter(titular=True)
        base = titulares if titulares.exists() else participacoes
        return Parlamentar.objects.filter(
            pk__in=base.values('parlamentar')).order_by('nome_parlamentar')

    def numero_membros(self):
        return self.votantes_aptos().count()

    def votacao_aberta_no_local(self):
        if RodadaComissao.objects.filter(eleicao__reuniao=self.reuniao,
                                         aberta=True).exists():
            return _('Já há um escrutínio aberto nesta reunião.')
        return ''

    def bloquear_local(self):
        Reuniao.objects.select_for_update().get(pk=self.reuniao_id)

    def proclamar(self):
        """
        Grava os cargos eleitos na composição da comissão. Num cargo único
        já ocupado, quem o ocupava passa ao cargo anterior do eleito.
        """
        with transaction.atomic():
            eleicao = EleicaoComissao.objects.select_for_update().get(
                pk=self.pk)
            if not eleicao.pode_proclamar():
                raise ValidationError(_(
                    'A eleição ainda não pode ser proclamada: falta eleger '
                    'algum cargo, há rodada aberta ou ela já foi '
                    'proclamada.'))
            participacoes = {p.parlamentar_id: p
                             for p in eleicao.participacoes()}
            for cargo, parlamentar in eleicao.composicao_eleita():
                participacao = participacoes.get(parlamentar.pk)
                if participacao is None:
                    raise ValidationError(_(
                        '%(parlamentar)s não faz parte da composição da '
                        'comissão.') % {'parlamentar': parlamentar})
                if cargo.unico:
                    for outra in participacoes.values():
                        if (outra.pk != participacao.pk and
                                outra.cargo_id == cargo.pk):
                            outra.cargo = participacao.cargo
                            outra.save()
                participacao.cargo = cargo
                participacao.save()
            eleicao.situacao = SITUACAO_CHOICES.proclamada
            eleicao.data_proclamacao = timezone.now()
            eleicao.save()


class CandidaturaComissao(AbstractCandidatura):
    eleicao = models.ForeignKey(
        EleicaoComissao, on_delete=models.CASCADE,
        related_name='candidaturas', verbose_name=_('Eleição'))
    cargo = models.ForeignKey(
        CargoComissao, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name=_('Cargo'))

    class Meta(AbstractCandidatura.Meta):
        verbose_name = _('Candidatura em comissão')
        verbose_name_plural = _('Candidaturas em comissão')
        constraints = [
            models.UniqueConstraint(
                fields=['eleicao', 'numero'],
                name='comissoes_candidaturacomissao_unique_numero'),
        ]


class IntegranteCandidaturaComissao(AbstractIntegranteCandidatura):
    candidatura = models.ForeignKey(
        CandidaturaComissao, on_delete=models.CASCADE,
        related_name='integrantes', verbose_name=_('Chapa'))
    cargo = models.ForeignKey(
        CargoComissao, on_delete=models.PROTECT, verbose_name=_('Cargo'))

    class Meta(AbstractIntegranteCandidatura.Meta):
        verbose_name = _('Integrante de chapa em comissão')
        verbose_name_plural = _('Integrantes de chapa em comissão')
        constraints = [
            models.UniqueConstraint(
                fields=['candidatura', 'parlamentar'],
                name='comissoes_integrantecandidatura_unique_parlamentar'),
        ]


class RodadaComissao(AbstractRodada):
    eleicao = models.ForeignKey(
        EleicaoComissao, on_delete=models.CASCADE, related_name='rodadas',
        verbose_name=_('Eleição'))
    cargo = models.ForeignKey(
        CargoComissao, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name=_('Cargo'))
    vencedora = models.ForeignKey(
        CandidaturaComissao, on_delete=models.SET_NULL, null=True,
        blank=True, related_name='rodadas_vencidas',
        verbose_name=_('Vencedora'))

    class Meta(AbstractRodada.Meta):
        verbose_name = _('Escrutínio da eleição da comissão')
        verbose_name_plural = _('Escrutínios da eleição da comissão')
        constraints = [
            models.UniqueConstraint(
                fields=['eleicao'], condition=Q(aberta=True),
                name='comissoes_rodadacomissao_unique_aberta'),
        ]


class ResultadoRodadaComissao(AbstractResultadoRodada):
    rodada = models.ForeignKey(
        RodadaComissao, on_delete=models.CASCADE,
        related_name='resultados', verbose_name=_('Escrutínio'))
    candidatura = models.ForeignKey(
        CandidaturaComissao, on_delete=models.CASCADE,
        related_name='resultados', verbose_name=_('Candidatura'))

    class Meta(AbstractResultadoRodada.Meta):
        verbose_name = _('Resultado de escrutínio da comissão')
        verbose_name_plural = _('Resultados de escrutínio da comissão')
        constraints = [
            models.UniqueConstraint(
                fields=['rodada', 'candidatura'],
                name='comissoes_resultadorodada_unique_candidatura'),
        ]


class VotoEleicaoComissao(AbstractVotoEleicao):
    rodada = models.ForeignKey(
        RodadaComissao, on_delete=models.CASCADE, related_name='votos',
        verbose_name=_('Escrutínio'))
    candidatura = models.ForeignKey(
        CandidaturaComissao, on_delete=models.CASCADE, null=True,
        blank=True, related_name='votos', verbose_name=_('Candidatura'),
        help_text=_('Vazia quando o voto é em branco.'))

    class Meta(AbstractVotoEleicao.Meta):
        verbose_name = _('Voto na eleição da comissão')
        verbose_name_plural = _('Votos na eleição da comissão')
        constraints = [
            models.UniqueConstraint(
                fields=['rodada', 'parlamentar'],
                name='comissoes_votoeleicaocomissao_unique_parlamentar'),
        ]

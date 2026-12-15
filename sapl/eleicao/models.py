"""
Classes abstratas da eleição. Os models concretos estão em
``sapl.sessao.models`` (Mesa) e ``sapl.comissoes.models`` (comissão). Cada
concreto acrescenta as chaves que mudam de um lugar para o outro (sessão ou
reunião, ``CargoMesa`` ou ``CargoComissao``) e implementa os ganchos
marcados com ``NotImplementedError``.

Os nomes reversos são os mesmos nos dois conjuntos (``candidaturas``,
``integrantes``, ``rodadas``, ``resultados``, ``votos``), e é com eles que
os métodos daqui trabalham.
"""
from django.db import models
from django.db.models import Max
from django.utils.translation import ugettext_lazy as _
from model_utils import Choices

from sapl.eleicao import apuracao
from sapl.parlamentares.models import Mandato, Parlamentar
from sapl.utils import YES_NO_CHOICES, get_settings_auth_user_model


MODALIDADE_CHOICES = Choices(
    (1, 'chapa', _('Chapa completa')),
    (2, 'cargo', _('Cargo a cargo')),
)

TIPO_VOTACAO_CHOICES = Choices(
    (1, 'nominal', _('Nominal')),
    (2, 'secreta', _('Secreta, por cédula')),
    (3, 'aclamacao', _('Aclamação')),
)

MAIORIA_CHOICES = Choices(
    (apuracao.MAIORIA_ABSOLUTA_MEMBROS, 'absoluta_membros',
     _('Absoluta dos membros no 1º escrutínio; simples no 2º, entre os '
       'dois mais votados')),
    (apuracao.MAIORIA_ABSOLUTA_VOTANTES, 'absoluta_votantes',
     _('Absoluta dos votantes no 1º escrutínio; simples no 2º, entre os '
       'dois mais votados')),
    (apuracao.MAIORIA_SIMPLES, 'simples',
     _('Simples, em escrutínio único')),
)

DESEMPATE_CHOICES = Choices(
    (1, 'idade', _('O mais idoso')),
    (2, 'legislaturas',
     _('O de mais legislaturas; persistindo o empate, o mais idoso')),
    (3, 'votacao',
     _('O mais votado na eleição municipal; persistindo o empate, o mais '
       'idoso')),
)

SITUACAO_CHOICES = Choices(
    (1, 'andamento', _('Em andamento')),
    (2, 'proclamada', _('Proclamada')),
)


class AbstractEleicao(models.Model):
    titulo = models.CharField(max_length=200, verbose_name=_('Título'))
    modalidade = models.PositiveSmallIntegerField(
        choices=MODALIDADE_CHOICES, default=MODALIDADE_CHOICES.chapa,
        verbose_name=_('Modalidade'))
    tipo_votacao = models.PositiveSmallIntegerField(
        choices=TIPO_VOTACAO_CHOICES, default=TIPO_VOTACAO_CHOICES.nominal,
        verbose_name=_('Tipo de votação'))
    maioria_exigida = models.PositiveSmallIntegerField(
        choices=MAIORIA_CHOICES, default=MAIORIA_CHOICES.absoluta_membros,
        verbose_name=_('Maioria exigida'))
    criterio_desempate = models.PositiveSmallIntegerField(
        choices=DESEMPATE_CHOICES, default=DESEMPATE_CHOICES.idade,
        verbose_name=_('Critério de desempate'))
    permite_mais_de_um_cargo = models.BooleanField(
        default=False, choices=YES_NO_CHOICES,
        verbose_name=_('Permitir candidatura a mais de um cargo?'),
        help_text=_('Por padrão, cada parlamentar entra em uma só '
                    'candidatura. Marque se o regimento permite concorrer '
                    'a mais de um cargo.'))
    data_inicio_mandato = models.DateField(
        verbose_name=_('Início do mandato'))
    data_fim_mandato = models.DateField(verbose_name=_('Fim do mandato'))
    situacao = models.PositiveSmallIntegerField(
        choices=SITUACAO_CHOICES, default=SITUACAO_CHOICES.andamento,
        verbose_name=_('Situação'))
    data_proclamacao = models.DateTimeField(
        null=True, blank=True, verbose_name=_('Proclamação'))
    observacao = models.TextField(blank=True, verbose_name=_('Observação'))

    # Model dos cargos: CargoMesa ou CargoComissao.
    cargo_model = None

    class Meta:
        abstract = True
        ordering = ('-id',)

    def __str__(self):
        return self.titulo

    # ------------------------------------------------------------------
    # Ganchos de cada model concreto

    @property
    def legislatura(self):
        raise NotImplementedError

    @property
    def data_referencia(self):
        """Data em que a eleição acontece."""
        raise NotImplementedError

    def parlamentares_aptos(self):
        """Quem pode ser candidato."""
        raise NotImplementedError

    def votantes_aptos(self):
        """Quem pode votar agora."""
        raise NotImplementedError

    def numero_membros(self):
        """Base da maioria absoluta dos membros."""
        raise NotImplementedError

    def votacao_aberta_no_local(self):
        """Mensagem se a sessão (ou reunião) já tem votação aberta."""
        raise NotImplementedError

    def bloquear_local(self):
        """Trava a linha da sessão (ou reunião) até o fim da transação."""
        raise NotImplementedError

    # ------------------------------------------------------------------

    @property
    def proclamada(self):
        return self.situacao == SITUACAO_CHOICES.proclamada

    @property
    def por_chapa(self):
        return self.modalidade == MODALIDADE_CHOICES.chapa

    @property
    def nominal(self):
        return self.tipo_votacao == TIPO_VOTACAO_CHOICES.nominal

    @property
    def secreta(self):
        return self.tipo_votacao == TIPO_VOTACAO_CHOICES.secreta

    @property
    def por_aclamacao(self):
        return self.tipo_votacao == TIPO_VOTACAO_CHOICES.aclamacao

    def cargos(self):
        """Cargos em disputa, na ordem dos cargos. Na chapa, ``[None]``."""
        if self.por_chapa:
            return [None]
        ids = self.candidaturas.filter(cargo__isnull=False).values_list(
            'cargo_id', flat=True)
        return list(self.cargo_model.objects.filter(id__in=ids).order_by(
            'id_ordenacao', 'id'))

    def rodada_aberta(self):
        return self.rodadas.filter(aberta=True).first()

    def rodadas_do_cargo(self, cargo):
        if cargo is None:
            qs = self.rodadas.filter(cargo__isnull=True)
        else:
            qs = self.rodadas.filter(cargo=cargo)
        return qs.order_by('numero', 'id')

    def eleita(self, cargo):
        """A candidatura eleita no cargo (ou a chapa eleita), ou None."""
        rodada = self.rodadas_do_cargo(cargo).filter(
            aberta=False, vencedora__isnull=False).last()
        return rodada.vencedora if rodada else None

    def parlamentares_eleitos(self, exceto_cargo=None):
        """Ids dos já eleitos nos outros cargos (cargo a cargo)."""
        ids = set()
        for cargo in self.cargos():
            if cargo is None or cargo == exceto_cargo:
                continue
            eleita = self.eleita(cargo)
            if eleita and eleita.parlamentar_id:
                ids.add(eleita.parlamentar_id)
        return ids

    def candidaturas_do_cargo(self, cargo):
        """
        Quem concorre no cargo. Quem já foi eleito para outro cargo não
        concorre, mesmo com a opção de candidatura a mais de um cargo.
        """
        if cargo is None:
            qs = self.candidaturas.all()
        else:
            qs = self.candidaturas.filter(cargo=cargo)
            eleitos = self.parlamentares_eleitos(exceto_cargo=cargo)
            if eleitos:
                qs = qs.exclude(parlamentar_id__in=eleitos)
        return qs.select_related('parlamentar').order_by('numero')

    def proxima_rodada(self, cargo):
        """
        ``(número, candidaturas)`` da próxima rodada do cargo, ou ``None``
        quando já há eleita, uma rodada aberta ou um empate que só quem
        preside resolve.
        """
        rodadas = list(self.rodadas_do_cargo(cargo))
        if any(r.aberta for r in rodadas):
            return None
        if any(r.vencedora_id for r in rodadas):
            return None
        if not rodadas:
            candidaturas = list(self.candidaturas_do_cargo(cargo))
            return (1, candidaturas) if candidaturas else None
        ultima = rodadas[-1]
        resultado = ultima.apurar()
        if ultima.numero == 1 and resultado.segundo_escrutinio:
            return (2, resultado.segundo_escrutinio)
        return None

    def empate_pendente(self, cargo):
        """A última rodada encerrada do cargo, se terminou num empate que o
        critério não resolveu e ainda não tem vencedora."""
        rodada = self.rodadas_do_cargo(cargo).filter(aberta=False).last()
        if rodada and not rodada.vencedora_id and rodada.apurar().empate:
            return rodada
        return None

    def situacao_cargos(self):
        """Um item por cargo em disputa, para a tela da eleição."""
        itens = []
        for cargo in self.cargos():
            rodadas = list(self.rodadas_do_cargo(cargo).select_related(
                'vencedora__parlamentar'))
            disputa = list(self.candidaturas_do_cargo(cargo))
            fora = [] if cargo is None else [
                c for c in self.candidaturas.filter(cargo=cargo)
                .select_related('parlamentar').order_by('numero')
                if c not in disputa]
            itens.append({
                'cargo': cargo,
                'rodadas': rodadas,
                'eleita': self.eleita(cargo),
                'aberta': next((r for r in rodadas if r.aberta), None),
                'proxima': self.proxima_rodada(cargo),
                'empate': self.empate_pendente(cargo),
                'candidaturas': disputa,
                # Inscritas no cargo que já venceram outro.
                'fora_da_disputa': fora,
            })
        return itens

    def composicao_eleita(self):
        """Lista de ``(cargo, parlamentar)`` que a proclamação grava."""
        if self.por_chapa:
            chapa = self.eleita(None)
            if not chapa:
                return []
            return [(i.cargo, i.parlamentar) for i in
                    chapa.integrantes.select_related(
                        'cargo', 'parlamentar').order_by(
                        'cargo__id_ordenacao', 'cargo_id')]
        composicao = []
        for cargo in self.cargos():
            eleita = self.eleita(cargo)
            if eleita and eleita.parlamentar_id:
                composicao.append((cargo, eleita.parlamentar))
        return composicao

    def pode_proclamar(self):
        cargos = self.cargos()
        return (not self.proclamada and not self.rodada_aberta() and
                bool(cargos) and all(self.eleita(c) for c in cargos))

    # ------------------------------------------------------------------
    # Desempate

    def chave_desempate(self, candidatura):
        """
        Chave do critério de desempate: o menor valor vence, e ``None`` é
        "não se sabe". Na chapa, vale o integrante do cargo mais alto (em
        geral, o candidato a Presidente).
        """
        parlamentar = candidatura.parlamentar_referencia()
        if parlamentar is None:
            return (None,)
        nascimento = parlamentar.data_nascimento
        if self.criterio_desempate == DESEMPATE_CHOICES.legislaturas:
            legislaturas = Mandato.objects.filter(
                parlamentar=parlamentar).values(
                'legislatura').distinct().count()
            return (-legislaturas, nascimento)
        if self.criterio_desempate == DESEMPATE_CHOICES.votacao:
            votos = Mandato.objects.filter(
                parlamentar=parlamentar,
                legislatura=self.legislatura).aggregate(
                Max('votos_recebidos'))['votos_recebidos__max']
            return (-(votos or 0), nascimento)
        return (nascimento,)

    def apurar(self, numero, votos, membros, votantes):
        return apuracao.apurar(
            numero=numero, maioria=self.maioria_exigida, votos=votos,
            membros=membros, votantes=votantes, chave=self.chave_desempate,
            criterio=self.get_criterio_desempate_display(),
            rotulo=lambda c: c.rotulo)


class AbstractCandidatura(models.Model):
    numero = models.PositiveIntegerField(verbose_name=_('Número na cédula'))
    nome = models.CharField(
        max_length=200, blank=True, verbose_name=_('Nome'),
        help_text=_('Nome da chapa. No cargo a cargo, se ficar vazio, vale o '
                    'nome do parlamentar.'))
    parlamentar = models.ForeignKey(
        Parlamentar, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name=_('Candidato'))

    class Meta:
        abstract = True
        ordering = ('numero',)

    def __str__(self):
        return '%s - %s' % (self.numero, self.rotulo)

    @property
    def rotulo(self):
        if self.nome:
            return self.nome
        if self.parlamentar_id:
            return self.parlamentar.nome_parlamentar
        return str(self.numero)

    def parlamentar_referencia(self):
        if self.parlamentar_id:
            return self.parlamentar
        integrante = self.integrantes.select_related('parlamentar').order_by(
            'cargo__id_ordenacao', 'cargo_id').first()
        return integrante.parlamentar if integrante else None

    def parlamentares(self):
        if self.parlamentar_id:
            return [self.parlamentar]
        return [i.parlamentar for i in self.integrantes.select_related(
            'parlamentar')]


class AbstractIntegranteCandidatura(models.Model):
    parlamentar = models.ForeignKey(
        Parlamentar, on_delete=models.PROTECT, verbose_name=_('Parlamentar'))

    class Meta:
        abstract = True
        ordering = ('cargo__id_ordenacao', 'cargo_id')

    def __str__(self):
        return '%s: %s' % (self.cargo, self.parlamentar)


class AbstractRodada(models.Model):
    numero = models.PositiveSmallIntegerField(
        default=1, verbose_name=_('Escrutínio'))
    aberta = models.BooleanField(default=True, verbose_name=_('Aberta?'))
    aclamacao = models.BooleanField(
        default=False, verbose_name=_('Por aclamação?'))
    data_hora_abertura = models.DateTimeField(
        auto_now_add=True, verbose_name=_('Abertura'))
    data_hora_encerramento = models.DateTimeField(
        null=True, blank=True, verbose_name=_('Encerramento'))
    votos_brancos = models.PositiveIntegerField(
        default=0, verbose_name=_('Votos em branco'))
    votos_nulos = models.PositiveIntegerField(
        default=0, verbose_name=_('Votos nulos'))
    votantes = models.PositiveIntegerField(
        default=0, verbose_name=_('Votantes'))
    membros = models.PositiveIntegerField(
        null=True, blank=True, verbose_name=_('Membros'),
        help_text=_('Base da maioria absoluta dos membros, gravada no '
                    'encerramento.'))
    desempate_aplicado = models.CharField(
        max_length=300, blank=True, verbose_name=_('Desempate aplicado'))
    resultado = models.CharField(
        max_length=500, blank=True, verbose_name=_('Resultado'))

    class Meta:
        abstract = True
        ordering = ('id',)

    def __str__(self):
        return self.descricao

    @property
    def descricao(self):
        texto = _('%(numero)sº escrutínio') % {'numero': self.numero}
        if self.cargo_id:
            texto = '%s - %s' % (texto, self.cargo)
        return texto

    def resultados_ordenados(self):
        return self.resultados.select_related(
            'candidatura__parlamentar').order_by('-votos',
                                                 'candidatura__numero')

    def participantes(self):
        return [r.candidatura for r in self.resultados.select_related(
            'candidatura__parlamentar').order_by('candidatura__numero')]

    def apurar(self):
        votos = [(r.candidatura, r.votos) for r in
                 self.resultados.select_related('candidatura__parlamentar')]
        return self.eleicao.apurar(self.numero, votos, self.membros,
                                   self.votantes)


class AbstractResultadoRodada(models.Model):
    votos = models.PositiveIntegerField(default=0, verbose_name=_('Votos'))

    class Meta:
        abstract = True
        ordering = ('-votos', 'candidatura__numero')

    def __str__(self):
        return '%s: %s' % (self.candidatura, self.votos)


class AbstractVotoEleicao(models.Model):
    """
    O voto nominal de um parlamentar. Na votação secreta por cédula não há
    voto individual: o operador lança só a contagem.
    """
    parlamentar = models.ForeignKey(
        Parlamentar, on_delete=models.PROTECT, verbose_name=_('Parlamentar'))
    user = models.ForeignKey(
        get_settings_auth_user_model(), on_delete=models.PROTECT,
        null=True, blank=True)
    ip = models.CharField(verbose_name=_('IP'), max_length=60, blank=True,
                          default='')
    data_hora = models.DateTimeField(
        verbose_name=_('Data/Hora'), auto_now=True, blank=True, null=True)

    class Meta:
        abstract = True
        ordering = ('parlamentar__nome_parlamentar',)

    def __str__(self):
        return '%s: %s' % (self.parlamentar, self.voto_rotulo)

    @property
    def voto_rotulo(self):
        if self.candidatura_id:
            return self.candidatura.rotulo
        return str(_('Em branco'))

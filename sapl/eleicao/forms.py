"""
Formulários comuns da eleição. Os concretos (Mesa e comissão) só dizem o
model no ``Meta``.
"""
import datetime

from crispy_forms.layout import Fieldset
from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils.translation import ugettext_lazy as _

from sapl.crispy_layout_mixin import SaplFormHelper, SaplFormLayout, to_row
from sapl.eleicao import servicos


def fim_de_mandato_padrao(inicio, legislatura):
    """Dois anos a partir do início, sem passar do fim da legislatura."""
    try:
        fim = inicio.replace(year=inicio.year + 2)
    except ValueError:  # 29 de fevereiro
        fim = inicio.replace(year=inicio.year + 2, day=28)
    fim -= datetime.timedelta(days=1)
    return min(fim, legislatura.data_fim)


class EleicaoFormBase(forms.ModelForm):
    # Depois da primeira rodada, as regras da eleição não mudam mais.
    TRAVADOS = ('modalidade', 'tipo_votacao', 'maioria_exigida',
                'criterio_desempate', 'permite_mais_de_um_cargo')

    class Meta:
        fields = ['titulo', 'modalidade', 'tipo_votacao', 'maioria_exigida',
                  'criterio_desempate', 'permite_mais_de_um_cargo',
                  'data_inicio_mandato', 'data_fim_mandato', 'observacao']
        widgets = {
            'data_inicio_mandato': forms.DateInput(format='%d/%m/%Y'),
            'data_fim_mandato': forms.DateInput(format='%d/%m/%Y'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['observacao'].widget.attrs['rows'] = 3
        if self.instance.pk and self.instance.rodadas.exists():
            for nome in self.TRAVADOS:
                self.fields[nome].disabled = True
                self.fields[nome].help_text = _(
                    'A votação já começou: este campo não muda mais.')
        self.helper = SaplFormHelper()
        self.helper.layout = SaplFormLayout(
            Fieldset(_('Eleição'),
                     to_row([('titulo', 12)]),
                     to_row([('modalidade', 4), ('tipo_votacao', 4),
                             ('permite_mais_de_um_cargo', 4)]),
                     to_row([('maioria_exigida', 6),
                             ('criterio_desempate', 6)]),
                     to_row([('data_inicio_mandato', 6),
                             ('data_fim_mandato', 6)]),
                     to_row([('observacao', 12)])))

    def clean(self):
        cleaned_data = super().clean()
        inicio = cleaned_data.get('data_inicio_mandato')
        fim = cleaned_data.get('data_fim_mandato')
        if inicio and fim and fim < inicio:
            raise ValidationError(_('O fim do mandato não pode ser anterior '
                                    'ao início.'))
        if (self.instance.pk and 'modalidade' in self.changed_data and
                self.instance.candidaturas.exists()):
            raise ValidationError(_('A modalidade não muda depois que há '
                                    'candidaturas. Apague-as antes.'))
        return cleaned_data


class CandidaturaFormBase(forms.ModelForm):
    """
    Na chapa, um campo de parlamentar por cargo. No cargo a cargo, o cargo e
    o candidato. As regras de candidatura estão em
    ``servicos.conflitos_de_candidatura``.
    """

    class Meta:
        fields = ['numero', 'nome', 'cargo', 'parlamentar']

    def __init__(self, *args, eleicao=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.eleicao = eleicao if eleicao is not None else \
            self.instance.eleicao
        aptos = self.eleicao.parlamentares_aptos()
        cargos = self.eleicao.cargo_model.objects.order_by(
            'id_ordenacao', 'id')
        self.campos_integrantes = []

        if self.eleicao.por_chapa:
            del self.fields['cargo']
            del self.fields['parlamentar']
            self.fields['nome'].required = True
            self.fields['nome'].label = _('Nome da chapa')
            self.fields['nome'].help_text = ''
            atuais = {}
            if self.instance.pk:
                atuais = {i.cargo_id: i.parlamentar_id
                          for i in self.instance.integrantes.all()}
            for cargo in cargos:
                nome = 'integrante_%s' % cargo.pk
                self.fields[nome] = forms.ModelChoiceField(
                    queryset=aptos, required=False, label=str(cargo),
                    initial=atuais.get(cargo.pk))
                self.campos_integrantes.append((nome, cargo))
            linhas = [to_row([('numero', 3), ('nome', 9)])]
            linhas += [to_row([(nome, 12)])
                       for nome, _cargo in self.campos_integrantes]
        else:
            self.fields['cargo'].queryset = cargos
            self.fields['cargo'].required = True
            self.fields['parlamentar'].queryset = aptos
            self.fields['parlamentar'].required = True
            linhas = [to_row([('numero', 3), ('cargo', 9)]),
                      to_row([('parlamentar', 6), ('nome', 6)])]

        if not self.instance.pk:
            maior = self.eleicao.candidaturas.aggregate(
                Max('numero'))['numero__max'] or 0
            self.fields['numero'].initial = maior + 1

        self.helper = SaplFormHelper()
        self.helper.layout = SaplFormLayout(
            Fieldset(_('Chapa') if self.eleicao.por_chapa
                     else _('Candidatura'), *linhas))

    def pares(self, cleaned_data):
        """``(cargo, parlamentar)`` da candidatura."""
        if self.eleicao.por_chapa:
            return [(cargo, cleaned_data[nome])
                    for nome, cargo in self.campos_integrantes
                    if cleaned_data.get(nome)]
        parlamentar = cleaned_data.get('parlamentar')
        return [(cleaned_data.get('cargo'), parlamentar)] \
            if parlamentar else []

    def clean(self):
        cleaned_data = super().clean()
        if self.errors:
            return cleaned_data

        bloqueio = servicos.candidaturas_bloqueadas(
            self.eleicao, cleaned_data.get('cargo'))
        if bloqueio:
            raise ValidationError(bloqueio)

        numero = cleaned_data.get('numero')
        repetido = self.eleicao.candidaturas.filter(numero=numero)
        if self.instance.pk:
            repetido = repetido.exclude(pk=self.instance.pk)
        if repetido.exists():
            raise ValidationError(_('Já há uma candidatura com o número '
                                    '%(numero)s.') % {'numero': numero})

        pares = self.pares(cleaned_data)
        if self.eleicao.por_chapa and not pares:
            raise ValidationError(_('Indique ao menos um integrante da '
                                    'chapa.'))
        erros = servicos.conflitos_de_candidatura(
            self.eleicao, pares, self.instance)
        if erros:
            raise ValidationError(erros)
        return cleaned_data

    def save(self, commit=True):
        with transaction.atomic():
            candidatura = super().save(commit=False)
            candidatura.eleicao = self.eleicao
            candidatura.save()
            if self.eleicao.por_chapa:
                candidatura.integrantes.all().delete()
                for cargo, parlamentar in self.pares(self.cleaned_data):
                    candidatura.integrantes.create(cargo=cargo,
                                                   parlamentar=parlamentar)
        return candidatura


class VotosNominaisForm(forms.Form):
    """O operador lança ou corrige os votos nominais da rodada."""
    NAO_VOTOU = ''
    BRANCO = 'branco'

    def __init__(self, *args, rodada, **kwargs):
        super().__init__(*args, **kwargs)
        self.rodada = rodada
        escolhas = [(self.NAO_VOTOU, _('Não votou')),
                    (self.BRANCO, _('Em branco'))]
        escolhas += [(str(c.pk), str(c)) for c in rodada.participantes()]
        votos = {v.parlamentar_id: v for v in rodada.votos.all()}
        self.parlamentares = list(rodada.eleicao.votantes_aptos())
        for parlamentar in self.parlamentares:
            voto = votos.get(parlamentar.pk)
            if voto is None:
                inicial = self.NAO_VOTOU
            elif voto.candidatura_id:
                inicial = str(voto.candidatura_id)
            else:
                inicial = self.BRANCO
            self.fields['voto_%s' % parlamentar.pk] = forms.ChoiceField(
                choices=escolhas, required=False, initial=inicial,
                label=parlamentar.nome_parlamentar)

    def votos(self):
        """``(parlamentar, escolha)``, com a escolha já como candidatura,
        ``None`` (branco) ou ``False`` (não votou)."""
        candidaturas = {str(c.pk): c for c in self.rodada.participantes()}
        for parlamentar in self.parlamentares:
            valor = self.cleaned_data.get('voto_%s' % parlamentar.pk, '')
            if valor == self.NAO_VOTOU:
                yield parlamentar, False
            elif valor == self.BRANCO:
                yield parlamentar, None
            else:
                yield parlamentar, candidaturas[valor]

    def campos(self):
        return [(parlamentar, self['voto_%s' % parlamentar.pk])
                for parlamentar in self.parlamentares]


class ContagemForm(forms.Form):
    """Votação secreta: a contagem das cédulas feita pela Mesa."""
    votos_brancos = forms.IntegerField(min_value=0, label=_('Em branco'))
    votos_nulos = forms.IntegerField(min_value=0, label=_('Nulos'))
    votantes = forms.IntegerField(
        min_value=0, label=_('Votantes'),
        help_text=_('Quantos parlamentares votaram. Tem de bater com a soma '
                    'dos votos.'))

    def __init__(self, *args, rodada, **kwargs):
        super().__init__(*args, **kwargs)
        self.rodada = rodada
        self.resultados = list(rodada.resultados.select_related(
            'candidatura__parlamentar').order_by('candidatura__numero'))
        for resultado in self.resultados:
            self.fields['candidatura_%s' % resultado.candidatura_id] = \
                forms.IntegerField(min_value=0, initial=resultado.votos,
                                   label=str(resultado.candidatura))
        self.fields['votos_brancos'].initial = rodada.votos_brancos
        self.fields['votos_nulos'].initial = rodada.votos_nulos
        self.fields['votantes'].initial = (
            rodada.votantes or rodada.eleicao.votantes_aptos().count())
        linhas = [to_row([('candidatura_%s' % r.candidatura_id, 12)])
                  for r in self.resultados]
        linhas.append(to_row([('votos_brancos', 4), ('votos_nulos', 4),
                              ('votantes', 4)]))
        self.helper = SaplFormHelper()
        self.helper.layout = SaplFormLayout(
            Fieldset(_('Contagem das cédulas'), *linhas),
            save_label=_('Gravar contagem'))

    def votos_por_candidatura(self):
        return {r.candidatura_id:
                self.cleaned_data['candidatura_%s' % r.candidatura_id]
                for r in self.resultados}


class EncerrarRodadaForm(forms.Form):
    membros = forms.IntegerField(
        min_value=0, label=_('Membros'),
        help_text=_('Base da maioria absoluta dos membros. Vem dos mandatos '
                    'titulares; corrija se o regimento contar diferente.'))

    def __init__(self, *args, rodada, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['membros'].initial = rodada.eleicao.numero_membros()
        self.helper = SaplFormHelper()
        self.helper.layout = SaplFormLayout(
            Fieldset(_('Encerrar e apurar'), to_row([('membros', 4)])),
            save_label=_('Encerrar e apurar'))


class DesempateForm(forms.Form):
    candidatura = forms.ChoiceField(label=_('Vencedora'))

    def __init__(self, *args, rodada, **kwargs):
        super().__init__(*args, **kwargs)
        self.empatadas = {str(c.pk): c for c in rodada.apurar().empate}
        self.fields['candidatura'].choices = [
            (pk, str(c)) for pk, c in self.empatadas.items()]
        self.helper = SaplFormHelper()
        self.helper.layout = SaplFormLayout(
            Fieldset(_('Decisão de quem preside'),
                     to_row([('candidatura', 12)])),
            save_label=_('Gravar decisão'))

    def escolhida(self):
        return self.empatadas[self.cleaned_data['candidatura']]


class ProclamarForm(forms.Form):
    """Na Mesa, a opção de trocar a composição de uma Mesa já cadastrada."""

    def __init__(self, *args, mesas=None, **kwargs):
        super().__init__(*args, **kwargs)
        if mesas is not None and mesas.exists():
            self.fields['substituir'] = forms.ModelChoiceField(
                queryset=mesas, required=False,
                empty_label=_('Não. Criar uma Mesa nova'),
                label=_('Substituir a composição de uma Mesa já cadastrada '
                        'no período?'))
        self.helper = SaplFormHelper()
        campos = [to_row([('substituir', 12)])] \
            if 'substituir' in self.fields else []
        self.helper.layout = SaplFormLayout(
            Fieldset(_('Proclamação'), *campos),
            save_label=_('Proclamar'))

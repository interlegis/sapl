import copy
import logging

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist
from django.db.models import Q
from django.urls import reverse
from drfautoapi.drfautoapi import DrfAutoApiSerializerMixin
from image_cropping.utils import get_backend
from rest_framework import serializers
from rest_framework.fields import SerializerMethodField

from sapl.base.models import Autor, CasaLegislativa, Metadata
from sapl.compilacao.models import Dispositivo
from sapl.compilacao.ordem import chave_entre
from sapl.parlamentares.models import Parlamentar, Mandato, Legislatura
from sapl.parlamentares.models import (ComposicaoMesa, Legislatura, Mandato,
                                      MesaDiretora, Parlamentar)
from sapl.sessao.models import ExpedienteMateria, OrdemDia, SessaoPlenaria


class SaplSerializerMixin(DrfAutoApiSerializerMixin):
    link_detail_backend = serializers.SerializerMethodField()
    metadata = SerializerMethodField()

    class Meta(DrfAutoApiSerializerMixin.Meta):
        fields = '__all__'

    @classmethod
    def get_hidden_fields(cls, request):
        """
        Nos models com registro de auditoria (campo `ip`), `ip` e `user`
        identificam quem fez a operação e de onde. Só aparecem para quem
        pode alterar o model.
        """
        hidden = super().get_hidden_fields(request)

        model = getattr(cls.Meta, 'model', None)
        if model is None:
            return hidden

        campos = {f.name for f in model._meta.concrete_fields}
        if 'ip' not in campos:
            return hidden

        user = getattr(request, 'user', None)
        perm = f'{model._meta.app_label}.change_{model._meta.model_name}'
        if not (user and user.has_perm(perm)):
            hidden |= {'ip', 'user'} & campos
        return hidden

    def get_metadata(self, obj) -> dict:
        """
        Numa listagem, busca de uma vez os metadados de todos os objetos da
        lista, em vez de uma query por objeto. O resultado fica no contexto
        do serializer raiz, compartilhado por toda a resposta.
        """
        content_type = ContentType.objects.get_for_model(obj._meta.model)
        cache = self.context.setdefault('_sapl_metadata', {}).setdefault(
            content_type.id, {})

        if obj.pk not in cache:
            pks = {obj.pk}
            if isinstance(self.parent, serializers.ListSerializer) and \
                    self.parent.instance is not None:
                pks |= {o.pk for o in self.parent.instance
                        if o.pk not in cache}

            encontrados = dict(Metadata.objects.filter(
                content_type=content_type, object_id__in=pks
            ).values_list('object_id', 'metadata'))
            for pk in pks:
                cache[pk] = encontrados.get(pk, {})

        return cache[obj.pk]

    def get_link_detail_backend(self, obj) -> str:
        try:
            return reverse(f'{self.Meta.model._meta.app_config.name}:{self.Meta.model._meta.model_name}_detail',
                           kwargs={'pk': obj.pk})
        except:
            return ''


class ChoiceSerializer(serializers.Serializer):
    value = serializers.SerializerMethodField()
    text = serializers.SerializerMethodField()

    def get_text(self, obj):
        return obj[1]

    def get_value(self, obj):
        return obj[0]


class ModelChoiceSerializer(ChoiceSerializer):

    def get_text(self, obj):
        return str(obj)

    def get_value(self, obj):
        return obj.id


class ModelChoiceObjectRelatedField(serializers.RelatedField):

    def to_representation(self, value):
        return ModelChoiceSerializer(value).data


class AutorSerializer(SaplSerializerMixin):

    autor_related = ModelChoiceObjectRelatedField(read_only=True)

    class Meta:
        model = Autor
        fields = '__all__'


class CasaLegislativaSerializer(SaplSerializerMixin):
    version = serializers.SerializerMethodField()

    def get_version(self, obj):
        return settings.SAPL_VERSION

    class Meta:
        model = CasaLegislativa
        fields = '__all__'


class ParlamentarSerializerPublic(SaplSerializerMixin):

    class Meta:
        model = Parlamentar
        exclude = ["cpf", "rg", "fax", "data_nascimento",
                   "endereco_residencia", "municipio_residencia",
                   "uf_residencia", "cep_residencia", "situacao_militar",
                   "telefone_residencia", "titulo_eleitor", "fax_residencia"]


class ParlamentarSerializer(SaplSerializerMixin):
    """
    Os dados pessoais (campos excluídos em ParlamentarSerializerPublic) só
    aparecem para quem pode cadastrar parlamentares. Como a regra está no
    serializer usado pela viewset, ela vale também quando o parlamentar é
    expandido a partir de outro model (?expand=parlamentar), e esses campos
    não podem ser usados em filtros nem na ordenação.
    """

    class Meta:
        model = Parlamentar
        fields = '__all__'

    @classmethod
    def get_hidden_fields(cls, request):
        hidden = super().get_hidden_fields(request)
        user = getattr(request, 'user', None)
        if not (user and user.has_perm('parlamentares.add_parlamentar')):
            hidden |= set(ParlamentarSerializerPublic.Meta.exclude)
        return hidden


class ParlamentarSerializerVerbose(SaplSerializerMixin):
    titular = serializers.SerializerMethodField('check_titular')
    partido = serializers.SerializerMethodField('check_partido')
    fotografia_cropped = serializers.SerializerMethodField('crop_fotografia')
    logger = logging.getLogger(__name__)

    def crop_fotografia(self, obj):
        thumbnail_url = ""
        try:
            import os
            if not obj.fotografia or not os.path.exists(obj.fotografia.path):
                return thumbnail_url
            self.logger.warning(f"Iniciando cropping da imagem {obj.fotografia}")
            thumbnail_url = get_backend().get_thumbnail_url(
                obj.fotografia,
                {
                    'size': (128, 128),
                    'box': obj.cropping,
                    'crop': True,
                    'detail': True,
                }
            )
            self.logger.warning(f"Cropping da imagem {obj.fotografia} realizado com sucesso")
        except Exception as e:
            self.logger.error(e)
            self.logger.error('erro processando arquivo: %s' %
                              obj.fotografia.path)

        return thumbnail_url

    def check_titular(self, obj):
        is_titular = None
        if not Legislatura.objects.exists():
            self.logger.error("Não há legislaturas cadastradas.")
            return ""

        try:
            legislatura = Legislatura.objects.get(
                id=self.context.get('legislatura'))
        except ObjectDoesNotExist:
            legislatura = Legislatura.objects.first()
        mandato = Mandato.objects.filter(
            parlamentar=obj,
            data_inicio_mandato__gte=legislatura.data_inicio,
            data_fim_mandato__lte=legislatura.data_fim
        ).order_by('-data_inicio_mandato').first()
        if mandato:
            is_titular = 'Sim' if mandato.titular else 'Não'
        else:
            is_titular = '-'
        return is_titular

    def check_partido(self, obj):
        # Coloca a filiação atual ao invés da última
        # As condições para mostrar a filiação são:
        # A data de filiacao deve ser menor que a data de fim
        # da legislatura e data de desfiliação deve nula, ou maior,
        # ou igual a data de fim da legislatura

        username = self.context['request'].user.username
        if not Legislatura.objects.exists():
            self.logger.error("Não há legislaturas cadastradas.")
            return ""
        try:
            legislatura = Legislatura.objects.get(
                id=self.context.get('legislatura'))
        except ObjectDoesNotExist:
            legislatura = Legislatura.objects.first()

        try:
            self.logger.debug("user=" + username + ". Tentando obter filiação do parlamentar com (data<={} e data_desfiliacao>={}) "
                              "ou (data<={} e data_desfiliacao=Null))."
                              .format(legislatura.data_fim, legislatura.data_fim, legislatura.data_fim))
            filiacao = obj.filiacao_set.get(Q(
                data__lte=legislatura.data_fim,
                data_desfiliacao__gte=legislatura.data_fim) | Q(
                data__lte=legislatura.data_fim,
                data_desfiliacao__isnull=True))

        # Caso não exista filiação com essas condições
        except ObjectDoesNotExist:
            self.logger.warning("user=" + username + ". Parlamentar com (data<={} e data_desfiliacao>={}) "
                                "ou (data<={} e data_desfiliacao=Null)) não possui filiação."
                                .format(legislatura.data_fim, legislatura.data_fim, legislatura.data_fim))
            filiacao = 'Não possui filiação'

        # Caso exista mais de uma filiação nesse intervalo
        # Entretanto, NÃO DEVE OCORRER
        except MultipleObjectsReturned:
            self.logger.error("user=" + username + ". O Parlamentar com (data<={} e data_desfiliacao>={}) "
                              "ou (data<={} e data_desfiliacao=Null)) possui duas filiações conflitantes"
                              .format(legislatura.data_fim, legislatura.data_fim, legislatura.data_fim))
            filiacao = 'O Parlamentar possui duas filiações conflitantes'

        # Caso encontre UMA filiação nessas condições
        else:
            self.logger.debug("user=" + username +
                              ". Filiação encontrada com sucesso.")
            filiacao = filiacao.partido.sigla

        return filiacao

    class Meta:
        model = Parlamentar
        fields = ['id', 'nome_parlamentar', 'fotografia_cropped',
                  'fotografia', 'ativo', 'partido', 'titular', ]


class SessaoPlenariaECidadaniaSerializer(serializers.ModelSerializer):

    codReuniao = serializers.SerializerMethodField('get_pk_sessao')
    codReuniaoPrincipal = serializers.SerializerMethodField('get_pk_sessao')
    txtTituloReuniao = serializers.SerializerMethodField('get_name')
    txtSiglaOrgao = serializers.SerializerMethodField('get_sigla_orgao')
    txtApelido = serializers.SerializerMethodField('get_name')
    txtNomeOrgao = serializers.SerializerMethodField('get_nome_orgao')
    codEstadoReuniao = serializers.SerializerMethodField(
        'get_estadoSessaoPlenaria')
    txtTipoReuniao = serializers.SerializerMethodField('get_tipo_sessao')
    txtObjeto = serializers.SerializerMethodField('get_assunto_sessao')
    txtLocal = serializers.SerializerMethodField('get_endereco_orgao')
    bolReuniaoConjunta = serializers.SerializerMethodField(
        'get_reuniao_conjunta')
    bolHabilitarEventoInterativo = serializers.SerializerMethodField(
        'get_iterativo')
    idYoutube = serializers.SerializerMethodField('get_url')
    codEstadoTransmissaoYoutube = serializers.SerializerMethodField(
        'get_estadoTransmissaoYoutube')
    datReuniaoString = serializers.SerializerMethodField('get_date')

    # Constantes SessaoPlenaria (de 1-9) (apenas 3 serão usados)
    SESSAO_FINALIZADA = 4
    SESSAO_EM_ANDAMENTO = 3
    SESSAO_CONVOCADA = 2

    # Constantes EstadoTranmissaoYoutube (de 0 a 2)
    TRANSMISSAO_ENCERRADA = 2
    TRANSMISSAO_EM_ANDAMENTO = 1
    SEM_TRANSMISSAO = 0

    class Meta:
        model = SessaoPlenaria
        fields = (
            'codReuniao',
            'codReuniaoPrincipal',
            'txtTituloReuniao',
            'txtSiglaOrgao',
            'txtApelido',
            'txtNomeOrgao',
            'codEstadoReuniao',
            'txtTipoReuniao',
            'txtObjeto',
            'txtLocal',
            'bolReuniaoConjunta',
            'bolHabilitarEventoInterativo',
            'idYoutube',
            'codEstadoTransmissaoYoutube',
            'datReuniaoString'
        )

    def get_pk_sessao(self, obj):
        return obj.pk

    def get_name(self, obj):
        return obj.__str__()

    def get_estadoSessaoPlenaria(self, obj):
        if obj.finalizada:
            return self.SESSAO_FINALIZADA
        elif obj.iniciada:
            return self.SESSAO_EM_ANDAMENTO
        else:
            return self.SESSAO_CONVOCADA

    def get_tipo_sessao(self, obj):
        return obj.tipo.__str__()

    def get_url(self, obj):
        return obj.url_video if obj.url_video else None

    def get_iterativo(self, obj):
        return obj.interativa if obj.interativa else False

    def get_date(self, obj):
        return "{} {}{}".format(
            obj.data_inicio.strftime("%d/%m/%Y"),
            obj.hora_inicio,
            ":00"
        )

    def get_estadoTransmissaoYoutube(self, obj):
        if obj.url_video:
            if obj.finalizada:
                return self.TRANSMISSAO_ENCERRADA
            else:
                return self.TRANSMISSAO_EM_ANDAMENTO
        else:
            return self.SEM_TRANSMISSAO

    def get_assunto_sessao(self, obj):
        pauta_sessao = ''
        ordem_dia = OrdemDia.objects.filter(sessao_plenaria=obj.pk)
        pauta_sessao = ', '.join([i.materia.__str__() for i in ordem_dia])

        return str(pauta_sessao)

    def get_endereco_orgao(self, obj):
        return self.casa().endereco

    def get_reuniao_conjunta(self, obj):
        return False

    def get_sigla_orgao(self, obj):
        return self.casa().sigla

    def get_nome_orgao(self, obj):
        return self.casa().nome

    def casa(self):
        return CasaLegislativa.objects.first()


class OrdemDiaSerializer(SaplSerializerMixin):
    """
    votacao_aberta/registro_aberto só podem ser alterados através do fluxo
    de abrir_votacao()/VotacaoNominalAbstract (sapl/sessao/views.py), que
    garante a invariante de no máximo uma matéria aberta por vez. Editáveis
    aqui, a API contornaria essa garantia por completo.
    """
    class Meta:
        model = OrdemDia
        fields = '__all__'
        read_only_fields = ('votacao_aberta', 'registro_aberto')


class ExpedienteMateriaSerializer(SaplSerializerMixin):
    """Ver OrdemDiaSerializer — mesmo motivo para os mesmos dois campos."""
    class Meta:
        model = ExpedienteMateria
        fields = '__all__'
        read_only_fields = ('votacao_aberta', 'registro_aberto')


class DispositivoSerializer(SaplSerializerMixin):
    """
    ordem e ordem_bloco_atualizador são chaves fracionárias
    (sapl.compilacao.ordem) geradas pelo editor a partir dos vizinhos. Um
    valor arbitrário, como o inteiro da coluna antiga, ordenaria fora do
    lugar sem erro. Na criação pela API, o dispositivo vai para o fim do
    texto.
    """
    class Meta:
        model = Dispositivo
        fields = '__all__'
        read_only_fields = ('ordem', 'ordem_bloco_atualizador')

    def create(self, validated_data):
        ultima = Dispositivo.objects.filter(
            ta=validated_data['ta']).order_by('-ordem').values_list(
            'ordem', flat=True).first()
        validated_data['ordem'] = chave_entre(ultima, None)
        return super().create(validated_data)
class ModelCleanMixin:
    """
    O ModelSerializer do DRF não chama Model.clean(). Este mixin aplica as
    regras de negócio do model também nas escritas pela API; a
    ValidationError do Django vira resposta 400 no run_validation do DRF.

    Fica fora do SaplSerializerMixin de propósito: aplicado a todos os
    models, passaria a rodar clean() que nunca foram validados pela API.
    O nome não termina em "Serializer" para o drfautoapi não tomá-lo como
    serializer de um model.
    """

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = copy.copy(self.instance) if self.instance \
            else self.Meta.model()
        for campo, valor in attrs.items():
            setattr(instance, campo, valor)
        instance.clean()
        return attrs


class MesaDiretoraSerializer(ModelCleanMixin, SaplSerializerMixin):
    class Meta:
        model = MesaDiretora
        fields = '__all__'
        # titulo tem default '' no model, e o DRF o tornaria opcional; o
        # formulário exige o título, e a API passa a exigir também.
        extra_kwargs = {'titulo': {'required': True, 'allow_blank': False}}


class ComposicaoMesaSerializer(ModelCleanMixin, SaplSerializerMixin):
    class Meta:
        model = ComposicaoMesa
        fields = '__all__'

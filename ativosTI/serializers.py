from rest_framework import serializers

from .models import Ativo, AtribuicaoLicenca, FotoAtivo, ContaLicenca, HistoricoResponsavel, Manutencao, TratamentoDados
from .regras import situacao_preventiva


class HistoricoResponsavelSerializer(serializers.ModelSerializer):
    class Meta:
        model = HistoricoResponsavel
        fields = ['id', 'ativo', 'responsavel_nome', 'setor', 'ate', 'observacao', 'criado_em']


class ManutencaoSerializer(serializers.ModelSerializer):
    criado_por_nome = serializers.SerializerMethodField()

    class Meta:
        model = Manutencao
        fields = ['id', 'ativo', 'tipo', 'data', 'descricao', 'tecnico', 'proxima', 'criado_por_nome', 'criado_em']

    def get_criado_por_nome(self, obj):
        u = obj.criado_por
        return (u.get_full_name() or u.username) if u else ''


class AtivoSerializer(serializers.ModelSerializer):
    situacao_preventiva = serializers.SerializerMethodField()
    colaborador_nome = serializers.CharField(source='colaborador.nome', read_only=True, default='')
    licencas = serializers.SerializerMethodField()
    alterado_por_nome = serializers.SerializerMethodField()
    filial_nome = serializers.CharField(source='filial.nome', read_only=True, default='')
    foto_capa = serializers.SerializerMethodField()
    qtd_fotos = serializers.SerializerMethodField()

    class Meta:
        model = Ativo
        fields = [
            'id', 'codigo', 'tipo', 'status', 'marca', 'modelo', 'processador', 'ram_gb', 'placa_video', 'armazenamento_gb',
            'disco', 'sistema_operacional', 'licenca_windows', 'nome_rede', 'nome_host', 'ip', 'mac', 'anydesk', 'numero_serie',
            'cloud_id', 'filial', 'filial_nome', 'latitude', 'longitude', 'foto_capa', 'qtd_fotos', 'local', 'local_original', 'setor', 'responsavel_nome', 'colaborador', 'colaborador_nome', 'email',
            'telefone', 'usuario_sga', 'preventiva', 'intervalo_preventiva_dias', 'ultima_preventiva', 'proxima_preventiva',
            'situacao_preventiva', 'licencas', 'observacao', 'criado_em', 'alterado_em', 'alterado_por_nome',
        ]
        read_only_fields = ['ultima_preventiva', 'proxima_preventiva', 'criado_em', 'alterado_em']

    def get_situacao_preventiva(self, obj):
        return situacao_preventiva(obj)

    def get_foto_capa(self, obj):
        fotos = list(obj.fotos.all())
        return fotos[0].id if fotos else None

    def get_qtd_fotos(self, obj):
        return len(obj.fotos.all())

    def validate(self, dados):
        # Sem filial escolhida, herda a do colaborador ligado.
        colab = dados.get('colaborador', getattr(self.instance, 'colaborador', None))
        filial = dados.get('filial', getattr(self.instance, 'filial', None))
        if colab and not filial:
            dados['filial'] = colab.filial
        return dados

    def get_licencas(self, obj):
        return [{'id': a.id, 'conta': a.conta.nome, 'tipo': a.conta.tipo, 'vaga': a.vaga} for a in obj.licencas.all()]

    def get_alterado_por_nome(self, obj):
        u = obj.alterado_por
        return (u.get_full_name() or u.username) if u else ''


class AtribuicaoLicencaSerializer(serializers.ModelSerializer):
    ativo_rotulo = serializers.SerializerMethodField()

    class Meta:
        model = AtribuicaoLicenca
        fields = ['id', 'conta', 'vaga', 'ocupante', 'setor', 'ativo', 'ativo_rotulo', 'conferido', 'situacao', 'observacao']

    def get_ativo_rotulo(self, obj):
        return str(obj.ativo) if obj.ativo_id else ''


class ContaLicencaSerializer(serializers.ModelSerializer):
    atribuicoes = AtribuicaoLicencaSerializer(many=True, read_only=True)
    ocupadas = serializers.SerializerMethodField()

    class Meta:
        model = ContaLicenca
        fields = ['id', 'tipo', 'nome', 'vagas', 'validade', 'ativa', 'observacao', 'atribuicoes', 'ocupadas']

    def get_ocupadas(self, obj):
        return sum(1 for a in obj.atribuicoes.all() if a.ocupante)


class TratamentoDadosSerializer(serializers.ModelSerializer):
    class Meta:
        model = TratamentoDados
        fields = [f.name for f in TratamentoDados._meta.fields]
        read_only_fields = ['criado_em', 'alterado_em']


class FotoAtivoSerializer(serializers.ModelSerializer):
    class Meta:
        model = FotoAtivo
        fields = ['id', 'ativo', 'legenda', 'ordem', 'criado_em']

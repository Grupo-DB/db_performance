from rest_framework import serializers

from .models import TAMANHOS_CAMISETA, Evento, Homenageado
from .regras import semestre_de


class EventoSerializer(serializers.ModelSerializer):
    total_homenageados = serializers.IntegerField(source='homenageados.count', read_only=True)

    class Meta:
        model = Evento
        fields = ['id', 'nome', 'data', 'periodo_inicio', 'periodo_fim', 'observacao', 'total_homenageados']

    def validate(self, attrs):
        data = attrs.get('data') or getattr(self.instance, 'data', None)
        inicio = attrs.get('periodo_inicio', getattr(self.instance, 'periodo_inicio', None))
        fim = attrs.get('periodo_fim', getattr(self.instance, 'periodo_fim', None))
        if data and not inicio and not fim and not self.instance:
            attrs['periodo_inicio'], attrs['periodo_fim'] = semestre_de(data)
        elif inicio and fim and inicio > fim:
            raise serializers.ValidationError({'periodo_fim': 'O fim do período vem antes do início.'})
        return attrs


class HomenageadoSerializer(serializers.ModelSerializer):
    class Meta:
        model = Homenageado
        fields = ['id', 'evento', 'colaborador', 'nome', 'setor', 'cargo', 'data_admissao', 'anos',
                  'tamanho_camiseta', 'brinde_pedido', 'camiseta_pedida', 'entregue', 'observacao']

    def validate_nome(self, v):
        v = (v or '').strip()
        if not v:
            raise serializers.ValidationError('Informe o nome completo.')
        return v

    def validate_anos(self, v):
        if v < 1 or v > 70:
            raise serializers.ValidationError('Anos de empresa entre 1 e 70.')
        return v

    def validate_tamanho_camiseta(self, v):
        v = (v or '').strip().upper()
        if v and v not in TAMANHOS_CAMISETA:
            raise serializers.ValidationError(f'Tamanho fora da lista ({", ".join(TAMANHOS_CAMISETA)}).')
        return v

    def validate(self, attrs):
        evento = attrs.get('evento') or getattr(self.instance, 'evento', None)
        colaborador = attrs.get('colaborador', getattr(self.instance, 'colaborador', None))
        if evento and colaborador:
            repetido = Homenageado.objects.filter(evento=evento, colaborador=colaborador)
            if self.instance:
                repetido = repetido.exclude(pk=self.instance.pk)
            if repetido.exists():
                raise serializers.ValidationError({'colaborador': f'{colaborador.nome} já está neste evento.'})
        return attrs

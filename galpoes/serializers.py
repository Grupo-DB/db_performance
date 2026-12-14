from rest_framework import serializers

from .models import FotoMedicao, Galpao, Medicao

TIPOS = {'pilha', 'crista', 'camada', 'apagar'}


class GalpaoSerializer(serializers.ModelSerializer):
    ultima_medicao = serializers.SerializerMethodField()

    class Meta:
        model = Galpao
        fields = ['id', 'nome', 'unidade', 'material', 'largura_m', 'comprimento_m', 'altura_cumeeira_m',
                  'altura_beiral_m', 'cobertura', 'folga_teto_m', 'angulo_repouso', 'densidade_kg_m3', 'contorno', 'ativo',
                  'ultima_medicao']

    def get_ultima_medicao(self, g):
        m = g.medicoes.first()
        return {'id': m.id, 'data': m.data, 'toneladas': m.toneladas} if m else None

    def validate(self, d):
        largura = d.get('largura_m', getattr(self.instance, 'largura_m', None))
        cum = d.get('altura_cumeeira_m', getattr(self.instance, 'altura_cumeeira_m', None))
        bei = d.get('altura_beiral_m', getattr(self.instance, 'altura_beiral_m', None))
        if largura is not None and largura <= 0:
            raise serializers.ValidationError({'largura_m': 'Informe a largura.'})
        if cum is not None and bei is not None and bei > cum:
            raise serializers.ValidationError({'altura_beiral_m': 'O beiral não pode ser mais alto que a cumeeira.'})
        return d

    def validate_contorno(self, c):
        ok = isinstance(c, list) and (len(c) == 0 or len(c) == 4) and all(
            isinstance(p, list) and len(p) == 2 and all(isinstance(v, (int, float)) for v in p)
            and -90 <= p[0] <= 90 and -180 <= p[1] <= 180 for p in c)
        if not ok:
            raise serializers.ValidationError('Contorno: 4 cantos [lat, lng].')
        return c


class FotoMedicaoSerializer(serializers.ModelSerializer):
    class Meta:
        model = FotoMedicao
        fields = ['id', 'imagem', 'ponto', 'criado_em']


class MedicaoSerializer(serializers.ModelSerializer):
    criado_por_nome = serializers.SerializerMethodField()
    fotos = FotoMedicaoSerializer(many=True, read_only=True)

    class Meta:
        model = Medicao
        fields = ['id', 'galpao', 'data', 'metodo', 'desenho', 'parametros', 'volume_m3', 'toneladas', 'area_m2',
                  'ocupacao_pct', 'observacao', 'fotos', 'criado_por', 'criado_por_nome', 'criado_em', 'atualizado_em']
        read_only_fields = ['criado_por', 'criado_em', 'atualizado_em']

    def get_criado_por_nome(self, m):
        u = m.criado_por
        return (u.get_full_name() or u.username) if u else None

    def validate_desenho(self, ops):
        if not isinstance(ops, list) or len(ops) > 2000:
            raise serializers.ValidationError('Desenho inválido.')
        for op in ops:
            if not isinstance(op, dict) or op.get('tipo') not in TIPOS or not isinstance(op.get('pontos'), list):
                raise serializers.ValidationError('Operação do desenho inválida.')
        return ops

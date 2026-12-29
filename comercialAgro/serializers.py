from datetime import date
from django.contrib.auth.models import User
from django.utils import timezone
from rest_framework import serializers

from . import regras
from .models import Contato, Cotacao, MetaAgro, NotificacaoAgro, Produtor, VendedorAgro


def _nome(user) -> str:
    return (user.get_full_name() or user.username) if user else ''


class MetaAgroSerializer(serializers.ModelSerializer):
    class Meta:
        model = MetaAgro
        fields = ['id', 'ano', 'toneladas']


class VendedorAgroSerializer(serializers.ModelSerializer):
    nome = serializers.CharField(read_only=True)
    username = serializers.CharField(source='user.username', read_only=True)
    user = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    metas = MetaAgroSerializer(many=True, read_only=True)

    class Meta:
        model = VendedorAgro
        fields = ['id', 'user', 'username', 'nome', 'papel', 'carteira', 'repcods', 'municipios', 'ativo', 'metas']
        read_only_fields = ['municipios']  # muda pela ação territorio, que tira o município de outro vendedor

    def validate_repcods(self, v):
        try:
            return sorted({int(x) for x in v or []})
        except (TypeError, ValueError):
            raise serializers.ValidationError('Informe só números (REPCOD do SGA).')


class ProdutorSerializer(serializers.ModelSerializer):
    potencial_t = serializers.FloatField(read_only=True)
    vendedor_nome = serializers.SerializerMethodField()
    laudo_url = serializers.SerializerMethodField()

    class Meta:
        model = Produtor
        fields = [
            'id', 'nome', 'documento', 'whatsapp', 'municipio', 'tipo', 'raio_atuacao_km', 'cliente_sga', 'cadastro', 'origem',
            'vendedor', 'vendedor_nome',
            'fornecedor_atual', 'concorrente_nome', 'preco_concorrente', 'frete_concorrente',
            'area_ha', 'area_pivo_ha', 'area_arrendada_ha', 'sementeira', 'culturas', 'ciclo_anos', 'ultima_aplicacao', 'dose_t_ha', 'cooperativa',
            'faz_analise', 'laudo_url', 'coleta_oferecida', 'perfil_confirmado_ano', 'potencial_t',
            'car_codigo', 'ajuste_cadastro', 'ajuste_pedido_em', 'criado_em', 'atualizado_em', 'cadastrado_em',
        ]
        read_only_fields = ['cliente_sga', 'cadastro', 'origem', 'vendedor', 'ajuste_cadastro', 'ajuste_pedido_em',
                            'criado_em', 'atualizado_em', 'cadastrado_em']

    def get_vendedor_nome(self, o):
        return o.vendedor.nome if o.vendedor else ''

    def get_laudo_url(self, o):
        if not o.laudo:
            return None
        req = self.context.get('request')
        return req.build_absolute_uri(o.laudo.url) if req else o.laudo.url

    def validate_culturas(self, v):
        return [c for c in (v or []) if c in regras.CULTURAS]

    def validate_ciclo_anos(self, v):
        if v is not None and v > 10:
            raise serializers.ValidationError('Ciclo de calagem de no máximo 10 anos.')
        return v


def _calagem_valida(v):
    """Cálculo de calagem do popup (15/12/2026): objeto JSON pequeno; vazio = sem cálculo."""
    import json
    if v in (None, ''):
        return {}
    if not isinstance(v, dict):
        raise serializers.ValidationError('Cálculo de calagem inválido.')
    if len(json.dumps(v)) > 8000:
        raise serializers.ValidationError('Cálculo de calagem grande demais.')
    return v


class ContatoSerializer(serializers.ModelSerializer):
    produtor_nome = serializers.CharField(source='produtor.nome', read_only=True)
    vendedor_nome = serializers.SerializerMethodField()
    tipo_rotulo = serializers.CharField(source='get_tipo_display', read_only=True)
    resultado_rotulo = serializers.CharField(source='get_resultado_display', read_only=True)

    class Meta:
        model = Contato
        fields = ['id', 'produtor', 'produtor_nome', 'vendedor', 'vendedor_nome', 'tipo', 'tipo_rotulo', 'data_hora',
                  'latitude', 'longitude', 'resultado', 'resultado_rotulo', 'observacao', 'calagem',
                  'proximo_passo', 'proximo_data', 'proximo_feito_em', 'criado_em']
        read_only_fields = ['vendedor', 'proximo_feito_em', 'criado_em']

    def get_vendedor_nome(self, o):
        return o.vendedor.nome if o.vendedor else ''

    def validate_calagem(self, v):
        return _calagem_valida(v)

    def validate_proximo_passo(self, v):
        if not (v or '').strip():
            raise serializers.ValidationError('Todo contato termina com o próximo passo.')
        return v.strip()


class CotacaoSerializer(serializers.ModelSerializer):
    produtor_nome = serializers.CharField(source='produtor.nome', read_only=True)
    produtor_tipo = serializers.CharField(source='produtor.get_tipo_display', read_only=True)
    produtor_cadastro = serializers.CharField(source='produtor.cadastro', read_only=True)
    cliente_sga = serializers.IntegerField(source='produtor.cliente_sga', read_only=True)
    vendedor_nome = serializers.SerializerMethodField()
    carteira = serializers.SerializerMethodField()
    status_rotulo = serializers.CharField(source='get_status_display', read_only=True)
    contra_condicao_rotulo = serializers.CharField(source='get_contra_condicao_display', read_only=True)
    decidido_por_nome = serializers.SerializerMethodField()
    lancado_por_nome = serializers.SerializerMethodField()
    confirmada_por_nome = serializers.SerializerMethodField()
    a_vista = serializers.SerializerMethodField()
    desconto = serializers.SerializerMethodField()
    desconto_efetivo = serializers.SerializerMethodField()
    preco_final = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    preco_liquido = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    volume_bonificado = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    volume_nota = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    prazo_final = serializers.IntegerField(read_only=True)
    n_orcamentos = serializers.SerializerMethodField()

    class Meta:
        model = Cotacao
        fields = [
            'id', 'produtor', 'produtor_nome', 'produtor_tipo', 'produtor_cadastro', 'cliente_sga', 'contato',
            'vendedor', 'vendedor_nome', 'carteira', 'status', 'status_rotulo',
            'produto_cod', 'produto_nome', 'unidade', 'filial', 'volume_t', 'retirada',
            'preco', 'preco_padrao', 'prazo_dias', 'data_pagamento', 'parcelas', 'justificativa', 'pendencia_credito',
            'bonificacao', 'bonificacao_tipo', 'bonificacao_base', 'frete_t', 'espalhacao_t', 'n_orcamentos', 'editada_em', 'preco_liquido', 'volume_bonificado', 'volume_nota', 'calagem',
            'a_vista', 'desconto', 'desconto_efetivo', 'preco_final', 'prazo_final',
            'decidido_por_nome', 'decidido_em', 'aprovada_direto', 'aprovada_em',
            'contra_preco', 'contra_prazo', 'contra_condicao', 'contra_condicao_rotulo', 'recado', 'respondida_em',
            'confirmada_por_nome', 'confirmada_em',
            'pedido_sga', 'lancado_por_nome', 'lancado_em', 'conferencia', 'divergente', 'corrigido_em',
            'vinculo_automatico', 'candidatos',
            'criado_em', 'atualizado_em',
        ]
        read_only_fields = [f for f in fields if f not in (
            'produtor', 'contato', 'produto_cod', 'filial', 'volume_t', 'retirada', 'preco', 'prazo_dias', 'data_pagamento', 'parcelas', 'justificativa',
            'bonificacao', 'bonificacao_tipo', 'bonificacao_base', 'calagem', 'frete_t', 'espalhacao_t')]

    def get_vendedor_nome(self, o):
        return o.vendedor.nome if o.vendedor else _nome(o.autor)

    def get_n_orcamentos(self, o):
        n = getattr(o, 'n_orc', None)
        return n if n is not None else (o.orcamentos.count() if o.pk else 0)

    def _validar_rs_t(self, v, nome):
        if v is not None and (v < 0 or v > 1000):
            raise serializers.ValidationError(f'{nome} entre R$ 0 e R$ 1.000 por tonelada.')
        return v or None

    def validate_frete_t(self, v):
        return self._validar_rs_t(v, 'Frete')

    def validate_espalhacao_t(self, v):
        return self._validar_rs_t(v, 'Espalhação')

    def get_carteira(self, o):
        return o.vendedor.carteira if o.vendedor else ''

    def get_decidido_por_nome(self, o):
        return _nome(o.decidido_por)

    def get_lancado_por_nome(self, o):
        return _nome(o.lancado_por)

    def get_confirmada_por_nome(self, o):
        return _nome(o.confirmada_por)

    def get_a_vista(self, o):
        return regras.a_vista(o.preco_liquido, o.prazo_final)

    def get_desconto(self, o):
        return regras.desconto_pct(o.preco_liquido, o.preco_padrao)

    def get_desconto_efetivo(self, o):
        return regras.desconto_efetivo(o.preco_liquido, o.prazo_final, o.preco_padrao)

    def validate(self, attrs):
        # 10/12/2026: ou um dos prazos fixos, ou uma data de pagamento (o prazo vira os dias até ela).
        data = attrs.get('data_pagamento')
        parcelas = attrs.get('parcelas') or []
        if parcelas:
            # 15/12/2026: parcelas iguais, cada uma num dia; o prazo vira o médio.
            hoje = timezone.localdate()
            try:
                datas = sorted({date.fromisoformat(str(p)[:10]) for p in parcelas})
            except (TypeError, ValueError):
                raise serializers.ValidationError({'parcelas': 'Data de parcela inválida.'})
            if len(datas) != len(parcelas) or not 2 <= len(datas) <= regras.MAX_PARCELAS:
                raise serializers.ValidationError({'parcelas': f'De 2 a {regras.MAX_PARCELAS} parcelas, cada uma num dia diferente.'})
            if datas[0] < hoje:
                raise serializers.ValidationError({'parcelas': 'Uma parcela está numa data que já passou.'})
            if (datas[-1] - hoje).days > regras.PRAZO_MAX_DIAS:
                raise serializers.ValidationError({'parcelas': f'Última parcela até {regras.PRAZO_MAX_DIAS} dias.'})
            attrs['parcelas'] = [d.isoformat() for d in datas]
            attrs['data_pagamento'] = None
            attrs['prazo_dias'] = regras.prazo_medio(datas, hoje)
        elif data:
            hoje = timezone.localdate()
            if data < hoje:
                raise serializers.ValidationError({'data_pagamento': 'A data de pagamento já passou.'})
            if (data - hoje).days > regras.PRAZO_MAX_DIAS:
                raise serializers.ValidationError({'data_pagamento': f'Data de pagamento até {regras.PRAZO_MAX_DIAS} dias.'})
            attrs['prazo_dias'] = regras.prazo_ate(data, hoje)
        elif 'prazo_dias' in attrs and attrs['prazo_dias'] not in regras.PRAZOS:
            raise serializers.ValidationError({'prazo_dias': 'Prazo deve ser à vista, 30, 60 ou 90 dias, ou uma data de pagamento.'})
        b, preco, base = attrs.get('bonificacao'), attrs.get('preco'), attrs.get('bonificacao_base')
        ref = base or preco
        if b and ref is not None and b >= ref:
            raise serializers.ValidationError({'bonificacao': 'A bonificação tem que ser menor que o preço de venda de referência.'})
        if base is not None and base <= 0:
            raise serializers.ValidationError({'bonificacao_base': 'Preço de venda de referência inválido.'})
        return attrs

    def validate_bonificacao(self, v):
        if v is None:
            return 0
        if v < 0:
            raise serializers.ValidationError('Bonificação não pode ser negativa.')
        return v

    def validate_calagem(self, v):
        return _calagem_valida(v)

    def validate_volume_t(self, v):
        if v <= 0:
            raise serializers.ValidationError('Informe o volume em toneladas.')
        return v

    def validate_preco(self, v):
        if v <= 0:
            raise serializers.ValidationError('Informe o preço por tonelada.')
        return v


class NotificacaoAgroSerializer(serializers.ModelSerializer):
    produtor_nome = serializers.CharField(source='cotacao.produtor.nome', read_only=True)
    cotacao_status = serializers.CharField(source='cotacao.status', read_only=True)
    tipo_rotulo = serializers.CharField(source='get_tipo_display', read_only=True)
    url = serializers.SerializerMethodField()

    class Meta:
        model = NotificacaoAgro
        fields = ['id', 'cotacao', 'produtor_nome', 'cotacao_status', 'tipo', 'tipo_rotulo', 'mensagem', 'lido', 'criado_em', 'url']

    def get_url(self, n):
        """Mesma tela do push: o DIVERGENTE leva o interno à fila e o vendedor à cotação."""
        from . import avisos
        return avisos._url(n.tipo, n.cotacao, para_interno=n.tipo == 'DIVERGENTE' and n.usuario not in avisos.vendedor(n.cotacao))

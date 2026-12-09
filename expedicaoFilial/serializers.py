import re
import unicodedata
from decimal import Decimal

from rest_framework import serializers

from . import regras
from .models import (AnotacaoMatriz, AvisoReajuste, CapacidadeCarregamento, CargaAvulsa, ConfigFilial, FormaEntrega,
                     FreteCidade, InfoEntregaCliente, ItemProgramacao, MovimentoEstoque, Motorista, PrecoTabela,
                     ProdutoFilial, Programacao, Reajuste, nome_usuario)


class ConfigFilialSerializer(serializers.ModelSerializer):
    class Meta:
        model = ConfigFilial
        fields = '__all__'
        read_only_fields = ['filial', 'atualizado_em']

    def validate_repcods_equipe(self, valor):
        try:
            return sorted({int(v) for v in valor or []})
        except (TypeError, ValueError):
            raise serializers.ValidationError('Informe os códigos dos vendedores (números).')


def url_imagem(produto, request=None):
    """Caminho RELATIVO (/media/…): atrás do nginx o Django não sabe o domínio (montaria http://localhost). O front prefixa."""
    return f'/media/{produto.imagem.name}' if produto.imagem else None


def fotos_por_codigo() -> dict[int, dict]:
    """Fotos do catálogo do Comercial (pedidosVenda.FotoProduto) por ESTQCOD: {codigo: {imagem, miniatura}}."""
    from pedidosVenda.models import FotoProduto

    out = {}
    for f in FotoProduto.objects.all():
        if not f.imagem:
            continue
        foto = {'imagem': f'/media/{f.imagem.name}', 'miniatura': f'/media/{(f.miniatura or f.imagem).name}'}
        for c in f.codigos or []:
            try:
                out[int(c)] = foto
            except (TypeError, ValueError):
                continue
    return out


# ── Foto da tabela de preços pelo nome ──
# A tabela de preços (planilha da filial) não tem código do SGA: a foto sai do catálogo do Comercial casando
# linha + produto + embalagem com a descrição da foto ("PRIMEX ARV-I MÉDIA 25 KG"). Conferido em 09/12/2026 nas 33
# linhas da MPA: 29 casam certo, 4 ficam sem (assentamento, os 2 pisos e o balde de 3 kg não têm foto no catálogo).
_PALAVRAS_VAZIAS = {'EM', 'DE', 'DA', 'DO', 'C', 'COM', 'E', 'SC', 'SACO', 'BALDE', 'A', 'P', 'INTERNA', 'EXTERNA',
                    'INTERIOR', 'EXTERIOR', 'DB', 'MPA'}
_SINONIMOS = {'CHI': 'CH-I', 'CHII': 'CH-II', 'ARVIII': 'ARV-III', 'MULTICHAPISCO': 'MULTI CHAPISCO', 'FIBRAS': 'FIBRA',
              'CV-C': 'CVC'}


def _palavras(*partes) -> set[str]:
    t = ' '.join(p or '' for p in partes)
    t = unicodedata.normalize('NFD', t).encode('ascii', 'ignore').decode().upper()
    t = re.sub(r'(\d+)\s*KG', r'\1KG', t)
    for de, para in _SINONIMOS.items():
        t = re.sub(rf'\b{re.escape(de)}\b', para, t)
    return {w.strip('-') for w in re.split(r'[^A-Z0-9\-]+', t) if w.strip('-') and w.strip('-') not in _PALAVRAS_VAZIAS}


def fotos_por_descricao() -> list[tuple[set[str], dict]]:
    from pedidosVenda.models import FotoProduto

    return [(_palavras(f.descricao), {'imagem': f'/media/{f.imagem.name}', 'miniatura': f'/media/{(f.miniatura or f.imagem).name}'})
            for f in FotoProduto.objects.exclude(descricao='') if f.imagem]


def foto_por_nome(linha: str, produto: str, embalagem: str, fotos: list[tuple[set[str], dict]]) -> dict | None:
    """Melhor foto para o item: mesma marca (linha), ao menos uma palavra do produto em comum além da marca, e o
    peso (25KG) igual quando os dois dizem; desempate pela proporção de palavras em comum."""
    alvo = _palavras(linha, produto, embalagem)
    marca = _palavras(linha)
    kg = {w for w in alvo if w.endswith('KG')}
    melhor, nota = None, 0.0
    for palavras, foto in fotos:
        fkg = {w for w in palavras if w.endswith('KG')}
        if kg and fkg and not (kg & fkg):
            continue
        if marca and not (marca & palavras):
            continue
        a, f = alvo - kg - marca, palavras - fkg - marca
        comum = a & f
        if not comum:
            continue
        n = len(comum) / max(1, len(a | f)) + (0.25 if kg & fkg else 0)
        if n > nota:
            melhor, nota = foto, n
    return melhor


def fotos_dos_produtos(produtos) -> dict[int, dict]:
    """Foto de cada produto da filial: a enviada aqui; senão a do catálogo do Comercial (pedidosVenda.FotoProduto) por
    código do SGA — 34 dos 37 produtos da MPA já têm lá (09/12/2026)."""
    from pedidosVenda.models import FotoProduto

    por_codigo = {}
    for f in FotoProduto.objects.all():
        for c in f.codigos or []:
            try:
                por_codigo[int(c)] = f
            except (TypeError, ValueError):
                continue
    out = {}
    for p in produtos:
        if p.imagem:
            u = url_imagem(p)
            out[p.pk] = {'imagem': u, 'miniatura': u, 'origem': 'filial'}
            continue
        for c in p.codigos or []:
            f = por_codigo.get(int(c['cod'] if isinstance(c, dict) else c))
            if f and f.imagem:
                out[p.pk] = {'imagem': f'/media/{f.imagem.name}',
                             'miniatura': f'/media/{(f.miniatura or f.imagem).name}', 'origem': 'comercial'}
                break
    return out


class ProdutoFilialSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProdutoFilial
        fields = ['id', 'filial', 'nome', 'codigos', 'peso_kg', 'un_palete', 'saldo_inicial', 'minimo', 'maximo',
                  'ordem', 'ativo', 'observacao', 'imagem_url', 'foto']
        read_only_fields = ['filial']

    imagem_url = serializers.SerializerMethodField()
    # Foto em uso (a própria ou a do catálogo do Comercial): {imagem, miniatura, origem} | None. Caminhos relativos.
    foto = serializers.SerializerMethodField()

    def get_imagem_url(self, obj):
        return url_imagem(obj, self.context.get('request'))

    def get_foto(self, obj):
        fotos = self.context.get('fotos')
        if fotos is None:
            fotos = fotos_dos_produtos([obj])
        return fotos.get(obj.pk)

    def validate_nome(self, valor):
        return (valor or '').strip().upper()

    def validate_codigos(self, valor):
        limpos, vistos = [], set()
        for c in valor or []:
            try:
                cod = int(c['cod'] if isinstance(c, dict) else c)
                fator = float(c.get('fator', 1) if isinstance(c, dict) else 1) or 1.0
            except (TypeError, ValueError, KeyError):
                raise serializers.ValidationError('Código inválido.')
            if cod in vistos:
                continue
            vistos.add(cod)
            limpos.append({'cod': cod, 'fator': fator})
        return limpos

    def validate(self, attrs):
        filial = self.instance.filial if self.instance else self.context['filial']
        cods = {c['cod'] for c in attrs.get('codigos', [])}
        if cods:
            outros = ProdutoFilial.objects.filter(filial=filial)
            if self.instance:
                outros = outros.exclude(pk=self.instance.pk)
            for o in outros:
                repetidos = cods & {int(c['cod'] if isinstance(c, dict) else c) for c in o.codigos or []}
                if repetidos:
                    raise serializers.ValidationError(
                        {'codigos': f'O código {min(repetidos)} já é do produto {o.nome}. Um código só pode ser de um produto.'})
        return attrs


class MotoristaSerializer(serializers.ModelSerializer):
    class Meta:
        model = Motorista
        fields = ['id', 'filial', 'nome', 'ativo', 'ordem']
        read_only_fields = ['filial']

    def validate_nome(self, valor):
        return (valor or '').strip().upper()


class FormaEntregaSerializer(serializers.ModelSerializer):
    class Meta:
        model = FormaEntrega
        fields = ['id', 'filial', 'nome', 'agenda_munck', 'retira', 'ativo', 'ordem']
        read_only_fields = ['filial']

    def validate_nome(self, valor):
        return (valor or '').strip().upper()


class ItemProgramacaoSerializer(serializers.ModelSerializer):
    produto_nome = serializers.CharField(source='produto.nome', read_only=True, default=None)

    class Meta:
        model = ItemProgramacao
        fields = ['id', 'produto', 'produto_nome', 'estq_cod', 'descricao', 'quantidade', 'peso_kg']
        read_only_fields = ['estq_cod', 'peso_kg']


class ProgramacaoSerializer(serializers.ModelSerializer):
    """Leitura completa (status, alertas e totais vêm do contexto calculado em lote)."""

    itens = ItemProgramacaoSerializer(many=True, required=False)
    forma_nome = serializers.CharField(source='forma.nome', read_only=True, default=None)
    motorista_nome = serializers.CharField(source='motorista.nome', read_only=True, default=None)
    atualizado_por_nome = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    alertas = serializers.SerializerMethodField()
    peso_kg = serializers.SerializerMethodField()
    paletes = serializers.SerializerMethodField()
    info_entrega = serializers.SerializerMethodField()

    class Meta:
        model = Programacao
        fields = ['id', 'filial', 'pedido_sga', 'manual', 'cliente_cod', 'cliente', 'cidade', 'vendedor', 'repcod',
                  'data_pedido', 'forma', 'forma_nome', 'data_prevista', 'motorista', 'motorista_nome', 'viagem',
                  'ordem_viagem', 'espaco_retira', 'data_saida', 'cancelado', 'observacao', 'sga_situacao',
                  'sga_saldo', 'sga_nota', 'sga_sincronizado_em', 'atualizado_em', 'atualizado_por_nome', 'itens',
                  'status', 'alertas', 'peso_kg', 'paletes', 'info_entrega']
        read_only_fields = ['filial', 'pedido_sga', 'manual', 'repcod', 'sga_situacao', 'sga_saldo', 'sga_nota',
                            'sga_sincronizado_em', 'atualizado_em']
        # O nº do pedido só entra pela sincronização ou por "vincular pedido"; a unicidade fica no banco.
        validators = []

    def get_atualizado_por_nome(self, obj):
        return nome_usuario(obj.atualizado_por)

    def get_status(self, obj):
        return regras.status(obj)

    def get_alertas(self, obj):
        return self.context.get('alertas', {}).get(obj.pk, [])

    def get_peso_kg(self, obj):
        return round(self.context.get('totais', {}).get(obj.pk, (0, 0, 0))[0], 1)

    def get_paletes(self, obj):
        return round(self.context.get('totais', {}).get(obj.pk, (0, 0, 0))[1], 2)

    def get_info_entrega(self, obj):
        return self.context.get('infos', {}).get(obj.pk)

    def validate(self, attrs):
        config = self.context['config']
        inst = self.instance
        forma = attrs.get('forma', inst.forma if inst else None)
        espaco = attrs.get('espaco_retira', inst.espaco_retira if inst else None)
        viagem = attrs.get('viagem', inst.viagem if inst else 1)
        filial = inst.filial if inst else self.context['filial']
        if forma and forma.filial != filial:
            raise serializers.ValidationError({'forma': 'Forma de entrega de outra filial.'})
        motorista = attrs.get('motorista')
        if motorista and motorista.filial != filial:
            raise serializers.ValidationError({'motorista': 'Motorista de outra filial.'})
        if espaco is not None and not (1 <= espaco <= config.espacos_retira):
            raise serializers.ValidationError({'espaco_retira': f'O espaço vai de 1 a {config.espacos_retira}.'})
        if viagem and not (1 <= viagem <= max(1, config.viagens_por_dia)):
            raise serializers.ValidationError({'viagem': f'A viagem vai de 1 a {config.viagens_por_dia}.'})
        if inst and not inst.manual:
            # Pedido do SGA: cliente e itens são do SGA.
            for campo in ('cliente', 'cidade', 'vendedor', 'cliente_cod', 'pedido_sga', 'data_pedido', 'itens'):
                attrs.pop(campo, None)
        if inst is None and not (attrs.get('cliente') or '').strip():
            raise serializers.ValidationError({'cliente': 'Informe o cliente.'})
        return attrs

    def _gravar_itens(self, prog, itens):
        prog.itens.all().delete()
        novos = []
        for i in itens:
            produto = i.get('produto')
            qtd = float(i.get('quantidade') or 0)
            if produto is None:
                continue
            novos.append(ItemProgramacao(
                programacao=prog, produto=produto, descricao=produto.nome, quantidade=Decimal(str(qtd)),
                peso_kg=Decimal(str(regras.peso_item(qtd, produto, 0))),
            ))
        ItemProgramacao.objects.bulk_create(novos)

    def create(self, validated):
        itens = validated.pop('itens', [])
        validated['manual'] = True
        validated['filial'] = self.context['filial']
        prog = Programacao.objects.create(**validated)
        self._gravar_itens(prog, itens)
        return prog

    def update(self, instance, validated):
        itens = validated.pop('itens', None)
        prog = super().update(instance, validated)
        if itens is not None and prog.manual:
            self._gravar_itens(prog, itens)
        return prog


class MovimentoEstoqueSerializer(serializers.ModelSerializer):
    produto_nome = serializers.CharField(source='produto.nome', read_only=True)
    criado_por_nome = serializers.SerializerMethodField()

    class Meta:
        model = MovimentoEstoque
        fields = ['id', 'filial', 'produto', 'produto_nome', 'data', 'tipo', 'quantidade', 'nota_sga', 'nota_numero',
                  'origem', 'observacao', 'criado_em', 'criado_por_nome']
        read_only_fields = ['filial', 'nota_sga', 'nota_numero', 'criado_em']

    def get_criado_por_nome(self, obj):
        return nome_usuario(obj.criado_por)

    def validate_quantidade(self, valor):
        if valor is None or valor <= 0:
            raise serializers.ValidationError('A quantidade precisa ser maior que zero.')
        return valor

    def validate(self, attrs):
        produto = attrs.get('produto') or (self.instance.produto if self.instance else None)
        filial = self.instance.filial if self.instance else self.context['filial']
        if produto and produto.filial != filial:
            raise serializers.ValidationError({'produto': 'Produto de outra filial.'})
        if self.instance and self.instance.nota_sga:
            raise serializers.ValidationError('Entrada vinda do SGA: desfaça o recebimento da nota em Transferências.')
        return attrs


class AnotacaoMatrizSerializer(serializers.ModelSerializer):
    class Meta:
        model = AnotacaoMatriz
        fields = ['pedido_sga', 'frete', 'observacao', 'atualizado_em']
        read_only_fields = ['atualizado_em']


class FreteCidadeSerializer(serializers.ModelSerializer):
    calculado = serializers.SerializerMethodField()

    class Meta:
        model = FreteCidade
        fields = ['id', 'filial', 'municipio', 'pedagio_munck', 'retorno_munck', 'pedagio_ze', 'frete_ze',
                  'observacao', 'calculado']
        read_only_fields = ['filial']

    def get_calculado(self, obj):
        return regras.frete(obj, self.context['config'])


class InfoEntregaClienteSerializer(serializers.ModelSerializer):
    class Meta:
        model = InfoEntregaCliente
        fields = ['id', 'filial', 'cliente_cod', 'cliente', 'cidade', 'observacao', 'atualizado_em']
        read_only_fields = ['filial', 'atualizado_em']

    def validate_cliente(self, valor):
        valor = (valor or '').strip().upper()
        if not valor:
            raise serializers.ValidationError('Informe o cliente.')
        return valor


class PrecoTabelaSerializer(serializers.ModelSerializer):
    """`revenda_com_frete` = revenda + % de frete da configuração (colunas G/H da aba TABELA)."""

    frete_valor = serializers.SerializerMethodField()
    revenda_com_frete = serializers.SerializerMethodField()
    atualizado_por_nome = serializers.SerializerMethodField()
    foto = serializers.SerializerMethodField()

    class Meta:
        model = PrecoTabela
        fields = ['id', 'filial', 'linha', 'produto', 'embalagem', 'unidade', 'preco_gc', 'preco_mc', 'preco_revenda',
                  'frete', 'ordem', 'ativo', 'observacao', 'frete_valor', 'revenda_com_frete', 'atualizado_em',
                  'atualizado_por_nome', 'foto']
        read_only_fields = ['filial', 'atualizado_em']

    def validate_produto(self, valor):
        valor = ' '.join((valor or '').split()).upper()
        if not valor:
            raise serializers.ValidationError('Informe o produto.')
        return valor

    def validate_linha(self, valor):
        return ' '.join((valor or '').split()).upper()

    def get_frete_valor(self, obj):
        return regras.frete_tabela(obj, self.context['config'])[0]

    def get_foto(self, obj):
        if '_fotos_nome' not in self.context:  # uma consulta por listagem, não por linha
            self.context['_fotos_nome'] = fotos_por_descricao()
        return foto_por_nome(obj.linha, obj.produto, obj.embalagem, self.context['_fotos_nome'])

    def get_revenda_com_frete(self, obj):
        return regras.frete_tabela(obj, self.context['config'])[1]

    def get_atualizado_por_nome(self, obj):
        return nome_usuario(obj.atualizado_por) if obj.atualizado_por_id else ''


class AvisoReajusteSerializer(serializers.ModelSerializer):
    avisado_por_nome = serializers.SerializerMethodField()

    class Meta:
        model = AvisoReajuste
        fields = ['id', 'reajuste', 'cliente_cod', 'cliente', 'cidade', 'vendedor', 'tabela', 'observacao', 'avisado',
                  'avisado_em', 'avisado_por_nome']
        read_only_fields = ['avisado_em', 'avisado_por_nome']

    def validate_cliente(self, valor):
        valor = ' '.join((valor or '').split()).upper()
        if not valor:
            raise serializers.ValidationError('Informe o cliente.')
        return valor

    def get_avisado_por_nome(self, obj):
        return nome_usuario(obj.avisado_por) if obj.avisado_por_id else ''


class ReajusteSerializer(serializers.ModelSerializer):
    total = serializers.IntegerField(read_only=True, default=0)
    avisados = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Reajuste
        fields = ['id', 'filial', 'nome', 'vigencia', 'encerrado', 'observacao', 'criado_em', 'total', 'avisados']
        read_only_fields = ['filial', 'criado_em']

    def validate_nome(self, valor):
        valor = ' '.join((valor or '').split())
        if not valor:
            raise serializers.ValidationError('Dê um nome ao reajuste (ex.: Reajuste janeiro/2027).')
        return valor


class CapacidadeCarregamentoSerializer(serializers.ModelSerializer):
    class Meta:
        model = CapacidadeCarregamento
        fields = ['id', 'data', 'capacidade', 'observacao']


class CargaAvulsaSerializer(serializers.ModelSerializer):
    class Meta:
        model = CargaAvulsa
        fields = ['id', 'filial', 'data', 'descricao', 'motorista', 'volumes', 'veiculo', 'observacao']
        read_only_fields = ['filial']

    def validate_descricao(self, valor):
        valor = ' '.join((valor or '').split()).upper()
        if not valor:
            raise serializers.ValidationError('Descreva a carga (ex.: CIMENTO).')
        return valor

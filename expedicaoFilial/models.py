"""
Expedição da filial (CD MPA) — substitui as planilhas "PEDIDOS OK" e
"PEDIDOS_TESTE_automatizado" (02/12/2026).

O que vem do SGA e NÃO se digita mais:
- pedidos da filial (PEDFIL) com saldo, com itens e peso;
- transferências recebidas (notas 5151 da matriz e 6151 da UP ATM para o
  cliente 2 "DB POA", que é o CD MPA);
- venda faturada das últimas semanas (demanda → mínimo/máximo sugerido);
- pedidos da equipe que saem pela matriz e as cargas compostas (CARGAFRAC).

O que a filial digita aqui: a programação de cada pedido (forma de entrega,
dia, motorista e viagem do munck, espaço da retira), a saída, os ajustes de
estoque, os fretes por cidade e as observações de entrega dos clientes.
"""
from decimal import Decimal

from django.conf import settings
from django.db import models

FILIAL_MPA = 1


def nome_usuario(user) -> str:
    if not user:
        return ''
    return user.get_full_name() or user.username


class ConfigFilial(models.Model):
    """Parâmetros da aba CADASTRO (células amarelas) + o que o módulo precisa saber da filial."""

    filial = models.PositiveSmallIntegerField(primary_key=True)
    nome = models.CharField(max_length=60, default='CD MPA')
    # Saldo inicial dos produtos vale a partir desta data: saídas e entradas antes dela não contam.
    data_saldo_inicial = models.DateField(null=True, blank=True)
    munck_paletes_max = models.DecimalField(max_digits=6, decimal_places=2, default=10)
    munck_peso_max_kg = models.DecimalField(max_digits=9, decimal_places=2, default=15000)
    viagens_por_dia = models.PositiveSmallIntegerField(default=3)
    espacos_retira = models.PositiveSmallIntegerField(default=30)
    # Sugestão de mínimo/máximo (aba DEMANDA MPA).
    dias_uteis_semana = models.PositiveSmallIntegerField(default=5)
    cobertura_min_dias = models.DecimalField(max_digits=5, decimal_places=2, default=2)
    cobertura_max_dias = models.DecimalField(max_digits=5, decimal_places=2, default=5)
    semanas_demanda = models.PositiveSmallIntegerField(default=26)
    semanas_regular = models.PositiveSmallIntegerField(default=13)
    semanas_ocasional = models.PositiveSmallIntegerField(default=4)
    # Cliente do SGA que representa a filial nas notas de transferência (2 = "DB POA").
    cliente_sga_destino = models.PositiveIntegerField(default=2)
    # Vendedores (REPCOD) da equipe: filtra a aba "Matriz" e os carregamentos.
    repcods_equipe = models.JSONField(default=list, blank=True)
    # Aba FRETES: parâmetros das contas e as regras escritas embaixo da tabela.
    frete_munck_ton_padrao = models.DecimalField(max_digits=5, decimal_places=2, default=12)
    frete_munck_ton_autorizado = models.DecimalField(max_digits=5, decimal_places=2, default=14)
    frete_ze_ton = models.DecimalField(max_digits=5, decimal_places=2, default=15)
    frete_ze_acrescimo_pct = models.DecimalField(max_digits=5, decimal_places=2, default=11)
    frete_ze_mais_pct = models.DecimalField(max_digits=5, decimal_places=2, default=10)
    frete_ze_fin_pct = models.DecimalField(max_digits=5, decimal_places=2, default=25)
    regras_frete_munck = models.TextField(blank=True, default='')
    regras_frete_ze = models.TextField(blank=True, default='')
    # Aba TABELA: % de frete somado ao preço de revenda (células J7/J8 da planilha).
    frete_pct_argamassa = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('9.86'))
    frete_pct_cal = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('8.64'))
    tabela_vigencia = models.DateField(null=True, blank=True)
    # Aba CARREGAMENTO: quanto a matriz carrega por dia (sacos/volumes) para a equipe.
    carregamento_capacidade_dia = models.PositiveIntegerField(default=3000)
    # Lotação de referência dos veículos das cargas da matriz (o SGA não guarda): esquema de montagem e barras.
    lotacao_carreta_t = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('32'))
    lotacao_caminhao_t = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('18'))
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Configuração da filial'
        verbose_name_plural = 'Configurações da filial'

    def __str__(self):
        return f'{self.filial} — {self.nome}'


class ProdutoFilial(models.Model):
    """
    Produto como a filial chama (aba CADASTRO): "GROSSA C/ FIBRA", "FIN PÓ INT".

    ``codigos``: ``[{"cod": 29905, "fator": 1}, …]`` — todos os ESTQCOD do SGA que
    são este produto: o da venda na MPA, os antigos e os da UP ATM (que tem
    códigos próprios). ``fator`` converte a quantidade do código para a unidade
    da filial (17726 = caixa com 6 baldes de 3 kg ⇒ fator 6).
    """

    filial = models.PositiveSmallIntegerField(default=FILIAL_MPA, db_index=True)
    nome = models.CharField(max_length=60)
    codigos = models.JSONField(default=list, blank=True)
    peso_kg = models.DecimalField(max_digits=8, decimal_places=3, default=0)
    un_palete = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    saldo_inicial = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    # Vazio = usa o sugerido pela demanda.
    minimo = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    maximo = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    ordem = models.PositiveIntegerField(default=0)
    ativo = models.BooleanField(default=True)
    observacao = models.CharField(max_length=255, blank=True, default='')
    # 09/12/2026: o SGA não tem foto destes produtos (ESTOQUEFOTO vazio nos 37); a filial envia. Miniatura ≤ 800 px.
    imagem = models.ImageField(upload_to='expedicao_filial/produtos/', blank=True, default='')

    class Meta:
        ordering = ['filial', 'ordem', 'nome']
        unique_together = [('filial', 'nome')]

    def __str__(self):
        return self.nome


class Motorista(models.Model):
    filial = models.PositiveSmallIntegerField(default=FILIAL_MPA, db_index=True)
    nome = models.CharField(max_length=60)
    ativo = models.BooleanField(default=True)
    ordem = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['filial', 'ordem', 'nome']
        unique_together = [('filial', 'nome')]

    def __str__(self):
        return self.nome


class FormaEntrega(models.Model):
    """MUNCK, RETIRA, FILIAL, PRODOCIMO, ZE IVAN, TRANSPORTADORA…"""

    filial = models.PositiveSmallIntegerField(default=FILIAL_MPA, db_index=True)
    nome = models.CharField(max_length=60)
    # Entra na agenda do munck (dia + motorista + viagem, com limite de peso e paletes).
    agenda_munck = models.BooleanField(default=False)
    # Ocupa um espaço da retira até o cliente buscar.
    retira = models.BooleanField(default=False)
    ativo = models.BooleanField(default=True)
    ordem = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['filial', 'ordem', 'nome']
        unique_together = [('filial', 'nome')]

    def __str__(self):
        return self.nome


class Programacao(models.Model):
    """
    Um pedido da filial e como ele sai. Nasce sozinho do SGA (``pedido_sga``) ou
    à mão (pedido ainda sem número, como os "sem nº" da agenda da planilha).
    """

    filial = models.PositiveSmallIntegerField(default=FILIAL_MPA, db_index=True)
    pedido_sga = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    manual = models.BooleanField(default=False)
    cliente_cod = models.PositiveIntegerField(null=True, blank=True)
    cliente = models.CharField(max_length=120, blank=True, default='')
    cidade = models.CharField(max_length=80, blank=True, default='')
    vendedor = models.CharField(max_length=80, blank=True, default='')
    repcod = models.PositiveIntegerField(null=True, blank=True)
    data_pedido = models.DateField(null=True, blank=True)

    forma = models.ForeignKey(FormaEntrega, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    data_prevista = models.DateField(null=True, blank=True, db_index=True)
    motorista = models.ForeignKey(Motorista, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    viagem = models.PositiveSmallIntegerField(default=1)
    ordem_viagem = models.PositiveIntegerField(default=0)
    espaco_retira = models.PositiveSmallIntegerField(null=True, blank=True)
    data_saida = models.DateField(null=True, blank=True, db_index=True)
    cancelado = models.BooleanField(default=False)
    observacao = models.TextField(blank=True, default='')

    # Espelho do SGA na última sincronização.
    sga_situacao = models.SmallIntegerField(null=True, blank=True)  # PEDSIT
    sga_saldo = models.BooleanField(default=True)                   # ainda tem saldo a despachar
    sga_nota = models.CharField(max_length=60, blank=True, default='')
    sga_sincronizado_em = models.DateTimeField(null=True, blank=True)

    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)
    atualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                       on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-data_pedido', '-pedido_sga', '-id']
        constraints = [
            # Sem número (manual) fica NULL, e NULL não colide em índice único no MySQL.
            models.UniqueConstraint(fields=['filial', 'pedido_sga'], name='expfil_prog_pedido_unico'),
        ]

    def __str__(self):
        return f'{self.pedido_sga or "sem nº"} — {self.cliente}'


class ItemProgramacao(models.Model):
    programacao = models.ForeignKey(Programacao, on_delete=models.CASCADE, related_name='itens')
    produto = models.ForeignKey(ProdutoFilial, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    estq_cod = models.PositiveIntegerField(null=True, blank=True)
    descricao = models.CharField(max_length=150, blank=True, default='')
    # Na unidade da filial (já multiplicada pelo fator do código).
    quantidade = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    peso_kg = models.DecimalField(max_digits=12, decimal_places=3, default=0)

    class Meta:
        ordering = ['id']


class MovimentoEstoque(models.Model):
    """Entradas e ajustes. As saídas de venda são as programações com data de saída."""

    TRANSF = 'TRANSF'
    AJUSTE_MAIS = 'AJUSTE+'
    AJUSTE_MENOS = 'AJUSTE-'
    TIPOS = [(TRANSF, 'Transferência recebida'), (AJUSTE_MAIS, 'Ajuste +'), (AJUSTE_MENOS, 'Ajuste −')]

    filial = models.PositiveSmallIntegerField(default=FILIAL_MPA, db_index=True)
    produto = models.ForeignKey(ProdutoFilial, on_delete=models.PROTECT, related_name='movimentos')
    data = models.DateField(db_index=True)
    tipo = models.CharField(max_length=8, choices=TIPOS)
    quantidade = models.DecimalField(max_digits=12, decimal_places=2)
    # Transferência vinda do SGA: NFCOD da nota (uma nota só entra uma vez).
    nota_sga = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    nota_numero = models.PositiveIntegerField(null=True, blank=True)
    origem = models.CharField(max_length=60, blank=True, default='')
    observacao = models.CharField(max_length=255, blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-data', '-id']


class NotaIgnorada(models.Model):
    """Transferência do SGA que a filial decidiu não lançar (nota errada, devolvida)."""

    filial = models.PositiveSmallIntegerField(default=FILIAL_MPA)
    nota_sga = models.PositiveIntegerField()
    motivo = models.CharField(max_length=255, blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name='+')

    class Meta:
        unique_together = [('filial', 'nota_sga')]


class AnotacaoMatriz(models.Model):
    """O que a aba MATRIZ tinha além do SGA: tipo de frete e observação do pedido."""

    pedido_sga = models.PositiveIntegerField(unique=True)
    frete = models.CharField(max_length=60, blank=True, default='')
    observacao = models.CharField(max_length=255, blank=True, default='')
    atualizado_em = models.DateTimeField(auto_now=True)
    atualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                       on_delete=models.SET_NULL, related_name='+')


class FreteCidade(models.Model):
    """Aba FRETES: uma linha por município do litoral/região."""

    filial = models.PositiveSmallIntegerField(default=FILIAL_MPA, db_index=True)
    municipio = models.CharField(max_length=80)
    pedagio_munck = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    retorno_munck = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    # Vazio = metade do pedágio do munck (fórmula da planilha).
    pedagio_ze = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    frete_ze = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    observacao = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        ordering = ['filial', 'municipio']
        unique_together = [('filial', 'municipio')]


class InfoEntregaCliente(models.Model):
    """Aba INF ENTREGAS: "tem empilhadeira", "precisa chapa"… aparece na programação."""

    filial = models.PositiveSmallIntegerField(default=FILIAL_MPA, db_index=True)
    cliente_cod = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    cliente = models.CharField(max_length=120)
    cidade = models.CharField(max_length=80, blank=True, default='')
    observacao = models.CharField(max_length=255)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['cliente']


# ── Aba TABELA ──────────────────────────────────────────────────────────────

class PrecoTabela(models.Model):
    """Uma linha da tabela de preços da filial (GC, MC e Revenda)."""

    FRETE_NENHUM, FRETE_ARGAMASSA, FRETE_CAL = '', 'argamassa', 'cal'
    FRETES = [(FRETE_NENHUM, 'Sem frete'), (FRETE_ARGAMASSA, 'Argamassa'), (FRETE_CAL, 'Cal')]

    filial = models.PositiveSmallIntegerField(default=FILIAL_MPA, db_index=True)
    linha = models.CharField(max_length=60, blank=True, default='')
    produto = models.CharField(max_length=120)
    embalagem = models.CharField(max_length=30, blank=True, default='')
    unidade = models.CharField(max_length=60, blank=True, default='')
    preco_gc = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    preco_mc = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    preco_revenda = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    frete = models.CharField(max_length=12, choices=FRETES, blank=True, default=FRETE_NENHUM)
    ordem = models.PositiveIntegerField(default=0)
    ativo = models.BooleanField(default=True)
    observacao = models.CharField(max_length=255, blank=True, default='')
    atualizado_em = models.DateTimeField(auto_now=True)
    atualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                       on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['filial', 'ordem', 'id']


# ── Aba AVISO REAJUSTE ──────────────────────────────────────────────────────

class Reajuste(models.Model):
    """Uma rodada de reajuste: a lista de quem já foi avisado e de quem falta."""

    filial = models.PositiveSmallIntegerField(default=FILIAL_MPA, db_index=True)
    nome = models.CharField(max_length=80)
    vigencia = models.DateField(null=True, blank=True)
    encerrado = models.BooleanField(default=False)
    observacao = models.CharField(max_length=255, blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['filial', '-criado_em']


class AvisoReajuste(models.Model):
    reajuste = models.ForeignKey(Reajuste, on_delete=models.CASCADE, related_name='avisos')
    cliente_cod = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    cliente = models.CharField(max_length=120)
    cidade = models.CharField(max_length=80, blank=True, default='')
    vendedor = models.CharField(max_length=80, blank=True, default='')
    tabela = models.CharField(max_length=60, blank=True, default='')
    observacao = models.CharField(max_length=255, blank=True, default='')
    avisado = models.BooleanField(default=False)
    avisado_em = models.DateTimeField(null=True, blank=True)
    avisado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['reajuste', 'cliente']


# ── Aba CARREGAMENTO ────────────────────────────────────────────────────────

class CapacidadeCarregamento(models.Model):
    """Dia em que a matriz carrega diferente do padrão (ex.: 3.750 em vez de 3.000)."""

    filial = models.PositiveSmallIntegerField(default=FILIAL_MPA, db_index=True)
    data = models.DateField()
    capacidade = models.PositiveIntegerField()
    observacao = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        ordering = ['filial', 'data']
        unique_together = [('filial', 'data')]


class CargaAvulsa(models.Model):
    """Carga que ocupa o carregamento mas não está no SGA (ex.: cimento da Buenas)."""

    filial = models.PositiveSmallIntegerField(default=FILIAL_MPA, db_index=True)
    data = models.DateField(db_index=True)
    descricao = models.CharField(max_length=120)
    motorista = models.CharField(max_length=60, blank=True, default='')
    volumes = models.DecimalField(max_digits=10, decimal_places=1, default=0)
    veiculo = models.CharField(max_length=10, blank=True, default='',
                               choices=[('', '—'), ('carreta', 'Carreta'), ('caminhao', 'Caminhão')])
    observacao = models.CharField(max_length=255, blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['filial', 'data', 'id']

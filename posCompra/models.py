from django.conf import settings
from django.db import models


class AcompanhamentoOC(models.Model):
    """O que o Manager acrescenta à ordem de compra do SGA: forma de pagamento combinada e observação
    da conferência. Uma linha por OC, criada na primeira edição."""
    oc = models.PositiveIntegerField(unique=True)
    pagamento = models.CharField(max_length=120, blank=True, default='')
    observacao = models.TextField(blank=True, default='')
    # 18/12/2026: previsão de entrega combinada com o fornecedor; vazia = vale a do SGA (pedido + prazo).
    previsao_manual = models.DateField(null=True, blank=True)
    atualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name='+')
    atualizado_em = models.DateTimeField(auto_now=True)
    # 23/12/2026: quem escreveu a observação e quando (atualizado_* muda também com pagamento/previsão).
    observacao_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name='+')
    observacao_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'acompanhamento de ordem de compra'
        verbose_name_plural = 'acompanhamentos de ordens de compra'

    def __str__(self):
        return f'OC {self.oc}'


class MaterialConserto(models.Model):
    """18/12/2026: material enviado ao fornecedor para conserto (motor, bomba, redutor...). Cadastro do Manager;
    a ordem de compra do SGA é opcional e só se liga pelo número."""
    ENVIADO, ORCAMENTO, SERVICO, RETORNANDO, RECEBIDO = 'enviado', 'orcamento', 'servico', 'retornando', 'recebido'
    SITUACOES = [(ENVIADO, 'Enviado ao fornecedor'), (ORCAMENTO, 'Aguardando orçamento'),
                 (SERVICO, 'Realizando serviço'), (RETORNANDO, 'Retornando'), (RECEBIDO, 'Recebido')]

    oc = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    codigo = models.CharField(max_length=30, blank=True, default='')
    nome = models.CharField(max_length=200)
    comprador = models.CharField(max_length=80, blank=True, default='')
    fornecedor = models.CharField(max_length=200, blank=True, default='')
    data_envio = models.DateField(null=True, blank=True)
    situacao = models.CharField(max_length=12, choices=SITUACOES, default=ENVIADO)
    previsao = models.DateField(null=True, blank=True)
    pagamento = models.CharField(max_length=120, blank=True, default='')
    observacao = models.TextField(blank=True, default='')
    recebido_em = models.DateField(null=True, blank=True)
    # 18/12/2026 (2ª etapa): linha que veio da nota de remessa para conserto do SGA (CFOP 5915/6915).
    # chave_sga = ITEMNOTAFISCAL.INFNUM; retorno_* = nota de entrada de retorno (1916/2916) casada por item + CNPJ.
    origem = models.CharField(max_length=6, default='manual')   # 'sga' | 'manual'
    chave_sga = models.PositiveBigIntegerField(null=True, blank=True, unique=True)
    nf_numero = models.PositiveBigIntegerField(null=True, blank=True)
    quantidade = models.FloatField(null=True, blank=True)
    valor = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    retorno_nf = models.PositiveBigIntegerField(null=True, blank=True)
    retorno_data = models.DateField(null=True, blank=True)
    quant_retornada = models.FloatField(default=0)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+')
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name='+')
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-data_envio', '-id']
        verbose_name = 'material em conserto'
        verbose_name_plural = 'materiais em conserto'

    def __str__(self):
        return f'{self.codigo} {self.nome}'.strip()

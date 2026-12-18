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

    class Meta:
        verbose_name = 'acompanhamento de ordem de compra'
        verbose_name_plural = 'acompanhamentos de ordens de compra'

    def __str__(self):
        return f'OC {self.oc}'

"""
Manutenção Pesada (16/12/2026): mural dos equipamentos pesados (TAG começando por VEC no SGA).

O SGA não diz se o equipamento está operando: a situação é marcada aqui pela manutenção (com sugestão
quando há OS ativa com "EQUIPAMENTO PARADO"/"RESTRIÇÕES" no SGA). As OS continuam sendo do SGA: aqui só
se guarda o vínculo (número da OS) com o problema do equipamento.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone

OPERANDO, RESTRICAO, PARADO = 'OPERANDO', 'RESTRICAO', 'PARADO'
SITUACOES = [(OPERANDO, 'Operando'), (RESTRICAO, 'Operando com restrição'), (PARADO, 'Fora de operação')]


class SituacaoEquipamento(models.Model):
    """Situação atual de um equipamento (um registro por EQPCOD; sem registro = operando)."""
    equipamento = models.IntegerField(unique=True, help_text='EQUIPAMENTO.EQPCOD do SGA')
    tag = models.CharField(max_length=60, blank=True, default='')
    situacao = models.CharField(max_length=12, choices=SITUACOES, default=OPERANDO)
    problema = models.TextField(blank=True, default='')
    previsao_retorno = models.DateField(null=True, blank=True)
    desde = models.DateTimeField(default=timezone.now, help_text='Quando entrou na situação atual')
    atualizado_em = models.DateTimeField(auto_now=True)
    atualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                       on_delete=models.SET_NULL, related_name='+')

    class Meta:
        verbose_name = 'situação do equipamento'

    def __str__(self):
        return f'{self.tag or self.equipamento}: {self.situacao}'


class VinculoOS(models.Model):
    """OS do SGA ligada ao problema do equipamento."""
    equipamento = models.IntegerField(db_index=True)
    os = models.IntegerField(help_text='MANUTENCAO.MANCOD do SGA')
    observacao = models.CharField(max_length=300, blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name='+')

    class Meta:
        unique_together = ('equipamento', 'os')
        ordering = ['-criado_em']


class HistoricoSituacao(models.Model):
    """Cada gravação da situação (quem, quando, o quê) — linha do tempo no detalhe."""
    equipamento = models.IntegerField(db_index=True)
    situacao = models.CharField(max_length=12, choices=SITUACOES)
    problema = models.TextField(blank=True, default='')
    previsao_retorno = models.DateField(null=True, blank=True)
    evento = models.CharField(max_length=200, blank=True, default='')
    em = models.DateTimeField(auto_now_add=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-em', '-id']

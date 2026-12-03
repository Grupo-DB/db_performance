"""Aniversariantes de tempo de empresa (pedido do RH, 03/12/2026).

Duas vezes por ano o RH faz o almoço dos aniversariantes de empresa e precisa, para cada
evento, dos nomes completos e de quantos anos cada um comemora — o brinde e a camiseta são
pedidos por ano comemorado. Os anos são lançados À MÃO (pedido do RH); a tela só sugere a
partir da data de admissão do cadastro, e o RH confirma ou corrige.

``Evento`` (almoço de 15/12/2026) → ``Homenageado`` (nome, anos, camiseta, brinde, entrega).
O homenageado guarda nome/setor/cargo/admissão do momento do lançamento: o cadastro pode
mudar (ou a pessoa sair) e a lista do evento continua como foi.
"""
from django.db import models

from avaliacoes.management.models import Colaborador

TAMANHOS_CAMISETA = ['PP', 'P', 'M', 'G', 'GG', 'XG', 'XGG', 'EG']


class Evento(models.Model):
    nome = models.CharField(max_length=120, default='Almoço dos aniversariantes')
    data = models.DateField(help_text='Dia do almoço.')
    # Aniversários de admissão que este evento cobre (ex.: 01/07 a 31/12). Só orienta a sugestão.
    periodo_inicio = models.DateField(null=True, blank=True)
    periodo_fim = models.DateField(null=True, blank=True)
    observacao = models.TextField(blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-data', '-id']

    def __str__(self):
        return f'{self.nome} ({self.data:%d/%m/%Y})'


class Homenageado(models.Model):
    evento = models.ForeignKey(Evento, on_delete=models.CASCADE, related_name='homenageados')
    colaborador = models.ForeignKey(Colaborador, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='homenagens_tempo_empresa')
    nome = models.CharField(max_length=150)
    setor = models.CharField(max_length=150, blank=True, default='')
    cargo = models.CharField(max_length=150, blank=True, default='')
    data_admissao = models.DateField(null=True, blank=True)
    anos = models.PositiveSmallIntegerField(help_text='Anos de empresa que comemora neste evento (manual).')
    tamanho_camiseta = models.CharField(max_length=5, blank=True, default='')
    brinde_pedido = models.BooleanField(default=False)
    camiseta_pedida = models.BooleanField(default=False)
    entregue = models.BooleanField(default=False)
    observacao = models.CharField(max_length=255, blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-anos', 'nome']

    def __str__(self):
        return f'{self.nome} — {self.anos} anos'

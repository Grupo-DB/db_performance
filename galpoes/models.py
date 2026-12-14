"""Medição do estoque nos galpões (piloto 14/12/2026: graneleiro da FCM 3).

A pessoa desenha as pilhas na planta (pilha cônica pelo ângulo de repouso, crista, camada, apagar);
o desenho fica guardado como a LISTA DE OPERAÇÕES, para reabrir e ajustar, e a tela grava junto o
volume e as toneladas que calculou. Depois entram a trena a laser (alturas por ponto) e o 3D por fotos.
"""
from django.conf import settings
from django.db import models


class Galpao(models.Model):
    nome = models.CharField(max_length=100)
    unidade = models.CharField(max_length=60, blank=True, default='')
    material = models.CharField(max_length=80, blank=True, default='')
    # Medidas INTERNAS. Corte transversal: muros até o beiral e cobertura em arco até a cumeeira.
    largura_m = models.DecimalField(max_digits=6, decimal_places=2)
    comprimento_m = models.DecimalField(max_digits=6, decimal_places=2)
    altura_cumeeira_m = models.DecimalField(max_digits=5, decimal_places=2)
    altura_beiral_m = models.DecimalField(max_digits=5, decimal_places=2)
    COBERTURAS = [('ARCO', 'Arco'), ('DUAS_AGUAS', 'Duas águas (reta até a cumeeira)')]
    cobertura = models.CharField(max_length=12, choices=COBERTURAS, default='ARCO')
    folga_teto_m = models.DecimalField(max_digits=4, decimal_places=2, default=1,
                                       help_text='Distância mínima entre o material e a cobertura')
    angulo_repouso = models.DecimalField(max_digits=4, decimal_places=1, default=45)
    densidade_kg_m3 = models.DecimalField(max_digits=7, decimal_places=1)
    contorno = models.JSONField(default=list, blank=True, help_text='Cantos [lat, lng] no mapa')
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ['nome']

    def __str__(self):
        return self.nome


class Medicao(models.Model):
    METODOS = [('DESENHO', 'Desenho na planta'), ('TRENA', 'Alturas medidas'), ('ESCANEAMENTO', 'Escaneamento 3D')]

    galpao = models.ForeignKey(Galpao, on_delete=models.CASCADE, related_name='medicoes')
    data = models.DateField()
    metodo = models.CharField(max_length=15, choices=METODOS, default='DESENHO')
    desenho = models.JSONField(default=list, blank=True, help_text='Operações do desenho, na ordem')
    # Parâmetros usados no cálculo (o galpão pode mudar depois; a medição fica como foi feita)
    parametros = models.JSONField(default=dict, blank=True)
    volume_m3 = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    toneladas = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    area_m2 = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    ocupacao_pct = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    observacao = models.TextField(blank=True, default='')
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='medicoes_galpao')
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-data', '-id']


class FotoMedicao(models.Model):
    """Foto do galpão anexada à medição (a que a IA leu ou só para quem revisar conferir o desenho)."""
    PONTOS = [('INICIO', 'Na ponta 0 m, olhando para o fundo'), ('FIM', 'Na ponta do fundo, olhando para a ponta 0 m')]

    medicao = models.ForeignKey(Medicao, on_delete=models.CASCADE, related_name='fotos')
    imagem = models.ImageField(upload_to='galpoes/%Y/%m/')
    ponto = models.CharField(max_length=8, choices=PONTOS, default='INICIO')
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']

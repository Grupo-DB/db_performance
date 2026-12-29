"""Financeiro no Manager (29/12/2026, pedido do Financeiro):

1. Prestação de contas do cartão corporativo (comercial e ATM): a pessoa lança as despesas da semana com
   o comprovante e envia; o Crédito confere item a item (ok ou glosa) e dá a prestação por conferida.
   Antes: formulário Word mandado por e-mail toda sexta.
2. Apresentações em HTML do Planejamento Financeiro (semanal, só Gerentes Executivos e Direção) e dos
   Índices de Inadimplência (mensal, todos): guardadas aqui, com aviso no sino e push ao publicar.

Arquivos (comprovantes e HTML) ficam em privado/financas, FORA do MEDIA_ROOT: o nginx serve /media sem login.
"""
from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.storage import FileSystemStorage
from django.db import models

privado = FileSystemStorage(location=str(settings.BASE_DIR / 'privado' / 'financas'))


class PrestacaoCartao(models.Model):
    STATUS = [('RASCUNHO', 'Em preenchimento'), ('ENVIADA', 'Enviada ao Crédito'), ('DEVOLVIDA', 'Devolvida para corrigir'),
              ('CONFERIDA', 'Conferida')]

    usuario = models.ForeignKey(User, on_delete=models.PROTECT, related_name='prestacoes_cartao')
    semana_inicio = models.DateField(help_text='Segunda-feira da semana das despesas')
    semana_fim = models.DateField()
    cartao_final = models.CharField(max_length=4, blank=True, default='', help_text='4 últimos dígitos do cartão (opcional)')
    observacao = models.TextField(blank=True, default='')
    status = models.CharField(max_length=10, choices=STATUS, default='RASCUNHO', db_index=True)
    enviada_em = models.DateTimeField(null=True, blank=True)
    devolvida_em = models.DateTimeField(null=True, blank=True)
    motivo_devolucao = models.TextField(blank=True, default='')
    conferida_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    conferida_em = models.DateTimeField(null=True, blank=True)
    parecer = models.TextField(blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-semana_inicio', '-id']
        constraints = [models.UniqueConstraint(fields=['usuario', 'semana_inicio'], name='prestacao_cartao_semana')]

    def __str__(self):
        return f'{self.usuario} · {self.semana_inicio:%d/%m/%Y}'


class ItemCartao(models.Model):
    TIPOS = [('ALIMENTACAO', 'Alimentação'), ('COMBUSTIVEL', 'Combustível'), ('ESTACIONAMENTO', 'Estacionamento'),
             ('HOSPEDAGEM', 'Hospedagem'), ('PEDAGIO', 'Pedágio'), ('MANUTENCAO', 'Manutenção'), ('OUTROS', 'Outros')]
    CONFERENCIA = [('PENDENTE', 'A conferir'), ('OK', 'Conferido'), ('GLOSADO', 'Glosado')]

    prestacao = models.ForeignKey(PrestacaoCartao, on_delete=models.CASCADE, related_name='itens')
    data = models.DateField()
    tipo = models.CharField(max_length=15, choices=TIPOS)
    descricao = models.CharField(max_length=200, blank=True, default='')
    valor = models.DecimalField(max_digits=10, decimal_places=2)
    comprovante = models.FileField(storage=privado, upload_to='comprovantes/%Y/%m', blank=True, max_length=255)
    comprovante_nome = models.CharField(max_length=200, blank=True, default='')
    conferencia = models.CharField(max_length=10, choices=CONFERENCIA, default='PENDENTE')
    motivo_glosa = models.CharField(max_length=300, blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['data', 'id']


class Publicacao(models.Model):
    CANAIS = [('PLANEJAMENTO', 'Planejamento Financeiro'), ('INADIMPLENCIA', 'Índices de Inadimplência')]

    canal = models.CharField(max_length=15, choices=CANAIS, db_index=True)
    titulo = models.CharField(max_length=200)
    referencia = models.DateField(help_text='Data da semana (planejamento) ou 1º dia do mês (inadimplência)')
    observacao = models.TextField(blank=True, default='')
    arquivo = models.FileField(storage=privado, upload_to='publicacoes/%Y', max_length=255)
    arquivo_nome = models.CharField(max_length=200)
    tamanho = models.PositiveIntegerField(default=0)
    sha256 = models.CharField(max_length=64, db_index=True)
    publicado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    publicado_em = models.DateTimeField(auto_now_add=True)
    ativa = models.BooleanField(default=True, help_text='Removida pelo Financeiro = False (o arquivo fica guardado)')

    class Meta:
        ordering = ['-referencia', '-publicado_em']


class LeituraPublicacao(models.Model):
    publicacao = models.ForeignKey(Publicacao, on_delete=models.CASCADE, related_name='leituras')
    usuario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='+')
    primeira_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['publicacao', 'usuario'], name='leitura_publicacao_unica')]


class NotificacaoFinancas(models.Model):
    TIPOS = [('PUBLICACAO', 'Apresentação publicada'), ('ENVIADA', 'Prestação do cartão para conferir'),
             ('DEVOLVIDA', 'Prestação devolvida'), ('CONFERIDA', 'Prestação conferida')]

    usuario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notificacoes_financas')
    tipo = models.CharField(max_length=12, choices=TIPOS)
    mensagem = models.CharField(max_length=300)
    url = models.CharField(max_length=200)
    publicacao = models.ForeignKey(Publicacao, on_delete=models.CASCADE, null=True, blank=True, related_name='+')
    prestacao = models.ForeignKey(PrestacaoCartao, on_delete=models.CASCADE, null=True, blank=True, related_name='+')
    lido = models.BooleanField(default=False, db_index=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-criado_em', '-id']

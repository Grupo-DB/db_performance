"""Gestão de Dados e Ativos de TI.

Veio da planilha "Acessos.xlsx" da TI (abas DispositivosDados, Manutenção Preventiva,
Impressoras, CâmerasDVRs, Licenças windows maquinas e ContasOffice) e da necessidade de
um inventário de dados pessoais com cronograma de retenção (LGPD).

**Senhas não entram aqui de propósito**: a planilha guardava senhas em texto aberto
(SGA, contas Microsoft, câmeras). Guarde-as num gerenciador de senhas; aqui fica só o usuário.
"""
from django.conf import settings
from django.db import models

from django.core.files.storage import FileSystemStorage

from avaliacoes.management.models import Colaborador, Filial

# Fotos fora do /media público: servidas só pela API, com login e grupo.
PRIVADO = FileSystemStorage(
    location=getattr(settings, 'ATIVOS_TI_PRIVADO', settings.BASE_DIR / 'privado' / 'ativos_ti'),
    base_url=None,
)


class Ativo(models.Model):
    """Equipamento de TI e quem o usa (responsável)."""
    TIPOS = [
        ('NOTEBOOK', 'Notebook'), ('PC', 'Computador'), ('MINI_PC', 'Mini PC'), ('CELULAR', 'Celular'),
        ('TABLET', 'Tablet'), ('IMPRESSORA', 'Impressora'), ('DVR', 'DVR'), ('CAMERA', 'Câmera IP'),
        ('SERVIDOR', 'Servidor'), ('REDE', 'Equipamento de rede'), ('OUTRO', 'Outro'),
    ]
    STATUS = [('EM_USO', 'Em uso'), ('RESERVA', 'Reserva'), ('MANUTENCAO', 'Em manutenção'), ('BAIXADO', 'Baixado')]
    DISCOS = [('', '—'), ('SSD', 'SSD'), ('NVME', 'NVMe'), ('HD', 'HD')]
    LICENCAS = [('', 'Não verificada'), ('ORIGINAL', 'Original'), ('IRREGULAR', 'Irregular'), ('SEM', 'Sem Windows / não se aplica')]

    codigo = models.CharField(max_length=30, blank=True, default='', db_index=True,
                              help_text='Número de controle da TI (o "Id" da planilha) ou patrimônio.')
    tipo = models.CharField(max_length=12, choices=TIPOS, default='NOTEBOOK')
    status = models.CharField(max_length=12, choices=STATUS, default='EM_USO')
    marca = models.CharField(max_length=60, blank=True, default='')
    modelo = models.CharField(max_length=100, blank=True, default='')
    processador = models.CharField(max_length=80, blank=True, default='')
    ram_gb = models.PositiveSmallIntegerField(null=True, blank=True)
    placa_video = models.CharField(max_length=60, blank=True, default='')
    armazenamento_gb = models.PositiveIntegerField(null=True, blank=True)
    disco = models.CharField(max_length=5, choices=DISCOS, blank=True, default='')
    sistema_operacional = models.CharField(max_length=60, blank=True, default='')
    licenca_windows = models.CharField(max_length=10, choices=LICENCAS, blank=True, default='')

    nome_rede = models.CharField(max_length=80, blank=True, default='', help_text='Nome do dispositivo na rede.')
    nome_host = models.CharField(max_length=80, blank=True, default='')
    ip = models.CharField(max_length=45, blank=True, default='')
    mac = models.CharField(max_length=30, blank=True, default='')
    anydesk = models.CharField(max_length=40, blank=True, default='')
    numero_serie = models.CharField(max_length=60, blank=True, default='')
    cloud_id = models.CharField(max_length=60, blank=True, default='', help_text='Número de série / nuvem do DVR ou câmera.')

    filial = models.ForeignKey(Filial, null=True, blank=True, on_delete=models.SET_NULL, related_name='ativos_ti')
    local = models.CharField(max_length=100, blank=True, default='')
    # Ponto no mapa (opcional): o celular preenche com "usar minha localização".
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    local_original = models.CharField(max_length=100, blank=True, default='')
    setor = models.CharField(max_length=80, blank=True, default='')
    responsavel_nome = models.CharField(max_length=120, blank=True, default='')
    colaborador = models.ForeignKey(Colaborador, null=True, blank=True, on_delete=models.SET_NULL, related_name='ativos_ti')
    email = models.CharField(max_length=120, blank=True, default='')
    telefone = models.CharField(max_length=30, blank=True, default='')
    usuario_sga = models.CharField(max_length=60, blank=True, default='', help_text='Só o usuário; senha nunca.')

    preventiva = models.BooleanField(default=False, help_text='Entra no plano de manutenção preventiva.')
    # A planilha somava 240 dias à data da manutenção (09/03 → 04/11).
    intervalo_preventiva_dias = models.PositiveSmallIntegerField(default=240)
    ultima_preventiva = models.DateField(null=True, blank=True)
    proxima_preventiva = models.DateField(null=True, blank=True)

    observacao = models.TextField(blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)
    alterado_em = models.DateTimeField(auto_now=True)
    alterado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['tipo', 'codigo', 'id']
        verbose_name = 'ativo de TI'
        verbose_name_plural = 'ativos de TI'

    def __str__(self):
        return ' '.join(x for x in [self.get_tipo_display(), self.codigo, self.marca, self.modelo] if x)


class FotoAtivo(models.Model):
    """Foto do equipamento. A primeira (menor ordem) é a capa na listagem."""
    ativo = models.ForeignKey(Ativo, on_delete=models.CASCADE, related_name='fotos')
    arquivo = models.FileField(upload_to='fotos/%Y/', storage=PRIVADO)
    miniatura = models.FileField(upload_to='miniaturas/%Y/', storage=PRIVADO, blank=True)
    legenda = models.CharField(max_length=120, blank=True, default='')
    ordem = models.PositiveSmallIntegerField(default=0)
    criado_em = models.DateTimeField(auto_now_add=True)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['ordem', 'id']

    def delete(self, *args, **kwargs):
        for f in (self.arquivo, self.miniatura):
            if f:
                f.delete(save=False)
        super().delete(*args, **kwargs)


class HistoricoResponsavel(models.Model):
    """Quem já usou o equipamento (a coluna "Antigo Usuário" da planilha vira histórico)."""
    ativo = models.ForeignKey(Ativo, on_delete=models.CASCADE, related_name='historico')
    responsavel_nome = models.CharField(max_length=120)
    setor = models.CharField(max_length=80, blank=True, default='')
    ate = models.DateField(null=True, blank=True)
    observacao = models.CharField(max_length=200, blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-criado_em', '-id']


class Manutencao(models.Model):
    TIPOS = [('PREVENTIVA', 'Preventiva'), ('CORRETIVA', 'Corretiva')]
    ativo = models.ForeignKey(Ativo, on_delete=models.CASCADE, related_name='manutencoes')
    tipo = models.CharField(max_length=10, choices=TIPOS, default='PREVENTIVA')
    data = models.DateField()
    descricao = models.TextField(blank=True, default='')
    tecnico = models.CharField(max_length=80, blank=True, default='')
    proxima = models.DateField(null=True, blank=True, help_text='Vazio: calcula pelo intervalo do equipamento.')
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-data', '-id']


class ContaLicenca(models.Model):
    """Conta ou licença que se divide entre pessoas/máquinas (ex.: grupodb2@outlook.com.br com 12 usuários)."""
    TIPOS = [('OFFICE', 'Microsoft 365 / Office'), ('MICROSOFT', 'Conta Microsoft'), ('WINDOWS', 'Windows'),
             ('ANTIVIRUS', 'Antivírus'), ('OUTRO', 'Outro')]
    tipo = models.CharField(max_length=10, choices=TIPOS, default='OFFICE')
    nome = models.CharField(max_length=120, help_text='E-mail da conta ou nome da licença.')
    vagas = models.PositiveSmallIntegerField(null=True, blank=True)
    validade = models.DateField(null=True, blank=True)
    ativa = models.BooleanField(default=True)
    observacao = models.TextField(blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['tipo', 'nome']

    def __str__(self):
        return self.nome


class AtribuicaoLicenca(models.Model):
    conta = models.ForeignKey(ContaLicenca, on_delete=models.CASCADE, related_name='atribuicoes')
    vaga = models.CharField(max_length=30, blank=True, default='', help_text='Ex.: "Usuário 3".')
    ocupante = models.CharField(max_length=150, blank=True, default='', help_text='Pessoa ou máquina.')
    setor = models.CharField(max_length=80, blank=True, default='')
    ativo = models.ForeignKey(Ativo, null=True, blank=True, on_delete=models.SET_NULL, related_name='licencas')
    conferido = models.BooleanField(default=False, help_text='O "OK" da planilha.')
    SITUACOES = [('', 'Não verificada'), ('ORIGINAL', 'Original'), ('IRREGULAR', 'Irregular (pirata/crackeada)')]
    situacao = models.CharField(max_length=10, choices=SITUACOES, blank=True, default='')
    observacao = models.CharField(max_length=200, blank=True, default='')

    class Meta:
        ordering = ['conta', 'id']


class TratamentoDados(models.Model):
    """Uma linha do inventário de dados pessoais (ROPA) — e o seu prazo de retenção.

    O conjunto das linhas, com prazo e ação ao fim, é o "cronograma de retenção de dados".
    """
    BASES = [
        ('', 'A definir'),
        ('CONSENTIMENTO', 'Consentimento (art. 7º, I)'),
        ('OBRIGACAO_LEGAL', 'Obrigação legal ou regulatória (art. 7º, II)'),
        ('CONTRATO', 'Execução de contrato (art. 7º, V)'),
        ('DIREITOS', 'Exercício de direitos em processo (art. 7º, VI)'),
        ('VIDA', 'Proteção da vida (art. 7º, VII)'),
        ('SAUDE', 'Tutela da saúde (art. 7º, VIII)'),
        ('LEGITIMO_INTERESSE', 'Legítimo interesse (art. 7º, IX)'),
        ('CREDITO', 'Proteção do crédito (art. 7º, X)'),
    ]
    ACOES = [('ELIMINAR', 'Eliminar'), ('ANONIMIZAR', 'Anonimizar'), ('ARQUIVAR', 'Arquivar (acesso restrito)'), ('REVISAR', 'Revisar caso a caso')]
    SITUACOES = [('RASCUNHO', 'Rascunho'), ('VALIDADO', 'Validado'), ('REVISAR', 'Precisa revisar')]

    nome = models.CharField(max_length=150, help_text='Ex.: Atendimento por WhatsApp.')
    area = models.CharField(max_length=80, blank=True, default='', help_text='Área dona do dado (RH, Comercial…).')
    onde_fica = models.CharField(max_length=200, blank=True, default='', help_text='Módulo do Manager, ERP, planilha, papel…')
    finalidade = models.TextField(blank=True, default='')
    titulares = models.CharField(max_length=200, blank=True, default='', help_text='De quem é o dado: colaboradores, candidatos, clientes…')
    categorias_dados = models.TextField(blank=True, default='', help_text='Quais dados: nome, CPF, telefone, endereço…')
    dados_sensiveis = models.BooleanField(default=False, help_text='Saúde, biometria, origem racial, religião… (art. 11).')
    base_legal = models.CharField(max_length=20, choices=BASES, blank=True, default='')
    compartilhado_com = models.TextField(blank=True, default='')
    transferencia_internacional = models.TextField(blank=True, default='', help_text='Serviços fora do Brasil (Google, Meta, OpenAI…).')

    prazo_meses = models.PositiveIntegerField(null=True, blank=True, help_text='Vazio = ainda não definido.')
    prazo_texto = models.CharField(max_length=200, blank=True, default='', help_text='Ex.: "enquanto durar o vínculo + 5 anos".')
    inicio_contagem = models.CharField(max_length=150, blank=True, default='', help_text='A partir de quando conta o prazo.')
    acao_fim = models.CharField(max_length=10, choices=ACOES, default='REVISAR')
    rotina_automatica = models.BooleanField(default=False, help_text='O sistema já apaga/anonimiza sozinho?')
    responsavel = models.CharField(max_length=120, blank=True, default='')

    situacao = models.CharField(max_length=10, choices=SITUACOES, default='RASCUNHO')
    validado_por = models.CharField(max_length=120, blank=True, default='')
    validado_em = models.DateField(null=True, blank=True)
    revisar_em = models.DateField(null=True, blank=True)
    observacao = models.TextField(blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)
    alterado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['area', 'nome']
        verbose_name = 'tratamento de dados pessoais'
        verbose_name_plural = 'tratamentos de dados pessoais'

    def __str__(self):
        return self.nome

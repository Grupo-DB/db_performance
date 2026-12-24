"""Gestão de Acessos a Informações e Sistemas (ADM.22), Classificação da Informação (ADM.24) e
o canal de incidentes / requisições de titulares do ADM.23. Começou em 24/12/2026.

Vocabulário igual ao dos procedimentos: recurso, dono (titular + substituto), conta, acesso,
solicitação (solicitar → autorizar → executar), revisão periódica, movimentação do RH.
"""
from django.contrib.auth.models import Group, User
from django.db import models

AMBIENTES = [('REDE', 'Pastas do servidor'), ('MINERION', 'Minerion'), ('MANAGER', 'DB Manager')]
NIVEIS = [('LEITURA', 'Leitura'), ('ESCRITA', 'Escrita'), ('ADMIN', 'Administração')]
CLASSIFICACOES = [('PUBLICA', 'Pública'), ('INTERNA', 'Interna'), ('CONFIDENCIAL', 'Confidencial'), ('RESTRITA', 'Restrita')]
ORDEM_CLASSIFICACAO = {'PUBLICA': 0, 'INTERNA': 1, 'CONFIDENCIAL': 2, 'RESTRITA': 3}


class GestorSetor(models.Model):
    """Quem é o gestor de cada setor (o cadastro do RH não tem esse campo). Define a equipe que o gestor vê e gerencia."""
    setor = models.ForeignKey('management.Setor', on_delete=models.CASCADE, related_name='gestores_acesso')
    gestor = models.ForeignKey(User, on_delete=models.CASCADE, related_name='setores_geridos')
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('setor', 'gestor')]


class Recurso(models.Model):
    TIPOS = [
        ('PASTA_SETOR', 'Pasta de setor'), ('PASTA_COMPARTILHADA', 'Pasta compartilhada'), ('PASTA_INDIVIDUAL', 'Pasta individual'),
        ('PASTA_COMITE', 'Pasta de comitê'), ('MODULO_MINERION', 'Módulo do Minerion'), ('PERFIL_MINERION', 'Perfil do Minerion'),
        ('APP_MANAGER', 'Aplicativo do DB Manager'),
    ]
    nome = models.CharField(max_length=150)
    ambiente = models.CharField(max_length=10, choices=AMBIENTES)
    tipo = models.CharField(max_length=20, choices=TIPOS)
    caminho = models.CharField(max_length=300, blank=True, default='', help_text='Caminho da pasta, módulo ou tela.')
    descricao = models.TextField(blank=True, default='')
    # DB Manager: o grupo do Django que dá o acesso (a TI aplica com um clique).
    grupo = models.ForeignKey(Group, on_delete=models.SET_NULL, null=True, blank=True, related_name='recursos_acesso')
    dono = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='recursos_dono')
    substituto = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='recursos_substituto')
    # Nomeação do dono aprovada pela Gerência Executiva (ADM.22, responsabilidades).
    dono_aprovado = models.BooleanField(default=False)
    dono_aprovado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    dono_aprovado_em = models.DateTimeField(null=True, blank=True)
    classificacao = models.CharField(max_length=12, choices=CLASSIFICACOES, default='INTERNA')
    # Sensível (ex.: Ações Trabalhistas): não aparece no catálogo para quem não tem acesso.
    sensivel = models.BooleanField(default=False)
    ativo = models.BooleanField(default=True)
    ultima_revisao_em = models.DateField(null=True, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    alterado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['ambiente', 'nome']

    def __str__(self):
        return self.nome

    @property
    def comite(self):
        return self.tipo == 'PASTA_COMITE'


class Conta(models.Model):
    """Credencial num ambiente. Uma pessoa pode ter uma conta por ambiente; genéricas não têm pessoa."""
    TIPOS = [('PESSOAL', 'Pessoal'), ('GENERICA', 'Genérica'), ('TESTE', 'Teste'), ('SERVICO', 'Serviço / integração')]
    SITUACOES = [('SOLICITADA', 'Criação solicitada'), ('ATIVA', 'Ativa'), ('BLOQUEADA', 'Bloqueada'), ('EXCLUIDA', 'Excluída')]
    SANEAMENTO = [('', 'Não avaliada'), ('CONFIRMADO', 'Confirmado'), ('DUVIDA', 'Dúvida'), ('EXCLUIR', 'Excluir')]

    ambiente = models.CharField(max_length=10, choices=AMBIENTES)
    login = models.CharField(max_length=150, blank=True, default='')
    tipo = models.CharField(max_length=10, choices=TIPOS, default='PESSOAL')
    colaborador = models.ForeignKey('management.Colaborador', on_delete=models.SET_NULL, null=True, blank=True, related_name='contas_acesso')
    # Prestador de serviço ou quem não está na folha.
    nome_pessoa = models.CharField(max_length=150, blank=True, default='')
    # DB Manager: o usuário do Django ligado a esta conta.
    usuario = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='contas_acesso')
    # Gestor que responde pela conta (genéricas) / que registrou a criação (registra também a exclusão).
    responsavel = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='contas_responsavel')
    situacao = models.CharField(max_length=10, choices=SITUACOES, default='ATIVA')
    bloqueada_em = models.DateTimeField(null=True, blank=True)
    excluida_em = models.DateTimeField(null=True, blank=True)
    bloqueio_temporario = models.BooleanField(default=False, help_text='Afastamento: bloqueio que volta.')
    senha_trocada_em = models.DateField(null=True, blank=True, help_text='Genéricas: troca semestral.')
    saneamento = models.CharField(max_length=10, choices=SANEAMENTO, blank=True, default='')
    saneamento_obs = models.CharField(max_length=300, blank=True, default='')
    observacao = models.TextField(blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)
    alterado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['ambiente', 'login']

    def __str__(self):
        return f'{self.get_ambiente_display()}: {self.login or self.nome_exibicao}'

    @property
    def nome_exibicao(self):
        if self.colaborador_id:
            return self.colaborador.nome
        if self.nome_pessoa:
            return self.nome_pessoa
        if self.usuario_id:
            return (self.usuario.get_full_name() or self.usuario.username).strip()
        return self.login


class Acesso(models.Model):
    """Uma linha da Matriz de Acesso (recurso × conta). Revogado fica no histórico (ativo=False)."""
    ORIGENS = [('SOLICITACAO', 'Solicitação'), ('EMERGENCIAL', 'Emergencial'), ('DONO', 'Nomeação do dono'), ('INICIAL', 'Matriz inicial')]
    recurso = models.ForeignKey(Recurso, on_delete=models.CASCADE, related_name='acessos')
    conta = models.ForeignKey(Conta, on_delete=models.CASCADE, related_name='acessos')
    nivel = models.CharField(max_length=8, choices=NIVEIS, default='LEITURA')
    origem = models.CharField(max_length=12, choices=ORIGENS, default='SOLICITACAO')
    termino = models.DateField(null=True, blank=True, help_text='Acesso temporário: revogado no vencimento.')
    ativo = models.BooleanField(default=True)
    concedido_em = models.DateTimeField(auto_now_add=True)
    revogado_em = models.DateTimeField(null=True, blank=True)
    # Emergencial: o dono valida depois (ADM.22 item 10).
    validacao_pendente = models.BooleanField(default=False)

    class Meta:
        ordering = ['recurso__nome']


class Solicitacao(models.Model):
    TIPOS = [
        ('CONCEDER', 'Conceder acesso'), ('ALTERAR', 'Alterar nível'), ('REVOGAR', 'Revogar acesso'),
        ('CRIAR_CONTA', 'Criar conta'), ('BLOQUEAR_CONTA', 'Bloquear conta'), ('DESBLOQUEAR_CONTA', 'Desbloquear conta'),
        ('EXCLUIR_CONTA', 'Excluir conta'),
    ]
    SITUACOES = [
        ('AGUARDANDO_DONO', 'Aguardando o dono'), ('AUTORIZADA', 'Aguardando a TI'), ('NEGADA', 'Negada'),
        ('EXECUTADA', 'Executada'), ('CANCELADA', 'Cancelada'),
    ]
    ORIGENS = [('MANUAL', 'Pedido'), ('REVISAO', 'Revisão periódica'), ('RH', 'Movimentação do RH'), ('VENCIMENTO', 'Vencimento'),
               ('EMERGENCIAL', 'Emergencial'), ('DONO', 'Nomeação do dono'), ('ROTINA', 'Rotina')]

    tipo = models.CharField(max_length=18, choices=TIPOS)
    situacao = models.CharField(max_length=16, choices=SITUACOES, default='AGUARDANDO_DONO')
    origem = models.CharField(max_length=12, choices=ORIGENS, default='MANUAL')
    recurso = models.ForeignKey(Recurso, on_delete=models.PROTECT, null=True, blank=True, related_name='solicitacoes')
    conta = models.ForeignKey(Conta, on_delete=models.PROTECT, null=True, blank=True, related_name='solicitacoes')
    acesso = models.ForeignKey(Acesso, on_delete=models.SET_NULL, null=True, blank=True, related_name='solicitacoes')
    nivel = models.CharField(max_length=8, choices=NIVEIS, blank=True, default='')
    termino = models.DateField(null=True, blank=True)
    justificativa = models.TextField(blank=True, default='')
    emergencial = models.BooleanField(default=False)

    solicitante = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='acessos_solicitados')
    solicitado_em = models.DateTimeField(auto_now_add=True)
    prazo_autorizacao = models.DateTimeField(null=True, blank=True)
    autorizador = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='acessos_autorizados')
    autorizado_em = models.DateTimeField(null=True, blank=True)
    decisao_obs = models.TextField(blank=True, default='')
    prazo_execucao = models.DateTimeField(null=True, blank=True)
    executor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='acessos_executados')
    executado_em = models.DateTimeField(null=True, blank=True)
    execucao_obs = models.TextField(blank=True, default='')
    # Avisos de atraso já mandados (substituto, Gerência Executiva).
    escalada_substituto_em = models.DateTimeField(null=True, blank=True)
    escalada_gerencia_em = models.DateTimeField(null=True, blank=True)
    lembrete_ti_em = models.DateTimeField(null=True, blank=True)
    movimentacao = models.ForeignKey('Movimentacao', on_delete=models.SET_NULL, null=True, blank=True, related_name='solicitacoes')
    item_revisao = models.ForeignKey('ItemRevisao', on_delete=models.SET_NULL, null=True, blank=True, related_name='solicitacoes')

    class Meta:
        ordering = ['-solicitado_em']


class Revisao(models.Model):
    """Revisão semestral dos acessos de um recurso pelo dono (ou da TI pela Gerência, das genéricas pelo gestor)."""
    ESCOPOS = [('RECURSO', 'Acessos de um recurso (dono)'), ('TI', 'Acessos da equipe de TI (Gerência Executiva)'),
               ('GENERICAS', 'Contas genéricas (gestor responsável)')]
    escopo = models.CharField(max_length=10, choices=ESCOPOS, default='RECURSO')
    recurso = models.ForeignKey(Recurso, on_delete=models.CASCADE, null=True, blank=True, related_name='revisoes')
    ciclo = models.CharField(max_length=7, help_text='AAAA-S, ex.: 2027-1.')
    # Vazio no escopo TI: qualquer pessoa da Gerência Executiva conclui.
    revisor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='revisoes_acesso')
    criada_em = models.DateTimeField(auto_now_add=True)
    prazo = models.DateField()
    concluida_em = models.DateTimeField(null=True, blank=True)
    concluida_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    escalada_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-criada_em']


class ItemRevisao(models.Model):
    DECISOES = [('', 'A decidir'), ('MANTER', 'Manter'), ('ALTERAR', 'Alterar nível'), ('REVOGAR', 'Revogar')]
    revisao = models.ForeignKey(Revisao, on_delete=models.CASCADE, related_name='itens')
    acesso = models.ForeignKey(Acesso, on_delete=models.CASCADE, related_name='itens_revisao')
    decisao = models.CharField(max_length=8, choices=DECISOES, blank=True, default='')
    nivel_novo = models.CharField(max_length=8, choices=NIVEIS, blank=True, default='')
    observacao = models.CharField(max_length=300, blank=True, default='')


class Movimentacao(models.Model):
    """Registro do RH no dia da ocorrência (ADM.22: admissão, transferência, afastamento, desligamento)."""
    TIPOS = [('ADMISSAO', 'Admissão'), ('TRANSFERENCIA', 'Transferência de setor'), ('AFASTAMENTO', 'Afastamento'),
             ('RETORNO', 'Retorno de afastamento'), ('DESLIGAMENTO', 'Desligamento')]
    tipo = models.CharField(max_length=14, choices=TIPOS)
    colaborador = models.ForeignKey('management.Colaborador', on_delete=models.PROTECT, related_name='movimentacoes_acesso')
    data = models.DateField()
    setor_novo = models.ForeignKey('management.Setor', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    observacao = models.TextField(blank=True, default='')
    registrado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    registrado_em = models.DateTimeField(auto_now_add=True)
    # Desligamento: concluído quando todas as contas estiverem bloqueadas.
    concluida_em = models.DateTimeField(null=True, blank=True)
    # Exclusão definitiva (90 dias depois): o gestor confirma que os arquivos foram transferidos/guardados.
    arquivos_confirmados_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    arquivos_confirmados_em = models.DateTimeField(null=True, blank=True)
    arquivos_destino = models.CharField(max_length=300, blank=True, default='')

    class Meta:
        ordering = ['-data', '-id']


class Evento(models.Model):
    """Trilha de auditoria (ADM.22 item 17): quem fez o quê e quando — inclusive consultas à matriz completa."""
    quando = models.DateTimeField(auto_now_add=True)
    usuario = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    acao = models.CharField(max_length=40)
    descricao = models.TextField()
    solicitacao = models.ForeignKey(Solicitacao, on_delete=models.SET_NULL, null=True, blank=True, related_name='eventos')
    recurso = models.ForeignKey(Recurso, on_delete=models.SET_NULL, null=True, blank=True, related_name='eventos')
    conta = models.ForeignKey(Conta, on_delete=models.SET_NULL, null=True, blank=True, related_name='eventos')

    class Meta:
        ordering = ['-quando']


class Notificacao(models.Model):
    usuario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notificacoes_acesso')
    tipo = models.CharField(max_length=20)
    mensagem = models.CharField(max_length=300)
    link = models.CharField(max_length=200, blank=True, default='')
    # Para a rotina diária não repetir o mesmo aviso (ex.: "sem-uso:conta:12").
    chave = models.CharField(max_length=80, blank=True, default='', db_index=True)
    lido = models.BooleanField(default=False)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-criado_em']


# ───────────── ADM.23 — canal de incidentes e requisições dos titulares ─────────────

class Incidente(models.Model):
    SITUACOES = [('COMUNICADO', 'Comunicado'), ('EM_ANALISE', 'Em análise'), ('ENCERRADO', 'Encerrado')]
    RISCOS = [('', 'A avaliar'), ('BAIXO', 'Baixo'), ('MEDIO', 'Médio'), ('ALTO', 'Alto')]
    TIPOS = [('VAZAMENTO', 'Vazamento / envio indevido'), ('ACESSO', 'Acesso não autorizado'), ('PERDA', 'Perda ou extravio'),
             ('ALTERACAO', 'Alteração indevida'), ('OUTRO', 'Outro')]
    tipo = models.CharField(max_length=10, choices=TIPOS, default='OUTRO')
    detectado_em = models.DateTimeField()
    comunicado_em = models.DateTimeField(auto_now_add=True)
    comunicado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='incidentes_comunicados')
    area = models.CharField(max_length=100, blank=True, default='')
    descricao = models.TextField()
    dados_envolvidos = models.TextField(blank=True, default='')
    titulares_estimados = models.PositiveIntegerField(null=True, blank=True)
    dados_sensiveis = models.BooleanField(default=False)
    situacao = models.CharField(max_length=10, choices=SITUACOES, default='COMUNICADO')
    risco = models.CharField(max_length=5, choices=RISCOS, blank=True, default='')
    avaliacao = models.TextField(blank=True, default='')
    medidas = models.TextField(blank=True, default='')
    diretoria_acionada = models.BooleanField(default=False)
    anpd_notificada_em = models.DateField(null=True, blank=True)
    titulares_notificados_em = models.DateField(null=True, blank=True)
    referencia_vencyone = models.CharField(max_length=60, blank=True, default='')
    encerrado_em = models.DateTimeField(null=True, blank=True)
    alterado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-comunicado_em']


class RequisicaoTitular(models.Model):
    TIPOS = [('CONFIRMACAO', 'Confirmação de tratamento'), ('ACESSO', 'Acesso aos dados'), ('CORRECAO', 'Correção'),
             ('ELIMINACAO', 'Eliminação'), ('INFORMACAO', 'Informação sobre compartilhamento'),
             ('CONSENTIMENTO', 'Revogação do consentimento'), ('OUTRO', 'Outro')]
    CANAIS = [('SITE', 'Site (contato)'), ('EMAIL', 'E-mail dpo@'), ('AREA', 'Recebida por uma área'), ('OUTRO', 'Outro')]
    SITUACOES = [('RECEBIDA', 'Recebida'), ('EM_ANDAMENTO', 'Em andamento'), ('RESPONDIDA', 'Respondida'), ('INDEFERIDA', 'Indeferida')]
    titular = models.CharField(max_length=150)
    tipo_titular = models.CharField(max_length=60, blank=True, default='', help_text='Trabalhador, candidato, cliente…')
    contato = models.CharField(max_length=200, blank=True, default='')
    tipo = models.CharField(max_length=14, choices=TIPOS)
    canal = models.CharField(max_length=6, choices=CANAIS, default='EMAIL')
    detalhe = models.TextField(blank=True, default='')
    recebida_em = models.DateField()
    prazo = models.DateField()
    identidade_validada = models.BooleanField(default=False)
    situacao = models.CharField(max_length=12, choices=SITUACOES, default='RECEBIDA')
    resposta = models.TextField(blank=True, default='')
    respondida_em = models.DateField(null=True, blank=True)
    registrada_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    criado_em = models.DateTimeField(auto_now_add=True)
    alterado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-recebida_em', '-id']

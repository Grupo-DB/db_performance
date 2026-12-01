"""
Pendências de cada módulo para a página inicial (ver blocos.py).

A ordem de registro é a ordem na página (dentro de urgentes / não urgentes).
Os grupos repetem os das telas onde a pendência se resolve (guards do front), e a função
repete a regra do backend da tela — quem vê o número consegue abrir a lista.
Só contagens no banco do Manager: nada de SGA.
"""
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from .blocos import bloco

# ── Comercial Agro ──────────────────────────────────────────────────────────
AGRO_GESTOR = ('Admin', 'Master', 'agroGestor')
AGRO_INTERNO = AGRO_GESTOR + ('agroInterno',)
AGRO = AGRO_INTERNO + ('agroVendedor',)


@bloco('agro.aprovar', modulo='Comercial Agro', titulo='Cotações para aprovar', icone='pi pi-check-square',
       rota='/agro/aprovacoes', rota_m='/m/agro/aprovacoes', grupos=AGRO_GESTOR)
def agro_aprovar(user, grupos):
    from comercialAgro.models import Cotacao
    n = Cotacao.objects.filter(status='AGUARDANDO').count()
    return {'quantidade': n, 'urgente': True, 'detalhe': 'Aguardando a sua decisão de preço'}


@bloco('agro.contraproposta', modulo='Comercial Agro', titulo='Contrapropostas para responder', icone='pi pi-replay',
       rota='/agro/cotacoes', rota_m='/m/agro/cotacoes', grupos=AGRO)
def agro_contraproposta(user, grupos):
    from comercialAgro.models import Cotacao
    n = Cotacao.objects.filter(status='CONTRAPROPOSTA', vendedor__user=user, vendedor__ativo=True).count()
    return {'quantidade': n, 'urgente': True, 'detalhe': 'O gestor propôs outro preço; leve ao produtor'}


@bloco('agro.lancar', modulo='Comercial Agro', titulo='Cotações aprovadas para lançar no SGA', icone='pi pi-send',
       rota='/agro/lancamentos', rota_m='/m/agro/lancamentos', grupos=AGRO_INTERNO)
def agro_lancar(user, grupos):
    from comercialAgro.models import Cotacao
    n = Cotacao.objects.filter(status='APROVADA').count()
    div = Cotacao.objects.filter(status='LANCADA', divergente=True).count()
    detalhe = f'{div} lançado(s) com divergência para conferir' if div else 'Viram pedido no SGA'
    return {'quantidade': n + div, 'detalhe': detalhe}


# ── Pedidos de Venda (Construção Civil) ─────────────────────────────────────
VENDAS_GESTAO = ('Admin', 'Master', 'vendasGestao')
VENDAS_FILA = VENDAS_GESTAO + ('vendasInterno',)
VENDAS = VENDAS_FILA + ('vendasPedidos',)


@bloco('vendas.aprovar', modulo='Pedidos de Venda', titulo='Pedidos para aprovar', icone='pi pi-check-square',
       rota='/vendas/aprovacoes', rota_m='/m/vendas/aprovacoes', grupos=VENDAS_GESTAO)
def vendas_aprovar(user, grupos):
    from pedidosVenda.models import PedidoVenda
    n = PedidoVenda.objects.filter(status='AGUARDANDO_APROVACAO').count()
    return {'quantidade': n, 'urgente': True, 'detalhe': 'Crédito ou preço fora da regra'}


@bloco('vendas.fila', modulo='Pedidos de Venda', titulo='Pedidos para lançar no SGA', icone='pi pi-inbox',
       rota='/vendas/fila', rota_m='/m/vendas/fila', grupos=VENDAS_FILA)
def vendas_fila(user, grupos):
    from pedidosVenda.fluxo import _pode_lancar
    from pedidosVenda.models import PedidoVenda
    if not _pode_lancar(user):
        return None
    # Os que já são deste interno ou ainda sem dono (os assumidos por outro não contam).
    n = (PedidoVenda.objects.filter(status__in=['ENVIADO', 'EM_LANCAMENTO'])
         .filter(Q(interno=user) | Q(interno__isnull=True)).count())
    return {'quantidade': n, 'detalhe': 'Enviados pelos vendedores'}


@bloco('vendas.devolvidos', modulo='Pedidos de Venda', titulo='Pedidos devolvidos para corrigir', icone='pi pi-undo',
       rota='/vendas/pedidos', rota_m='/m/vendas/pedidos', grupos=VENDAS)
def vendas_devolvidos(user, grupos):
    from pedidosVenda.models import PedidoVenda
    n = PedidoVenda.objects.filter(vendedor=user, status='DEVOLVIDO').count()
    return {'quantidade': n, 'urgente': True, 'detalhe': 'O interno devolveu com observação'}


# ── Contratos (Gestão de Documentos) ────────────────────────────────────────
@bloco('documentos.aprovar', modulo='Gestão de Documentos', titulo='Contratos para aprovar', icone='pi pi-file-check',
       rota='/gestaoDocumentos/gestaoDocumentos')
def documentos_aprovar(user, grupos):
    """Sem grupo: quem aprova é quem foi indicado no contrato. No sequencial, só quando é a vez dele."""
    from gestaoDocumentos.models import AprovacaoContrato
    anterior = AprovacaoContrato.objects.filter(contrato=OuterRef('contrato'), situacao='PENDENTE').filter(
        Q(ordem__lt=OuterRef('ordem')) | Q(ordem=OuterRef('ordem'), id__lt=OuterRef('id')))
    qs = (AprovacaoContrato.objects
          .filter(aprovador=user, situacao='PENDENTE', contrato__situacao_aprovacao='PENDENTE')
          .exclude(Q(contrato__modo_aprovacao='SEQUENCIAL') & Exists(anterior)))
    ids = list(qs.values_list('contrato_id', flat=True)[:2])
    n = qs.count()
    # Um só: o link já abre a gaveta de aprovação dele.
    rota = f'/gestaoDocumentos/gestaoDocumentos?aprovacao={ids[0]}' if n == 1 else None
    return {'quantidade': n, 'urgente': True, 'rota': rota, 'detalhe': 'Indicado(s) para a sua aprovação'}


@bloco('documentos.vencimento', modulo='Gestão de Documentos', titulo='Documentos vencendo ou vencidos',
       icone='pi pi-calendar-clock', rota='/gestaoDocumentos/gestaoDocumentos')
def documentos_vencimento(user, grupos):
    """Os avisos de vencimento que chegaram a este usuário e ele ainda não leu."""
    from gestaoDocumentos.models import DocumentoNotificacao
    base = DocumentoNotificacao.objects.filter(usuario_notificado=user, lido=False)
    n = base.filter(tipo__in=['VENCIMENTO_PROXIMO', 'VENCIMENTO_HOJE', 'VENCIDO']).count()
    vencidos = base.filter(tipo='VENCIDO').count()
    return {'quantidade': n, 'urgente': bool(vencidos),
            'detalhe': f'{vencidos} já vencido(s)' if vencidos else 'Avisos de vencimento não lidos'}


# ── Despesas ────────────────────────────────────────────────────────────────
DESPESAS_GESTOR = ('Admin', 'Master', 'despesasGestor')
DESPESAS = DESPESAS_GESTOR + ('lancadorDespesas',)  # guard da tela


@bloco('despesas.aprovar', modulo='Despesas', titulo='Despesas para aprovar', icone='pi pi-wallet',
       rota='/despesas/despesas', rota_m='/m/despesas/despesas', grupos=DESPESAS_GESTOR)
def despesas_aprovar(user, grupos):
    from despesas.models import Despesa
    return {'quantidade': Despesa.objects.filter(status='PENDENTE').count(), 'urgente': True}


@bloco('despesas.reembolso', modulo='Despesas', titulo='Reembolsos a pagar', icone='pi pi-money-bill',
       rota='/despesas/despesas', rota_m='/m/despesas/despesas', grupos=DESPESAS_GESTOR)
def despesas_reembolso(user, grupos):
    from despesas.models import Despesa
    n = Despesa.objects.filter(reembolsavel=True, reembolsada=False, status__in=['APROVADA', 'LANCADA']).count()
    return {'quantidade': n, 'detalhe': 'Aprovadas e ainda não reembolsadas'}


@bloco('despesas.recusadas', modulo='Despesas', titulo='Despesas suas recusadas', icone='pi pi-times-circle',
       rota='/despesas/despesas', rota_m='/m/despesas/despesas', grupos=DESPESAS)
def despesas_recusadas(user, grupos):
    from comercialAgro.models import nome_usuario
    from despesas.models import Despesa
    n = Despesa.objects.filter(Q(usuario=user) | Q(usuario__isnull=True, colaborador=nome_usuario(user)),
                               status='RECUSADA').count()
    return {'quantidade': n, 'detalhe': 'Corrija e reenvie para o gestor'}


# ── Tarefas (Kanban) ────────────────────────────────────────────────────────
@bloco('tarefas.recebidas', modulo='Tarefas', titulo='Tarefas atribuídas a você', icone='pi pi-inbox',
       rota='/avaliacoes/welcome', rota_m='/m/tarefas')
def tarefas_recebidas(user, grupos):
    from kanban.models import KanbanTask
    n = (KanbanTask.objects.filter(responsavel=user, organizada_em__isnull=True, concluido_em__isnull=True)
         .exclude(coluna__quadro__criado_por=user).count())
    return {'quantidade': n, 'detalhe': 'Ainda não organizadas numa lista sua'}


@bloco('tarefas.atrasadas', modulo='Tarefas', titulo='Tarefas atrasadas', icone='pi pi-clock',
       rota='/avaliacoes/welcome', rota_m='/m/tarefas')
def tarefas_atrasadas(user, grupos):
    from kanban.models import KanbanTask
    n = (KanbanTask.objects.filter(Q(responsavel=user) | Q(responsavel__isnull=True, dono=user),
                                   prazo__lt=timezone.localdate(), concluido_em__isnull=True)
         .exclude(coluna__is_concluida=True).count())
    return {'quantidade': n, 'urgente': True, 'detalhe': 'Prazo vencido e não concluídas'}


# ── Avaliações de funcionários ──────────────────────────────────────────────
@bloco('avaliacoes.pendentes', modulo='Avaliações', titulo='Avaliações de funcionários para fazer', icone='pi pi-star',
       rota='/avaliacoes/novaliacao', rota_m='/m/avaliacoes/nova')
def avaliacoes_pendentes(user, grupos):
    """Sem grupo: avaliador é quem tem cadastro de Avaliador. Mesma regra do e-mail/push (vinculos.py)."""
    from avaliacoes.management.models import Avaliador
    from avaliacoes.management.utils import obterTrimestre
    from avaliacoes.management.vinculos import avaliados_pendentes
    av = Avaliador.objects.filter(user=user).first()
    if not av:
        return None
    periodo = obterTrimestre(timezone.now())
    return {'quantidade': avaliados_pendentes(av, periodo).count(), 'detalhe': periodo}


# ── RH: experiência e vagas ─────────────────────────────────────────────────
RH = ('Admin', 'Master', 'RHGestor')


@bloco('rh.experiencia', modulo='Gestão de Pessoas', titulo='Contratos de experiência vencendo', icone='pi pi-hourglass',
       rota='/avaliacoes/acompanhamento-experiencia', grupos=RH)
def rh_experiencia(user, grupos):
    """Janela do sino e do e-mail (aprendizes/avisos.py): de 30 dias vencido até 7 dias à frente."""
    from datetime import timedelta
    from aprendizes.models import Acompanhamento, Etapa
    hoje = timezone.localdate()
    qs = Etapa.objects.filter(situacao=Etapa.PENDENTE, tipo__in=[Etapa.PRIMEIRO_VENCIMENTO, Etapa.PRORROGACAO],
                              acompanhamento__situacao=Acompanhamento.EM_ANDAMENTO,
                              vencimento__gte=hoje - timedelta(days=30), vencimento__lte=hoje + timedelta(days=7))
    vencidas = qs.filter(vencimento__lt=hoje).count()
    return {'quantidade': qs.count(), 'urgente': bool(vencidas),
            'detalhe': f'{vencidas} já vencido(s)' if vencidas else 'Vencem nos próximos 7 dias'}


@bloco('rh.vagas_atrasadas', modulo='Recrutamento', titulo='Vagas com prazo vencido', icone='pi pi-user-plus',
       rota='/recrutamento/vagas', rota_m='/m/recrutamento/vagas', grupos=RH)
def rh_vagas_atrasadas(user, grupos):
    from recrutamento.models import Vaga
    abertas = Vaga.objects.filter(status__in=Vaga.STATUS_EM_ANDAMENTO)
    n = abertas.filter(prazo_encerramento__lt=timezone.localdate()).count()
    return {'quantidade': n, 'detalhe': f'{abertas.count()} vaga(s) em andamento no total'}


# ── Controle de Qualidade ───────────────────────────────────────────────────
LAB_GESTAO = ('Admin', 'Master', 'LabGestor')


@bloco('qualidade.aprovar_os', modulo='Controle de Qualidade', titulo='OS encerradas para aprovar',
       icone='pi pi-check-circle', rota='/controleQualidade/arquivo', rota_m='/m/qualidade/arquivo', grupos=LAB_GESTAO)
def qualidade_aprovar_os(user, grupos):
    from controleQualidade.analise.models import Analise
    return {'quantidade': Analise.objects.filter(finalizada=True, aprovada=False).count()}


@bloco('qualidade.laudo', modulo='Controle de Qualidade', titulo='OS aprovadas para encaminhar ao laudo',
       icone='pi pi-file', rota='/controleQualidade/arquivo', rota_m='/m/qualidade/arquivo', grupos=LAB_GESTAO)
def qualidade_laudo(user, grupos):
    from controleQualidade.analise.models import Analise
    return {'quantidade': Analise.objects.filter(finalizada=True, aprovada=True, laudo=False).count()}


# ── Conformidade Legal ──────────────────────────────────────────────────────
CONFORMIDADE = ('Admin', 'Master', 'ConformidadeLegal')


@bloco('conformidade.requisitos', modulo='Conformidade Legal', titulo='Requisitos seus com verificação vencida',
       icone='pi pi-list-check', rota='/conformidade/requisitos', grupos=CONFORMIDADE)
def conformidade_requisitos(user, grupos):
    from conformidadeLegal.avisos import requisitos_aplicaveis
    n = requisitos_aplicaveis({'responsavel': user.pk}).filter(proxima_verificacao__lt=timezone.localdate()).count()
    return {'quantidade': n, 'urgente': True}


@bloco('conformidade.planos', modulo='Conformidade Legal', titulo='Planos de ação seus atrasados',
       icone='pi pi-flag', rota='/conformidade/planos', grupos=CONFORMIDADE)
def conformidade_planos(user, grupos):
    from conformidadeLegal.avisos import planos_abertos
    n = planos_abertos({'responsavel': user.pk}).filter(prazo__lt=timezone.localdate()).count()
    return {'quantidade': n, 'urgente': True}


# ── Vistorias ───────────────────────────────────────────────────────────────
VIST_AVALIADOR = ('Admin', 'VistoriaAvaliador')
VIST_GESTAO = ('Admin', 'Master', 'VistoriaGestor')
VIST_SUSPENSOES = VIST_GESTAO + ('VistoriaGerente', 'VistoriaPCM', 'VistoriaSESMT')


@bloco('vistorias.minhas', modulo='Vistorias', titulo='Vistorias para fazer', icone='pi pi-verified',
       rota='/vistorias/minhas', rota_m='/m/vistorias/minhas', grupos=VIST_AVALIADOR)
def vistorias_minhas(user, grupos):
    """Programadas até este mês e ainda não feitas (regra do MinhasView) + as que ele deixou em andamento."""
    from vistorias.models import ProgramaItem, Vistoria
    from vistorias.views import equipamentos_visiveis
    hoje = timezone.localdate()
    y, m = hoje.year, hoje.month
    programadas = (ProgramaItem.objects
                   .filter(equipamento__in=equipamentos_visiveis(user).filter(ativo=True), situacao='PROGRAMADA')
                   .filter(Q(ano__lt=y) | Q(ano=y, mes__lte=m)).filter(ano__gte=y - 1)
                   .exclude(vistorias__status__in=('CONCLUIDA', 'VALIDADA')).distinct())
    atrasadas = programadas.filter(Q(ano__lt=y) | Q(ano=y, mes__lt=m)).count()
    andamento = Vistoria.objects.filter(avaliador=user, status='ANDAMENTO').count()
    partes = [f'{atrasadas} de meses anteriores' if atrasadas else '', f'{andamento} em andamento' if andamento else '']
    return {'quantidade': programadas.count(), 'urgente': bool(atrasadas),
            'detalhe': ' · '.join(p for p in partes if p) or 'Programadas para este mês'}


@bloco('vistorias.validar', modulo='Vistorias', titulo='Vistorias aguardando validação', icone='pi pi-check-square',
       rota='/vistorias/lista', rota_m='/m/vistorias/lista', grupos=VIST_GESTAO)
def vistorias_validar(user, grupos):
    from vistorias.models import Impedimento, Vistoria
    from vistorias.views import equipamentos_visiveis
    n = Vistoria.objects.filter(equipamento__in=equipamentos_visiveis(user), status='CONCLUIDA').count()
    imp = Impedimento.objects.filter(decisao='PENDENTE').count()
    return {'quantidade': n + imp,
            'detalhe': f'{imp} impedimento(s) para decidir' if imp else 'Concluídas pelos avaliadores'}


@bloco('vistorias.suspensoes', modulo='Vistorias', titulo='Equipamentos suspensos com pendência sua',
       icone='pi pi-ban', rota='/vistorias/suspensoes', rota_m='/m/vistorias/suspensoes', grupos=VIST_SUSPENSOES)
def vistorias_suspensoes(user, grupos):
    """PCM corrige as NCs pendentes; SESMT valida as corrigidas (gestão faz os dois)."""
    from vistorias.models import NCCritica
    from vistorias.permissions import pode_corrigir, pode_liberar
    from vistorias.views import equipamentos_visiveis
    status = (['PENDENTE'] if pode_corrigir(user) else []) + (['CORRIGIDA'] if pode_liberar(user) else [])
    if not status:
        return None
    n = NCCritica.objects.filter(status__in=status, suspensao__status__in=('SUSPENSA', 'AGUARDANDO'),
                                 suspensao__equipamento__in=equipamentos_visiveis(user)).count()
    return {'quantidade': n, 'urgente': True, 'detalhe': 'Não conformidades críticas'}


# ── Combustível ─────────────────────────────────────────────────────────────
@bloco('combustivel.conferir', modulo='Combustível', titulo='Abastecimentos para conferir', icone='pi pi-filter-fill',
       rota='/combustivel/abastecimentos', rota_m='/m/combustivel/abastecimentos',
       grupos=('Admin', 'Master', 'CombustivelGestor'))
def combustivel_conferir(user, grupos):
    from combustivel.models import Abastecimento
    base = Abastecimento.objects.filter(situacao='REGISTRADO')
    bloqueados = base.filter(bloqueado=True).count()
    return {'quantidade': base.count(), 'urgente': bool(bloqueados),
            'detalhe': f'{bloqueados} bloqueado(s) precisando de correção' if bloqueados else 'Registrados no campo'}

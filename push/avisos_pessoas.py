"""
Push de Avaliações e Gestão de Pessoas (30/11/2026).

- Avaliações pendentes: task semanal, um push por avaliador com o total.
- Feedback registrado, vaga aberta/mudou de status, entrega de uniforme: sinais_pessoas.py.
- Desligamento classificado pela IA: chamado de recrutamento/tasks.py.

Tudo passa por `servico.enviar`, que nunca lança.
"""
import logging

from celery import shared_task
from django.contrib.auth.models import User
from django.utils import timezone

from . import servico

logger = logging.getLogger(__name__)

GRUPO_RH = 'RHGestor'


def usuarios_rh():
    return list(User.objects.filter(groups__name=GRUPO_RH, is_active=True).distinct().values_list('id', flat=True))


# ── Avaliações ────────────────────────────────────────────────────────────────

@shared_task
def avaliacoes_pendentes_semanal():
    """
    Segunda 08:00 de Brasília. Só roda dentro do período que o RH definiu na tela
    (mesmo critério do e-mail): fora dele não há o que cobrar. Não cria notify.send:
    o sino já tem as linhas por avaliado; o celular recebe só o total.
    """
    from avaliacoes.datacalc.models import Periodo
    from avaliacoes.management.tasks import _periodo_vigente
    from avaliacoes.management.utils import obterTrimestre
    from avaliacoes.management.vinculos import avaliadores_com_pendencias

    try:
        periodo = _periodo_vigente()
    except Periodo.DoesNotExist:
        return 0

    restam = (periodo.dataFim - timezone.localdate()).days
    prazo = 'termina hoje' if restam == 0 else f'termina em {periodo.dataFim:%d/%m}'
    enviados = 0
    for avaliador, pendentes in avaliadores_com_pendencias(obterTrimestre(timezone.now())):
        if not avaliador.user_id:
            continue
        n = pendentes.count()
        servico.enviar([avaliador.user_id], 'Avaliações pendentes',
                       f'Você tem {n} avaliação(ões) pendente(s). O período {prazo}.',
                       url='/avaliacoes/novaliacao', tag='avaliacoes-pendentes', sincrono=True)
        enviados += 1
    return enviados


def feedback_registrado(avaliacao) -> None:
    """O avaliado (se tiver login) fica sabendo que o gestor registrou o feedback."""
    avaliado = avaliacao.avaliado
    if not getattr(avaliado, 'user_id', None):
        return
    quem = getattr(avaliacao.avaliador, 'nome', '') or 'seu gestor'
    servico.enviar([avaliado.user_id], 'Feedback da sua avaliação',
                   f'{quem} registrou o feedback da sua avaliação.',
                   url='/avaliacoes/feedbacks', tag=f'feedback-{avaliacao.pk}')


# ── RH ────────────────────────────────────────────────────────────────────────

def desligamento_classificado(formulario) -> None:
    """Formulário de desligamento classificado pela IA (só a task; importação em massa não avisa)."""
    d = formulario.desligamento
    tipo = dict(type(formulario).FORMULARIOS).get(formulario.formulario, 'Formulário')
    motivo = ''
    c = formulario.classificacao or {}
    if isinstance(c, dict) and c.get('motivos'):
        m = c['motivos']
        motivo = f' · {m[0] if isinstance(m, list) and m else m}'
    servico.enviar(usuarios_rh(), f'Desligamento: {d.nome}', f'{tipo} recebido e classificado{motivo}.',
                   url='/recrutamento/desligamentos', tag=f'deslig-{d.pk}', sincrono=True)


def vaga_mudou(vaga, criada: bool) -> None:
    status = vaga.get_status_display()
    if criada:
        titulo, corpo = 'Vaga aberta', f'{vaga.descricao}' + (f' — {vaga.requisitante}' if vaga.requisitante else '')
    else:
        titulo, corpo = f'Vaga {status.lower()}', vaga.descricao
    servico.enviar(usuarios_rh(), titulo, corpo, url='/recrutamento/vagas', tag=f'vaga-{vaga.pk}')


# ── Uniformes ─────────────────────────────────────────────────────────────────

def uniforme_entregue(pedido, itens: int) -> None:
    """O colaborador do pedido (se tiver login) é avisado da entrega. `itens` = quantos foram entregues agora."""
    colab = pedido.colaborador
    if not itens or not colab or not getattr(colab, 'user_id', None):
        return
    pendentes = pedido.itens.filter(entregue=False).count()
    resto = ' Ainda há peças a entregar.' if pendentes else ''
    servico.enviar([colab.user_id], 'Uniforme entregue',
                   f'{itens} peça(s) do seu pedido "{pedido.campanha}" foram entregues.{resto}',
                   url='', tag=f'uniforme-{pedido.pk}')

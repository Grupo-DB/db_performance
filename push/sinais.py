"""
Receivers que transformam notificação gravada em push.

Só pega o que é gravado com `.create()`/`.save()`: `bulk_create` não dispara
post_save, por isso cada `bulk_create` de notificação chama `servico.avisar()`
logo depois, na própria fonte. Os dois caminhos nunca se somam no mesmo registro.
"""
import logging

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from catalogos.models import NotificacaoPecas, PedidoNotificacao
from gestaoDocumentos.models import DocumentoNotificacao
from kanban.models import KanbanTask
from pedidosVenda.models import PedidoVendaNotificacao
from whatsapp.models import WhatsAppNotificacao

from . import servico

logger = logging.getLogger(__name__)


def _ao_criar(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        servico.avisar([instance])


for _modelo in (WhatsAppNotificacao, PedidoNotificacao, PedidoVendaNotificacao,
                DocumentoNotificacao, NotificacaoPecas):
    post_save.connect(_ao_criar, sender=_modelo, dispatch_uid=f'push-{_modelo.__name__}')


# ── Kanban: tarefa atribuída ──────────────────────────────────────────────────
# Os avisos de prazo do Kanban são calculados no navegador; o que vira push aqui é
# o momento em que a tarefa cai na caixa "Atribuídas a mim" de alguém (criação já
# com responsável ou transferência). Prazo do dia sai no job diário (tasks.py).

@receiver(pre_save, sender=KanbanTask, dispatch_uid='push-kanban-pre')
def _kanban_guardar_responsavel(sender, instance, raw=False, **kwargs):
    instance._push_resp_anterior = None
    if raw or not instance.pk:
        return
    instance._push_resp_anterior = (
        KanbanTask.objects.filter(pk=instance.pk).values_list('responsavel_id', flat=True).first())


@receiver(post_save, sender=KanbanTask, dispatch_uid='push-kanban-post')
def _kanban_atribuida(sender, instance, created, raw=False, **kwargs):
    if raw or not instance.responsavel_id or instance.concluido_em:
        return
    if instance.responsavel_id == instance.dono_id:
        return  # tarefa para si mesmo não é aviso
    if not created and getattr(instance, '_push_resp_anterior', None) == instance.responsavel_id:
        return
    quem = instance.dono.get_full_name() or instance.dono.username
    prazo = f' · prazo {instance.prazo:%d/%m}' if instance.prazo else ''
    servico.enviar([instance.responsavel_id], 'Tarefa atribuída a você',
                   f'{instance.titulo} — de {quem}{prazo}', url='/avaliacoes/welcome',
                   tag=f'kanban-{instance.pk}')

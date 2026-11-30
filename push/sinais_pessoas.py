"""
Receivers do push de Pessoas: feedback de avaliação, vaga, item de uniforme entregue.

Cada um compara com o valor gravado (pre_save) para avisar só na virada, não a
cada save. A entrega em lote de uniformes usa queryset.update() e não passa por
aqui: é avisada na action `entregar` (uniformes/views.py).
"""
import logging

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from avaliacoes.management.models import Avaliacao
from recrutamento.models import Vaga
from uniformes.models import ItemPedido

from . import avisos_pessoas

logger = logging.getLogger(__name__)


def _anterior(modelo, instance, campo):
    if not instance.pk:
        return None
    return modelo.objects.filter(pk=instance.pk).values_list(campo, flat=True).first()


# ── Avaliação: feedback ───────────────────────────────────────────────────────

@receiver(pre_save, sender=Avaliacao, dispatch_uid='push-avaliacao-feedback-pre')
def _avaliacao_pre(sender, instance, raw=False, **kwargs):
    instance._push_feedback_antes = None if raw else _anterior(Avaliacao, instance, 'feedback')


@receiver(post_save, sender=Avaliacao, dispatch_uid='push-avaliacao-feedback-post')
def _avaliacao_post(sender, instance, created, raw=False, **kwargs):
    if raw or not instance.feedback:
        return
    if created or getattr(instance, '_push_feedback_antes', None) is False:
        try:
            avisos_pessoas.feedback_registrado(instance)
        except Exception:  # noqa: BLE001
            logger.exception('push: feedback')


# ── Vaga ──────────────────────────────────────────────────────────────────────

@receiver(pre_save, sender=Vaga, dispatch_uid='push-vaga-pre')
def _vaga_pre(sender, instance, raw=False, **kwargs):
    instance._push_status_antes = None if raw else _anterior(Vaga, instance, 'status')


@receiver(post_save, sender=Vaga, dispatch_uid='push-vaga-post')
def _vaga_post(sender, instance, created, raw=False, **kwargs):
    # id_legado = veio da planilha (importar_rh_xlsm): importar não é abrir vaga.
    if raw or instance.id_legado or instance.status == Vaga.STATUS_NAO_INFORMADO:
        return
    antes = getattr(instance, '_push_status_antes', None)
    if not created and (antes is None or antes == instance.status):
        return
    try:
        avisos_pessoas.vaga_mudou(instance, criada=created)
    except Exception:  # noqa: BLE001
        logger.exception('push: vaga')


# ── Uniformes: item entregue um a um ──────────────────────────────────────────

@receiver(pre_save, sender=ItemPedido, dispatch_uid='push-uniforme-pre')
def _item_pre(sender, instance, raw=False, **kwargs):
    instance._push_entregue_antes = None if raw else _anterior(ItemPedido, instance, 'entregue')


@receiver(post_save, sender=ItemPedido, dispatch_uid='push-uniforme-post')
def _item_post(sender, instance, created, raw=False, **kwargs):
    if raw or created or not instance.entregue or getattr(instance, '_push_entregue_antes', None) is not False:
        return
    try:
        avisos_pessoas.uniforme_entregue(instance.pedido, 1)
    except Exception:  # noqa: BLE001
        logger.exception('push: uniforme')

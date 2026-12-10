from celery import shared_task


@shared_task
def vincular_pedidos():
    """A cada 10 min no horário comercial (CELERY_BEAT_SCHEDULE): cotação confirmada ↔ pedido do SGA."""
    from .vinculo import vincular_pendentes
    return vincular_pendentes()

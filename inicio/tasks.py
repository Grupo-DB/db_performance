from celery import shared_task


@shared_task
def calcular_carteiras(dia: str) -> int:
    """Calcula as carteiras do mês para a página inicial (ver indicadores._carteiras_do_mes)."""
    from datetime import date

    from .indicadores import calcular_carteiras_agora
    return len(calcular_carteiras_agora(date.fromisoformat(dia)))

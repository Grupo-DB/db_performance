from celery import shared_task


@shared_task
def calcular_estoque_calc() -> int:
    """Lê a view dbCALCARIO (~80 s) para o estoque do BI Produção. Ver estoque.py."""
    from .estoque import calcular_calc
    return len(calcular_calc())

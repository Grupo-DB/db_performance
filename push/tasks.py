"""Avisos por push que não nascem de um evento, e sim do calendário."""
import datetime as dt
from collections import defaultdict

from celery import shared_task
from django.utils import timezone

from . import servico


@shared_task
def kanban_prazos_do_dia():
    """
    07:30 de Brasília: cada pessoa recebe UM push com as tarefas que vencem hoje e
    as que venceram ontem (lembrete único do atraso, para não cobrar todo dia).
    Destinatário é o responsável; sem responsável, o dono.
    """
    from kanban.models import KanbanTask

    hoje = timezone.localdate()
    ontem = hoje - dt.timedelta(days=1)
    tarefas = (KanbanTask.objects
               .filter(concluido_em__isnull=True, prazo__in=[hoje, ontem], coluna__is_concluida=False)
               .values('responsavel_id', 'dono_id', 'titulo', 'prazo'))
    por_usuario = defaultdict(lambda: {'hoje': [], 'atrasada': []})
    for t in tarefas:
        uid = t['responsavel_id'] or t['dono_id']
        por_usuario[uid]['hoje' if t['prazo'] == hoje else 'atrasada'].append(t['titulo'])

    for uid, g in por_usuario.items():
        partes = []
        if g['hoje']:
            partes.append(f'{len(g["hoje"])} vence(m) hoje')
        if g['atrasada']:
            partes.append(f'{len(g["atrasada"])} venceu ontem')
        titulos = (g['atrasada'] + g['hoje'])[:3]
        corpo = '; '.join(titulos) + ('…' if len(g['atrasada']) + len(g['hoje']) > 3 else '')
        servico.enviar([uid], 'Tarefas: ' + ', '.join(partes), corpo, url='/avaliacoes/welcome',
                       tag=f'kanban-dia-{hoje:%Y%m%d}', sincrono=True)
    return len(por_usuario)


# Celery só descobre tasks.py: as rotinas de outros módulos do app entram registradas por aqui.
from . import avisos_suprimentos  # noqa: E402,F401
from . import avisos_comercial  # noqa: E402,F401
from . import avisos_qualidade  # noqa: E402,F401

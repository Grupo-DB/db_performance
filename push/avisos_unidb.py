"""
Push da UniDB (treinamentos).

Quem recebe: aluno só tem login pelo vínculo Aluno.colaborador → Colaborador.user.
Aluno externo, ou funcionário ainda não casado com o cadastro de colaboradores, fica
sem push (o RH continua avisando como hoje). O instrutor da turma é texto livre
(nome), sem usuário, por isso não entra.

Matrícula de turma já passada não avisa: a importação da planilha (8.458 matrículas
históricas) e o lançamento retroativo do RH não podem virar uma enxurrada de push.
"""
import datetime as dt
import logging

from celery import shared_task
from django.utils import timezone

from . import servico

logger = logging.getLogger(__name__)


def _quando(d) -> str:
    return d.strftime('%d/%m') if d else 'data a definir'


def usuarios_dos_alunos(alunos_ids) -> list[int]:
    from unidb.models import Aluno
    return list(Aluno.objects.filter(id__in=list(alunos_ids), ativo=True,
                                     colaborador__user__isnull=False,
                                     colaborador__user__is_active=True)
                .values_list('colaborador__user_id', flat=True).distinct())


def _turma_vale(turma) -> bool:
    if turma.status != 'ATIVO':
        return False
    return turma.data_inicial is None or turma.data_inicial >= timezone.localdate()


def avisar_matriculas(matriculas) -> None:
    """Após create/bulk_create de Matricula. Agrupa por turma: um envio por turma."""
    try:
        por_turma = {}
        for m in matriculas or []:
            if m.situacao == 'MATRICULADO':
                por_turma.setdefault(m.turma_id, set()).add(m.aluno_id)
        if not por_turma:
            return
        from unidb.models import Turma
        for turma in Turma.objects.select_related('curso').filter(id__in=por_turma):
            if not _turma_vale(turma):
                continue
            ids = usuarios_dos_alunos(por_turma[turma.id])
            servico.enviar(ids, 'Você foi matriculado num treinamento',
                           f'{turma.curso.nome} — início {_quando(turma.data_inicial)}.',
                           url='', tag=f'unidb-mat-{turma.id}')
    except Exception:  # noqa: BLE001 — push nunca derruba a matrícula
        logger.exception('push unidb: falha ao avisar matrículas')


def avisar_convite(convite) -> None:
    """Link da ficha (anônima, sem login) para os matriculados da turma."""
    try:
        if convite.cancelado:
            return
        turma = convite.turma
        alunos = turma.matriculas.exclude(situacao='DESISTENTE').values_list('aluno_id', flat=True)
        ids = usuarios_dos_alunos(alunos)
        servico.enviar(ids, 'Avalie o treinamento',
                       f'{turma.curso.nome}: sua opinião é anônima e leva 2 minutos.',
                       url=f'/p/avaliacao-treinamento/{convite.token}', tag=f'unidb-aval-{turma.id}')
    except Exception:  # noqa: BLE001
        logger.exception('push unidb: falha ao avisar convite')


@shared_task
def turmas_de_amanha() -> int:
    """Véspera: matriculados (não desistentes) das turmas ativas que começam amanhã."""
    from unidb.models import Turma
    amanha = timezone.localdate() + dt.timedelta(days=1)
    n = 0
    for turma in Turma.objects.select_related('curso').filter(data_inicial=amanha, status='ATIVO'):
        alunos = turma.matriculas.exclude(situacao='DESISTENTE').values_list('aluno_id', flat=True)
        ids = usuarios_dos_alunos(alunos)
        if not ids:
            continue
        local = f' · instrutor {turma.instrutor}' if turma.instrutor else ''
        servico.enviar(ids, 'Treinamento amanhã', f'{turma.curso.nome} começa amanhã ({_quando(amanha)}){local}.',
                       url='', tag=f'unidb-amanha-{turma.id}', sincrono=True)
        n += 1
    return n

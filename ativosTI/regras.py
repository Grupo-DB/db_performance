"""Regras do módulo: preventiva, situação dos equipamentos e resumo do painel."""
from datetime import date, timedelta

from django.db.models import Count, Max

from .models import Ativo, AtribuicaoLicenca, Manutencao, TratamentoDados

DIAS_AVISO_PREVENTIVA = 30


def recalcular_preventiva(ativo: Ativo) -> None:
    """Última preventiva = a mais recente; próxima = a informada nela ou data + intervalo do equipamento."""
    ultima = ativo.manutencoes.filter(tipo='PREVENTIVA').order_by('-data', '-id').first()
    if ultima:
        ativo.ultima_preventiva = ultima.data
        ativo.proxima_preventiva = ultima.proxima or (ultima.data + timedelta(days=ativo.intervalo_preventiva_dias or 240))
        ativo.save(update_fields=['ultima_preventiva', 'proxima_preventiva', 'alterado_em'])


def situacao_preventiva(ativo: Ativo, hoje: date | None = None) -> str:
    """'' (fora do plano), SEM_REGISTRO, VENCIDA, A_VENCER ou EM_DIA."""
    if not ativo.preventiva or ativo.status == 'BAIXADO':
        return ''
    if not ativo.proxima_preventiva:
        return 'SEM_REGISTRO'
    hoje = hoje or date.today()
    if ativo.proxima_preventiva < hoje:
        return 'VENCIDA'
    if ativo.proxima_preventiva <= hoje + timedelta(days=DIAS_AVISO_PREVENTIVA):
        return 'A_VENCER'
    return 'EM_DIA'


COMPUTADORES = ('NOTEBOOK', 'PC', 'MINI_PC')


def resumo() -> dict:
    ativos = list(Ativo.objects.exclude(status='BAIXADO'))
    hoje = date.today()
    prev = [situacao_preventiva(a, hoje) for a in ativos]
    comp = [a for a in ativos if a.tipo in COMPUTADORES]
    trat = TratamentoDados.objects.all()
    return {
        'ativos': len(ativos),
        'por_tipo': dict(Ativo.objects.exclude(status='BAIXADO').values_list('tipo').annotate(n=Count('id'))),
        'por_status': dict(Ativo.objects.values_list('status').annotate(n=Count('id'))),
        'por_setor': sorted(
            ({'setor': s or 'Sem setor', 'n': n} for s, n in
             Ativo.objects.exclude(status='BAIXADO').filter(tipo__in=COMPUTADORES).values_list('setor').annotate(n=Count('id'))),
            key=lambda x: -x['n']),
        'preventiva': {k: prev.count(k) for k in ('VENCIDA', 'A_VENCER', 'EM_DIA', 'SEM_REGISTRO')},
        'sem_responsavel': sum(1 for a in comp if a.status == 'EM_USO' and not a.responsavel_nome and not a.colaborador_id),
        'sem_anydesk': sum(1 for a in comp if a.status == 'EM_USO' and not a.anydesk),
        'windows_irregular': sum(1 for a in comp if a.licenca_windows == 'IRREGULAR')
            + AtribuicaoLicenca.objects.filter(situacao='IRREGULAR', ativo__isnull=True).count(),
        'windows_nao_verificado': sum(1 for a in comp if not a.licenca_windows),
        'ram_ate_4gb': sum(1 for a in comp if a.ram_gb and a.ram_gb <= 4),
        'disco_hd': sum(1 for a in comp if a.disco == 'HD'),
        'tratamentos': trat.count(),
        'tratamentos_sem_prazo': trat.filter(prazo_meses__isnull=True, prazo_texto='').count(),
        'tratamentos_validados': trat.filter(situacao='VALIDADO').count(),
        'tratamentos_sem_rotina': trat.filter(rotina_automatica=False).exclude(acao_fim='REVISAR').count(),
        'ultima_manutencao': Manutencao.objects.aggregate(m=Max('data'))['m'],
    }

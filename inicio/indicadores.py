"""
Indicadores da página inicial — fase 2, "Seus números" (ver blocos.py, seção indicadores).

Cada função reaproveita o cálculo da tela de origem (a mesma regra e, quando há, o mesmo
cache), para o número da página inicial bater com o da tela. As que leem o SGA são as do
Comercial; as demais contam no banco do Manager.
"""
from datetime import date, timedelta

from django.db.models import Sum
from django.utils import timezone

from .blocos import cache_inicio, indicador
from .provedores import AGRO, DESPESAS_GESTOR, RH, VIST_GESTAO


def _variacao(atual: float, anterior: float) -> float | None:
    return (atual - anterior) / anterior * 100 if anterior else None


def _mes(hoje: date) -> tuple[date, date, date, date]:
    """Início do mês, hoje, e o mês anterior até o mesmo dia (comparação justa)."""
    ini = hoje.replace(day=1)
    ant_fim_mes = ini - timedelta(days=1)
    ant_ini = ant_fim_mes.replace(day=1)
    ant_ate = ant_ini.replace(day=min(hoje.day, ant_fim_mes.day))
    return ini, hoje, ant_ini, ant_ate


# ── Produção (BI Dashboard Produção; regra em producao.py) ──────────────────
PRODUCAO = ('Admin', 'Master', 'GestorOperacoes')
_MESES = ['janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho', 'agosto', 'setembro',
          'outubro', 'novembro', 'dezembro']


def _producao_do_dia(hoje: date) -> dict:
    """Uma leitura do SGA a cada 10 min para todos (compartilhada entre os processos)."""
    from . import producao
    cache = cache_inicio()
    chave = f'inicio:producao:{hoje.isoformat()}'
    dados = cache.get(chave)
    if dados is None:
        dados = {k: dict(v) for k, v in producao.ler(hoje).items()}
        cache.set(chave, dados, 10 * 60)
    return dados


def _registrar_producao():
    from . import producao

    for chave, rotulo, _, rota, rota_m in producao.PRODUTOS:
        def calcular(user, grupos, chave=chave, rotulo=rotulo):
            hoje = timezone.localdate()
            p = producao.periodo(hoje)
            r = producao.resumo(_producao_do_dia(hoje).get(chave, {}), p)
            if not r['mes'] and not r['anterior']:
                return None  # fábrica parada nos dois meses (ex.: rebritagem): não ocupa espaço
            ultimo = (f'Último dia lançado {r["ultimo_dia"]:%d/%m}: {r["ultimo"]:,.0f} t'.replace(',', '.')
                      if r['ultimo_dia'] else 'Nada lançado no mês ainda')
            return {'valor': r['mes'], 'formato': 't',
                    'titulo': f'{rotulo} · produção de {_MESES[p["ref"].month - 1]}',
                    'variacao': _variacao(r['mes'], r['anterior']),
                    'comparacao': f'mesmo período de {_MESES[p["ant_ini"].month - 1]}',
                    'detalhe': ultimo}

        indicador(f'producao.{chave}', modulo='Produção', titulo=rotulo, icone='pi pi-chart-bar',
                  rota=rota, rota_m=rota_m, grupos=PRODUCAO)(calcular)


_registrar_producao()


# ── Comercial: faturamento (BI) ─────────────────────────────────────────────
@indicador('bi.faturamento', modulo='BI Comercial', titulo='Faturamento do mês', icone='pi pi-chart-line',
           rota='/bi/comercial', rota_m='/m/bi/comercial', grupos=('Admin', 'Master', 'comercialBI'))
def bi_faturamento(user, grupos):
    """Medida Faturamento do BI (mesmo cálculo do push das 18h30) contra o mês anterior até o mesmo dia."""
    from biComercial.comercial import mes_diario
    from push.avisos_comercial import _meta_comercial_do_mes, brl
    hoje = timezone.localdate()
    mes = mes_diario(hoje.strftime('%Y-%m'), hoje=hoje)
    fat = float(mes['totais']['faturamento'])
    ant = float(mes['anterior']['mesmo_periodo']['faturamento'])
    dia = next((d for d in mes['dias'] if d['data'] == hoje.isoformat()), None)
    meta = _meta_comercial_do_mes(hoje.replace(day=1))
    return {'valor': fat, 'formato': 'brl', 'meta': meta or None,
            'variacao': _variacao(fat, ant), 'comparacao': 'mês anterior até hoje',
            'detalhe': f'Hoje {brl(float(dia["faturamento"]) if dia else 0)}'}


# ── Comercial: a meta do vendedor (Comissões) ───────────────────────────────
VENDEDORES = ('vendasConstCivil', 'vendasAgro', 'vendasPedidos', 'vendasInterno', 'agroVendedor')


def _chave_carteiras(hoje: date) -> str:
    return f'inicio:carteiras:{hoje.isoformat()}'


def calcular_carteiras_agora(hoje: date) -> list[dict]:
    """Cálculo de comissões do mês (pesado: lê o SGA, pode passar de um minuto). Roda no Celery."""
    from push.avisos_comercial import _limites_mes, _metas_do_mes, carteiras, ler_comissoes
    try:
        ini, fim = _limites_mes(hoje)
        linhas = carteiras(ler_comissoes(ini, fim), _metas_do_mes(ini), hoje)
        cache_inicio().set(_chave_carteiras(hoje), linhas, 15 * 60)
        return linhas
    finally:
        cache_inicio().delete(_chave_carteiras(hoje) + ':calculando')


def _carteiras_do_mes(hoje: date) -> list[dict] | None:
    """
    Carteiras do mês, do cache (15 min, uma conta para todos os vendedores). Sem cache, pede o
    cálculo ao Celery e devolve None: a requisição da página não pode esperar o SGA (o gunicorn
    derrubaria por tempo). A trava evita disparar o cálculo uma vez por vendedor que abrir a página.
    """
    cache = cache_inicio()
    linhas = cache.get(_chave_carteiras(hoje))
    if linhas is not None:
        return linhas
    if cache.add(_chave_carteiras(hoje) + ':calculando', 1, 5 * 60):
        from .tasks import calcular_carteiras
        calcular_carteiras.delay(hoje.isoformat())
    return None


@indicador('comissoes.meta', modulo='Comissões', titulo='Sua meta do mês', icone='pi pi-bullseye',
           rota='/comissoes/acompanhamento', grupos=VENDEDORES)
def comissoes_meta(user, grupos):
    """Soma das carteiras do vendedor (ex.: Rodrigo FRONTEIRA + PLANALTO), como no push diário."""
    from push.avisos_comercial import _url_dos_segmentos, brl, usuarios_da_chave
    hoje = timezone.localdate()
    linhas = _carteiras_do_mes(hoje)
    if linhas is None:
        return {'calculando': True}
    minhas = [l for l in linhas if user.pk in usuarios_da_chave(l['chave'])]
    if not minhas:
        return None
    com_meta = [l for l in minhas if l['objetivo']]
    hojes = [l['hoje'] for l in minhas if l['hoje'] is not None]
    url = _url_dos_segmentos({l['segmento'] for l in minhas})
    r = {'formato': 'brl', 'rota': url, 'rota_m': '/m' + url,
         'detalhe': f'Hoje {brl(sum(hojes))}' if hojes else ''}
    if com_meta:
        r.update(valor=sum(l['realizado'] for l in com_meta), meta=sum(l['objetivo'] for l in com_meta))
    else:
        r.update(valor=sum(l['vendas'] for l in minhas), titulo='Suas vendas no mês')
    return r


# ── Comercial Agro: toneladas no ano ────────────────────────────────────────
@indicador('agro.toneladas', modulo='Comercial Agro', titulo='Toneladas vendidas no ano', icone='pi pi-sun',
           rota='/agro/inicio', rota_m='/m/agro/inicio', grupos=AGRO)
def agro_toneladas(user, grupos):
    """Mesma conta do Início do Agro: o vendedor vê as dele; gestor e interno, a equipe toda."""
    from comercialAgro import erp_agro
    from comercialAgro.models import MetaAgro, VendedorAgro
    from comercialAgro.views import ve_tudo, vendedor_de
    from push.avisos_comercial import brl
    hoje = timezone.localdate()
    if ve_tudo(user):
        repcods = sorted({int(r) for v in VendedorAgro.objects.filter(ativo=True) for r in v.repcods})
        meta = sum(float(m.toneladas) for m in MetaAgro.objects.filter(ano=hoje.year, vendedor__ativo=True))
        titulo = 'Toneladas vendidas no ano (equipe)'
    else:
        v = vendedor_de(user)
        if not v or not v.repcods:
            return None
        repcods = list(v.repcods)
        m = MetaAgro.objects.filter(vendedor=v, ano=hoje.year).first()
        meta, titulo = (float(m.toneladas) if m else 0), None
    vendas = erp_agro.vendas(repcods, hoje.year, hoje)
    return {'valor': vendas['toneladas'], 'formato': 't', 'meta': meta or None, 'titulo': titulo,
            'detalhe': f'{vendas["clientes_atendidos"]} clientes · {brl(vendas["valor"])}'}


# ── Controle de Qualidade ───────────────────────────────────────────────────
@indicador('qualidade.finalizadas', modulo='Controle de Qualidade', titulo='Análises finalizadas no mês',
           icone='pi pi-check-circle', rota='/controleQualidade/arquivo', rota_m='/m/qualidade/arquivo',
           grupos=('Admin', 'Master', 'LabGestor', 'LabOperador'))
def qualidade_finalizadas(user, grupos):
    from controleQualidade.analise.models import Analise
    ini, hoje, ant_ini, ant_ate = _mes(timezone.localdate())
    n = Analise.objects.filter(finalizada=True, finalizada_at__gte=ini, finalizada_at__lte=hoje).count()
    ant = Analise.objects.filter(finalizada=True, finalizada_at__gte=ant_ini, finalizada_at__lte=ant_ate).count()
    abertas = Analise.objects.filter(finalizada=False).count()
    return {'valor': n, 'variacao': _variacao(n, ant), 'comparacao': 'mês anterior até hoje',
            'detalhe': f'{abertas} em andamento'}


# ── Vistorias ───────────────────────────────────────────────────────────────
@indicador('vistorias.programa', modulo='Vistorias', titulo='Programa de vistorias do mês', icone='pi pi-verified',
           rota='/vistorias/painel', rota_m='/m/vistorias/painel', grupos=VIST_GESTAO + ('VistoriaGerente',))
def vistorias_programa(user, grupos):
    from vistorias.models import ProgramaItem
    from vistorias.views import equipamentos_visiveis
    hoje = timezone.localdate()
    itens = ProgramaItem.objects.filter(equipamento__in=equipamentos_visiveis(user), ano=hoje.year, mes=hoje.month,
                                        situacao='PROGRAMADA')
    total = itens.count()
    if not total:
        return None
    feitas = itens.filter(vistorias__status__in=('CONCLUIDA', 'VALIDADA')).distinct().count()
    return {'valor': feitas, 'meta': total, 'detalhe': f'{total - feitas} ainda por fazer'}


# ── Avaliações de funcionários ──────────────────────────────────────────────
@indicador('avaliacoes.trimestre', modulo='Avaliações', titulo='Suas avaliações no trimestre', icone='pi pi-star',
           rota='/avaliacoes/novaliacao', rota_m='/m/avaliacoes/nova')
def avaliacoes_trimestre(user, grupos):
    from avaliacoes.management.models import Avaliador
    from avaliacoes.management.utils import obterTrimestre
    from avaliacoes.management.vinculos import avaliados_do_avaliador, avaliados_pendentes
    av = Avaliador.objects.filter(user=user).first()
    if not av:
        return None
    total = avaliados_do_avaliador(av).count()
    if not total:
        return None
    periodo = obterTrimestre(timezone.now())
    feitas = total - avaliados_pendentes(av, periodo).count()
    return {'valor': feitas, 'meta': total, 'detalhe': periodo}


# ── RH ──────────────────────────────────────────────────────────────────────
@indicador('rh.recrutamento', modulo='Recrutamento', titulo='Vagas em andamento', icone='pi pi-user-plus',
           rota='/recrutamento/vagas', rota_m='/m/recrutamento/vagas', grupos=RH)
def rh_recrutamento(user, grupos):
    from aprendizes.models import Acompanhamento
    from recrutamento.models import Vaga
    vagas = Vaga.objects.filter(status__in=Vaga.STATUS_EM_ANDAMENTO).count()
    exp = Acompanhamento.objects.filter(situacao=Acompanhamento.EM_ANDAMENTO).count()
    return {'valor': vagas, 'detalhe': f'{exp} em período de experiência'}


# ── Despesas ────────────────────────────────────────────────────────────────
@indicador('despesas.mes', modulo='Despesas', titulo='Despesas do mês', icone='pi pi-wallet',
           rota='/despesas/dashDespesas', rota_m='/m/despesas/dashDespesas', grupos=DESPESAS_GESTOR)
def despesas_mes(user, grupos):
    from despesas.models import Despesa
    ini, hoje, ant_ini, ant_ate = _mes(timezone.localdate())
    base = Despesa.objects.exclude(status='RECUSADA')
    total = base.filter(data__gte=ini, data__lte=hoje).aggregate(s=Sum('valor'))['s'] or 0
    ant = base.filter(data__gte=ant_ini, data__lte=ant_ate).aggregate(s=Sum('valor'))['s'] or 0
    pend = Despesa.objects.filter(status='PENDENTE').count()
    return {'valor': total, 'formato': 'brl', 'variacao': _variacao(total, ant), 'comparacao': 'mês anterior até hoje',
            'detalhe': f'{pend} aguardando aprovação' if pend else 'Nenhuma aguardando aprovação'}

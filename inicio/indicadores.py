"""
Indicadores da página inicial — fase 2, "Seus números" (ver blocos.py, seção indicadores).

Cada função reaproveita o cálculo da tela de origem (a mesma regra e, quando há, o mesmo
cache), para o número da página inicial bater com o da tela. As que leem o SGA são as do
Comercial; as demais contam no banco do Manager.
"""
from datetime import date, timedelta

from django.db.models import Sum
from django.utils import timezone

from .blocos import cache_inicio, indicador, periodo_escolhido, referencia
from .provedores import AGRO, DESPESAS_GESTOR, RH, VIST_GESTAO


def _variacao(atual: float, anterior: float) -> float | None:
    return (atual - anterior) / anterior * 100 if anterior else None


def _comparacao() -> str:
    return 'mês anterior até o mesmo dia' if periodo_escolhido() else 'mês anterior até hoje'


def _quando(ref: date) -> str:
    """'hoje' ou 'em 27/11' (período escolhido)."""
    return f'em {ref:%d/%m}' if periodo_escolhido() else 'hoje'


def _mes(hoje: date) -> tuple[date, date, date, date]:
    """Início do mês, hoje, e o mês anterior até o mesmo dia (comparação justa)."""
    ini = hoje.replace(day=1)
    ant_fim_mes = ini - timedelta(days=1)
    ant_ini = ant_fim_mes.replace(day=1)
    ant_ate = ant_ini.replace(day=min(hoje.day, ant_fim_mes.day))
    return ini, hoje, ant_ini, ant_ate


def _entre(campo: str, ini: date, fim: date) -> dict:
    """Filtro de DateTimeField por dias locais, sem `__date` (no MySQL da VM vira CONVERT_TZ → NULL)."""
    from datetime import datetime, time
    tz = timezone.get_current_timezone()
    return {f'{campo}__gte': timezone.make_aware(datetime.combine(ini, time.min), tz),
            f'{campo}__lt': timezone.make_aware(datetime.combine(fim + timedelta(days=1), time.min), tz)}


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
            # Padrão: até ontem (hoje ainda está sendo lançado). Escolhido: até o próprio dia de referência.
            hoje = referencia() + timedelta(days=1) if periodo_escolhido() else timezone.localdate()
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
    hoje = referencia()
    mes = mes_diario(hoje.strftime('%Y-%m'), hoje=hoje)
    fim_mes = (hoje.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    if hoje in (timezone.localdate(), fim_mes):
        fat = float(mes['totais']['faturamento'])
    else:  # dia escolhido no meio do mês: os totais do BI pegam o mês inteiro, então soma os dias até ele
        fat = sum(float(d['faturamento'] or 0) for d in mes['dias'] if d['data'] <= hoje.isoformat())
    ant = float(mes['anterior']['mesmo_periodo']['faturamento'])
    dia = next((d for d in mes['dias'] if d['data'] == hoje.isoformat()), None)
    meta = _meta_comercial_do_mes(hoje.replace(day=1))
    return {'valor': fat, 'formato': 'brl', 'meta': meta or None,
            'variacao': _variacao(fat, ant), 'comparacao': _comparacao(),
            'detalhe': f'{_quando(hoje).capitalize()} {brl(float(dia["faturamento"]) if dia else 0)}'}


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
           rota='/comissoes/acompanhamento', grupos=VENDEDORES, papel='operador')
def comissoes_meta(user, grupos):
    """Soma das carteiras do vendedor (ex.: Rodrigo FRONTEIRA + PLANALTO), como no push diário."""
    from push.avisos_comercial import _url_dos_segmentos, brl, usuarios_da_chave
    hoje = referencia()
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
         'detalhe': f'{_quando(hoje).capitalize()} {brl(sum(hojes))}' if hojes else ''}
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
    hoje = referencia()  # o ano (safra) do período escolhido
    if ve_tudo(user):
        repcods = sorted({int(r) for v in VendedorAgro.objects.filter(ativo=True) for r in v.repcods})
        meta = sum(float(m.toneladas) for m in MetaAgro.objects.filter(ano=hoje.year, vendedor__ativo=True))
        titulo, papel = f'Toneladas vendidas em {hoje.year} (equipe)', 'gestor'
    else:
        v = vendedor_de(user)
        if not v or not v.repcods:
            return None
        repcods = list(v.repcods)
        m = MetaAgro.objects.filter(vendedor=v, ano=hoje.year).first()
        meta, titulo, papel = (float(m.toneladas) if m else 0), f'Toneladas vendidas em {hoje.year}', 'operador'
    vendas = erp_agro.vendas(repcods, hoje.year, hoje)
    return {'valor': vendas['toneladas'], 'formato': 't', 'meta': meta or None, 'titulo': titulo, 'papel': papel,
            'detalhe': f'{vendas["clientes_atendidos"]} clientes · {brl(vendas["valor"])}'}


# ── Controle de Qualidade ───────────────────────────────────────────────────
@indicador('qualidade.finalizadas', modulo='Controle de Qualidade', titulo='Análises finalizadas no mês',
           icone='pi pi-check-circle', rota='/controleQualidade/arquivo', rota_m='/m/qualidade/arquivo',
           grupos=('Admin', 'Master', 'LabGestor', 'LabOperador'))
def qualidade_finalizadas(user, grupos):
    from controleQualidade.analise.models import Analise
    ini, hoje, ant_ini, ant_ate = _mes(referencia())
    n = Analise.objects.filter(finalizada=True, finalizada_at__gte=ini, finalizada_at__lte=hoje).count()
    ant = Analise.objects.filter(finalizada=True, finalizada_at__gte=ant_ini, finalizada_at__lte=ant_ate).count()
    abertas = Analise.objects.filter(finalizada=False).count()
    # O laboratório inteiro é a "equipe" do operador também (a análise não guarda quem fez).
    papel = 'gestor' if grupos & {'Admin', 'Master', 'LabGestor'} else 'operador'
    return {'valor': n, 'variacao': _variacao(n, ant), 'comparacao': _comparacao(),
            'detalhe': f'{abertas} em andamento agora', 'papel': papel,
            'titulo': None if papel == 'gestor' else 'Análises finalizadas pelo laboratório no mês'}


# ── Vistorias ───────────────────────────────────────────────────────────────
@indicador('vistorias.programa', modulo='Vistorias', titulo='Programa de vistorias do mês', icone='pi pi-verified',
           rota='/vistorias/painel', rota_m='/m/vistorias/painel', grupos=VIST_GESTAO + ('VistoriaGerente',))
def vistorias_programa(user, grupos):
    from vistorias.models import ProgramaItem
    from vistorias.views import equipamentos_visiveis
    hoje = referencia()
    itens = ProgramaItem.objects.filter(equipamento__in=equipamentos_visiveis(user), ano=hoje.year, mes=hoje.month,
                                        situacao='PROGRAMADA')
    total = itens.count()
    if not total:
        return None
    feitas = itens.filter(vistorias__status__in=('CONCLUIDA', 'VALIDADA')).distinct().count()
    return {'valor': feitas, 'meta': total, 'detalhe': f'{total - feitas} ainda por fazer'}


# ── Avaliações de funcionários ──────────────────────────────────────────────
@indicador('avaliacoes.trimestre', modulo='Avaliações', titulo='Suas avaliações no trimestre', icone='pi pi-star',
           rota='/avaliacoes/novaliacao', rota_m='/m/avaliacoes/nova', papel='operador')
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
    periodo = obterTrimestre(referencia())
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
    return {'valor': vagas, 'detalhe': f'{exp} em período de experiência', 'agora': True}


# ── Despesas ────────────────────────────────────────────────────────────────
@indicador('despesas.mes', modulo='Despesas', titulo='Despesas do mês', icone='pi pi-wallet',
           rota='/despesas/dashDespesas', rota_m='/m/despesas/dashDespesas', grupos=DESPESAS_GESTOR)
def despesas_mes(user, grupos):
    from despesas.models import Despesa
    ini, hoje, ant_ini, ant_ate = _mes(referencia())
    base = Despesa.objects.exclude(status='RECUSADA')
    total = base.filter(data__gte=ini, data__lte=hoje).aggregate(s=Sum('valor'))['s'] or 0
    ant = base.filter(data__gte=ant_ini, data__lte=ant_ate).aggregate(s=Sum('valor'))['s'] or 0
    pend = Despesa.objects.filter(status='PENDENTE').count()
    return {'valor': total, 'formato': 'brl', 'variacao': _variacao(total, ant), 'comparacao': _comparacao(),
            'detalhe': f'{pend} aguardando aprovação' if pend else 'Nenhuma aguardando aprovação'}


# ── Números de quem opera (01/12/2026): o que a própria pessoa lançou/fez no mês ──
# Os de gestor acima mostram a área; estes, só o que é do usuário — o operador não vê o setor todo.
@indicador('despesas.minhas', modulo='Despesas', titulo='Suas despesas no mês', icone='pi pi-receipt',
           rota='/despesas/despesas', rota_m='/m/despesas/despesas', grupos=('lancadorDespesas',), papel='operador')
def despesas_minhas(user, grupos):
    from comercialAgro.models import nome_usuario
    from django.db.models import Q
    from despesas.models import Despesa
    ini, hoje, _, _ = _mes(referencia())
    minhas = Despesa.objects.filter(Q(usuario=user) | Q(usuario__isnull=True, colaborador=nome_usuario(user)))
    mes = minhas.filter(data__gte=ini, data__lte=hoje).exclude(status='RECUSADA')
    n = mes.count()
    if not n:
        return None
    pend = mes.filter(status='PENDENTE').count()
    return {'valor': mes.aggregate(s=Sum('valor'))['s'] or 0, 'formato': 'brl',
            'detalhe': f'{n} lançada(s) · {pend} aguardando aprovação' if pend else f'{n} lançada(s), todas aprovadas'}


COMBUSTIVEL_GESTAO = ('Admin', 'Master', 'CombustivelGestor')


@indicador('combustivel.mes', modulo='Combustível', titulo='Litros abastecidos no mês', icone='pi pi-filter-fill',
           rota='/combustivel/abastecimentos', rota_m='/m/combustivel/abastecimentos', grupos=COMBUSTIVEL_GESTAO)
def combustivel_mes(user, grupos):
    from combustivel.models import Abastecimento
    ini, hoje, ant_ini, ant_ate = _mes(referencia())
    base = Abastecimento.objects.exclude(situacao='CANCELADO')
    atual = base.filter(**_entre('abastecido_em', ini, hoje))
    litros = float(atual.aggregate(s=Sum('litros'))['s'] or 0)
    ant = float(base.filter(**_entre('abastecido_em', ant_ini, ant_ate))
                .aggregate(s=Sum('litros'))['s'] or 0)
    if not litros and not ant:
        return None
    return {'valor': litros, 'variacao': _variacao(litros, ant), 'comparacao': _comparacao(),
            'detalhe': f'{atual.count()} abastecimentos'}


@indicador('combustivel.meus', modulo='Combustível', titulo='Abastecimentos que você registrou no mês',
           icone='pi pi-filter-fill', rota='/combustivel/abastecimentos', rota_m='/m/combustivel/abastecimentos',
           grupos=('CombustivelOperador',), papel='operador')
def combustivel_meus(user, grupos):
    from combustivel.models import Abastecimento
    ini, hoje, _, _ = _mes(referencia())
    meus = (Abastecimento.objects.exclude(situacao='CANCELADO')
            .filter(registrado_por=user, **_entre('abastecido_em', ini, hoje)))
    n = meus.count()
    if not n:
        return None
    litros = float(meus.aggregate(s=Sum('litros'))['s'] or 0)
    de_hoje = meus.filter(**_entre('abastecido_em', hoje, hoje)).count()
    return {'valor': n, 'detalhe': f'{litros:,.0f} L · {de_hoje} {_quando(hoje)}'.replace(',', '.')}


@indicador('vistorias.minhas_mes', modulo='Vistorias', titulo='Vistorias que você fez no mês', icone='pi pi-verified',
           rota='/vistorias/minhas', rota_m='/m/vistorias/minhas', grupos=('VistoriaAvaliador',), papel='operador')
def vistorias_minhas_mes(user, grupos):
    from vistorias.models import Vistoria
    ini, hoje, _, _ = _mes(referencia())
    feitas = Vistoria.objects.filter(avaliador=user, status__in=('CONCLUIDA', 'VALIDADA'),
                                     **_entre('concluida_em', ini, hoje))
    n = feitas.count()
    if not n:
        return None
    validadas = feitas.filter(status='VALIDADA').count()
    return {'valor': n, 'detalhe': f'{validadas} validada(s) · {n - validadas} aguardando validação'}


@indicador('vendas.pedidos_mes', modulo='Pedidos de Venda', titulo='Pedidos lançados no SGA no mês',
           icone='pi pi-shopping-cart', rota='/vendas/pedidos', rota_m='/m/vendas/pedidos',
           grupos=('Admin', 'Master', 'vendasGestao', 'vendasInterno', 'vendasPedidos'))
def vendas_pedidos_mes(user, grupos):
    """Gestão e interno: todos os pedidos; o vendedor (vendasPedidos): só os dele."""
    from pedidosVenda.models import PedidoVenda
    ini, hoje, ant_ini, ant_ate = _mes(referencia())
    gestor = bool(grupos & {'Admin', 'Master', 'vendasGestao', 'vendasInterno'})
    base = PedidoVenda.objects.all() if gestor else PedidoVenda.objects.filter(vendedor=user)
    n = base.filter(status='LANCADO', **_entre('lancado_em', ini, hoje)).count()
    ant = base.filter(status='LANCADO', **_entre('lancado_em', ant_ini, ant_ate)).count()
    andamento = base.filter(status__in=('AGUARDANDO_APROVACAO', 'ENVIADO', 'EM_LANCAMENTO')).count()
    if not n and not ant and not andamento:
        return None
    return {'valor': n, 'variacao': _variacao(n, ant), 'comparacao': _comparacao(),
            'detalhe': f'{andamento} em andamento', 'papel': 'gestor' if gestor else 'operador',
            'titulo': None if gestor else 'Seus pedidos lançados no mês'}

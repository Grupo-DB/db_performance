"""
Resumos dos BIs na página inicial (01/12/2026, 2º pedido do usuário):

- BI Comercial (Admin, Master, comercialBI) e BI Produção (Admin, Master, GestorOperacoes):
  o mês corrente, com as mesmas contas das telas /bi/comercial e /bi/producao.
- Admin e Master escolhem o mês e, se quiserem, um dia: aí o resumo vai do dia 1º até o dia
  escolhido (comparação com o mês anterior até o mesmo dia) e mostra os números daquele dia.
  Os demais grupos veem sempre o mês corrente (o período da URL é ignorado).

Cada seção é um endpoint (a página pede as duas em paralelo; uma lenta ou fora não segura a outra).
O resultado fica 10 min no cache compartilhado, por período (é o mesmo para todos que podem ver).
"""
import logging
import re
import unicodedata
from datetime import date, timedelta

from django.utils import timezone

from .blocos import cache_inicio

logger = logging.getLogger(__name__)

GRUPOS_TOTAL = ('Admin', 'Master')
GRUPOS_COMERCIAL = GRUPOS_TOTAL + ('comercialBI',)
GRUPOS_PRODUCAO = GRUPOS_TOTAL + ('GestorOperacoes',)
CACHE_SEG = 10 * 60


def _grupos(user) -> set[str]:
    return set(user.groups.values_list('name', flat=True))


def pode_escolher_periodo(user) -> bool:
    return user.is_superuser or bool(_grupos(user) & set(GRUPOS_TOTAL))


# ── Recortes (03/12/2026) ───────────────────────────────────────────────────
# Cada bloco de BI da página inicial escolhe um recorte. Os filtros são os das telas do BI
# (biComercial.FILTROS / biProducao.FILTROS). "Agro e Óxidos": no Comercial, os grupos de gestão
# Calcário (o segmento Agronegócio inteiro) e Óxido (cal virgem/hidratada agrícola, que o SGA põe
# em Construção Civil); na Produção, a fábrica CPV › FCM, onde sai o calcário agrícola — os óxidos
# agrícolas não aparecem como produção própria nas diárias.
RECORTES = {
    'comercial': {
        'total': ('Empresa toda', {}),
        'agro': ('Agro e Óxidos', {'grupo': ['Calcario', 'Oxido']}),
        'cc': ('Construção Civil', {'segmento': ['Construcao Civil']}),
        'industrial': ('Industrial', {'segmento': ['Industrial']}),
    },
    'producao': {
        'total': ('Empresa toda', {}),
        'agro': ('Agro (calcário agrícola)', {'planta': ['CPV › FCM']}),
    },
}
# Carregamento por fábrica (04/12/2026): sai das notas de venda, cuja fábrica é o LOCAL de estoque
# ("FCM 01", "FCM 03"…), não a planta das diárias. A FCM do recorte Agro são os locais "FCM …".
CARREGAMENTO_RECORTE = {
    'total': lambda fabrica: True,
    'agro': lambda fabrica: re.match(r'\s*FCM\b', fabrica or '', re.I) is not None,
}
# Grupo que vê os resumos só no recorte Agro (1º grupo de página inicial; outros seguem o molde).
GRUPO_INICIAL_AGRO = 'inicialAgro'


def recortes_permitidos(user, secao: str) -> list[str]:
    """Recortes do resumo que o usuário pode ver: tudo para quem já via o BI; só 'agro' para o inicialAgro."""
    if secao not in RECORTES:
        return []
    grupos = {'comercial': GRUPOS_COMERCIAL, 'producao': GRUPOS_PRODUCAO}[secao]
    meus = _grupos(user)
    if user.is_superuser or meus & set(grupos):
        return list(RECORTES[secao])
    if GRUPO_INICIAL_AGRO in meus:
        return ['agro']
    return []


def pode_ver(user, secao: str) -> bool:
    return bool(recortes_permitidos(user, secao))


def recorte_de(user, secao: str, pedido: str | None) -> str:
    """Recorte pedido, se permitido; sem pedido, 'total' para quem pode e o único permitido para os demais.
    Pedido não permitido: ValueError (a view responde 403)."""
    permitidos = recortes_permitidos(user, secao)
    if pedido:
        if pedido not in permitidos:
            raise ValueError('Sem acesso a este recorte.')
        return pedido
    return 'total' if 'total' in permitidos else permitidos[0]


def periodo(user, mes: str | None, dia: str | None, hoje: date | None = None) -> dict:
    """
    {'ini', 'fim', 'ate', 'dia'}: `ate` é o último dia que conta (hoje no mês corrente, o dia
    escolhido, ou o fim do mês fechado); `dia` só quando o usuário escolheu um.
    Mês no futuro, dia fora do mês ou depois de hoje: ValueError (a tela mostra a mensagem).
    """
    hoje = hoje or timezone.localdate()
    if not pode_escolher_periodo(user):
        mes, dia = None, None
    escolhido = None
    if dia:
        try:
            escolhido = date.fromisoformat(dia)
        except ValueError:
            raise ValueError('Dia inválido (AAAA-MM-DD).')
        if escolhido > hoje:
            raise ValueError('O dia escolhido ainda não chegou.')
        mes = mes or escolhido.strftime('%Y-%m')
    if mes:
        try:
            a, m = (int(x) for x in mes.split('-'))
            ini = date(a, m, 1)
        except (ValueError, AttributeError):
            raise ValueError('Mês inválido (AAAA-MM).')
    else:
        ini = hoje.replace(day=1)
    if ini > hoje:
        raise ValueError('O mês escolhido ainda não começou.')
    fim = (ini + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    if escolhido and not (ini <= escolhido <= fim):
        raise ValueError('O dia escolhido não é do mês escolhido.')
    ate = escolhido or min(fim, hoje)
    return {'ini': ini, 'fim': fim, 'ate': ate, 'dia': escolhido}


def _variacao(atual, anterior):
    return round((atual - anterior) / anterior * 100, 1) if anterior else None


def _cache(chave: str, calcular, forcar: bool):
    cache = cache_inicio()
    if not forcar:
        try:
            dados = cache.get(chave)
        except Exception:
            logger.warning('inicio: cache compartilhado indisponível', exc_info=True)
            dados = None
        if dados is not None:
            return dados
    dados = calcular()
    try:
        cache.set(chave, dados, CACHE_SEG)
    except Exception:
        logger.warning('inicio: cache compartilhado indisponível', exc_info=True)
    return dados


def _cabecalho(p: dict, secao: str = '', recorte: str = 'total') -> dict:
    return {'mes': p['ini'].strftime('%Y-%m'), 'desde': p['ini'].isoformat(), 'ate': p['ate'].isoformat(),
            'dia': p['dia'].isoformat() if p['dia'] else None, 'calculado_em': timezone.now().isoformat(),
            'recorte': recorte, 'recorte_rotulo': RECORTES.get(secao, {}).get(recorte, ('', {}))[0]}


# ── BI Comercial ────────────────────────────────────────────────────────────
def comercial(p: dict, forcar: bool = False, recorte: str = 'total') -> dict:
    chave = f'inicio:resumo:comercial:{recorte}:{p["ini"]:%Y-%m}:{p["ate"].isoformat()}'
    return _cache(chave, lambda: _comercial(p, recorte), forcar)


def _comercial(p: dict, recorte: str = 'total') -> dict:
    """mes_diario do BI com `hoje` = último dia que conta: o anterior já vem cortado no mesmo dia.
    Os acumulados saem dos dias até `ate` (os totais do BI pegam o mês inteiro do SGA)."""
    from biComercial.comercial import mes_diario
    from push.avisos_comercial import _meta_comercial_do_mes

    m = mes_diario(p['ini'].strftime('%Y-%m'), filtros=RECORTES['comercial'][recorte][1], hoje=p['ate'])
    ate_dia = p['ate'].day
    dias = [d for d in m['dias'] if d['dia'] <= ate_dia]

    def soma(campo):
        return round(sum(float(d[campo] or 0) for d in dias), 2)

    acum = {c: soma(c) for c in ('valor', 'faturamento', 't', 'carregamento_t')}
    acum['notas'] = int(sum(d['notas'] for d in dias))
    acum['ticket'] = round(acum['valor'] / acum['t'], 2) if acum['t'] else None
    # Clientes distintos não se somam por dia: só valem os totais do BI quando o período é o mês até hoje/fim.
    acum['clientes'] = m['totais']['clientes'] if p['ate'] >= min(p['fim'], timezone.localdate()) else None
    com_venda = [d for d in dias if d['notas'] or d['valor']]
    acum['dias_com_venda'] = len(com_venda)
    acum['media_dia'] = round(acum['valor'] / len(com_venda), 2) if com_venda else 0.0

    ant = m['anterior']['mesmo_periodo']
    # 15/12/2026: o mesmo período do ano anterior. Com um dia escolhido antes do fim, o BI já corta no mesmo dia.
    aa = m.get('ano_anterior')
    aap = aa['mesmo_periodo'] if aa else None
    # A meta do mês é da empresa toda: num recorte, compará-la com uma parte só confundiria.
    meta = (_meta_comercial_do_mes(p['ini']) or None) if recorte == 'total' else None
    segs = [{'segmento': s['segmento'], 'valor': round(sum(s['valores'][:ate_dia]), 2)} for s in m['segmentos']]
    segs = sorted((s for s in segs if s['valor']), key=lambda s: -s['valor'])
    total_seg = sum(s['valor'] for s in segs if s['valor'] > 0) or 1
    for s in segs:
        s['pct'] = round(s['valor'] / total_seg * 100, 1)

    dia_sel = None
    if p['dia']:
        d = next((x for x in m['dias'] if x['data'] == p['dia'].isoformat()), None)
        if d:
            dia_sel = {'data': d['data'], 'semana': d['semana'], 'valor': d['valor'], 'faturamento': d['faturamento'],
                       't': d['t'], 'carregamento_t': d['carregamento_t'], 'notas': d['notas'], 'clientes': d['clientes'],
                       'ticket': d['ticket'], 'anterior_valor': d['anterior_valor']}
    melhor = max(com_venda, key=lambda x: x['valor'], default=None)
    return {
        **_cabecalho(p, 'comercial', recorte),
        'totais': acum,
        'anterior': {'mes': m['anterior']['mes'], 'ate': m['anterior']['ate'], 'valor': ant['valor'],
                     'faturamento': ant['faturamento'], 'carregamento_t': ant['carregamento_t']},
        'ano_anterior': {'mes': aa['mes'], 'ate': aa['ate'], 'valor': aap['valor'], 'faturamento': aap['faturamento'],
                         'carregamento_t': aap['carregamento_t']} if aa else None,
        'variacao_ano': {'valor': _variacao(acum['valor'], aap['valor']),
                         'faturamento': _variacao(acum['faturamento'], aap['faturamento']),
                         'carregamento_t': _variacao(acum['carregamento_t'], aap['carregamento_t'])} if aa else None,
        'variacao': {'valor': _variacao(acum['valor'], ant['valor']),
                     'faturamento': _variacao(acum['faturamento'], ant['faturamento']),
                     'carregamento_t': _variacao(acum['carregamento_t'], ant['carregamento_t'])},
        'meta': meta,
        'segmentos': segs[:8],
        'dias': [{'dia': d['dia'], 'data': d['data'], 'valor': d['valor'], 'faturamento': d['faturamento'],
                  'ano_anterior_valor': d.get('ano_anterior_valor'), 'futuro': d['dia'] > ate_dia} for d in m['dias']],
        'dia_escolhido': dia_sel,
        'melhor_dia': {'data': melhor['data'], 'valor': melhor['valor']} if melhor else None,
        'ultima_nota': m['ultima_nota'],
    }


# ── BI Produção ─────────────────────────────────────────────────────────────
def producao(p: dict, forcar: bool = False, recorte: str = 'total') -> dict:
    chave = f'inicio:resumo:producao:{recorte}:{p["ini"]:%Y-%m}:{p["ate"].isoformat()}'
    return _cache(chave, lambda: _producao(p, recorte), forcar)


def _sem_turno(motivo: str) -> bool:
    """'Turno sem programação de produção' é tempo sem turno, não quebra: a tela do BI o tira das paradas."""
    s = unicodedata.normalize('NFKD', motivo or '').encode('ascii', 'ignore').decode()
    return bool(re.search(r'sem\s+programa', s, re.I))


def _carregamento(p: dict, recorte: str) -> dict:
    """Carregamento por fábrica no mesmo período; se o SGA falhar aqui, o resto do bloco continua."""
    from biProducao import estoque
    try:
        filtro = CARREGAMENTO_RECORTE.get(recorte, CARREGAMENTO_RECORTE['total'])
        linhas = [x for x in estoque.carregamento_por_fabrica(p['ini'], p['ate']) if filtro(x['chave'])]
        return {'fabricas': linhas, 'total': round(sum(x['volume'] or 0 for x in linhas), 2), 'erro': None}
    except Exception:  # noqa: BLE001
        logger.exception('Carregamento por fábrica da página inicial')
        return {'fabricas': [], 'total': None, 'erro': 'Carregamento indisponível agora (SGA).'}


def _producao(p: dict, recorte: str = 'total') -> dict:
    """painel() do BI Produção do dia 1º até `ate` (o período de comparação ele mesmo calcula)."""
    from biProducao import producao as bi

    r = bi.painel(p['ini'], p['ate'], filtros=RECORTES['producao'][recorte][1])
    tot, ant = r['totais'] or {}, r['anterior'] or {}

    def med(d, c):
        return d.get(c) if d else None

    totais = {c: med(tot, c) for c in ('volume', 'disponibilidade', 'produtividade', 'horas_operacao',
                                       'horas_parada', 'custo', 'custo_t', 'equipamentos', 'dias')}
    sem_lancamento = not totais['volume']
    dia_sel = None
    if p['dia'] and r['serie']['escala'] == 'dia':
        ponto = next((x for x in r['serie']['pontos'] if x['chave'] == p['dia'].isoformat()), None)
        if ponto:
            dia_sel = {'data': ponto['chave'], 'volume': ponto['volume'], 'horas_parada': ponto['horas_parada'],
                       'disponibilidade': ponto['disponibilidade'], 'produtividade': ponto['produtividade']}
    return {
        **_cabecalho(p, 'producao', recorte),
        'comparacao': r['comparacao'],
        'totais': totais,
        'anterior': {c: med(ant, c) for c in ('volume', 'disponibilidade', 'produtividade', 'horas_parada', 'custo_t')},
        # Sem produção lançada (ex.: dia 1º), "−100%" só assusta: sem variação, a tela avisa.
        'variacao': {c: None if sem_lancamento else _variacao(totais[c] or 0, med(ant, c) or 0)
                     for c in ('volume', 'horas_parada', 'custo_t')},
        'sem_lancamento': sem_lancamento,
        'por_planta': [{'chave': x['chave'], 'volume': x['volume'], 'disponibilidade': x['disponibilidade'],
                        'etapas': [{'etapa': f['etapa'], 'volume': f['volume']} for f in r['por_fabrica']
                                   if f['planta'] == x['chave'] and f['volume']]}
                       for x in r['por_planta'] if x['volume']],
        'por_fabrica': [{'chave': x['chave'], 'planta': x['planta'], 'etapa': x['etapa'], 'volume': x['volume'],
                         'disponibilidade': x['disponibilidade'], 'produtividade': x['produtividade']}
                        for x in r['por_fabrica'] if x['volume']][:8],
        'carregamento': _carregamento(p, recorte),
        'paradas': [{'chave': x['chave'], 'horas': x['horas'], 'ocorrencias': x['ocorrencias']}
                    for x in r['paradas']['por_motivo'] if not _sem_turno(x['chave'])][:5],
        'britagem': {'volume': r['britagem']['volume'], 'viagens': r['britagem']['viagens']},
        'dias': [{'data': x['chave'], 'volume': x['volume']} for x in r['serie']['pontos']]
        if r['serie']['escala'] == 'dia' else [],
        'dia_escolhido': dia_sel,
    }

"""
BI Produção (01/12/2026): o Power BI "Dashboard Produção" dentro do Manager.

As consultas são as MESMAS do modelo (sql/*.sql, copiadas de INFO.PARTITIONS; só o início fixo
virou o período pedido) e as contas reproduzem as medidas e os relacionamentos dele
(INFO.VIEW.RELATIONSHIPS, exportado pelo usuário em 01/12/2026):

Relacionamentos que importam
- dCalendário[Data] → dDiária[DATA] → (CODIGO) fEventos, fOrigemBPR, fOrigemDPR.
- fDestinoBPR NÃO liga em dDiária: o filtro chega pela fOrigemBPR (CODIGO, muitos-para-muitos nos
  dois sentidos). Resultado: a produção de uma baixa só conta se a baixa tiver consumo lançado.
- fOrigemDPR[DTRDATA1] ↔ dCalendário fica inativo; só "Volume Britagem" o liga (USERELATIONSHIP),
  e aí valem as duas datas (a da diária de produção e a da diária de transporte).

Medidas (espécie TN, o padrão do botão; UN troca a produção pela quantidade em unidades)
- Volume              = Σ destino.TN + Σ transporte.PESO_TOTAL        (UN: Σ destino.QUANTIDADE)
- Horas disponíveis   = Σ dDiária.HRTOT;  Hora produção = Σ HRPRO;  Horas operação = Σ HROPER
- Hora parada         = Σ fEventos.EDPRHRTOT
- Disponibilidade     = 1 − parada ÷ disponíveis;  % hora produção = produção ÷ disponíveis
- Produtividade       = Volume ÷ horas operação (t/h)
- Dias trabalhados    = datas distintas;  Equipamentos = equipamentos distintos
- Tempo médio prod.   = hora produção ÷ dias ÷ equipamentos
- Custo               = Σ consumo.CUSTO + CUSTO_RATEIO;  Custo/Vol = custo ÷ Σ destino.TN (sem britagem)
- Volume britagem     = Σ transporte.PESO_TOTAL pela data da diária de transporte; Viagens = Σ VIAGEM

Como no BI, as horas somam as linhas da dDiária, que se repete por produto da diária (0,1% das
diárias de 2026 têm mais de um produto): nelas as horas contam mais de uma vez.
"""
from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from django.core.cache import cache
from sqlalchemy import text

from pedidosVenda import erp

logger = logging.getLogger(__name__)

_SQL_DIR = Path(__file__).with_name('sql')
CACHE_SEG = 10 * 60
PERIODO_MAX_DIAS = 3 * 366

# filtro da URL → coluna da dDiária (os segmentadores do BI + a planta, que o Manager separa)
FILTROS = {'unidade': 'UNIDADE', 'planta': 'PLANTA', 'fabrica': 'FABRICA', 'equipamento': 'EQUIPAMENTO',
           'produto': 'PRODUTO'}


def _sql(nome: str) -> str:
    return (_SQL_DIR / f'{nome}.sql').read_text(encoding='utf-8')


def _ler(nome: str, desde: date, ate: date) -> pd.DataFrame:
    with erp.engine().connect() as conn:
        return pd.read_sql(text(_sql(nome)), conn, params={'desde': desde, 'ate': ate + timedelta(days=1)})


def _txt(s) -> str:
    return re.sub(r'\s+', ' ', str(s or '')).strip()


def planta_de(fabrica: str) -> str:
    """'CPV > FCM > 2 - MOAGEM' → 'CPV › FCM'. Sem '>' (BRITAGEM, CALCINACAO…), o próprio nome."""
    partes = [p.strip() for p in (fabrica or '').split('>')]
    return ' › '.join(partes[:2]) if len(partes) >= 3 else (fabrica or '—')


def etapa_curta(fabrica: str) -> str:
    """'CPV > FCM > 2 - MOAGEM' → '2 - Moagem'."""
    partes = [p.strip() for p in (fabrica or '').split('>')]
    return partes[-1].title() if len(partes) >= 3 else (fabrica or '—').title()


def periodo(desde: date | None, ate: date | None, hoje: date | None = None) -> tuple[date, date]:
    hoje = hoje or date.today()
    ate = min(ate or hoje, hoje)
    desde = desde or ate.replace(day=1)
    if desde > ate:
        raise ValueError('A data inicial é depois da final.')
    if (ate - desde).days > PERIODO_MAX_DIAS:
        raise ValueError('Período máximo: 3 anos.')
    return desde, ate


def _anterior(desde: date, ate: date) -> tuple[date, date]:
    """Período de comparação: o mesmo número de dias logo antes (mês cheio → mês anterior cheio)."""
    if desde.day == 1 and (ate + timedelta(days=1)).day == 1:  # mês(es) fechado(s)
        meses = (ate.year - desde.year) * 12 + ate.month - desde.month + 1
        a = desde
        for _ in range(meses):
            a = (a - timedelta(days=1)).replace(day=1)
        return a, desde - timedelta(days=1)
    dias = (ate - desde).days + 1
    if desde.day == 1 and dias <= 31:  # mês corrente até hoje → mês anterior até o mesmo dia
        ini = (desde - timedelta(days=1)).replace(day=1)
        fim_ant = desde - timedelta(days=1)
        return ini, ini.replace(day=min(ate.day, fim_ant.day))
    return desde - timedelta(days=dias), desde - timedelta(days=1)


# ── Leitura (com cache) ─────────────────────────────────────────────────────
def preparar_diarias(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw.loc[:, ~raw.columns.duplicated()].copy()  # MATERIAL vem duas vezes no SQL do BI
    df['DATA'] = pd.to_datetime(df['DATA']).dt.normalize()
    for c in ('HRTOT', 'HRPRO', 'HROPER'):
        df[c] = pd.to_numeric(df[c], errors='coerce').fillna(0.0)
    df['UNIDADE'] = df['EMPRESA_FILIAL'].map(_txt)
    df['FABRICA'] = df['FABRICA'].map(_txt)
    df['PLANTA'] = df['FABRICA'].map(planta_de)
    df['EQUIPAMENTO'] = df['EQUIPAMENTO'].map(lambda s: _txt(s) or '—')
    df['PRODUTO'] = df['ESTOQUE'].map(lambda s: _txt(s) or '—')
    df['TIPO'] = df['CODIGO'].str.startswith('DPR').map({True: 'DPR', False: 'BPR'})
    return df[['CODIGO', 'TIPO', 'UNIDADE', 'PLANTA', 'FABRICA', 'EQUIPAMENTO', 'PRODUTO', 'DATA',
               'HRTOT', 'HRPRO', 'HROPER', 'CLIMA', 'MATERIAL']]


def preparar(brutos: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    d = preparar_diarias(brutos['diarias'])
    des = brutos['destino'].copy()
    des['TN'] = pd.to_numeric(des['TN'], errors='coerce').fillna(0.0)
    des['QUANTIDADE'] = pd.to_numeric(des['QUANTIDADE'], errors='coerce').fillna(0.0)
    des['PRODUTO'] = des['ESTOQUE'].map(_txt)
    con = brutos['consumo'].copy()
    con['CUSTO_TOTAL'] = (pd.to_numeric(con['CUSTO'], errors='coerce').fillna(0.0)
                          + pd.to_numeric(con['CUSTO_RATEIO'], errors='coerce').fillna(0.0))
    con['QUANTIDADE'] = pd.to_numeric(con['QUANTIDADE'], errors='coerce').fillna(0.0)
    con['PRODUTO'] = con['ESTOQUE'].map(_txt)
    tr = brutos['transporte'].copy()
    tr['PESO_TOTAL'] = pd.to_numeric(tr['PESO_TOTAL'], errors='coerce').fillna(0.0)
    tr['VIAGEM'] = pd.to_numeric(tr['VIAGEM'], errors='coerce').fillna(0)
    tr['DTR_DATA'] = pd.to_datetime(tr['DTRDATA1']).dt.normalize()
    for c in ('EQUIPAMENTO_TRANSPORTE', 'EQUIPAMENTO_CARGA', 'ESTOQUE'):
        tr[c] = tr[c].map(lambda s: _txt(s) or '—')
    ev = brutos['eventos'].copy()
    ev['HORAS'] = pd.to_numeric(ev['EDPRHRTOT'], errors='coerce').fillna(0.0)
    ev['EVENTO'] = ev['EVENTO'].map(lambda s: _txt(s).capitalize() or '—')
    ev['EQUIPAMENTO_CAUSA'] = ev['EQUIPAMENTO_CAUSA'].map(lambda s: _txt(s) or '—')
    return {'diarias': d, 'destino': des, 'consumo': con, 'transporte': tr, 'eventos': ev}


def ler(desde: date, ate: date) -> dict[str, pd.DataFrame]:
    chave = f'bi:prod:{desde}:{ate}'
    dados = cache.get(chave)
    if dados is None:
        brutos = {n: _ler(n, desde, ate) for n in ('diarias', 'destino', 'consumo', 'transporte', 'eventos')}
        dados = preparar(brutos)
        cache.set(chave, dados, CACHE_SEG)
    return dados


def filtrar(d: pd.DataFrame, filtros: dict[str, list[str]]) -> pd.DataFrame:
    for k, vals in (filtros or {}).items():
        if vals and k in FILTROS:
            d = d[d[FILTROS[k]].isin(vals)]
    return d


# ── Medidas ─────────────────────────────────────────────────────────────────
def _r(v, casas=2):
    return None if v is None or pd.isna(v) else round(float(v), casas)


def _div(a, b):
    return a / b if b else None


class Medidas:
    """Medidas do BI para um recorte da dDiária (as tabelas fato filtradas pelo CODIGO)."""

    def __init__(self, dados: dict[str, pd.DataFrame], especie: str = 'TN'):
        self.especie = especie
        des, con, tr, ev = dados['destino'], dados['consumo'], dados['transporte'], dados['eventos']
        com_consumo = set(con['CODIGO'])
        des = des[des['CODIGO'].isin(com_consumo)]  # filtro via fOrigemBPR (ver o cabeçalho)
        self.vol_des = des.groupby('CODIGO')['QUANTIDADE' if especie == 'UN' else 'TN'].sum()
        self.ficha_tn = des.groupby('CODIGO')['TN'].sum()
        self.vol_tr = tr.groupby('CODIGO')['PESO_TOTAL'].sum() if especie == 'TN' else pd.Series(dtype=float)
        self.parada = ev.groupby('CODIGO')['HORAS'].sum()
        self.custo = con.groupby('CODIGO')['CUSTO_TOTAL'].sum()
        self.consumo = con.groupby('CODIGO')['QUANTIDADE'].sum()
        self.des, self.con, self.tr, self.ev = des, con, tr, ev

    def volume_de(self, codigos) -> float:
        return float(self.vol_des.reindex(codigos).sum() + self.vol_tr.reindex(codigos).sum())

    def calcular(self, d: pd.DataFrame) -> dict:
        cods = pd.Index(d['CODIGO'].unique())
        vol = self.volume_de(cods)
        disp, prod, oper = float(d['HRTOT'].sum()), float(d['HRPRO'].sum()), float(d['HROPER'].sum())
        parada = float(self.parada.reindex(cods).sum())
        dias, eqps = d['DATA'].nunique(), d['EQUIPAMENTO'].nunique()
        custo = float(self.custo.reindex(cods).sum())
        ficha = float(self.ficha_tn.reindex(cods).sum())
        return {
            'volume': _r(vol), 'horas_disponiveis': _r(disp), 'horas_producao': _r(prod), 'horas_operacao': _r(oper),
            'horas_parada': _r(parada), 'disponibilidade': _r(1 - parada / disp, 4) if disp else None,
            'pct_producao': _r(_div(prod, disp), 4), 'produtividade': _r(_div(vol, oper)),
            'dias': int(dias), 'equipamentos': int(eqps),
            'tempo_medio': _r(prod / dias / eqps) if dias and eqps else None,
            'custo': _r(custo), 'custo_t': _r(_div(custo, ficha)),
        }


def _por(d: pd.DataFrame, m: Medidas, col: str, extra=None, limite: int | None = None) -> list[dict]:
    linhas = []
    for chave, g in d.groupby(col, sort=False):
        linha = {'chave': chave, **m.calcular(g)}
        if extra:
            linha.update(extra(g))
        linhas.append(linha)
    linhas.sort(key=lambda x: -(x['volume'] or 0))
    return linhas[:limite] if limite else linhas


def _serie(d: pd.DataFrame, m: Medidas, desde: date, ate: date) -> dict:
    """Por dia até 62 dias; por mês acima disso. Dias/meses sem diária entram zerados."""
    diario = (ate - desde).days <= 62
    if diario:
        chaves = [desde + timedelta(days=i) for i in range((ate - desde).days + 1)]
        rot = d['DATA'].dt.date
        fmt = lambda k: k.isoformat()  # noqa: E731
    else:
        chaves, a = [], desde.replace(day=1)
        while a <= ate:
            chaves.append(a.strftime('%Y-%m'))
            a = (a + timedelta(days=32)).replace(day=1)
        rot = d['DATA'].dt.strftime('%Y-%m')
        fmt = lambda k: k  # noqa: E731
    grupos = {k: g for k, g in d.groupby(rot)}
    pontos = []
    for k in chaves:
        g = grupos.get(k)
        med = m.calcular(g) if g is not None and len(g) else {}
        pontos.append({'chave': fmt(k), 'volume': med.get('volume') or 0, 'horas_operacao': med.get('horas_operacao') or 0,
                       'horas_parada': med.get('horas_parada') or 0, 'produtividade': med.get('produtividade'),
                       'disponibilidade': med.get('disponibilidade')})
    return {'escala': 'dia' if diario else 'mes', 'pontos': pontos}


def opcoes_cascata(d: pd.DataFrame, mapa: dict[str, str], filtros: dict[str, list[str]] | None) -> dict[str, list[str]]:
    """Opções em cascata (01/12/2026), como no BI Comercial: cada filtro mostra só o que existe com os OUTROS
    filtros escolhidos (fábrica → etapas dela → equipamentos delas), sem se restringir a si mesmo — dá para marcar
    mais de um. O que já está marcado fica na lista."""
    filtros = {k: v for k, v in (filtros or {}).items() if v and k in mapa}
    saida = {}
    for k, c in mapa.items():
        base = d
        for o, vals in filtros.items():
            if o != k:
                base = base[base[mapa[o]].isin(vals)]
        saida[k] = sorted({x for x in base[c].dropna().unique() if x and x != '—'} | set(filtros.get(k, [])))
    return saida


def painel(desde: date | None = None, ate: date | None = None, filtros: dict[str, list[str]] | None = None,
           especie: str = 'TN') -> dict:
    desde, ate = periodo(desde, ate)
    ant_ini, ant_fim = _anterior(desde, ate)
    especie = 'UN' if str(especie).upper() == 'UN' else 'TN'
    todos = ler(ant_ini, ate)
    di = todos['diarias']
    atual = di[(di['DATA'] >= pd.Timestamp(desde)) & (di['DATA'] <= pd.Timestamp(ate))]
    antes = di[(di['DATA'] >= pd.Timestamp(ant_ini)) & (di['DATA'] <= pd.Timestamp(ant_fim))]
    d, d_ant = filtrar(atual, filtros), filtrar(antes, filtros)
    m = Medidas(todos, especie)
    cods = set(d['CODIGO'])

    # Paradas (fEventos pelo CODIGO das diárias filtradas)
    ev = m.ev[m.ev['CODIGO'].isin(cods)]
    eqp_da_diaria = d.drop_duplicates('CODIGO').set_index('CODIGO')['EQUIPAMENTO']
    ev = ev.assign(EQUIPAMENTO=ev['CODIGO'].map(eqp_da_diaria))
    motivos = (ev.groupby('EVENTO').agg(horas=('HORAS', 'sum'), ocorrencias=('HORAS', 'size'))
               .sort_values('horas', ascending=False).reset_index())
    tot_par = float(motivos['horas'].sum()) or 1.0
    acum = 0.0
    por_motivo = []
    for r in motivos.itertuples():
        acum += r.horas
        por_motivo.append({'chave': r.EVENTO, 'horas': _r(r.horas), 'ocorrencias': int(r.ocorrencias),
                           'acumulado': _r(acum / tot_par, 4)})

    # Britagem (Volume Britagem: data da diária de transporte, e as duas datas valem)
    tr = m.tr[m.tr['CODIGO'].isin(cods)]
    tr = tr[(tr['DTR_DATA'] >= pd.Timestamp(desde)) & (tr['DTR_DATA'] <= pd.Timestamp(ate))]
    oper_brit = float(d[d['CODIGO'].isin(set(tr['CODIGO']))]['HROPER'].sum())

    def agrupar_tr(col):
        g = tr.groupby(col).agg(volume=('PESO_TOTAL', 'sum'), viagens=('VIAGEM', 'sum')).sort_values('volume', ascending=False)
        return [{'chave': k, 'volume': _r(v.volume), 'viagens': int(v.viagens)} for k, v in g.iterrows()]

    # Produção por produto (o que saiu das baixas + o que a britagem entregou)
    des = m.des[m.des['CODIGO'].isin(cods)]
    col_q = 'QUANTIDADE' if especie == 'UN' else 'TN'
    prods = des.groupby('PRODUTO')[col_q].sum()
    if especie == 'TN':
        tr_vol = m.tr[m.tr['CODIGO'].isin(cods)].groupby('ESTOQUE')['PESO_TOTAL'].sum()
        prods = prods.add(tr_vol, fill_value=0)
    por_produto = [{'chave': k, 'volume': _r(v)} for k, v in prods.sort_values(ascending=False).items() if v]

    # Consumo e custo
    con = m.con[m.con['CODIGO'].isin(cods)]
    consumo = (con.groupby('PRODUTO').agg(quantidade=('QUANTIDADE', 'sum'), custo=('CUSTO_TOTAL', 'sum'),
                                          especie=('ESPECIE', 'first'))
               .sort_values('custo', ascending=False).reset_index())

    return {
        'periodo': {'desde': desde.isoformat(), 'ate': ate.isoformat()},
        'comparacao': {'desde': ant_ini.isoformat(), 'ate': ant_fim.isoformat()},
        'especie': especie,
        'opcoes': opcoes_cascata(atual, FILTROS, filtros),
        'totais': m.calcular(d) if len(d) else None,
        'anterior': m.calcular(d_ant) if len(d_ant) else None,
        'serie': _serie(d, m, desde, ate),
        'por_planta': _por(d, m, 'PLANTA'),
        'por_fabrica': _por(d, m, 'FABRICA', extra=lambda g: {'planta': g['PLANTA'].iloc[0],
                                                               'etapa': etapa_curta(g['FABRICA'].iloc[0])}),
        'por_equipamento': _por(d, m, 'EQUIPAMENTO', extra=lambda g: {'fabrica': g['FABRICA'].mode().iloc[0],
                                                                       'planta': g['PLANTA'].mode().iloc[0]}),
        'por_produto': por_produto[:40],
        'paradas': {
            'total': _r(float(motivos['horas'].sum())) if len(motivos) else 0,
            'ocorrencias': int(len(ev)),
            'por_motivo': por_motivo[:25],
            'por_causa': [{'chave': k, 'horas': _r(v)} for k, v in
                          ev[ev['EQUIPAMENTO_CAUSA'] != '—'].groupby('EQUIPAMENTO_CAUSA')['HORAS'].sum()
                          .sort_values(ascending=False).head(15).items()],
            'por_equipamento': [{'chave': k, 'horas': _r(v)} for k, v in
                                ev.groupby('EQUIPAMENTO')['HORAS'].sum().sort_values(ascending=False).head(15).items()],
        },
        'britagem': {
            'volume': _r(float(tr['PESO_TOTAL'].sum())), 'viagens': int(tr['VIAGEM'].sum()),
            'produtividade': _r(_div(float(tr['PESO_TOTAL'].sum()), oper_brit)),
            'por_carga': agrupar_tr('EQUIPAMENTO_CARGA')[:15],
            'por_transporte': agrupar_tr('EQUIPAMENTO_TRANSPORTE')[:15],
            'por_material': agrupar_tr('ESTOQUE')[:15],
            'serie': [{'chave': k.date().isoformat(), 'volume': _r(v)} for k, v in
                      tr.groupby('DTR_DATA')['PESO_TOTAL'].sum().items()] if (ate - desde).days <= 62 else
                     [{'chave': k, 'volume': _r(v)} for k, v in
                      tr.groupby(tr['DTR_DATA'].dt.strftime('%Y-%m'))['PESO_TOTAL'].sum().items()],
        },
        'consumo': [{'chave': r.PRODUTO, 'quantidade': _r(r.quantidade), 'custo': _r(r.custo), 'especie': _txt(r.especie)}
                    for r in consumo.head(40).itertuples()],
    }

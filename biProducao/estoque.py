"""
Estoque do BI Produção (lado "MedidasEstoque" do Power BI "Dashboard Produção").

- Posição de Estoque (dia D) = saldo da MOVESTOQUE até D (fMovEstoque: itens dos grupos de produção,
  sem o calcário granel 1 e 4) + o acumulado da view dbCALCARIO até D (fMovEstoqueCalc, que traz o
  calcário granel calculado). Em TN: quantidade × peso do item ÷ 1000 (dEstoque).
- Estoque inicial = posição no dia anterior ao período; Estoque final = posição no último dia.
- Produção = fProducao "PRODUCAO" (itens de destino das baixas, menos industrialização p/ terceiros);
  Entradas = fProducao "ENTRADA" (compras e devoluções de venda pela nota de entrada).
- Carregamento = −fVendas "VENDA" (notas de saída que movimentam estoque); Perda = −fVendas "PERDA".
- Mov. interna = fTransfProdCalc (calcário levado entre FCM 1/2 e FCM 3, com sinal).
- Outras movimentações = o que sobra para fechar o final. No BI a perda não entra nessa conta (aparece
  na coluna e de novo dentro de "outras"); aqui ela entra, para a linha fechar sem contar duas vezes.

A view dbCALCARIO leva ~80 s: é lida no Celery (tasks.calcular_estoque_calc) e guardada por 2 h no
cache compartilhado; enquanto não há cache, a resposta vem com `calculando` e sem o calcário granel.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta

import pandas as pd
from django.core.cache import cache

from .producao import CACHE_SEG, _ler as _ler_periodo, _r, _sql, _txt, opcoes_cascata, periodo

logger = logging.getLogger(__name__)

CHAVE_CALC = 'bi:prod:estoque_calc'
CACHE_CALC = 2 * 60 * 60
# 23/12/2026: + grupo do almoxarifado e espécie do item; o produto sai com o código ("1234 · NOME").
FILTROS = {'unidade': 'UNIDADE', 'fabrica': 'FABRICA', 'grupo': 'GRUPO', 'tipo': 'TIPO_ITEM', 'produto': 'PRODUTO'}


def _cache_compartilhado():
    from inicio.blocos import cache_inicio
    return cache_inicio()


def _ler_sem_periodo(nome: str, **params) -> pd.DataFrame:
    from sqlalchemy import text

    from pedidosVenda import erp
    with erp.engine().connect() as conn:
        return pd.read_sql(text(_sql(nome)), conn, params=params)


# ── estoque calculado (view lenta) ──────────────────────────────────────────
def calcular_calc() -> pd.DataFrame:
    """Lê a dbCALCARIO (lenta) e guarda. Chamado pelo Celery."""
    c = _cache_compartilhado()
    try:
        df = _ler_sem_periodo('est_calc')
        df['DATA'] = pd.to_datetime(df['DATA']).dt.normalize()
        df['Q'] = pd.to_numeric(df['Q'], errors='coerce').fillna(0.0)
        c.set(CHAVE_CALC, df, CACHE_CALC)
        return df
    finally:
        c.delete(CHAVE_CALC + ':calculando')


def calc_do_cache() -> pd.DataFrame | None:
    """O que houver no cache; sem nada, dispara o cálculo (uma vez) e devolve None."""
    c = _cache_compartilhado()
    df = c.get(CHAVE_CALC)
    if df is None and c.add(CHAVE_CALC + ':calculando', 1, 10 * 60):
        from .tasks import calcular_estoque_calc
        calcular_estoque_calc.delay()
    return df


# ── leitura ─────────────────────────────────────────────────────────────────
def _cadastros() -> tuple[pd.DataFrame, dict]:
    chave = 'bi:prod:est_cadastros:v2'
    v = cache.get(chave)
    if v is None:
        itens = _ler_sem_periodo('est_itens')
        itens['Produto'] = itens['Produto'].map(_txt)
        itens['Peso'] = pd.to_numeric(itens['Peso'], errors='coerce').fillna(0.0)
        itens['Grupo'] = (itens['Grupo'] if 'Grupo' in itens else pd.Series('', index=itens.index)).map(lambda s: _txt(s) or 'Sem grupo')
        itens['Especie'] = itens['Especie'].map(lambda s: _txt(s) or '—')
        fab = _ler_sem_periodo('fabricas')
        nomes = {int(r.FABRICA_CODIGO): _txt(r.FABRICA) for r in fab.itertuples() if r.FABRICA_CODIGO is not None}
        v = (itens, nomes)
        cache.set(chave, v, 6 * 60 * 60)
    return v


def _ler_movimentos(ate: date) -> pd.DataFrame:
    chave = f'bi:prod:est_mov:{ate}'
    df = cache.get(chave)
    if df is None:
        df = _ler_sem_periodo('est_mov', ate=ate + timedelta(days=1))
        df['DATA'] = pd.to_datetime(df['DATA']).dt.normalize()
        df['Q'] = pd.to_numeric(df['Q'], errors='coerce').fillna(0.0)
        cache.set(chave, df, CACHE_SEG)
    return df


def _ler_fluxos(desde: date, ate: date) -> dict[str, pd.DataFrame]:
    chave = f'bi:prod:est_fluxos:{desde}:{ate}'
    v = cache.get(chave)
    if v is None:
        prod = _ler_periodo('est_producao', desde, ate)
        prod = prod.rename(columns={'Data': 'DATA', 'PRODUCAO_QUANTIDADE': 'Q', 'PRODUCAO_ENTRADA': 'TIPO'})
        ven = _ler_periodo('est_vendas', desde, ate)
        # "Fabrica 1" do BI: as notas da DB-POA vão para a fábrica 112.
        ven['FABRICA'] = ven.apply(lambda r: 112 if _txt(r['EMPRESA_FILIAL']) == 'DB-POA' else r['FABRICA'], axis=1)
        ven = ven.rename(columns={'VENDA_QUANTIDADE': 'Q'})
        # Transferência: o filtro do SQL é na saída (DTRDATA1) e a data é a chegada (DTRDATA2).
        tr = _ler_periodo('est_transf', desde - timedelta(days=7), ate)
        tr = tr.rename(columns={'ESTOQUE': 'Q'})
        for df in (prod, ven, tr):
            df['DATA'] = pd.to_datetime(df['DATA']).dt.normalize()
            df['Q'] = pd.to_numeric(df['Q'], errors='coerce').fillna(0.0)
        tr = tr[(tr['DATA'] >= pd.Timestamp(desde)) & (tr['DATA'] <= pd.Timestamp(ate))]
        v = {'producao': prod, 'vendas': ven, 'transf': tr}
        cache.set(chave, v, CACHE_SEG)
    return v


def _rotular(df: pd.DataFrame, itens: pd.DataFrame, fabricas: dict, especie: str) -> pd.DataFrame:
    """Unidade, fábrica (nome), produto e a quantidade na espécie pedida (TN ou unidades)."""
    if df.empty:
        return df.assign(UNIDADE=[], FABRICA=[], PRODUTO=[], GRUPO=[], TIPO_ITEM=[], CODIGO=[], V=[])
    i = itens.set_index('Cod_Estoque')
    cod = pd.to_numeric(df['ESTOQUE_CODIGO'], errors='coerce')
    fab = pd.to_numeric(df['FABRICA'], errors='coerce')
    fator = cod.map(i['Peso']).fillna(0.0) / 1000.0 if especie == 'TN' else 1.0
    return df.assign(
        UNIDADE=df['EMPRESA_FILIAL'].map(_txt),
        FABRICA=fab.map(lambda x: fabricas.get(int(x), f'Local {int(x)}') if pd.notna(x) and x > 0 else 'Sem fábrica'),
        PRODUTO=[f'{int(c)} · {n}' if pd.notna(c) and isinstance(n, str) else (str(int(c)) if pd.notna(c) else '—')
                 for c, n in zip(cod, cod.map(i['Produto']))],
        GRUPO=cod.map(i['Grupo']).fillna('Sem grupo'),
        TIPO_ITEM=cod.map(i['Especie']).fillna('—'),
        CODIGO=cod.astype('Int64'),
        V=df['Q'] * fator,
    )


def _filtrar(df: pd.DataFrame, filtros: dict) -> pd.DataFrame:
    for k, vals in (filtros or {}).items():
        if vals and k in FILTROS:
            df = df[df[FILTROS[k]].isin(vals)]
    return df


def painel(desde: date | None = None, ate: date | None = None, filtros: dict | None = None, especie: str = 'TN') -> dict:
    desde, ate = periodo(desde, ate)
    especie = 'UN' if str(especie).upper() == 'UN' else 'TN'
    itens, fabricas = _cadastros()
    # Só os itens do BI (dEstoque): as fatos trazem outros (ex.: entradas de grupos fora da lista).
    validos = set(itens['Cod_Estoque'])
    calc = calc_do_cache()
    pos = _ler_movimentos(ate)
    if calc is not None:
        pos = pd.concat([pos, calc[calc['DATA'] <= pd.Timestamp(ate)]], ignore_index=True)
    pos = pos[pos['ESTOQUE_CODIGO'].isin(validos)]
    pos_todos = _rotular(pos, itens, fabricas, especie)
    pos = _filtrar(pos_todos, filtros)
    fl = _ler_fluxos(desde, ate)
    prod_todos = _rotular(fl['producao'][fl['producao']['ESTOQUE_CODIGO'].isin(validos)], itens, fabricas, especie)
    prod = _filtrar(prod_todos, filtros)
    ven = _filtrar(_rotular(fl['vendas'][fl['vendas']['ESTOQUE_CODIGO'].isin(validos)], itens, fabricas, especie), filtros)
    tr = _filtrar(_rotular(fl['transf'][fl['transf']['ESTOQUE_CODIGO'].isin(validos)], itens, fabricas, especie), filtros)

    chave = ['FABRICA', 'PRODUTO']
    ini = pos[pos['DATA'] < pd.Timestamp(desde)].groupby(chave)['V'].sum()
    fim = pos.groupby(chave)['V'].sum()
    producao = prod[prod['TIPO'] == 'PRODUCAO'].groupby(chave)['V'].sum()
    entradas = prod[prod['TIPO'] == 'ENTRADA'].groupby(chave)['V'].sum()
    carreg = -ven[ven['TIPO'] == 'VENDA'].groupby(chave)['V'].sum()
    perda = -ven[ven['TIPO'] == 'PERDA'].groupby(chave)['V'].sum()
    mov = tr.groupby(chave)['V'].sum()
    tab = pd.DataFrame({'inicial': ini, 'producao': producao, 'entradas': entradas, 'carregamento': carreg,
                        'perda': perda, 'mov_interna': mov, 'final': fim}).fillna(0.0)
    tab['outras'] = tab['final'] - tab[['inicial', 'producao', 'entradas', 'carregamento', 'perda', 'mov_interna']].sum(axis=1)
    tab = tab[(tab.abs() > 0.005).any(axis=1)]
    colunas = ['inicial', 'producao', 'entradas', 'carregamento', 'perda', 'mov_interna', 'outras', 'final']

    def linha(nome, s):
        return {'chave': nome, **{c: _r(s[c]) for c in colunas}}

    # Código, grupo e espécie de cada produto (para a tabela e o Excel).
    info = pd.concat([pos[['PRODUTO', 'CODIGO', 'GRUPO', 'TIPO_ITEM']], prod[['PRODUTO', 'CODIGO', 'GRUPO', 'TIPO_ITEM']]]) \
        .drop_duplicates('PRODUTO').set_index('PRODUTO')

    def linha_prod(nome, s):
        d = linha(nome, s)
        if nome in info.index:
            r = info.loc[nome]
            d.update(codigo=int(r['CODIGO']) if pd.notna(r['CODIGO']) else None, grupo=r['GRUPO'], tipo=r['TIPO_ITEM'])
        return d

    fabricas_out = []
    for fab, g in tab.groupby(level=0):
        prods = [linha_prod(p, r) for (_, p), r in g.iterrows()]
        prods.sort(key=lambda x: -abs(x['final'] or 0))
        fabricas_out.append({**linha(fab, g.sum()), 'produtos': prods})
    fabricas_out.sort(key=lambda x: -abs(x['final'] or 0))

    # Série: posição no fim de cada dia (até 92 dias) ou de cada mês, com produção e carregamento.
    diario = (ate - desde).days <= 92
    base = pos.groupby('DATA')['V'].sum().sort_index().cumsum()
    if diario:
        datas = pd.date_range(desde, ate, freq='D')
        grupo = lambda s: s.dt.strftime('%Y-%m-%d')  # noqa: E731
        rotulos = [d.strftime('%Y-%m-%d') for d in datas]
    else:
        fins = pd.date_range(desde, ate, freq='ME').tolist()
        if not fins or fins[-1] < pd.Timestamp(ate):
            fins.append(pd.Timestamp(ate))
        datas = pd.DatetimeIndex(fins)
        grupo = lambda s: s.dt.strftime('%Y-%m')  # noqa: E731
        rotulos = [d.strftime('%Y-%m') for d in datas]
    saldo = base.reindex(base.index.union(datas)).ffill().reindex(datas).fillna(0.0)
    p_s = prod[prod['TIPO'] == 'PRODUCAO'].groupby(grupo(prod[prod['TIPO'] == 'PRODUCAO']['DATA']))['V'].sum()
    v_s = ven[ven['TIPO'] == 'VENDA'].groupby(grupo(ven[ven['TIPO'] == 'VENDA']['DATA']))['V'].sum()
    serie = [{'chave': k, 'estoque': _r(saldo.iloc[i]), 'producao': _r(p_s.get(k, 0.0)), 'carregamento': _r(v_s.get(k, 0.0))}
             for i, k in enumerate(rotulos)]

    tot = tab.sum()
    # Opções sobre os dados SEM filtro, em cascata: antes saíam dos já filtrados e a lista de fábricas encolhia
    # para a escolhida, sem dar para marcar outra.
    cols = list(FILTROS.values())
    opcoes_base = pd.concat([pos_todos[cols], prod_todos[cols]])
    return {
        'periodo': {'desde': desde.isoformat(), 'ate': ate.isoformat()},
        'especie': especie,
        'calculando': calc is None,
        'opcoes': opcoes_cascata(opcoes_base, FILTROS, filtros),
        'totais': {c: _r(tot.get(c, 0.0)) for c in colunas},
        'fabricas': fabricas_out,
        'serie': {'escala': 'dia' if diario else 'mes', 'pontos': serie},
    }


def carregamento_por_fabrica(desde: date, ate: date, especie: str = 'TN') -> list[dict]:
    """Carregamento (notas de venda que movimentam estoque) por fábrica, maior primeiro.

    É a coluna Carregamento do painel(), sem ler a posição de estoque (usado na página inicial, 04/12/2026).
    Na fVendas a venda vem positiva; o painel() a mostra com sinal de saída.
    """
    itens, fabricas = _cadastros()
    ven = _ler_fluxos(desde, ate)['vendas']
    ven = ven[ven['ESTOQUE_CODIGO'].isin(set(itens['Cod_Estoque'])) & (ven['TIPO'] == 'VENDA')]
    ven = _rotular(ven, itens, fabricas, 'UN' if str(especie).upper() == 'UN' else 'TN')
    if ven.empty:
        return []
    s = ven.groupby('FABRICA')['V'].sum().abs().sort_values(ascending=False)
    return [{'chave': fab, 'volume': _r(v)} for fab, v in s.items() if v > 0.005]


def materia_prima(filtros: dict | None = None) -> dict:
    """fMPEstoque: posição atual dos itens do grupo 1701 (árvore), por grupo."""
    chave = 'bi:prod:mp'
    df = cache.get(chave)
    if df is None:
        df = _ler_sem_periodo('mp_estoque')
        cache.set(chave, df, CACHE_SEG)
    df = df.assign(UNIDADE=df['EMPRESA_FILIAL'].map(_txt), GRUPO=df['GRUPO'].map(_txt), ITEM=df['ESTOQUE'].map(_txt),
                   Q=pd.to_numeric(df['ESTOQUE_QUANTIDADE'], errors='coerce').fillna(0.0))
    if (filtros or {}).get('unidade'):
        df = df[df['UNIDADE'].isin(filtros['unidade'])]
    grupos = []
    for g, x in df.groupby('GRUPO'):
        itens = (x.groupby(['ITEM', 'ESPECIE'])['Q'].sum().reset_index().sort_values('Q', ascending=False))
        itens = itens[itens['Q'].abs() > 0.0005]  # item cadastrado sem saldo não ocupa a lista
        if itens.empty:
            continue
        grupos.append({'chave': g.split('>>')[-1].strip().title(), 'caminho': g, 'itens': [
            {'item': r.ITEM, 'especie': _txt(r.ESPECIE), 'quantidade': _r(r.Q, 3)} for r in itens.itertuples()]})
    grupos.sort(key=lambda x: x['caminho'])
    return {'unidades': sorted(df['UNIDADE'].dropna().unique().tolist()), 'grupos': grupos}

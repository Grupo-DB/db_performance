"""
BI DRE (08/12/2026): o Power BI "DRE - Dagoberto Barcellos" dentro do Manager.
Fase 1 = página "Demonstração de Resultado do Exercício Corrente - Simulado" (resultado por produto).

A consulta é a fDemonstrativoProd do modelo (sql/demonstrativo.sql): notas de venda x custo
gerencial do SGA (CUSTOGERENCIAL, apurado no fechamento do mês). As contas são as medidas do BI:

- Receita Líquida = Receita Bruta − ICMS − PIS − COFINS
- Custo Total     = custo gerencial do produto no mês/empresa/filial (CPV, CMV na revenda, ATM na filial 3;
                    na fábrica já inclui perda e doação)
- Custo (coluna)  = Custo Total − Doação;  Bonificação = Doação
- Lucro Bruto     = Receita Líquida − Custo Total (= − Custo − Bonificação)
- M.C             = Lucro Bruto ÷ Receita Bruta × 100
- Preço Médio     = Receita Bruta ÷ t;  Custo Médio = Custo ÷ t

Mês ainda não encerrado no SGA (ENCERRAMENTO): o custo gerencial não existe; o BI usa o custo médio do
último mês encerrado (Custo Total ÷ t daquele mês, por produto e empresa/filial) x as toneladas do mês.
Aqui também, e a linha vem marcada como estimada. Diferença deliberada: no mês aberto o BI calcula o
Lucro Bruto contra o Custo Total INTEIRO do mês encerrado (dá lucro muito negativo); aqui usa o custo
estimado, coerente com a coluna Custo.

Testes contra o BI (08/12/2026): Out/2026, Matriz, Calcário Agrícola DB Granel 22.963,52 t,
Custo 1.372.264,25 (Custo Total 1.459.181,71 − Doação 86.917,46), Lucro Bruto 515.234,71, M.C 26,00.
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

import pandas as pd
from django.core.cache import cache
from sqlalchemy import text

from pedidosVenda import erp

logger = logging.getLogger(__name__)

_SQL = Path(__file__).with_name('sql') / 'demonstrativo.sql'
CACHE_SEG = 10 * 60
MESES_MAX = 36

# Agrupamentos do BI (os botões Grupo / Grupo Comercial / Linha de Produtos / Local Produção).
AGRUPAMENTOS = {'linha': 'LINHA_PRODUTO', 'grupo': 'GRUPO', 'grupo_comercial': 'GRUPO_COMERCIAL', 'local': 'LOCAL_PRODUCAO'}
# filtro da URL → coluna
FILTROS = {
    'filial': 'EMPFIL_NOME', 'linha': 'LINHA_PRODUTO', 'grupo': 'GRUPO',
    'grupo_comercial': 'GRUPO_COMERCIAL', 'local': 'LOCAL_PRODUCAO', 'produto': 'PRODUTO',
}
_SOMAS = ('QUANT', 'RECEITA_BRUTA', 'ICMS', 'PIS', 'COFINS', 'CUSTO', 'BONIFICACAO', 'CUSTO_TOTAL_EF')


# ── Meses ──────────────────────────────────────────────────────────────────────────────────

def mes_int(s: str) -> int:
    """'2026-10' → 202610 (ValueError se inválido)."""
    a, m = s.split('-')
    a, m = int(a), int(m)
    if not (2000 <= a <= 2100 and 1 <= m <= 12):
        raise ValueError(f'Mês inválido: {s} (AAAA-MM).')
    return a * 100 + m


def mes_txt(m: int) -> str:
    return f'{m // 100}-{m % 100:02d}'


def somar_meses(m: int, n: int) -> int:
    i = (m // 100) * 12 + (m % 100 - 1) + n
    return (i // 12) * 100 + i % 12 + 1


def _primeiro_dia(m: int) -> date:
    return date(m // 100, m % 100, 1)


def meses_encerrados() -> set[int]:
    """Meses (AAAAMM) encerrados no SGA, com a regra da coluna ENCERRADO do BI: há encerramento
    ENCSIT 1 no último dia do mês e nenhum ENCSIT 0 (reaberto/em andamento)."""
    chave = 'biDre:encerrados'
    if (v := cache.get(chave)) is not None:
        return v
    linhas = erp._rows("""
        SELECT YEAR(ENCDATA2) * 100 + MONTH(ENCDATA2) MES,
               SUM(CASE WHEN ENCSIT = 1 THEN 1 ELSE 0 END) FECHADOS,
               SUM(CASE WHEN ENCSIT = 0 THEN 1 ELSE 0 END) ABERTOS
        FROM ENCERRAMENTO (NOLOCK)
        WHERE ENCDATA2 = EOMONTH(ENCDATA2)
        GROUP BY YEAR(ENCDATA2) * 100 + MONTH(ENCDATA2)""")
    v = {int(r['MES']) for r in linhas if r['FECHADOS'] and not r['ABERTOS']}
    cache.set(chave, v, CACHE_SEG)
    return v


def referencia(mes: int, encerrados: set[int]) -> int | None:
    """Mês encerrado cujo custo médio vale para um mês aberto: o último encerrado antes dele."""
    anteriores = [m for m in encerrados if m < mes]
    return max(anteriores) if anteriores else None


def rotulos_filial(df: pd.DataFrame) -> pd.Series:
    """Rótulo da empresa/filial: só a filial na Dagoberto (empresa 1, como no BI); nas outras empresas,
    'EMPRESA · FILIAL' — a DB Transportes também tem MATRIZ."""
    fil = df['FILIAL'].fillna('').astype(str).str.strip()
    emp = df['EMPRESA'].fillna('').astype(str).str.strip().str.replace(r'\s+(LTDA|S\.?A\.?|S/A)$', '', regex=True)
    return fil.where(df['NFEMP'].astype(int) == 1, emp + ' · ' + fil)


# ── Dados ──────────────────────────────────────────────────────────────────────────────────

def _base(mes_ini: int, mes_fim: int) -> pd.DataFrame:
    """Uma linha por mês x empresa/filial x produto (cache de 10 min por período)."""
    chave = f'biDre:base:{mes_ini}:{mes_fim}'
    df = cache.get(chave)
    if df is None:
        with erp.engine().connect() as c:
            df = pd.read_sql(text(_SQL.read_text(encoding='utf-8')), c, params={
                'desde': _primeiro_dia(mes_ini), 'ate': _primeiro_dia(somar_meses(mes_fim, 1)),
                'mes_ini': mes_ini, 'mes_fim': mes_fim,
            })
        cache.set(chave, df, CACHE_SEG)
    return df.copy()


def calcular(df: pd.DataFrame, encerrados: set[int], mes_ini: int, mes_fim: int) -> pd.DataFrame:
    """Aplica as medidas do BI linha a linha (mês x empresa/filial x produto) dentro do período.
    `df` pode trazer meses anteriores ao período: são os meses de referência dos meses abertos."""
    if df.empty:
        return df.assign(EMPFIL=[], EMPFIL_NOME=[], CUSTO=[], BONIFICACAO=[], CUSTO_TOTAL_EF=[], ESTIMADO=[], REF=[])
    df = df.copy()
    for c in ('QUANT', 'RECEITA_BRUTA', 'ICMS', 'PIS', 'COFINS', 'CUSTO_TOTAL', 'DOACAO', 'PERDA'):
        df[c] = pd.to_numeric(df[c], errors='coerce').fillna(0.0)
    df['MESANO'] = df['MESANO'].astype(int)
    df['EMPFIL'] = df['NFEMP'].astype(int) * 100 + df['NFFIL'].astype(int)
    df['EMPFIL_NOME'] = rotulos_filial(df)
    for c in ('LINHA_PRODUTO', 'GRUPO', 'GRUPO_COMERCIAL', 'LOCAL_PRODUCAO', 'PRODUTO', 'UNIDADE'):
        df[c] = df[c].fillna('NAO INFORMADO').astype(str).str.strip()
    df['ESTOQUE_CODIGO'] = df['ESTOQUE_CODIGO'].astype(str).str.strip()

    # custo médio por produto x empresa/filial de cada mês (Custo Total ÷ t, como o BI no mês aberto)
    cm = df[df['QUANT'] > 0].assign(CM=lambda x: x['CUSTO_TOTAL'] / x['QUANT'])
    cm = {(int(r.MESANO), int(r.EMPFIL), r.ESTOQUE_CODIGO): float(r.CM) for r in cm.itertuples()}

    out = df[(df['MESANO'] >= mes_ini) & (df['MESANO'] <= mes_fim)].copy()
    refs = {m: (None if m in encerrados else referencia(m, encerrados)) for m in out['MESANO'].unique()}
    out['ESTIMADO'] = ~out['MESANO'].isin(encerrados)
    out['REF'] = out['MESANO'].map(lambda m: refs.get(int(m)))

    def custo(r) -> float:
        if not r.ESTIMADO:
            return r.CUSTO_TOTAL - r.DOACAO
        medio = cm.get((int(r.REF), int(r.EMPFIL), r.ESTOQUE_CODIGO)) if r.REF else None
        return (medio or 0.0) * r.QUANT - r.DOACAO

    out['CUSTO'] = [custo(r) for r in out.itertuples()]
    out['BONIFICACAO'] = out['DOACAO']
    out['CUSTO_TOTAL_EF'] = out['CUSTO'] + out['BONIFICACAO']
    out['SEM_REF'] = out['ESTIMADO'] & (out['CUSTO_TOTAL_EF'] == 0) & (out['QUANT'] > 0)
    return out


def medidas(df: pd.DataFrame) -> dict:
    s = {c: float(df[c].sum()) if len(df) else 0.0 for c in _SOMAS}
    q, rb = s['QUANT'], s['RECEITA_BRUTA']
    rl = rb - s['ICMS'] - s['PIS'] - s['COFINS']
    lucro = rl - s['CUSTO_TOTAL_EF']
    r2 = lambda v: round(v, 2)
    return {
        'quant': round(q, 3), 'receita_bruta': r2(rb), 'icms': r2(s['ICMS']), 'pis': r2(s['PIS']), 'cofins': r2(s['COFINS']),
        'receita_liquida': r2(rl), 'custo': r2(s['CUSTO']), 'bonificacao': r2(s['BONIFICACAO']), 'lucro_bruto': r2(lucro),
        'mc': round(lucro / rb * 100, 2) if rb else None,
        'preco_medio': r2(rb / q) if q else None,
        'custo_medio': r2(s['CUSTO'] / q) if q else None,
        'estimado': bool(len(df) and df['ESTIMADO'].any()),
    }


def demonstrativo(de: str | None, ate: str | None, filtros: dict, agrupar: str = 'linha') -> dict:
    hoje = date.today().year * 100 + date.today().month
    mes_fim = mes_int(ate) if ate else hoje
    mes_ini = mes_int(de) if de else mes_fim
    if mes_ini > mes_fim:
        mes_ini, mes_fim = mes_fim, mes_ini
    if (mes_fim // 100 - mes_ini // 100) * 12 + mes_fim % 100 - mes_ini % 100 >= MESES_MAX:
        raise ValueError(f'Período de no máximo {MESES_MAX} meses.')
    col_grupo = AGRUPAMENTOS.get(agrupar)
    if not col_grupo:
        raise ValueError('Agrupamento inválido.')

    encerrados = meses_encerrados()
    abertos = [m for m in _meses(mes_ini, mes_fim) if m not in encerrados]
    refs = [r for r in (referencia(m, encerrados) for m in abertos) if r]
    ler_desde = min([mes_ini, *refs])
    df = calcular(_base(ler_desde, mes_fim), encerrados, mes_ini, mes_fim)

    opcoes = {k: sorted(df[c].dropna().unique().tolist()) if len(df) else [] for k, c in FILTROS.items()}
    for k, vs in (filtros or {}).items():
        if k in FILTROS and vs:
            df = df[df[FILTROS[k]].isin(vs)]

    grupos = []
    for chave, g in (df.groupby(col_grupo, sort=False) if len(df) else []):
        produtos = []
        for (cod, nome), p in g.groupby(['ESTOQUE_CODIGO', 'PRODUTO'], sort=False):
            produtos.append({'codigo': cod, 'produto': nome, 'unidade': p['UNIDADE'].iloc[0],
                             'sem_custo': bool(p['SEM_REF'].any()), **medidas(p)})
        produtos.sort(key=lambda x: -x['receita_bruta'])
        grupos.append({'chave': chave, **medidas(g), 'produtos': produtos})
    grupos.sort(key=lambda x: -x['receita_bruta'])

    meses = []
    for m in _meses(mes_ini, mes_fim):
        dm = df[df['MESANO'] == m] if len(df) else df
        ref = None if m in encerrados else referencia(m, encerrados)
        meses.append({'mes': mes_txt(m), 'encerrado': m in encerrados, 'referencia': mes_txt(ref) if ref else None, **medidas(dm)})

    filiais = [{'chave': k, **medidas(f)} for k, f in (df.groupby('EMPFIL_NOME') if len(df) else [])]
    filiais.sort(key=lambda x: -x['receita_bruta'])

    return {
        'periodo': {'de': mes_txt(mes_ini), 'ate': mes_txt(mes_fim)},
        'agrupar': agrupar,
        'ultimo_encerrado': mes_txt(max(encerrados)) if encerrados else None,
        'opcoes': opcoes,
        'totais': medidas(df),
        'grupos': grupos,
        'meses': meses,
        'filiais': filiais,
    }


def _meses(ini: int, fim: int) -> list[int]:
    out, m = [], ini
    while m <= fim:
        out.append(m)
        m = somar_meses(m, 1)
    return out

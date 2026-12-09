"""Itens críticos › Resumo das embalagens (08/12/2026).

Substitui a aba RESUMO da planilha "Embalagens - Acompanhamento": custo das embalagens
baixadas no mês ÷ receita bruta do mês.

- Custo = baixas de estoque por requisição (MOVESTOQUE, MESTQREFTIPO = 2, todas as filiais e
  posições, líquidas de devolução) dos itens do grupo MATERIA PRIMA / EMBALAGEM › EMBALAGEM.
  A aba "Fat" da planilha era esse relatório para 56 itens fixos; aqui vale o grupo inteiro,
  então embalagem nova entra sozinha. Conferido 01/2025–04/2026: ±1% por mês.
- Receita bruta = lançamentos contábeis das contas 3101 (venda de produtos) da Dagoberto (empresa 1),
  sem frete (3102) nem outras receitas (3103) — biDre.contabil. Todas as filiais somadas bate ao
  centavo com o valor digitado na planilha em 01/2025; em 01/2026 a diferença é de R$ 32.
- A planilha dividia só as embalagens da MATRIZ pela receita de TODAS as filiais (a ATM gasta
  ~R$ 2,5 mi/ano de embalagem e ficava de fora). Aqui é custo e receita do mesmo recorte:
  todas as filiais, ou uma filial com a receita dela.
- Tipo (papel, big bag, palete…) e produto (argamassa, cal…) vêm da árvore do grupo:
  EMBALAGEM › <tipo> › <produto>.
"""
from __future__ import annotations

import logging
from datetime import date

import pandas as pd
from sqlalchemy import text

from . import almoxarifado as ax

logger = logging.getLogger(__name__)

GRUPO_PAI = 'MATERIA PRIMA / EMBALAGEM'
GRUPO = 'EMBALAGEM'
CONTA_RECEITA = '3101'
TOP_ITENS = 15

_SQL_BAIXAS = """
    SELECT MESTQESTQ ESTQ, MESTQFIL FIL, YEAR(MESTQDATA) * 100 + MONTH(MESTQDATA) MES,
           -SUM(MESTQQUANT) QUANT, -SUM(MESTQCUSTO) CUSTO
    FROM MOVESTOQUE
    WHERE MESTQEMP = :emp AND MESTQREFTIPO = 2 AND MESTQDATA >= :desde AND MESTQDATA < :ate
      AND MESTQESTQ IN ({itens})
    GROUP BY MESTQESTQ, MESTQFIL, YEAR(MESTQDATA) * 100 + MONTH(MESTQDATA)
"""
_SQL_ITENS = "SELECT ESTQCOD, ESTQNOME, ESTQGALM, ESPSIGLA FROM ESTOQUE LEFT JOIN ESPECIE ON ESPCOD = ESTQESP WHERE ESTQGALM IN ({grupos})"


def _titulo(t: str) -> str:
    t = ' '.join(str(t or '').split()).strip()
    if not t:
        return 'Outros'
    t = t.title()
    for a, b in (('Strech', 'Stretch'), ('Calcario', 'Calcário'), ('Tecnica', 'Técnica'), ('Plastico', 'Plástico'),
                 ('Papelao', 'Papelão'), ('Rotulo', 'Rótulo')):
        t = t.replace(a, b)
    return {'Rafia': 'Ráfia', 'Pallets (Novo)': 'Palete', 'Pallets (Usado)': 'Palete', 'Pallets': 'Palete'}.get(t, t)


def classificar(grupos: pd.DataFrame) -> dict[int, tuple[str, str]]:
    """{GALMCOD: (tipo, produto)} para os grupos abaixo de MATERIA PRIMA / EMBALAGEM › EMBALAGEM."""
    g = grupos.copy()
    g['GALMCOD'] = pd.to_numeric(g.GALMCOD, errors='coerce').fillna(-1).astype(int)
    g['GALMGALMPAI'] = pd.to_numeric(g.GALMGALMPAI, errors='coerce').fillna(0).astype(int)
    g['NOME'] = g.GALMNOME.fillna('').astype(str).str.strip().str.upper()
    pai = dict(zip(g.GALMCOD, g.GALMGALMPAI))
    nome = dict(zip(g.GALMCOD, g.NOME))
    raiz = [c for c in g.GALMCOD if nome[c] == GRUPO and nome.get(pai.get(c, 0), '') == GRUPO_PAI]
    if not raiz:
        return {}
    raiz = raiz[0]
    out: dict[int, tuple[str, str]] = {raiz: ('Outros', 'Geral')}
    for c in g.GALMCOD:
        cadeia, k = [], c
        while k and k != raiz and len(cadeia) < 10:
            cadeia.append(k)
            k = pai.get(k, 0)
        if k != raiz or not cadeia:
            continue
        cadeia.reverse()                       # [tipo, produto, …]
        tipo = _titulo(nome[cadeia[0]])
        produto = _titulo(nome[cadeia[1]]) if len(cadeia) > 1 else 'Geral'
        out[c] = (tipo, produto)
    return out


def _mes_txt(m: int) -> str:
    return f'{m // 100:04d}-{m % 100:02d}'


def _normalizar(baixas: pd.DataFrame) -> pd.DataFrame:
    b = baixas.copy() if len(baixas) else pd.DataFrame(columns=['ESTQ', 'FIL', 'MES', 'QUANT', 'CUSTO'])
    if 'FIL' not in b:
        b['FIL'] = 0
    for c in ('QUANT', 'CUSTO'):
        b[c] = pd.to_numeric(b[c], errors='coerce').fillna(0.0)
    for c in ('ESTQ', 'FIL', 'MES'):
        b[c] = pd.to_numeric(b[c], errors='coerce').fillna(-1).astype(int)
    return b


def por_filial(baixas: pd.DataFrame, receita: dict[tuple[int, int], float], ano: int, nomes: dict[int, str]) -> list[dict]:
    """Ano inteiro por filial: custo, receita e %. Filial sem custo de embalagem e sem receita fica fora."""
    b = _normalizar(baixas)
    b = b[(b.MES // 100) == ano]
    custo = b.groupby('FIL').CUSTO.sum().to_dict()
    rec: dict[int, float] = {}
    for (m, f), v in receita.items():
        if m // 100 == ano:
            rec[f] = rec.get(f, 0.0) + v
    out = []
    for f in sorted(set(custo) | set(rec)):
        c, r = round(float(custo.get(f, 0.0)), 2), round(float(rec.get(f, 0.0)), 2)
        if abs(c) < 0.005 and abs(r) < 0.005:
            continue
        out.append({'filial': int(f), 'nome': nomes.get(int(f), f'Filial {f}'), 'custo': c, 'receita': r,
                    'pct': round(c / r * 100, 3) if r > 0 else None})
    return sorted(out, key=lambda x: -x['custo'])


def montar(baixas: pd.DataFrame, itens: pd.DataFrame, classes: dict, receita: dict[tuple[int, int], float], ano: int, hoje: date,
           filial: int | None = None) -> dict:
    """baixas: ESTQ, FIL, MES (AAAAMM), QUANT, CUSTO (positivos = saída). itens: ESTQCOD, ESTQNOME, ESTQGALM, ESPSIGLA.
    receita: {(AAAAMM, filial): valor}. filial None = todas."""
    anos = [ano - 1, ano]
    meses = [a * 100 + m for a in anos for m in range(1, 13)]
    mes_atual = hoje.year * 100 + hoje.month
    b = _normalizar(baixas)
    if filial is not None:
        b = b[b.FIL == filial].copy()
    rec_mes: dict[int, float] = {}
    for (m, f), v in receita.items():
        if filial is None or f == filial:
            rec_mes[m] = rec_mes.get(m, 0.0) + v
    receita = rec_mes
    info = {int(r.ESTQCOD): r for r in itens.itertuples()}
    b['TIPO'] = [classes.get(int(getattr(info.get(e), 'ESTQGALM', -1) or -1), ('Outros', 'Geral'))[0] for e in b.ESTQ]
    b['PRODUTO'] = [classes.get(int(getattr(info.get(e), 'ESTQGALM', -1) or -1), ('Outros', 'Geral'))[1] for e in b.ESTQ]

    custo_mes = b.groupby('MES').CUSTO.sum().to_dict()
    linhas = []
    for m in meses:
        futuro = m > mes_atual
        custo = round(float(custo_mes.get(m, 0.0)), 2)
        rec = round(float(receita.get(m, 0.0)), 2)
        linhas.append({'mes': _mes_txt(m), 'ano': m // 100, 'custo': None if futuro else custo, 'receita': None if futuro else rec,
                       'pct': round(custo / rec * 100, 3) if rec > 0 and not futuro else None,
                       'aberto': m == mes_atual, 'futuro': futuro})

    def total(a: int, ate_mes: int | None = None) -> dict:
        ls = [l for l in linhas if l['ano'] == a and not l['futuro'] and (ate_mes is None or int(l['mes'][5:]) <= ate_mes)]
        c = round(sum(l['custo'] or 0 for l in ls), 2)
        r = round(sum(l['receita'] or 0 for l in ls), 2)
        return {'ano': a, 'custo': c, 'receita': r, 'pct': round(c / r * 100, 3) if r > 0 else None, 'meses': len(ls)}

    # Comparação igual com igual: no ano corrente, até o último mês FECHADO (o mês atual está pela metade).
    ate = max(hoje.month - 1, 0) if ano == hoje.year else 12
    totais = {'atual': total(ano), 'anterior': total(ano - 1),
              'comparavel': {'ate_mes': ate, 'atual': total(ano, ate), 'anterior': total(ano - 1, ate)}}

    do_ano = b[(b.MES // 100) == ano]

    def quebra(col: str) -> list[dict]:
        if do_ano.empty:
            return []
        t = do_ano.groupby(col).CUSTO.sum()
        ant = b[(b.MES // 100) == ano - 1]
        ant = ant[(ant.MES % 100) <= ate].groupby(col).CUSTO.sum()
        comp = do_ano[(do_ano.MES % 100) <= ate].groupby(col).CUSTO.sum()
        soma = float(t.sum()) or 1.0
        mens = do_ano.groupby([col, 'MES']).CUSTO.sum()
        out = []
        for k, v in t.sort_values(ascending=False).items():
            # variação = mesmo período (até o último mês fechado) deste ano × do anterior
            a, c = float(ant.get(k, 0.0)), float(comp.get(k, 0.0))
            out.append({'nome': k, 'custo': round(float(v), 2), 'part': round(float(v) / soma * 100, 2),
                        'anterior': round(a, 2), 'comparavel': round(c, 2),
                        'variacao': round((c - a) / a * 100, 1) if a > 0 else None,
                        'meses': [round(float(mens.get((k, ano * 100 + mm), 0.0)), 2) for mm in range(1, 13)]})
        return out

    top = []
    if not do_ano.empty:
        t = do_ano.groupby('ESTQ').agg(QUANT=('QUANT', 'sum'), CUSTO=('CUSTO', 'sum')).sort_values('CUSTO', ascending=False)
        soma = float(t.CUSTO.sum()) or 1.0
        for e, r in t.head(TOP_ITENS).iterrows():
            i = info.get(int(e))
            top.append({'codigo': int(e), 'nome': str(getattr(i, 'ESTQNOME', '') or f'Item {e}').strip(),
                        'unidade': str(getattr(i, 'ESPSIGLA', '') or '').strip(),
                        'tipo': classes.get(int(getattr(i, 'ESTQGALM', -1) or -1), ('Outros', 'Geral'))[0],
                        'quant': round(float(r.QUANT), 2), 'custo': round(float(r.CUSTO), 2),
                        'unitario': round(float(r.CUSTO) / float(r.QUANT), 4) if r.QUANT else None,
                        'part': round(float(r.CUSTO) / soma * 100, 2)})

    return {'ano': ano, 'anos': anos, 'filial': filial, 'meses': linhas, 'totais': totais, 'por_tipo': quebra('TIPO'),
            'por_produto': quebra('PRODUTO'), 'top_itens': top, 'itens_no_grupo': int(len(itens))}


def _receita(ini: int, fim: int) -> dict[tuple[int, int], float]:
    """{(AAAAMM, filial): receita bruta 3101} da Dagoberto (empresa 1)."""
    from biDre import contabil
    lanc = contabil._lancamentos(ini, fim)
    if lanc.empty:
        return {}
    rb = lanc[lanc['CONTA'].astype(str).str.startswith(CONTA_RECEITA) & (pd.to_numeric(lanc['NFEMP'], errors='coerce') == ax.EMPRESA)]
    return {(int(m), int(f)): float(v) for (m, f), v in rb.groupby(['MESANO', 'NFFIL']).VALOR.sum().items()}


def _dados(ano: int, hoje: date) -> tuple:
    def ler():
        classes = classificar(ax._ler(ax._SQL_GRUPOS))
        if not classes:
            raise ValueError('Grupo MATERIA PRIMA / EMBALAGEM › EMBALAGEM não encontrado no SGA.')
        itens = ax._ler(text(_SQL_ITENS.format(grupos=','.join(str(c) for c in classes))))
        cods = sorted({int(c) for c in itens.ESTQCOD})
        ate = date(ano + 1, 1, 1)
        partes = []
        for i in range(0, len(cods), 2000):
            lote = ','.join(map(str, cods[i:i + 2000]))
            partes.append(ax._ler(text(_SQL_BAIXAS.format(itens=lote)), emp=ax.EMPRESA, desde=date(ano - 1, 1, 1), ate=ate))
        baixas = pd.concat(partes, ignore_index=True) if partes else pd.DataFrame()
        receita = _receita((ano - 1) * 100 + 1, min(ano * 100 + 12, hoje.year * 100 + hoje.month))
        return baixas, itens, classes, receita

    return ax._cacheado(f'almox:embalagens:dados:{ano}:{hoje}', ax.CACHE_SEG, ler)


def resumo(ano: int | None = None, filial: int | None = None, hoje: date | None = None) -> dict:
    hoje = hoje or date.today()
    ano = ano or hoje.year
    baixas, itens, classes, receita = _dados(ano, hoje)
    nomes = {f['codigo']: f['nome'] for f in ax.filiais()}
    d = montar(baixas, itens, classes, receita, ano, hoje, filial)
    d['filiais'] = por_filial(baixas, receita, ano, nomes)
    d['filial_nome'] = nomes.get(filial, f'Filial {filial}') if filial is not None else 'Todas as filiais'
    return d

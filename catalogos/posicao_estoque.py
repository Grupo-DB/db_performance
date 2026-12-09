"""
Suprimentos › Posição do Estoque (09/12/2026): o relatório "02.1 - Posição do Estoque - Excel" do SGA
(Almoxarifado › Estoque) trazido para o Manager, com a mesma consulta e os mesmos filtros (grupo de
almoxarifado com os subgrupos, item, localização, só negativos e a ordenação) e um filtro a mais: a DATA.

Consulta do SGA (enviada pelo usuário): uma linha por QUANTESTOQUE (posição GERAL, FÁBRICA, fabricado…)
com saldo ≠ 0 na empresa/filial ativa; a 2ª etapa agrupa por item + localização somando mínimo, estoque,
estoque × custo e baixa pendente (BAIXAESTOQUE BESTSIT 3) e tirando a média do custo.

POSIÇÃO NUMA DATA: saldo de hoje − Σ MESTQQUANT dos movimentos com MESTQDATA depois do dia escolhido, na
mesma posição (empresa, filial, MESTQTIPO/MESTQREF = QESTQTIPO/QESTQREF). Conferido em 09/12/2026 contra o
saldo que o próprio SGA grava em cada movimento (MESTQESTOQUE + MESTQQUANT do último até a data): bate em
38.558 de 38.743 linhas; das 185 que não batem, 163 são lançamentos com data retroativa (o SGA grava o saldo
do momento em que digitou, não o da data do documento) — é a nossa conta que está certa — e as outras são
saldo do QUANTESTOQUE mexido sem movimento. O CUSTO é o médio de hoje (o SGA não guarda o histórico dele
por item); a coluna avisa.

CUSTO INVÁLIDO (09/12/2026): o custo médio dos FABRICADOS (QESTQTIPO 1, 39 linhas na matriz) estragou no SGA
com o saldo negativo — há −168.707, 2e8, 1e150 por saco. Os válidos vão até ~R$ 152 (cal). Regra: custo
negativo, ou acima de R$ 1.000 por unidade num fabricado, ou acima do teto geral (CUSTO_UNITARIO_MAX) marca o item
(`custo_invalido`). Desde 09/12/2026 (pedido do usuário) o custo ENTRA no total, igual ao SGA — a tela só avisa. Almoxarifado (tipo 0) tem peça legítima de
R$ 26 mil, por isso o teto baixo é só dos fabricados.
"""
from __future__ import annotations

import unicodedata
from datetime import date, datetime, timedelta

import pandas as pd

from . import almoxarifado as ax

EMPRESA = 1
CACHE_SEG = 300
CUSTO_FABRICADO_MAX = 1_000

_SQL_GRUPOS = """
SELECT GALMCOD, GALMNOME, GALMGALMPAI, GALMBLOQ, GALMSERVICO FROM GRUPOALMOXARIFADO
"""

# {depois}: CTE dos movimentos depois da data (só quando a data é no passado).
_SQL_POSICAO = """
WITH {cte}
POS AS (
    SELECT Q.QESTQESTQ, Q.QESTQEMP, Q.QESTQFIL, Q.QESTQTIPO, Q.QESTQESTMIN, Q.QESTQCUSTO,
           Q.QESTQLOC1, Q.QESTQLOC2, Q.QESTQLOC3, Q.QESTQLOC4,
           Q.QESTQESTOQUE {menos} SALDO
    FROM QUANTESTOQUE Q {junta}
    WHERE Q.QESTQEMP = :emp {filtro_filial}
)
SELECT GALMCOD, GALMNOME, ESTQCOD, REPLACE(ESTQNOME, '`', '') ESTQNOME, ESTQREF REF, ESPSIGLA, MESTNOME MARCA,
       P.QESTQFIL FILIAL, P.QESTQTIPO TIPO, P.QESTQESTMIN ESTOQUEMIN, P.SALDO ESTOQUE, P.QESTQCUSTO CUSTO,
       (SELECT SUM(BESTQUANT) FROM BAIXAESTOQUE
         WHERE BESTSIT = 3 AND BESTESTQ = ESTQCOD AND BESTEMP = P.QESTQEMP AND BESTFIL = P.QESTQFIL) BAIXA_PENDENTE,
       CASE WHEN P.QESTQLOC1 IS NOT NULL THEN P.QESTQLOC1 ELSE ESTQLOC1 END ALMOXARIFADO,
       CASE WHEN P.QESTQLOC2 IS NOT NULL THEN P.QESTQLOC2 ELSE ESTQLOC2 END PRATELEIRA,
       CASE WHEN P.QESTQLOC3 IS NOT NULL THEN P.QESTQLOC3 ELSE ESTQLOC3 END COLUNA,
       CASE WHEN P.QESTQLOC4 IS NOT NULL THEN P.QESTQLOC4 ELSE ESTQLOC4 END BOX,
       (SELECT MAX(MESTQDATA) FROM MOVESTOQUE WHERE MESTQESTQ = ESTQCOD {ultima}) ULTIMA_ALTERACAO
FROM ESTOQUE
JOIN ESPECIE ON ESPCOD = ESTQESP
JOIN POS P ON P.QESTQESTQ = ESTQCOD
JOIN GRUPOALMOXARIFADO ON GALMCOD = ESTQGALM
LEFT OUTER JOIN MARCAESTOQUE ON MESTCOD = ESTQMEST
WHERE ABS(P.SALDO) > 0.0000001
"""

_CTE_DEPOIS = """
DEP AS (
    SELECT MESTQESTQ, MESTQFIL, MESTQTIPO, MESTQREF, SUM(MESTQQUANT) QUANT
    FROM MOVESTOQUE
    WHERE MESTQEMP = :emp AND MESTQDATA >= :depois {filtro_mov}
    GROUP BY MESTQESTQ, MESTQFIL, MESTQTIPO, MESTQREF
),"""

COLUNAS_GRUPO = ['GALMCOD', 'GALMNOME', 'ESTQCOD', 'ESTQNOME', 'REF', 'ESPSIGLA', 'MARCA',
                 'ALMOXARIFADO', 'PRATELEIRA', 'COLUNA', 'BOX', 'ULTIMA_ALTERACAO']


def _txt(v) -> str:
    return '' if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()


def _sem_acento(t: str) -> str:
    return unicodedata.normalize('NFD', t or '').encode('ascii', 'ignore').decode().lower()


# ── Grupos ──────────────────────────────────────────────────────────────────

def _grupos_df() -> pd.DataFrame:
    return ax._cacheado('posicao:grupos', 3600, lambda: ax._ler(_SQL_GRUPOS))


def arvore(df: pd.DataFrame) -> dict[int, dict]:
    """{cod: {nome, pai, bloq, servico}}."""
    return {int(r.GALMCOD): {'nome': _txt(r.GALMNOME), 'pai': int(r.GALMGALMPAI or 0),
                             'bloq': _txt(r.GALMBLOQ) == 'S', 'servico': _txt(r.GALMSERVICO) == 'S'}
            for r in df.itertuples()}


def _cadeia(cod: int, nos: dict[int, dict], niveis: int = 6) -> list[int]:
    """O grupo e os ancestrais, até 6 níveis (como os G1..G6 do SGA)."""
    out, atual = [], cod
    while atual and atual in nos and len(out) < niveis:
        out.append(atual)
        atual = nos[atual]['pai']
    return out


def grupos_do_filtro(galm: int, nos: dict[int, dict]) -> set[int]:
    """Mesma regra do filtro do SGA: o grupo escolhido e os descendentes (até 6 níveis), sem os bloqueados e
    sem os que são serviço em toda a cadeia."""
    out = set()
    for cod, no in nos.items():
        if no['bloq']:
            continue
        cadeia = _cadeia(cod, nos)
        if galm not in cadeia:
            continue
        if all(nos[c]['servico'] for c in cadeia):
            continue
        out.add(cod)
    return out


def opcoes_grupos(nos: dict[int, dict]) -> list[dict]:
    """Lista para o seletor: caminho "RAIZ › SUB › …", em ordem de caminho."""
    out = []
    for cod, no in nos.items():
        if no['bloq']:
            continue
        cadeia = list(reversed(_cadeia(cod, nos, niveis=10)))
        out.append({'codigo': cod, 'nome': no['nome'], 'nivel': len(cadeia) - 1,
                    'caminho': ' › '.join(nos[c]['nome'] for c in cadeia)})
    return sorted(out, key=lambda g: _sem_acento(g['caminho']))


# ── Posição ─────────────────────────────────────────────────────────────────

def montar_sql(filial: int | None, depois: datetime | None) -> str:
    filtro_q = '' if filial is None else 'AND Q.QESTQFIL = :fil'
    if depois is None:
        return _SQL_POSICAO.format(cte='', menos='', junta='', filtro_filial=filtro_q, ultima='')
    filtro_mov = '' if filial is None else 'AND MESTQFIL = :fil'
    return _SQL_POSICAO.format(
        cte=_CTE_DEPOIS.format(filtro_mov=filtro_mov),
        menos='- COALESCE(D.QUANT, 0)',
        junta=('LEFT JOIN DEP D ON D.MESTQESTQ = Q.QESTQESTQ AND D.MESTQFIL = Q.QESTQFIL '
               'AND D.MESTQTIPO = Q.QESTQTIPO AND D.MESTQREF = Q.QESTQREF'),
        filtro_filial=filtro_q, ultima='AND MESTQDATA < :depois')


def _linhas(filial: int | None, dia: date | None) -> pd.DataFrame:
    """Uma linha por posição (1ª etapa do SGA), com cache curto."""
    depois = datetime.combine(dia + timedelta(days=1), datetime.min.time()) if dia else None

    def ler():
        params = {'emp': EMPRESA}
        if filial is not None:
            params['fil'] = filial
        if depois is not None:
            params['depois'] = depois
        return ax._ler(montar_sql(filial, depois), **params)
    chave = f"posicao:{'todas' if filial is None else filial}:{dia.isoformat() if dia else 'hoje'}"
    return ax._cacheado(chave, CACHE_SEG, ler)


def agrupar(df: pd.DataFrame) -> pd.DataFrame:
    """2ª etapa do SGA: soma por item + localização. Custo acima do teto (lixo do SGA, ex. 3e151) vira vazio."""
    if df.empty:
        return pd.DataFrame(columns=COLUNAS_GRUPO + ['ESTOQUEMIN', 'ESTOQUE', 'CUSTO', 'TOTAL', 'BAIXA_PENDENTE', 'NEGATIVO',
                                                     'CUSTO_INVALIDO'])
    d = df.copy()
    for c in ('ALMOXARIFADO', 'PRATELEIRA', 'COLUNA', 'BOX', 'MARCA', 'REF', 'ESPSIGLA', 'GALMNOME', 'ESTQNOME'):
        d[c] = d[c].map(_txt)
    d['ULTIMA_ALTERACAO'] = pd.to_datetime(d['ULTIMA_ALTERACAO'], errors='coerce')
    for c in ('ESTOQUEMIN', 'ESTOQUE', 'CUSTO', 'BAIXA_PENDENTE'):
        d[c] = pd.to_numeric(d[c], errors='coerce')
    fabricado = (pd.to_numeric(d['TIPO'], errors='coerce') == 1) if 'TIPO' in d else False
    d['CUSTO_INVALIDO'] = ((d['CUSTO'] < 0) | (d['CUSTO'] > ax.CUSTO_UNITARIO_MAX)
                           | (fabricado & (d['CUSTO'] > CUSTO_FABRICADO_MAX)))
    d['TOTAL'] = d['ESTOQUE'] * d['CUSTO']
    d['NEGATIVO'] = d['ESTOQUE'] < 0
    g = d.groupby(COLUNAS_GRUPO, dropna=False, sort=False).agg(
        ESTOQUEMIN=('ESTOQUEMIN', 'sum'), ESTOQUE=('ESTOQUE', 'sum'), CUSTO=('CUSTO', 'mean'),
        TOTAL=('TOTAL', lambda s: s.sum(min_count=1)), BAIXA_PENDENTE=('BAIXA_PENDENTE', lambda s: s.sum(min_count=1)),
        NEGATIVO=('NEGATIVO', 'any'), CUSTO_INVALIDO=('CUSTO_INVALIDO', 'any'),
    ).reset_index()
    return g


ORDENS = ('grupo', 'nome', 'codigo')


def filtrar_ordenar(g: pd.DataFrame, nos: dict[int, dict], galm: int | None = None, item: str = '',
                    local: str = '', negativo: bool = False, ordem: list[str] | None = None) -> pd.DataFrame:
    if galm:
        g = g[g['GALMCOD'].isin(grupos_do_filtro(galm, nos))]
    item = (item or '').strip()
    if item:
        if item.isdigit():
            g = g[g['ESTQCOD'] == int(item)]
        else:
            palavras = _sem_acento(item).split()
            alvo = (g['ESTQNOME'].map(_sem_acento) + ' ' + g['REF'].map(_sem_acento))
            for p in palavras:
                alvo_ok = alvo.str.contains(p, regex=False)
                g, alvo = g[alvo_ok], alvo[alvo_ok]
    if local:
        g = g[g['ALMOXARIFADO'].str.upper() == local.strip().upper()]
    if negativo:
        g = g[g['NEGATIVO']]
    # ORDER BY [GALMNOME, GALMCOD,] [ESTQNOME,] [ESTQCOD,] TOTAL DESC — como o SGA.
    chaves, asc = [], []
    for o in (ordem or []):
        if o == 'grupo':
            chaves += ['GALMNOME', 'GALMCOD']; asc += [True, True]
        elif o == 'nome':
            chaves.append('ESTQNOME'); asc.append(True)
        elif o == 'codigo':
            chaves.append('ESTQCOD'); asc.append(True)
    chaves.append('TOTAL'); asc.append(False)
    return g.sort_values(chaves, ascending=asc, na_position='last', kind='stable')


def _num(v, casas):
    return None if v is None or pd.isna(v) else round(float(v), casas)


def para_json(g: pd.DataFrame) -> list[dict]:
    out = []
    for r in g.itertuples(index=False):
        out.append({
            'grupo_cod': int(r.GALMCOD), 'grupo': r.GALMNOME, 'codigo': int(r.ESTQCOD), 'nome': r.ESTQNOME,
            'ref': r.REF, 'unidade': r.ESPSIGLA, 'marca': r.MARCA,
            'minimo': _num(r.ESTOQUEMIN, 2), 'estoque': _num(r.ESTOQUE, 2), 'custo': _num(r.CUSTO, 4),
            'total': _num(r.TOTAL, 2), 'baixa_pendente': _num(r.BAIXA_PENDENTE, 2),
            'almoxarifado': r.ALMOXARIFADO, 'prateleira': r.PRATELEIRA, 'coluna': r.COLUNA, 'box': r.BOX,
            'ultima_alteracao': None if pd.isna(r.ULTIMA_ALTERACAO) else r.ULTIMA_ALTERACAO.date().isoformat(),
            'negativo': bool(r.NEGATIVO), 'custo_invalido': bool(r.CUSTO_INVALIDO),
        })
    return out


def posicao(filial: int | None, dia: date | None, galm: int | None = None, item: str = '', local: str = '',
            negativo: bool = False, ordem: list[str] | None = None) -> dict:
    hoje = date.today()
    if dia is not None and dia >= hoje:
        dia = None  # hoje ou futuro = o saldo atual, sem refazer movimentos
    nos = arvore(_grupos_df())
    todos = agrupar(_linhas(filial, dia))
    g = filtrar_ordenar(todos, nos, galm=galm, item=item, local=local, negativo=negativo, ordem=ordem)
    itens = para_json(g)
    locais = sorted({x for x in todos['ALMOXARIFADO'] if x}) if not todos.empty else []
    return {
        'data': (dia or hoje).isoformat(), 'hoje': dia is None,
        'filial': 'todas' if filial is None else filial,
        'filiais': ax.filiais(),
        'itens': itens,
        'totais': {
            'itens': len(itens),
            'valor': round(float(g['TOTAL'].sum(min_count=1) or 0), 2) if len(g) else 0.0,
            'negativos': int(g['NEGATIVO'].sum()) if len(g) else 0,
            'com_baixa_pendente': int((g['BAIXA_PENDENTE'].fillna(0) != 0).sum()) if len(g) else 0,
            'custo_invalido': int(g['CUSTO_INVALIDO'].sum()) if len(g) else 0,
            # referência: o mesmo total sem os itens de custo inválido (o total oficial é o do SGA, com eles)
            'valor_sem_invalidos': round(float(g.loc[~g['CUSTO_INVALIDO'], 'TOTAL'].sum(min_count=1) or 0), 2) if len(g) else 0.0,
        },
        'grupos': opcoes_grupos(nos),
        'locais': locais,
    }

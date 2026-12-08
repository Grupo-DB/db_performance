"""
BI DRE, fase 2 (08/12/2026): a página "Demonstração de Resultado" do Power BI DRE — o DRE contábil.

Fonte: lançamentos das contas de resultado (sql/lancamentos.sql = fLancContabil do BI), com o sinal do BI
(valor = −(débito − crédito): receita positiva, custo/despesa negativa), e a depreciação da conta 1208013
(sql/depreciacao.sql = fDepreciação). A grade (dGradeDRE, embutida no BI) é GRADE abaixo:

- linha tipo 0 = soma dos lançamentos do Nivel 1;
- tipo 1 (subtotal) = soma acumulada de todas as linhas tipo 0 até ela (por isso o "Lucro Antes do
  IRPJ/CSLL" já inclui os Ajustes de Períodos Anteriores, como no BI);
- (+) Depreciação = −depreciação do mês; (=) Ebitda = Receita Bruta + Deduções + Custos + Despesas
  Operacionais + Depreciação; (%) Ebitda = Ebitda ÷ Receita Líquida (medida "Ebitda" do BI).

Conferido com o BI (Out/2026, MATRIZ): Receita Bruta 7.868.657,74, Lucro Bruto 1.148.505,28, Lucro Líquido
−3.245.515,81, Depreciação 589.965,98, Ebitda −11.567,00, (%) −0,17%.

Mês não encerrado no SGA (o custo e as despesas só fecham no encerramento), a regra do BI (medida DRE1):
- Custos = custo estimado da fase 1 (custo médio do último mês encerrado x t vendidas no mês);
- Despesas Operacionais e Depreciação = as do último mês encerrado;
- o resto (receitas, deduções, resultado financeiro, ajustes, não operacional, impostos) = o lançado no mês.
Diferenças deliberadas: o BI troca algumas linhas do mês aberto (a grade ganhou "Ajustes" na posição 10 e a
medida não acompanhou: "Não Operacional" mostra o Lucro Antes do IR, a Depreciação mostra o Ebitda…) e põe
como Lucro Líquido o do mês encerrado; aqui os subtotais do mês aberto saem das linhas, como num mês fechado.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
from django.core.cache import cache
from sqlalchemy import text

from pedidosVenda import erp

from . import dre

_SQL = Path(__file__).with_name('sql')

# (nome, tipo, ordem) — dGradeDRE do BI
GRADE = [
    ('Receita Bruta', 0, 1), ('Deduções de Vendas', 0, 2), ('Receita Líquida', 1, 3), ('Custos', 0, 4),
    ('Lucro Bruto', 1, 5), ('Despesas Operacionais', 0, 6), ('Lucro Operacional', 1, 7), ('Resultado Financeiro', 0, 8),
    ('Outras Receitas / Despesas', 0, 9), ('Ajustes Períodos Anteriores', 0, 10), ('Não Operacional', 0, 11),
    ('Lucro Antes do IRPJ/CSLL', 1, 12), ('Imposto e Contribuição', 0, 13), ('Lucro Líquido do Exercício', 1, 14),
    ('(+) Depreciação', 2, 15), ('(=) Ebitda', 3, 16), ('(%) Ebitda', 4, 17),
]
_EBITDA_BASE = ('Receita Bruta', 'Deduções de Vendas', 'Custos', 'Despesas Operacionais')
# Só fecham no encerramento: no mês aberto vêm do último mês encerrado (custos, da estimativa da fase 1).
_DO_ENCERRADO = ('Despesas Operacionais',)


def _ler(nome: str, mes_ini: int, mes_fim: int) -> pd.DataFrame:
    chave = f'biDre:{nome}:{mes_ini}:{mes_fim}'
    df = cache.get(chave)
    if df is None:
        with erp.engine().connect() as c:
            df = pd.read_sql(text((_SQL / f'{nome}.sql').read_text(encoding='utf-8')), c, params={
                'desde': date(mes_ini // 100, mes_ini % 100, 1),
                'ate': date(dre.somar_meses(mes_fim, 1) // 100, dre.somar_meses(mes_fim, 1) % 100, 1),
            })
        cache.set(chave, df, dre.CACHE_SEG)
    return df.copy()


def _lancamentos(mes_ini: int, mes_fim: int) -> pd.DataFrame:
    df = _ler('lancamentos', mes_ini, mes_fim)
    if df.empty:
        return df.assign(EMPFIL_NOME=[])
    df['MESANO'] = df['MESANO'].astype(int)
    df['VALOR'] = -pd.to_numeric(df['VALOR'], errors='coerce').fillna(0.0)  # sinal do DRE do BI
    df['EMPFIL_NOME'] = dre.rotulos_filial(df)
    df['CONTA'] = df['CONTA'].astype(str).str.strip()
    df['CONTA_NOME'] = df['CONTA_NOME'].fillna('').astype(str).str.strip()
    return df


def _depreciacao(mes_ini: int, mes_fim: int, lanc: pd.DataFrame) -> pd.DataFrame:
    df = _ler('depreciacao', mes_ini, mes_fim)
    if df.empty:
        return df.assign(EMPFIL_NOME=[])
    df['MESANO'] = df['MESANO'].astype(int)
    df['VALOR'] = -pd.to_numeric(df['VALOR'], errors='coerce').fillna(0.0)
    # rótulo da filial pelos nomes que vieram nos lançamentos (a consulta da depreciação não traz nomes)
    nomes = {(int(r.NFEMP), int(r.NFFIL)): r.EMPFIL_NOME for r in lanc[['NFEMP', 'NFFIL', 'EMPFIL_NOME']].drop_duplicates().itertuples()}
    df['EMPFIL_NOME'] = [nomes.get((int(e), int(f)), f'{int(e)}/{int(f)}') for e, f in zip(df['NFEMP'], df['NFFIL'])]
    return df


def _custo_estimado(mes: int, ref: int | None, encerrados: set[int], filiais: list[str]) -> float:
    """Custo do mês aberto pela fase 1 (custo médio do mês de referência x t do mês), em sinal de DRE."""
    if not ref:
        return 0.0
    df = dre.calcular(dre._base(min(ref, mes), mes), encerrados, mes, mes)
    if filiais and len(df):
        df = df[df['EMPFIL_NOME'].isin(filiais)]
    return -float(df['CUSTO'].sum()) if len(df) else 0.0


def _mes_curto(m: int) -> str:
    return f"{('Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez')[m % 100 - 1]}/{m // 100}"


def _arvore(df: pd.DataFrame) -> dict:
    """Nivel 1 → {total, filhos: Nivel 2 → {total, contas: conta → (nome, valor)}} de um mês."""
    out: dict = {}
    for (n1, n2, conta), v in df.groupby(['NIVEL1', 'NIVEL2', 'CONTA'])['VALOR'].sum().items():
        nome = df.loc[df['CONTA'] == conta, 'CONTA_NOME'].iloc[0]
        a = out.setdefault(n1, {'total': 0.0, 'filhos': {}})
        a['total'] += v
        b = a['filhos'].setdefault(n2, {'total': 0.0, 'contas': {}})
        b['total'] += v
        b['contas'][conta] = (nome, b['contas'].get(conta, ('', 0.0))[1] + v)
    return out


def _mes(m: int, lanc: pd.DataFrame, dep: pd.DataFrame, encerrados: set[int], filiais: list[str]) -> dict:
    """Valores da grade num mês: {linha: {'v', 'filhos', 'estimado'}}."""
    aberto = m not in encerrados
    ref = dre.referencia(m, encerrados) if aberto else None
    arv = _arvore(lanc[lanc['MESANO'] == m])
    if aberto:
        arv_ref = _arvore(lanc[lanc['MESANO'] == ref]) if ref else {}
        for n1 in _DO_ENCERRADO:
            arv[n1] = arv_ref.get(n1, {'total': 0.0, 'filhos': {}}) | {'estimado': True}
        custo = _custo_estimado(m, ref, encerrados, filiais)
        rotulo = f'Custo estimado (custo médio de {_mes_curto(ref)})' if ref else 'Sem mês encerrado de referência'
        arv['Custos'] = {'total': custo, 'filhos': {rotulo: {'total': custo, 'contas': {}}}, 'estimado': True}
    dm = ref if aberto else m
    depre = float(dep.loc[dep['MESANO'] == dm, 'VALOR'].sum()) if dm and len(dep) else 0.0

    linhas: dict = {}
    acumulado, acum_est = 0.0, False
    for nome, tipo, _ordem in GRADE:
        if tipo == 0:
            a = arv.get(nome, {'total': 0.0, 'filhos': {}})
            acumulado += a['total']
            acum_est = acum_est or bool(a.get('estimado'))
            linhas[nome] = {'v': a['total'], 'filhos': a['filhos'], 'estimado': bool(a.get('estimado'))}
        elif tipo == 1:
            linhas[nome] = {'v': acumulado, 'filhos': {}, 'estimado': acum_est}
        elif tipo == 2:
            linhas[nome] = {'v': depre, 'filhos': {}, 'estimado': aberto}
        elif tipo == 3:
            linhas[nome] = {'v': sum(linhas[n]['v'] for n in _EBITDA_BASE) + depre, 'filhos': {}, 'estimado': aberto}
    return {'linhas': linhas, 'aberto': aberto, 'referencia': dre.mes_txt(ref) if ref else None}


def demonstracao(de: str | None, ate: str | None, filiais: list[str] | None = None) -> dict:
    hoje = date.today().year * 100 + date.today().month
    mes_fim = dre.mes_int(ate) if ate else hoje
    mes_ini = dre.mes_int(de) if de else mes_fim
    if mes_ini > mes_fim:
        mes_ini, mes_fim = mes_fim, mes_ini
    meses = dre._meses(mes_ini, mes_fim)
    if len(meses) > dre.MESES_MAX:
        raise ValueError(f'Período de no máximo {dre.MESES_MAX} meses.')
    filiais = filiais or []

    encerrados = dre.meses_encerrados()
    refs = [r for r in (dre.referencia(m, encerrados) for m in meses if m not in encerrados) if r]
    ler_desde = min([mes_ini, *refs])
    lanc = _lancamentos(ler_desde, mes_fim)
    dep = _depreciacao(ler_desde, mes_fim, lanc)
    opcoes = sorted(lanc['EMPFIL_NOME'].unique().tolist()) if len(lanc) else []
    if filiais:
        lanc = lanc[lanc['EMPFIL_NOME'].isin(filiais)] if len(lanc) else lanc
        dep = dep[dep['EMPFIL_NOME'].isin(filiais)] if len(dep) else dep
    if lanc.empty:
        lanc = pd.DataFrame(columns=['MESANO', 'NIVEL1', 'NIVEL2', 'CONTA', 'CONTA_NOME', 'VALOR'])

    por_mes = {m: _mes(m, lanc, dep, encerrados, filiais) for m in meses}
    r2 = lambda v: round(float(v), 2)

    def valores(f) -> tuple[dict, float]:
        vs = {dre.mes_txt(m): r2(f(por_mes[m])) for m in meses}
        return vs, r2(sum(vs.values()))

    linhas = []
    for nome, tipo, ordem in GRADE:
        if tipo == 4:
            continue
        vs, total = valores(lambda pm, n=nome: pm['linhas'][n]['v'])
        estimado = [dre.mes_txt(m) for m in meses if por_mes[m]['linhas'][nome]['estimado']]
        filhos = []
        if tipo == 0:
            n2s = sorted({n2 for m in meses for n2 in por_mes[m]['linhas'][nome]['filhos']})
            for n2 in n2s:
                f_vs, f_total = valores(lambda pm, a=nome, b=n2: pm['linhas'][a]['filhos'].get(b, {}).get('total', 0.0))
                contas = sorted({c for m in meses for c in por_mes[m]['linhas'][nome]['filhos'].get(n2, {}).get('contas', {})})
                netos = []
                for c in contas:
                    c_vs, c_total = valores(lambda pm, a=nome, b=n2, cc=c: pm['linhas'][a]['filhos'].get(b, {}).get('contas', {}).get(cc, ('', 0.0))[1])
                    nome_c = next((por_mes[m]['linhas'][nome]['filhos'][n2]['contas'][c][0] for m in meses
                                   if c in por_mes[m]['linhas'][nome]['filhos'].get(n2, {}).get('contas', {})), '')
                    netos.append({'conta': c, 'nome': nome_c, 'valores': c_vs, 'total': c_total})
                netos.sort(key=lambda x: x['total'])
                filhos.append({'nome': n2, 'valores': f_vs, 'total': f_total, 'contas': netos})
            filhos.sort(key=lambda x: -abs(x['total']))
        linhas.append({'nome': nome, 'tipo': tipo, 'ordem': ordem, 'valores': vs, 'total': total, 'estimado': estimado, 'filhos': filhos})

    # (%) Ebitda = Ebitda ÷ Receita Líquida (mês a mês e no total)
    rl = next(x for x in linhas if x['nome'] == 'Receita Líquida')
    eb = next(x for x in linhas if x['nome'] == '(=) Ebitda')
    pct = lambda a, b: round(a / b * 100, 2) if b else None
    linhas.append({'nome': '(%) Ebitda', 'tipo': 4, 'ordem': 17, 'filhos': [], 'estimado': eb['estimado'],
                   'valores': {k: pct(eb['valores'][k], rl['valores'][k]) for k in rl['valores']}, 'total': pct(eb['total'], rl['total'])})

    return {
        'periodo': {'de': dre.mes_txt(mes_ini), 'ate': dre.mes_txt(mes_fim)},
        'ultimo_encerrado': dre.mes_txt(max(encerrados)) if encerrados else None,
        'meses': [{'mes': dre.mes_txt(m), 'encerrado': not por_mes[m]['aberto'], 'referencia': por_mes[m]['referencia']} for m in meses],
        'opcoes': {'filial': opcoes},
        'linhas': linhas,
    }

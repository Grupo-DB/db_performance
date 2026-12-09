"""
Itens críticos (08/12/2026): as planilhas de acompanhamento do almoxarifado (Lubrificantes,
Correia em V, Embalagens matriz/ATM) viraram listas no app (models.ListaCritica/ItemCritico).

Por item, do SGA na hora (mesmas fontes do Almoxarifado e dos Insumos):
- estoque = saldo do almoxarifado GERAL (o mesmo das telas); `saldo_fabrica` é o que já foi
  transferido para a FÁBRICA e ainda não consumido (informativo, como a coluna da planilha);
- consumo = saída do GERAL (requisição + transferência por lançamento de produção), líquido de
  devolução — almox_insumos.ler_movimento; mês a mês (12 meses de calendário, o atual até hoje) e
  nos últimos 15/30/60/90 dias (as colunas da planilha de embalagens);
- cobertura (dias) = estoque ÷ consumo médio diário dos últimos `lista.base_dias`;
- compra em andamento = a mesma do Almoxarifado (requisição/coleta/ordem, nota pendente).

Situação (a coluna "AVISO" das planilhas):
- sob_demanda: marcado "não comprar" — fica na lista, sem aviso;
- sem_estoque: estoque zero com consumo;
- atencao: cobertura abaixo de `atencao_dias` (planilha: "estoque < média do mês"/"< consumo de 30 dias");
- excesso: cobertura acima de `excesso_dias` (só embalagens: "> consumo de 90 dias");
- sem_consumo: não saiu nada nos últimos `base_dias`;
- ok.
Sugestão de compra = o que falta para cobrir `atencao_dias` (+ o prazo, se houver) descontando
o que já está em compra.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta

import pandas as pd

from . import almoxarifado as ax
from . import almox_insumos as ins

logger = logging.getLogger(__name__)

JANELAS = (15, 30, 60, 90)
BASES = (30, 60, 90, 180, 365)
MESES = 12
SITUACOES = ('sem_estoque', 'atencao', 'ok', 'excesso', 'sem_consumo', 'sob_demanda')


def _n(v) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if pd.isna(f) else f


def situacao(saldo: float, cons_dia: float, cobertura: float | None, atencao: int, excesso: int | None,
             nao_comprar: bool) -> str:
    if nao_comprar:
        return 'sob_demanda'
    if cons_dia <= 0:
        return 'sem_consumo'
    if saldo <= 0:
        return 'sem_estoque'
    if cobertura is not None and cobertura < atencao:
        return 'atencao'
    if excesso and cobertura is not None and cobertura > excesso:
        return 'excesso'
    return 'ok'


def meses_rotulos(hoje: date) -> list[str]:
    atual = pd.Timestamp(hoje).to_period('M')
    return [str(atual - k) for k in range(MESES - 1, -1, -1)]


def consumo_por_item(mov: pd.DataFrame, hoje: date, base_dias: int) -> dict[int, dict]:
    """{codigo: {meses: [12], janelas: {15: q, …}, base: q}} a partir do movimento diário preparado."""
    if mov.empty:
        return {}
    fim = pd.Timestamp(hoje)
    rot = meses_rotulos(hoje)
    m = mov[mov.CONS_Q != 0].copy()
    m['MES'] = m.DIA.dt.to_period('M').astype(str)
    out: dict[int, dict] = {}
    for cod, g in m.groupby('ESTQ'):
        por_mes = g.groupby('MES').CONS_Q.sum()
        idade = (fim - g.DIA).dt.days
        out[int(cod)] = {
            'meses': [round(float(por_mes.get(r, 0.0)), 3) for r in rot],
            # "últimos N dias" inclui hoje: idade 0..N-1
            # Devolução maior que a saída no período deixaria negativo: conta como zero.
            'janelas': {n: max(0.0, round(float(g.CONS_Q[idade < n].sum()), 3)) for n in JANELAS},
            'base': max(0.0, round(float(g.CONS_Q[idade < base_dias].sum()), 3)),
            # valor (R$) do consumo no período da média — soma de seção com unidades diferentes
            'base_valor': max(0.0, round(float(g.CONS_V[idade < base_dias].sum()), 2)) if 'CONS_V' in g else 0.0,
        }
    return out


def regra(it, lista) -> dict:
    """Prazos que valem para o item: o do item, senão o da seção, senão o da lista.
    excesso 0 em qualquer nível = sem aviso de excesso."""
    sec = (getattr(lista, 'regras_secao', None) or {}).get(it.secao or '') or {}
    atencao, origem_a = lista.atencao_dias, 'lista'
    excesso, origem_e = lista.excesso_dias, 'lista'
    if sec.get('atencao_dias'):
        atencao, origem_a = int(sec['atencao_dias']), 'secao'
    if sec.get('excesso_dias') is not None:
        excesso, origem_e = int(sec['excesso_dias']), 'secao'
    if getattr(it, 'atencao_dias', None):
        atencao, origem_a = it.atencao_dias, 'item'
    if getattr(it, 'excesso_dias', None) is not None:
        excesso, origem_e = it.excesso_dias, 'item'
    return {'atencao_dias': atencao, 'excesso_dias': excesso or None, 'origem_atencao': origem_a, 'origem_excesso': origem_e,
            'item_atencao_dias': getattr(it, 'atencao_dias', None), 'item_excesso_dias': getattr(it, 'excesso_dias', None)}


def montar_item(it, r, cons: dict | None, lista) -> dict:
    """`it` = ItemCritico; `r` = linha do df do almoxarifado (None se o código não existe no SGA)."""
    cons = cons or {}
    saldo = _n(r.SALDO) if r is not None else 0.0
    base_q = _n(cons.get('base'))
    cons_dia = base_q / lista.base_dias if lista.base_dias else 0.0
    cobertura = round(saldo / cons_dia, 1) if cons_dia > 0 else None
    compra = ax.resumo_compra(getattr(r, 'COMPRAS', None) if r is not None else None)
    rg = regra(it, lista)
    sit = situacao(saldo, cons_dia, cobertura, rg['atencao_dias'], rg['excesso_dias'], it.nao_comprar)
    alvo = cons_dia * rg['atencao_dias']
    sugestao = max(0.0, alvo - saldo - compra['em_compra']) if sit in ('sem_estoque', 'atencao') else 0.0
    return {
        'id': it.id,
        'codigo': it.codigo,
        'existe': r is not None,
        'nome': str(r.ESTQNOME or '').strip() if r is not None else f'Item {it.codigo} não encontrado no SGA',
        'unidade': str(r.ESPSIGLA or '').strip() if r is not None else '',
        'grupo_item': (getattr(r, 'GALM_NOME', None) or getattr(r, 'SUB_NOME', '') or '') if r is not None else '',
        'localizacao': ax._texto_loc(getattr(r, 'LOCAL', '')) if r is not None else '',
        'secao': it.secao,
        'nao_comprar': it.nao_comprar,
        'observacao': it.observacao,
        'observacao_por': ins.nome_usuario(it.observacao_por) if it.observacao_por_id else '',
        'observacao_em': it.observacao_em.isoformat() if it.observacao_em else None,
        'saldo': round(saldo, 3),
        'saldo_fabrica': round(_n(getattr(r, 'SALDO_FABRICA', 0.0)), 3) if r is not None else 0.0,
        # O df do almoxarifado soma as filiais e guarda só o VALOR (o CUSTO some no groupby): custo = valor ÷ saldo.
        'custo': round(_n(r.VALOR) / saldo, 4) if r is not None and saldo > 0 else round(_n(getattr(r, 'CUSTO', 0.0)), 4) if r is not None else 0.0,
        'valor': round(_n(getattr(r, 'VALOR', 0.0)), 2) if r is not None else 0.0,
        'minimo_sga': round(_n(getattr(r, 'MINIMO_SGA', getattr(r, 'MINIMO', 0.0))), 3) if r is not None else 0.0,
        'consumo_meses': cons.get('meses') or [0.0] * MESES,
        'consumo_janelas': {str(n): _n((cons.get('janelas') or {}).get(n)) for n in JANELAS},
        'media_mensal': round(cons_dia * 30, 3),
        'consumo_dia': round(cons_dia, 4),
        'consumo_dia_valor': round(_n(cons.get('base_valor')) / lista.base_dias, 4) if lista.base_dias else 0.0,
        'cobertura_dias': cobertura,
        'situacao': sit,
        'regra': rg,
        'sugestao': round(sugestao, 3),
        'tem_foto': bool(getattr(r, 'TEM_FOTO', False)) if r is not None else False,
        **compra,
    }


def lista_dict(lista) -> dict:
    return {'id': lista.id, 'nome': lista.nome, 'filial': lista.filial, 'icone': lista.icone,
            'base_dias': lista.base_dias, 'atencao_dias': lista.atencao_dias, 'excesso_dias': lista.excesso_dias,
            'regras_secao': getattr(lista, 'regras_secao', None) or {}, 'ordem': lista.ordem}


def contar(itens: list[dict]) -> dict:
    c = {s: 0 for s in SITUACOES}
    for i in itens:
        c[i['situacao']] += 1
    c['itens'] = len(itens)
    c['em_compra'] = sum(1 for i in itens if i['compras'])
    c['alerta_sem_compra'] = sum(1 for i in itens if i['situacao'] in ('sem_estoque', 'atencao') and not i['compras'])
    c['valor'] = round(sum(i['valor'] for i in itens), 2)
    return c


TETO_GRUPO_DIAS = 365


def somar_conjunto(itens: list[dict], atencao: int, excesso: int | None) -> dict:
    """Cobertura de um conjunto de itens somado (seção ou lista toda) — regras em grupos_secao."""
    conta = [i for i in itens if not i['nao_comprar'] and i['existe']]
    unidades = sorted({i['unidade'] for i in conta if i['unidade']})
    g = {'itens': len(itens), 'somados': len(conta), 'unidade': unidades[0] if len(unidades) == 1 else '',
         'unidades_mistas': len(unidades) > 1, 'atencao_dias': atencao, 'excesso_dias': excesso,
         'base': None, 'saldo': None, 'consumo_dia': None, 'cobertura_dias': None, 'situacao': None,
         'alertas': sum(1 for i in itens if i['situacao'] in ('sem_estoque', 'atencao'))}
    if conta:
        if len(unidades) <= 1:
            pares = [(i['saldo'], i['consumo_dia']) for i in conta]
            g['base'] = 'quantidade'
        else:
            pares = [(i['valor'], i.get('consumo_dia_valor') or 0.0) for i in conta]
            g['base'] = 'valor'
        # Cada item entra com no máximo 1 ano do próprio consumo: sobra de um item (ou estoque parado,
        # sem consumo) não "cobre" os outros zerados.
        saldo = sum(min(max(0.0, est), dia * TETO_GRUPO_DIAS) for est, dia in pares)
        cons = sum(dia for _, dia in pares)
        cob = round(saldo / cons, 1) if cons > 0 else None
        g.update(saldo=round(saldo, 3), consumo_dia=round(cons, 4), cobertura_dias=cob,
                 situacao=situacao(saldo, cons, cob, atencao, excesso, False))
    return g


def grupos_secao(itens: list[dict], lista) -> list[dict]:
    """Cobertura de cada seção somada: estoque da seção ÷ consumo diário da seção, com os prazos da seção.
    Mesma unidade: em quantidade. Unidades diferentes (saco UN + palete PC): em valor — estoque em R$ ÷ consumo em R$/dia.
    Itens "não comprar" e os que não existem no SGA ficam fora; cada item conta no máximo 1 ano do próprio consumo."""
    regras = getattr(lista, 'regras_secao', None) or {}
    ordem: list[str] = []
    por: dict[str, list[dict]] = {}
    for i in itens:
        if i['secao'] not in por:
            ordem.append(i['secao'])
            por[i['secao']] = []
        por[i['secao']].append(i)
    out = []
    for sec in ordem:
        if not sec:
            continue
        r = regras.get(sec) or {}
        atencao = int(r.get('atencao_dias') or lista.atencao_dias)
        excesso = (int(r['excesso_dias']) or None) if r.get('excesso_dias') is not None else lista.excesso_dias
        g = {'secao': sec, **somar_conjunto(por[sec], atencao, excesso)}
        out.append(g)
    return out


def montar(listas, df_por_filial: dict, mov_por_filial: dict, hoje: date) -> dict:
    out = []
    for lista in listas:
        df = df_por_filial.get(lista.filial)
        linhas = {int(c): r for c, r in zip(df.ESTQCOD, df.itertuples())} if df is not None else {}
        mov = mov_por_filial.get(lista.filial)
        cons = consumo_por_item(mov, hoje, lista.base_dias) if mov is not None else {}
        itens = [montar_item(it, linhas.get(it.codigo), cons.get(it.codigo), lista) for it in lista.itens.all()]
        out.append({**lista_dict(lista), 'resumo': contar(itens), 'itens': itens, 'grupos': grupos_secao(itens, lista),
                    'geral': {'secao': '', **somar_conjunto(itens, lista.atencao_dias, lista.excesso_dias)}})
    return {'meses': meses_rotulos(hoje), 'janelas': list(JANELAS), 'listas': out}


def painel(hoje: date | None = None) -> dict:
    from .models import ListaCritica

    hoje = hoje or date.today()
    listas = list(ListaCritica.objects.prefetch_related('itens__observacao_por').all())
    df_f, mov_f = {}, {}
    desde = (pd.Timestamp(hoje).to_period('M') - (MESES - 1)).to_timestamp().date()
    desde = min(desde, hoje - timedelta(days=max(BASES)))
    for filial in sorted({l.filial for l in listas}):
        df, erp, _ = ax._preparado(filial)
        df_f[filial] = df
        codigos = sorted({it.codigo for l in listas if l.filial == filial for it in l.itens.all()})
        mov_f[filial] = ins.preparar_movimento(ins.ler_movimento(filial, codigos, desde))
    dados = montar(listas, df_f, mov_f, hoje)
    dados['filiais'] = ax.filiais()
    return dados

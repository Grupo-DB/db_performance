"""Custo médio por tonelada dos produtos agro, com a regra do DRE do Power BI (biDre).

08/12/2026: o gestor quer ver o custo junto da cotação para saber a margem antes de aprovar.
Fonte = a mesma da tela /bi/dre (aba Produtos): CUSTOGERENCIAL do SGA lido pela venda do mês,
Custo = Custo Total − Doação, custo médio = Custo ÷ t. Vale o ÚLTIMO MÊS FECHADO em que o produto
vendeu naquela empresa/filial (até MESES_ATRAS meses fechados para trás); mês aberto não serve
porque o custo só existe depois do fechamento. Gestor e vendedores veem (views.ve_custo); o interno não.
"""
from __future__ import annotations

from datetime import date

from django.core.cache import cache

from biDre import dre

# 08/12: 12 meses fechados — o último com venda vale na cotação e a série inteira aparece ao clicar no custo.
MESES_ATRAS = 12
CACHE_SEG = 60 * 60


def _linha(mes: int, r) -> dict:
    rb, q = float(r['RECEITA_BRUTA']), float(r['QUANT'])
    return {
        'mes': dre.mes_txt(int(mes)),
        'custo_t': round(float(r['CUSTO']) / q, 2),
        'quant_t': round(q, 2),
        'preco_medio_t': round(rb / q, 2),
        # ICMS+PIS+COFINS sobre a receita bruta no mesmo mês (calcário ~0,4%; cal ~0%)
        'deducoes_pct': round(100 * float(r['ICMS'] + r['PIS'] + r['COFINS']) / rb, 2) if rb else 0.0,
    }


def _tabela(empfil: int) -> dict:
    """{produto_cod: {'meses': [...mais recente primeiro], 'total': {...}}} de uma empresa/filial,
    só meses fechados com venda e custo."""
    encerrados = dre.meses_encerrados()
    hoje = date.today().year * 100 + date.today().month
    fechados = sorted((m for m in encerrados if m <= hoje), reverse=True)[:MESES_ATRAS]
    if not fechados:
        return {}
    chave = f'agro:custos12:{empfil}:{fechados[0]}'
    if (v := cache.get(chave)) is not None:
        return v
    ini, fim = fechados[-1], fechados[0]
    df = dre.calcular(dre._base(ini, fim), encerrados, ini, fim)
    df = df[(df['EMPFIL'] == empfil) & (df['QUANT'] > 0) & df['MESANO'].isin(fechados)]
    soma = df.groupby(['ESTOQUE_CODIGO', 'MESANO'])[['QUANT', 'CUSTO', 'RECEITA_BRUTA', 'ICMS', 'PIS', 'COFINS']].sum()
    tabela: dict[int, dict] = {}
    for (cod, mes), r in sorted(soma.iterrows(), key=lambda x: -x[0][1]):
        try:
            cod = int(cod)
        except ValueError:
            continue
        if r['CUSTO'] <= 0:
            continue
        tabela.setdefault(cod, {'meses': []})['meses'].append(_linha(mes, r))
    for item in tabela.values():
        q = sum(m['quant_t'] for m in item['meses'])
        item['total'] = {
            'meses': len(item['meses']), 'quant_t': round(q, 2),
            # média ponderada pelas toneladas (custo total ÷ t total do período)
            'custo_t': round(sum(m['custo_t'] * m['quant_t'] for m in item['meses']) / q, 2),
            'preco_medio_t': round(sum(m['preco_medio_t'] * m['quant_t'] for m in item['meses']) / q, 2),
        }
    cache.set(chave, tabela, CACHE_SEG)
    return tabela


def custo_medio(produto_cod: int, filial: int = 0, empresa: int = 1) -> dict | None:
    """Custo do último mês fechado com venda do produto na empresa/filial da cotação (matriz = 1/0)."""
    item = _tabela(empresa * 100 + int(filial or 0)).get(int(produto_cod))
    return item['meses'][0] if item else None


def historico(produto_cod: int, filial: int = 0, empresa: int = 1) -> dict:
    """Série dos últimos 12 meses fechados (mês a mês + média ponderada) para o detalhe do custo."""
    item = _tabela(empresa * 100 + int(filial or 0)).get(int(produto_cod))
    return item or {'meses': [], 'total': None}

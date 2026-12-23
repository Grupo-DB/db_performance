"""Leitura do SGA (Minerion) para o Comercial Agro. Só leitura: o app nunca grava no SGA.

Conexão, busca de cliente, preço de tabela e financeiro vêm de pedidosVenda.erp.
Levantado em 19/11/2026:

- Produto agro = ESTOQUE.ESTQGALM em regras.GRUPOS_AGRO. Cotação é em toneladas, então só
  entram os produtos vendidos em TN (granel, big bag); os ensacados (SC) ficam de fora.
- Toneladas do pedido = IPEDQUANT × ESTQPESO ÷ 1000 (ESTQPESO em kg por unidade; TN = 1000).
- Vendido = pedidos ativos (PEDSIT = 0, o único que gera nota) do ano, pelo PEDREP.
- Saldo a carregar = IPEDQUANT − IPEDQUANTDESP − IPEDQUANTCANC, só de pedido dos últimos
  12 meses (há saldo de 2024 nunca baixado); "carregando" = há carregamento pendente
  (NFSIT = 0, NFNUM < 0, como no painel de cargas) para o pedido.
"""
from __future__ import annotations

from datetime import date, timedelta

from django.core.cache import cache

from pedidosVenda import erp as base

from . import regras

CACHE_SEG = 300
SALDO_DIAS = 365
_AGRO = ','.join(str(g) for g in regras.GRUPOS_AGRO)
_TONS = "(I.IPEDQUANT * CASE WHEN E.ESTQPESO > 0 THEN E.ESTQPESO ELSE 1000 END / 1000.0)"
_SALDO_TONS = ("((I.IPEDQUANT - I.IPEDQUANTDESP - ISNULL(I.IPEDQUANTCANC, 0))"
               " * CASE WHEN E.ESTQPESO > 0 THEN E.ESTQPESO ELSE 1000 END / 1000.0)")


def _reps(repcods) -> str:
    r = base._inteiros(repcods)
    return ','.join(str(x) for x in r) if r else '-1'


def _filtro_reps(repcods) -> str:
    """`AND P.PEDREP IN (...)`, ou nada quando `repcods` é None = todos os representantes do SGA
    (14/12/2026: "Toda a equipe" do gestor/interno mostra o agro inteiro, como o BI)."""
    return '' if repcods is None else f'AND P.PEDREP IN ({_reps(repcods)})'


def _chave_reps(repcods) -> str:
    return 'todos' if repcods is None else _reps(repcods)


def _d(v: date) -> str:
    return v.strftime('%Y%m%d')  # o SQL Server do SGA recusa '2026-01-01' (erro 242)


# ── Produtos e preço padrão ─────────────────────────────────────────────────

def produtos(filial: int = 0, cliente: int | None = None) -> list[dict]:
    """Produtos agro vendidos em tonelada, com o preço padrão (tabela do SGA) na unidade."""
    catalogo = [p for p in base.catalogo(filial, cliente) if p.get('grupo_cod') in regras.GRUPOS_AGRO]
    itens = [p for p in catalogo if (p.get('unidade') or '').upper() in ('TN', 'TON', 'T')]
    # 16/12/2026: o preço padrão da cotação é R$ 90/t (regras.PRECO_PADRAO_T) em vez da tabela geral do SGA;
    # o preço próprio do cliente (PRECOCLIENTE dele) continua valendo. `preco_sga` guarda o da tabela.
    out = [{'cod': p['cod'], 'descricao': p['descricao'], 'unidade': p['unidade'],
            'preco_padrao': float(p['preco_tabela']) if p['preco_cliente'] else float(regras.PRECO_PADRAO_T),
            'preco_sga': float(p['preco_tabela']), 'preco_cliente': p['preco_cliente']} for p in itens]
    # Só o que NÃO tem tabela: os sacos de calcário/filler (25 kg) têm preço e ficam fora de propósito.
    com_tabela = {p['cod'] for p in catalogo}
    out += [p for p in _sem_tabela() if p['cod'] not in com_tabela]
    return out


def _sem_tabela() -> list[dict]:
    """Produtos agro SEM preço de tabela, mas vendidos nos últimos 12 meses.

    01/12/2026: a cal agrícola (grupo 1974, "Óxido" no BI: Cal Virgem e Cal Hidratada Big Bag)
    é vendida pela matriz em TN e não tem PRECOCLIENTE nenhum, então ficava fora da cotação.
    Entra com preco_padrao None: o vendedor digita o preço e a cotação vai sempre ao gestor
    (regras.precisa_aprovacao sem padrão = True). Fertilizantes sem venda continuam fora.
    Entra também o que não é TN (Cal Virgem SC 20 kg): a cotação segue em t e R$/t e o
    `peso_kg` da unidade (ESTQPESO) converte; o pedido é conferido em t pelo mesmo peso.
    Os ensacados de calcário têm tabela e continuam fora (decisão de 19/11).
    """
    chave = 'agro:produtos_sem_tabela'
    dados = cache.get(chave)
    if dados is not None:
        return dados
    linhas = base._limpar(base._rows(f"""
        SELECT E.ESTQCOD cod, E.ESTQNOME descricao, ESP.ESPSIGLA unidade, E.ESTQPESO peso_kg
        FROM ESTOQUE E JOIN ESPECIE ESP ON ESP.ESPCOD = E.ESTQESP
        WHERE E.ESTQGALM IN ({_AGRO}) AND ISNULL(E.ESTQBLOQ, 'N') <> 'S' AND E.ESTQPESO > 0
          AND EXISTS (SELECT 1 FROM ITEMPEDIDO I JOIN PEDIDO P ON P.PEDNUM = I.IPEDPED
                      WHERE I.IPEDESTQ = E.ESTQCOD AND P.PEDSIT = 0 AND P.PEDDATA >= :desde)
        ORDER BY E.ESTQGALM, E.ESTQNOME
    """, desde=_d(date.today() - timedelta(days=SALDO_DIAS))))
    dados = [{'cod': l['cod'], 'descricao': l['descricao'], 'unidade': l['unidade'], 'peso_kg': float(l['peso_kg']),
              'preco_padrao': None, 'preco_cliente': False} for l in linhas]
    cache.set(chave, dados, CACHE_SEG)
    return dados


def preco_padrao(produto: int, filial: int = 0, cliente: int | None = None) -> float | None:
    return base.precos_vigentes(filial, cliente, [int(produto)]).get(int(produto))


# ── Pedidos agro ────────────────────────────────────────────────────────────

_SQL_PEDIDOS = f"""
    SELECT G.*,
           CASE WHEN EXISTS (SELECT 1 FROM NOTAFISCAL N WHERE N.NFPED = G.pedido AND N.NFSIT = 0 AND N.NFNUM < 0
                               AND N.NFDATACHEGADA >= DATEADD(day, -30, GETDATE())) THEN 1 ELSE 0 END carregando
    FROM (
        SELECT P.PEDNUM pedido, P.PEDCLI cliente, C.CLINOME nome, P.PEDREP repcod, CAST(P.PEDDATA AS DATE) data,
               SUM({_TONS}) toneladas, SUM(I.IPEDQUANT * I.IPEDUNIT) valor, SUM({_SALDO_TONS}) saldo_t
        FROM PEDIDO P
        JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM
        JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ
        JOIN CLIENTE C ON C.CLICOD = P.PEDCLI
        WHERE P.PEDSIT = 0 AND E.ESTQGALM IN ({_AGRO}) {{filtro}}
          AND P.PEDDATA >= :desde AND P.PEDDATA < :ate
        GROUP BY P.PEDNUM, P.PEDCLI, C.CLINOME, P.PEDREP, CAST(P.PEDDATA AS DATE)
    ) G
"""


def pedidos(repcods, desde: date, ate: date) -> list[dict]:
    chave = f'comercialAgro:pedidos:{_chave_reps(repcods)}:{desde}:{ate}'
    linhas = cache.get(chave)
    if linhas is None:
        linhas = base._limpar(base._rows(_SQL_PEDIDOS.format(filtro=_filtro_reps(repcods)), desde=_d(desde), ate=_d(ate)))
        for l in linhas:
            l['toneladas'] = round(float(l['toneladas'] or 0), 2)
            l['valor'] = round(float(l['valor'] or 0), 2)
            l['saldo_t'] = round(max(0.0, float(l['saldo_t'] or 0)), 2)
            l['carregando'] = bool(l['carregando'])
        cache.set(chave, linhas, CACHE_SEG)
    return linhas


def vendas(repcods, ano: int, hoje: date | None = None, detalhe: bool = False) -> dict:
    """Minhas vendas no ano (safra = ano civil): vendido, valor, clientes, saldo a carregar.
    `detalhe` (só a tela de Vendas) junta mês a mês × ano anterior, principais clientes e produtos."""
    hoje = hoje or date.today()
    peds = pedidos(repcods, date(ano, 1, 1), date(ano + 1, 1, 1))
    # Carteira ativa = clientes com pedido agro do vendedor nos 24 meses até hoje.
    carteira = pedidos(repcods, hoje - timedelta(days=730), hoje + timedelta(days=1))
    toneladas = sum(p['toneladas'] for p in peds)
    valor = sum(p['valor'] for p in peds)
    atendidos = {p['cliente'] for p in peds}
    nomes = {p['cliente']: p['nome'] for p in carteira}
    ultima = {}
    for p in carteira:
        ultima[p['cliente']] = max(ultima.get(p['cliente'], p['data']), p['data'])
    sem_compra = sorted(({'cliente': c, 'nome': nomes[c], 'ultima_compra': ultima[c]}
                         for c in nomes if c not in atendidos), key=lambda x: x['ultima_compra'], reverse=True)
    # Saldo só de pedido dos últimos 12 meses: há pedido de 2024 com saldo nunca baixado no SGA.
    corte = hoje - timedelta(days=SALDO_DIAS)
    a_carregar = sorted((p for p in peds + carteira if p['saldo_t'] > 0.01 and p['data'] >= corte),
                        key=lambda p: (not p['carregando'], p['data']))
    vistos, saldo = set(), []
    for p in a_carregar:
        if p['pedido'] not in vistos:
            vistos.add(p['pedido'])
            saldo.append(p)
    out = {
        'ano': ano,
        'toneladas': round(toneladas, 1),
        'valor': round(valor, 2),
        'preco_medio_t': round(valor / toneladas, 2) if toneladas else None,
        'pedidos': len(peds),
        # 14/12/2026: pedido efetivado = já carregou tudo (sem saldo); o resto ainda tem o que carregar.
        'pedidos_efetivados': sum(1 for p in peds if p['saldo_t'] <= 0.01),
        'clientes_atendidos': len(atendidos),
        'carteira_ativa': len(nomes),
        'saldo_t': round(sum(p['saldo_t'] for p in saldo), 1),
        'a_carregar': saldo,
        'sem_compra': sem_compra,
    }
    if detalhe:
        out.update(_vendas_detalhe(repcods, ano, hoje, peds))
    return out


def carregado(repcods, ano: int, hoje: date | None = None) -> dict:
    """Toneladas CARREGADAS no ano pelas notas fiscais, com as regras do BI Comercial.

    14/12/2026, pedido do usuário: o "Vendido" desta tela conta pedido (pela data do pedido, inclusive o
    que ainda não saiu) e não batia com o BI, que conta carregamento. Este número é o do BI Comercial
    filtrado pelos REPCOD do vendedor: notas com a flag de carregamento, as naturezas que o BI deixa
    marcadas e TODOS os produtos do representante (`agro_t` separa o segmento Agronegócio do BI).
    Reaproveita a leitura e o cache do BI (a 1ª leitura do ano leva ~15 s).
    """
    from biComercial import comercial as bi
    hoje = hoje or date.today()
    desde, ate = date(ano, 1, 1), min(hoje, date(ano, 12, 31))
    reps = None if repcods is None else {int(r) for r in repcods}   # None = todos os representantes
    mensal = [{'mes': m, 'toneladas': 0.0} for m in range(1, 13)]
    vazio = {'ano': ano, 'desde': desde, 'ate': ate, 'toneladas': 0.0, 'agro_t': 0.0, 'valor': 0.0, 'valor_agro': 0.0, 'notas_agro': 0, 'bi': None,
             'notas': 0, 'mensal': mensal}
    if (reps is not None and not reps) or desde > ate:
        return vazio
    df = bi.ler_faturamento(desde, ate)
    if df.empty:
        return vazio
    nat = bi.naturezas_padrao(sorted(df.NATUREZA.unique()))
    d = df[df.NATUREZA.isin(nat)]
    if reps is not None:
        d = d[d.REP_COD.isin(reps)]
    car = d[d.CARR]
    # 14/12/2026 ("faça o mesmo que o BI aqui"): a página Vendas do BI com Segmento = Agronegócio, montada
    # pela MESMA função do BI (cards + segmento › representante › cliente com o valor de cada mês).
    ag = d[d.SEGMENTO == 'Agronegocio']
    m = bi.montar(ag, ag, desde, ate)
    painel_bi = {'totais': m['totais'], 'vendas': m['vendas'], 'meses': [x['mes'] for x in m['mensal']]}
    for mes, t in car.groupby(car.DATA.dt.month).TN.sum().items():
        mensal[int(mes) - 1]['toneladas'] = round(float(t), 1)
    return {
        **vazio,
        'toneladas': round(float(car.TN.sum()), 1),
        'agro_t': round(float(car[car.SEGMENTO == 'Agronegocio'].TN.sum()), 1),
        # "Vendas realizadas" do BI = valor de TODAS as notas (nas naturezas do BI); a flag FAT é o card
        # "Faturamento", bem menor (corrigido 14/12/2026: o efetivado saía R$ 3,35 mi em vez de R$ 15,17 mi).
        'valor': round(float(d.VALOR.sum()), 2),
        # Linha do representante DENTRO do segmento Agronegócio na tabela "Vendas realizadas" do BI
        # (Ildomar: R$ 14,92 mi × R$ 15,17 mi do card, que soma todos os segmentos). É o que a tela mostra.
        'valor_agro': round(float(d[d.SEGMENTO == 'Agronegocio'].VALOR.sum()), 2),
        'notas': int(car.NFCOD.nunique()),
        # 14/12/2026: a tela mostra o segmento Agronegócio (em "Toda a equipe" o total seria a empresa inteira)
        'notas_agro': int(car[car.SEGMENTO == 'Agronegocio'].NFCOD.nunique()),
        'bi': painel_bi,
    }


def _vendas_detalhe(repcods, ano: int, hoje: date, peds: list[dict]) -> dict:
    # 08/12/2026 — tela de Vendas modernizada: mês a mês × ano anterior, principais clientes e produtos.
    ant = pedidos(repcods, date(ano - 1, 1, 1), date(ano, 1, 1))
    mensal = [{'mes': m, 'toneladas': 0.0, 'valor': 0.0, 'anterior_t': 0.0} for m in range(1, 13)]
    for p in peds:
        mensal[p['data'].month - 1]['toneladas'] += p['toneladas']
        mensal[p['data'].month - 1]['valor'] += p['valor']
    for p in ant:
        mensal[p['data'].month - 1]['anterior_t'] += p['toneladas']
    for m in mensal:
        m['toneladas'], m['valor'], m['anterior_t'] = round(m['toneladas'], 1), round(m['valor'], 2), round(m['anterior_t'], 1)
    # Mesmo período do ano anterior: até o mesmo dia (ano corrente) ou o ano inteiro (ano fechado).
    if ano == hoje.year:
        try:
            limite = hoje.replace(year=ano - 1)
        except ValueError:  # 29/02
            limite = hoje.replace(year=ano - 1, day=28)
        ant_periodo = sum(p['toneladas'] for p in ant if p['data'] <= limite)
    else:
        ant_periodo = sum(p['toneladas'] for p in ant)
    por_cli: dict[int, dict] = {}
    for p in peds:
        c = por_cli.setdefault(p['cliente'], {'cliente': p['cliente'], 'nome': p['nome'], 'toneladas': 0.0, 'valor': 0.0, 'pedidos': 0})
        c['toneladas'] += p['toneladas']
        c['valor'] += p['valor']
        c['pedidos'] += 1
    clientes = sorted(por_cli.values(), key=lambda c: c['toneladas'], reverse=True)
    for c in clientes:
        c['toneladas'], c['valor'] = round(c['toneladas'], 1), round(c['valor'], 2)
    return {
        'mensal': mensal,
        'anterior_periodo_t': round(ant_periodo, 1),
        'anterior_total_t': round(sum(p['toneladas'] for p in ant), 1),
        'clientes': clientes[:15],
        'produtos': vendas_por_produto(repcods, ano),
    }


def vendas_por_produto(repcods, ano: int) -> list[dict]:
    """Toneladas, valor e preço médio por produto agro nos pedidos do vendedor no ano."""
    chave = f'comercialAgro:vendas_prod:{_chave_reps(repcods)}:{ano}'
    v = cache.get(chave)
    if v is None:
        linhas = base._limpar(base._rows(f"""
            SELECT E.ESTQCOD cod, E.ESTQNOME produto, SUM({_TONS}) toneladas, SUM(I.IPEDQUANT * I.IPEDUNIT) valor,
                   COUNT(DISTINCT P.PEDCLI) clientes
            FROM PEDIDO P
            JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM
            JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ
            WHERE P.PEDSIT = 0 AND E.ESTQGALM IN ({_AGRO}) {_filtro_reps(repcods)}
              AND P.PEDDATA >= :desde AND P.PEDDATA < :ate
            GROUP BY E.ESTQCOD, E.ESTQNOME
            ORDER BY SUM({_TONS}) DESC
        """, desde=_d(date(ano, 1, 1)), ate=_d(date(ano + 1, 1, 1))))
        v = []
        for l in linhas:
            t, val = float(l['toneladas'] or 0), float(l['valor'] or 0)
            v.append({'cod': int(l['cod']), 'produto': (l['produto'] or '').strip(), 'toneladas': round(t, 1),
                      'valor': round(val, 2), 'preco_medio_t': round(val / t, 2) if t else None, 'clientes': int(l['clientes'])})
        cache.set(chave, v, CACHE_SEG)
    return v


def media_preco(repcods, produto: int, ano: int) -> float | None:
    """Preço médio ponderado (R$/t) do produto nos pedidos do vendedor no ano."""
    chave = f'comercialAgro:media:{_reps(repcods)}:{int(produto)}:{ano}'
    v = cache.get(chave)
    if v is None:
        linhas = base._rows(f"""
            SELECT SUM(I.IPEDQUANT * I.IPEDUNIT) valor, SUM(I.IPEDQUANT) qt
            FROM PEDIDO P JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM
            WHERE P.PEDSIT = 0 AND P.PEDREP IN ({_reps(repcods)}) AND I.IPEDESTQ = :prod
              AND P.PEDDATA >= :desde AND P.PEDDATA < :ate
        """, prod=int(produto), desde=_d(date(ano, 1, 1)), ate=_d(date(ano + 1, 1, 1)))
        l = linhas[0] if linhas else {}
        v = round(float(l['valor']) / float(l['qt']), 2) if l.get('qt') else 0
        cache.set(chave, v, CACHE_SEG)
    return v or None


def historico_cliente(cliente: int, anos: int = 3, hoje: date | None = None) -> list[dict]:
    """Toneladas agro compradas por ano (pedidos ativos), do ano atual para trás."""
    hoje = hoje or date.today()
    linhas = base._rows(f"""
        SELECT YEAR(P.PEDDATA) ano, SUM({_TONS}) toneladas, SUM(I.IPEDQUANT * I.IPEDUNIT) valor
        FROM PEDIDO P JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ
        WHERE P.PEDSIT = 0 AND P.PEDCLI = :cli AND E.ESTQGALM IN ({_AGRO}) AND P.PEDDATA >= :desde
        GROUP BY YEAR(P.PEDDATA)
    """, cli=int(cliente), desde=_d(date(hoje.year - anos + 1, 1, 1)))
    por_ano = {int(l['ano']): l for l in linhas}
    return [{'ano': a, 'toneladas': round(float(por_ano[a]['toneladas']), 1) if a in por_ano else 0.0,
             'valor': round(float(por_ano[a]['valor']), 2) if a in por_ano else 0.0}
            for a in range(hoje.year, hoje.year - anos, -1)]


def cliente(cod: int) -> dict | None:
    c = base.detalhar_cliente(int(cod), [])
    if not c:
        return None
    return {'cod': c['cod'], 'nome': (c.get('nome') or '').strip(), 'fantasia': (c.get('fantasia') or '').strip(),
            'documento': c.get('documento') or '', 'cidade': c.get('cidade') or '',
            'celular': c.get('celular') or c.get('telefone') or '', 'repcod': c.get('repcod'),
            'vendedor_carteira': c.get('vendedor_carteira') or '', 'bloqueado': c.get('bloqueado', False)}


def buscar(texto: str, repcods) -> list[dict]:
    return base.buscar_clientes(texto, list(repcods), limite=20)


def financeiro(cod: int) -> dict:
    return base.situacao_financeira(int(cod))


# ── Conferência do pedido lançado ───────────────────────────────────────────

def pedido(numero: int) -> dict | None:
    """Pedido do SGA com os itens, para conferir com a cotação."""
    cab = base._limpar(base._rows("""
        SELECT P.PEDNUM numero, P.PEDCLI cliente, C.CLINOME nome, P.PEDREP repcod, CAST(P.PEDDATA AS DATE) data,
               P.PEDSIT situacao, P.PEDPGTOPRAZOST prazo_texto, P.PEDFIL filial
        FROM PEDIDO P JOIN CLIENTE C ON C.CLICOD = P.PEDCLI WHERE P.PEDNUM = :n
    """, n=int(numero)))
    if not cab:
        return None
    p = cab[0]
    p['prazo_texto'] = (p.get('prazo_texto') or '').strip()
    p['prazo'] = regras.prazo_em_dias(p['prazo_texto'])
    p['itens'] = base._limpar(base._rows(f"""
        SELECT I.IPEDESTQ produto, E.ESTQNOME descricao, {_TONS} toneladas,
               -- R$/t como a cotação: saco de 20 kg a R$ 15 = R$ 750/t (TN tem ESTQPESO 1000 → igual)
               I.IPEDUNIT * 1000.0 / CASE WHEN E.ESTQPESO > 0 THEN E.ESTQPESO ELSE 1000 END preco
        FROM ITEMPEDIDO I JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ WHERE I.IPEDPED = :n
    """, n=int(numero)))
    for i in p['itens']:
        i['toneladas'] = round(float(i['toneladas'] or 0), 2)
        i['preco'] = round(float(i['preco'] or 0), 2)
    return p


def pedidos_do_cliente(cliente: int, produto: int, desde: date) -> list[dict]:
    """Pedidos ativos (PEDSIT 0) do cliente com o produto, feitos a partir de `desde`.

    Para achar sozinho o pedido que o interno lançou para uma cotação confirmada.
    """
    linhas = base._limpar(base._rows(f"""
        SELECT P.PEDNUM numero, CAST(P.PEDDATA AS DATE) data, P.PEDPGTOPRAZOST prazo_texto,
               SUM({_TONS}) volume_t
        FROM PEDIDO P
        JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM
        JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ
        WHERE P.PEDCLI = :cli AND I.IPEDESTQ = :prod AND P.PEDSIT = 0 AND P.PEDDATA >= '{_d(desde)}'
        GROUP BY P.PEDNUM, P.PEDDATA, P.PEDPGTOPRAZOST
        ORDER BY P.PEDNUM
    """, cli=int(cliente), prod=int(produto)))
    for p in linhas:
        p['volume_t'] = round(float(p['volume_t'] or 0), 2)
        p['data'] = str(p['data'])[:10] if p.get('data') else None
        p['prazo_texto'] = (p.get('prazo_texto') or '').strip()
    return linhas


# ── Mercado por município (cruza com o IBGE pelo CIDADE.CIDCODIBGE do cliente) ──

def vendas_por_municipio(desde: date, ate: date, repcods=None) -> dict[int, dict]:
    """Toneladas agro e clientes por município IBGE (cidade do cadastro do cliente)."""
    filtro = f'AND P.PEDREP IN ({_reps(repcods)})' if repcods is not None else ''
    chave = f'comercialAgro:vendas_mun:{_reps(repcods) if repcods is not None else "todos"}:{desde}:{ate}'
    v = cache.get(chave)
    if v is None:
        linhas = base._rows(f"""
            SELECT CI.CIDCODIBGE ibge, COUNT(DISTINCT P.PEDCLI) clientes, SUM({_TONS}) toneladas,
                   SUM(I.IPEDQUANT * I.IPEDUNIT) valor
            FROM PEDIDO P
            JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM
            JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ
            JOIN CLIENTE C ON C.CLICOD = P.PEDCLI
            JOIN CIDADE CI ON CI.CIDCOD = C.CLICIDADE
            WHERE P.PEDSIT = 0 AND E.ESTQGALM IN ({_AGRO}) AND P.PEDDATA >= :desde AND P.PEDDATA < :ate
              AND CI.CIDCODIBGE > 0 {filtro}
            GROUP BY CI.CIDCODIBGE
        """, desde=_d(desde), ate=_d(ate))
        v = {int(l['ibge']): {'clientes': int(l['clientes']), 'toneladas': round(float(l['toneladas'] or 0), 1),
                              'valor': round(float(l['valor'] or 0), 2)} for l in linhas}
        cache.set(chave, v, CACHE_SEG)
    return v


def vendas_por_cliente(clientes: list[int], desde: date, ate: date, repcods=None) -> dict[int, dict]:
    """Toneladas agro de cada cliente no período, com o IBGE da cidade do cadastro (revenda/cooperativa)."""
    cods = sorted({int(c) for c in clientes if c})
    if not cods:
        return {}
    filtro = f'AND P.PEDREP IN ({_reps(repcods)})' if repcods is not None else ''
    linhas = base._rows(f"""
        SELECT P.PEDCLI cliente, MAX(CI.CIDCODIBGE) ibge, SUM({_TONS}) toneladas
        FROM PEDIDO P
        JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM
        JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ
        JOIN CLIENTE C ON C.CLICOD = P.PEDCLI
        JOIN CIDADE CI ON CI.CIDCOD = C.CLICIDADE
        WHERE P.PEDSIT = 0 AND E.ESTQGALM IN ({_AGRO}) AND P.PEDDATA >= :desde AND P.PEDDATA < :ate
          AND P.PEDCLI IN ({','.join(str(c) for c in cods)}) {filtro}
        GROUP BY P.PEDCLI
    """, desde=_d(desde), ate=_d(ate))
    return {int(l['cliente']): {'ibge': int(l['ibge'] or 0), 'toneladas': round(float(l['toneladas'] or 0), 1)} for l in linhas}


def vendas_mensais(desde: date, ate: date, repcods=None) -> list[dict]:
    """Toneladas agro por mês (para a sazonalidade da projeção)."""
    filtro = f'AND P.PEDREP IN ({_reps(repcods)})' if repcods is not None else ''
    chave = f'comercialAgro:vendas_mes:{_reps(repcods) if repcods is not None else "todos"}:{desde}:{ate}'
    v = cache.get(chave)
    if v is None:
        linhas = base._rows(f"""
            SELECT YEAR(P.PEDDATA) ano, MONTH(P.PEDDATA) mes, SUM({_TONS}) toneladas
            FROM PEDIDO P
            JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM
            JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ
            WHERE P.PEDSIT = 0 AND E.ESTQGALM IN ({_AGRO}) AND P.PEDDATA >= :desde AND P.PEDDATA < :ate {filtro}
            GROUP BY YEAR(P.PEDDATA), MONTH(P.PEDDATA)
            ORDER BY 1, 2
        """, desde=_d(desde), ate=_d(ate))
        v = [{'ano': int(l['ano']), 'mes': int(l['mes']), 'toneladas': round(float(l['toneladas'] or 0), 1)} for l in linhas]
        cache.set(chave, v, CACHE_SEG)
    return v


def clientes_do_municipio(ibge: int, desde: date, ate: date, repcods=None) -> list[dict]:
    """Quem comprou produto agro no município (cidade do cadastro do cliente) no período."""
    filtro = f'AND P.PEDREP IN ({_reps(repcods)})' if repcods is not None else ''
    linhas = base._limpar(base._rows(f"""
        SELECT C.CLICOD cliente, C.CLINOME nome, R.REPNOME vendedor, COUNT(DISTINCT P.PEDNUM) pedidos,
               SUM({_TONS}) toneladas, SUM(I.IPEDQUANT * I.IPEDUNIT) valor, MAX(CAST(P.PEDDATA AS DATE)) ultima
        FROM PEDIDO P
        JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM
        JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ
        JOIN CLIENTE C ON C.CLICOD = P.PEDCLI
        JOIN CIDADE CI ON CI.CIDCOD = C.CLICIDADE
        LEFT JOIN REPRESENTANTE R ON R.REPCOD = C.CLIREP
        WHERE P.PEDSIT = 0 AND E.ESTQGALM IN ({_AGRO}) AND P.PEDDATA >= :desde AND P.PEDDATA < :ate
          AND CI.CIDCODIBGE = :ibge {filtro}
        GROUP BY C.CLICOD, C.CLINOME, R.REPNOME
        ORDER BY SUM({_TONS}) DESC
    """, desde=_d(desde), ate=_d(ate), ibge=int(ibge)))
    for l in linhas:
        l['toneladas'] = round(float(l['toneladas'] or 0), 1)
        l['valor'] = round(float(l['valor'] or 0), 2)
        l['nome'] = (l['nome'] or '').strip()
        l['vendedor'] = (l['vendedor'] or '').strip()
    return linhas


def ultimas_compras(clientes) -> dict[int, date]:
    """Data do último pedido agro (qualquer época) de cada cliente: ativo × ex-cliente × nunca comprou."""
    cods = base._inteiros(clientes)
    if not cods:
        return {}
    linhas = base._rows(f"""
        SELECT P.PEDCLI c, MAX(CAST(P.PEDDATA AS DATE)) u
        FROM PEDIDO P JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ
        WHERE P.PEDSIT = 0 AND E.ESTQGALM IN ({_AGRO}) AND P.PEDCLI IN ({','.join(str(c) for c in cods)})
        GROUP BY P.PEDCLI
    """)
    return {int(l['c']): l['u'] for l in linhas if l['u']}


def compras_cliente(cliente: int) -> dict:
    """Histórico completo de compras do cliente (07/12/2026): todos os pedidos ativos, de qualquer
    época e produto, item a item, com o resumo por ano. `agro` marca o item dos grupos agro (o
    resto é construção civil, cal industrial…). Toneladas pelo ESTQPESO, como no resto do app;
    `saldo_t` é o que o pedido ainda tem a carregar — só em pedido de até SALDO_DIAS (há saldo antigo
    nunca baixado no SGA). Pedido com a data vazia do SGA (1899-12-30) fica de fora.

    22/12/2026: `local_*` é a propriedade de entrega do pedido — PEDIDO.PEDECLI aponta para
    ENDERECOCLIENTE (nome fantasia da fazenda, endereço, cidade, inscrição estadual); 0 é o endereço
    do cadastro do cliente. Produtor com várias propriedades tem um endereço por fazenda (ex.: cliente 18
    com 9), não um código de cliente por fazenda."""
    cidade = base._CIDADE_UF.format(col='COALESCE(EC.ECLICIDADE, C.CLICIDADE)')
    linhas = base._limpar(base._rows(f"""
        SELECT P.PEDNUM pedido, CAST(P.PEDDATA AS DATE) data, P.PEDFIL filial, R.REPNOME vendedor,
               COALESCE(EC.ECLICOD, 0) local_cod,
               COALESCE(NULLIF(LTRIM(RTRIM(EC.ECLINOMEFANT)), ''), EC.ECLIENDERECO, C.CLIENDERECO) local_nome,
               {cidade} local_cidade, COALESCE(NULLIF(LTRIM(RTRIM(EC.ECLIINSC)), ''), C.CLIIEPR) local_ie,
               E.ESTQNOME produto, ESP.ESPSIGLA unidade, I.IPEDQUANT quantidade, I.IPEDUNIT unitario,
               I.IPEDQUANT * I.IPEDUNIT valor, {_TONS} toneladas, {_SALDO_TONS} saldo_t,
               CASE WHEN E.ESTQGALM IN ({_AGRO}) THEN 1 ELSE 0 END agro
        FROM PEDIDO P
        JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM
        JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ
        LEFT JOIN ESPECIE ESP ON ESP.ESPCOD = E.ESTQESP
        LEFT JOIN REPRESENTANTE R ON R.REPCOD = P.PEDREP
        JOIN CLIENTE C ON C.CLICOD = P.PEDCLI
        LEFT JOIN ENDERECOCLIENTE EC ON EC.ECLICOD = P.PEDECLI AND P.PEDECLI > 0
        WHERE P.PEDSIT = 0 AND P.PEDCLI = :cli AND P.PEDDATA >= '1901-01-01'
        ORDER BY P.PEDDATA DESC, P.PEDNUM DESC
    """, cli=int(cliente)))
    corte = date.today() - timedelta(days=SALDO_DIAS)
    itens, anos = [], {}
    for l in linhas:
        item = {
            'pedido': int(l['pedido']), 'data': l['data'], 'filial': l.get('filial'),
            'vendedor': (l.get('vendedor') or '').strip(), 'produto': (l.get('produto') or '').strip(),
            'unidade': (l.get('unidade') or '').strip(), 'quantidade': round(float(l['quantidade'] or 0), 3),
            'unitario': round(float(l['unitario'] or 0), 2), 'valor': round(float(l['valor'] or 0), 2),
            'toneladas': round(float(l['toneladas'] or 0), 2),
            'saldo_t': round(max(0.0, float(l['saldo_t'] or 0)), 2) if l['data'] >= corte else 0.0,
            'agro': bool(l['agro']),
            'local_cod': int(l.get('local_cod') or 0),
            'local_nome': ' '.join(str(l.get('local_nome') or '').split()),
            'local_cidade': (l.get('local_cidade') or '').strip(),
            'local_ie': (l.get('local_ie') or '').strip(),
        }
        itens.append(item)
        a = anos.setdefault(item['data'].year, {'ano': item['data'].year, 'pedidos': set(), 'toneladas': 0.0,
                                                 'valor': 0.0, 'toneladas_agro': 0.0, 'valor_agro': 0.0})
        a['pedidos'].add(item['pedido'])
        a['toneladas'] += item['toneladas']
        a['valor'] += item['valor']
        if item['agro']:
            a['toneladas_agro'] += item['toneladas']
            a['valor_agro'] += item['valor']
    resumo = [{**a, 'pedidos': len(a['pedidos']), **{k: round(a[k], 2) for k in
               ('toneladas', 'valor', 'toneladas_agro', 'valor_agro')}}
              for a in sorted(anos.values(), key=lambda x: -x['ano'])]
    return {'cliente': int(cliente), 'itens': itens, 'anos': resumo,
            'primeira_compra': itens[-1]['data'] if itens else None,
            'ultima_compra': itens[0]['data'] if itens else None}


def carteira_offline(repcods) -> list[dict]:
    """16/12/2026: clientes da carteira (os mesmos do pedido offline) para achar o produtor sem internet.
    Só o que a busca do contato mostra: código, nome, fantasia, documento e cidade."""
    from pedidosVenda import offline as ped_off
    chave = f'agro:carteira-offline:{_chave_reps(repcods)}'
    em_cache = cache.get(chave)
    if em_cache is not None:
        return em_cache
    cods = ped_off.clientes_da_carteira(list(repcods or []))
    linhas: list[dict] = []
    cidade = base._CIDADE_UF.format(col='C.CLICIDADE')
    for i in range(0, len(cods), 900):
        lote = ','.join(str(int(c)) for c in cods[i:i + 900])
        linhas += base._limpar(base._rows(f"""
            SELECT C.CLICOD cod, C.CLINOME nome, C.CLINOMEFANT fantasia, C.CLICNPJCPF documento, {cidade} cidade,
                   C.CLIREP repcod, C.CLIBLOQVENDA bloqueado_venda, C.CLIBLOQTOTAL bloqueado_total
            FROM CLIENTE C WHERE C.CLICOD IN ({lote})
        """))
    reps = set(base._inteiros(repcods))
    for l in linhas:
        l['bloqueado'] = l.pop('bloqueado_venda') == 'S' or l.pop('bloqueado_total') == 'S'
        l['da_carteira'] = l.get('repcod') in reps
    cache.set(chave, linhas, 3600)
    return linhas


# ── Acompanhamento de pedidos (23/12/2026) ───────────────────────────────────
# Aba "Pedidos" do Comercial Agro: pedido a pedido do SGA (só os itens agro), com a situação de
# carregamento, as notas/carregamentos e o local de entrega. Levantado no SGA em 23/12/2026:
# PEDSIT 0 = ativo (o único que carrega e gera nota), 2 = cancelado; 1, 4, 5 e 6 nunca têm despacho
# nem nota (significado não documentado → "não efetivado"). PEDBLOQ 'S' = bloqueado. PEDFIL é sempre 0
# no agro; PEDDATAPREV, PEDCULT e PEDPGTOFOBCIF vêm vazios (não servem de filtro).
# NOTAFISCAL: NFSIT 1 = emitida, 2 = cancelada, 0 com NFNUM < 0 = carregamento ainda não faturado.

SITUACAO_PEDIDO = {0: 'ativo', 2: 'cancelado'}


def _status_pedido(p: dict) -> str:
    if p['situacao'] == 'cancelado':
        return 'cancelado'
    if p['situacao'] != 'ativo':
        return 'nao_efetivado'
    if p['saldo_t'] <= 0.01:
        return 'concluido'
    if p['carregamentos_pendentes']:
        return 'carregando'
    return 'parcial' if p['carregado_t'] > 0.01 else 'aberto'


def acompanhamento_pedidos(repcods, desde: date, ate: date, abertos: bool = False, hoje: date | None = None) -> list[dict]:
    """Pedidos agro do período (pela data do pedido), item a item e com as notas.

    `abertos`: ignora o período e traz os pedidos ativos com saldo a carregar dos últimos SALDO_DIAS
    (o saldo de pedido mais antigo que isso nunca foi baixado no SGA e não é saldo de verdade)."""
    hoje = hoje or date.today()
    if abertos:
        desde, ate = hoje - timedelta(days=SALDO_DIAS), hoje + timedelta(days=1)
    chave = f'comercialAgro:acomp:{_chave_reps(repcods)}:{desde}:{ate}:{int(abertos)}'
    em_cache = cache.get(chave)
    if em_cache is not None:
        return em_cache
    filtro = _filtro_reps(repcods)
    peso = "CASE WHEN E.ESTQPESO > 0 THEN E.ESTQPESO ELSE 1000 END"
    sit = 'AND P.PEDSIT = 0' if abertos else ''
    cidade = base._CIDADE_UF.format(col='COALESCE(EC.ECLICIDADE, C.CLICIDADE)')
    cidade_cli = base._CIDADE_UF.format(col='C.CLICIDADE')
    onde = f"""E.ESTQGALM IN ({_AGRO}) {filtro} {sit}
          AND P.PEDDATA >= :desde AND P.PEDDATA < :ate"""
    linhas = base._limpar(base._rows(f"""
        SELECT P.PEDNUM pedido, CAST(P.PEDDATA AS DATE) data, P.PEDSIT sit, P.PEDBLOQ bloq,
               P.PEDREP repcod, R.REPNOME vendedor, P.PEDCLI cliente, C.CLINOME nome, C.CLINOMEFANT fantasia,
               C.CLICNPJCPF documento, {cidade_cli} cidade_cliente,
               COALESCE(EC.ECLICOD, 0) local_cod,
               COALESCE(NULLIF(LTRIM(RTRIM(EC.ECLINOMEFANT)), ''), EC.ECLIENDERECO, C.CLIENDERECO) local_nome,
               {cidade} local_cidade,
               P.PEDPGTOPRAZOST prazo_texto, CAST(P.PEDOBS AS varchar(600)) obs, P.PEDRESPFRETE resp_frete,
               I.IPEDNUM seq, I.IPEDESTQ produto, E.ESTQNOME descricao, ESP.ESPSIGLA unidade,
               {_TONS} toneladas, I.IPEDQUANT * I.IPEDUNIT valor, {_SALDO_TONS} saldo_t,
               (I.IPEDQUANTDESP * {peso} / 1000.0) carregado_t,
               (ISNULL(I.IPEDQUANTCANC, 0) * {peso} / 1000.0) cancelado_t,
               I.IPEDUNIT * 1000.0 / {peso} preco_t, I.IPEDTABPRECO tabela, I.IPEDDIFTABPRECO dif_tabela
        FROM PEDIDO P
        JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM
        JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ
        LEFT JOIN ESPECIE ESP ON ESP.ESPCOD = E.ESTQESP
        JOIN CLIENTE C ON C.CLICOD = P.PEDCLI
        LEFT JOIN REPRESENTANTE R ON R.REPCOD = P.PEDREP
        LEFT JOIN ENDERECOCLIENTE EC ON EC.ECLICOD = P.PEDECLI AND P.PEDECLI > 0
        WHERE {onde}
        ORDER BY P.PEDDATA DESC, P.PEDNUM DESC, I.IPEDNUM
    """, desde=_d(desde), ate=_d(ate)))
    notas = base._limpar(base._rows(f"""
        SELECT N.NFPED pedido, N.NFCOD cod, N.NFNUM num, N.NFSIT sit, N.NFDATA emitida, CAST(N.NFDATACHEGADA AS DATE) criado,
               LTRIM(RTRIM(ISNULL(N.NFPLACA, ''))) placa, M.MOTNOME motorista, N.NFPESOTOT peso, N.NFTOTAL total,
               X.natureza, X.flag, X.nop
        FROM NOTAFISCAL N
        LEFT JOIN MOTORISTA M ON M.MOTCOD = N.NFMOT AND N.NFMOT > 0
        -- Natureza da nota pelo 1º item (mesma regra do BI Comercial: flag 1 = faturamento, flag 2 = carregamento).
        OUTER APPLY (SELECT TOP 1 NO.NOPNOME natureza, NO.NOPFLAGNF flag, NO.NOPCOD nop FROM ITEMNOTAFISCAL INF
                     JOIN NATUREZAOPERACAO NO ON NO.NOPCOD = INF.INFNOP WHERE INF.INFNFCOD = N.NFCOD ORDER BY INF.INFQUANT DESC) X
        WHERE N.NFPED IN (SELECT DISTINCT P.PEDNUM FROM PEDIDO P JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM
                          JOIN ESTOQUE E ON E.ESTQCOD = I.IPEDESTQ WHERE {onde})
          AND (N.NFSIT = 1 OR (N.NFSIT = 0 AND N.NFNUM < 0 AND N.NFDATACHEGADA >= :recente))
        ORDER BY N.NFDATA, N.NFCOD
    """, desde=_d(desde), ate=_d(ate), recente=_d(hoje - timedelta(days=30))))
    por_pedido: dict[int, list] = {}
    for n in notas:
        pendente = n['sit'] == 0
        flag = str(n.get('flag') or '')
        fat = flag[:1] == 'S' and flag[24:25] != 'S'
        carr = flag[1:2] == 'S' and n.get('nop') != 2
        por_pedido.setdefault(int(n['pedido']), []).append({
            'natureza': ' '.join(str(n.get('natureza') or '').split()).title(),
            # faturamento = nota que fatura (venda futura fatura tudo antes); carregamento = saiu produto
            'faturamento': fat, 'carregou': carr,
            'num': abs(int(n['num'] or 0)), 'carregamento': pendente,
            'data': n['criado'] if pendente else n['emitida'],
            'placa': n.get('placa') or '', 'motorista': ' '.join(str(n.get('motorista') or '').split()),
            'peso': round(float(n['peso'] or 0), 3), 'total': round(float(n['total'] or 0), 2),
        })
    corte = hoje - timedelta(days=SALDO_DIAS)
    pedidos_d: dict[int, dict] = {}
    for l in linhas:
        num = int(l['pedido'])
        p = pedidos_d.get(num)
        if p is None:
            prazo_txt = (l.get('prazo_texto') or '').strip()
            ns = por_pedido.get(num, [])
            p = pedidos_d[num] = {
                'pedido': num, 'data': l['data'], 'situacao': SITUACAO_PEDIDO.get(l['sit'], 'outro'),
                'situacao_cod': l['sit'], 'bloqueado': (l.get('bloq') or '').strip().upper() == 'S',
                'repcod': l.get('repcod'), 'vendedor': ' '.join(str(l.get('vendedor') or '').split()),
                'cliente': int(l['cliente']), 'nome': ' '.join(str(l.get('nome') or '').split()),
                'fantasia': ' '.join(str(l.get('fantasia') or '').split()), 'documento': (l.get('documento') or '').strip(),
                'cidade_cliente': (l.get('cidade_cliente') or '').strip(),
                'local_cod': int(l.get('local_cod') or 0), 'local_nome': ' '.join(str(l.get('local_nome') or '').split()),
                'local_cidade': (l.get('local_cidade') or '').strip(),
                'prazo_texto': prazo_txt, 'prazo': regras.prazo_em_dias(prazo_txt),
                'obs': ' '.join(str(l.get('obs') or '').split()),
                'toneladas': 0.0, 'valor': 0.0, 'saldo_t': 0.0, 'carregado_t': 0.0, 'cancelado_t': 0.0,
                'saldo_antigo': l['data'] < corte, 'itens': [],
                'notas': [n for n in ns if not n['carregamento']],
                'carregamentos_pendentes': [n for n in ns if n['carregamento']],
            }
        saldo = max(0.0, float(l['saldo_t'] or 0)) if p['situacao'] == 'ativo' else 0.0
        item = {
            'seq': l.get('seq'), 'produto': l.get('produto'), 'descricao': (l.get('descricao') or '').strip(),
            'unidade': (l.get('unidade') or '').strip(),
            'toneladas': round(float(l['toneladas'] or 0), 2), 'valor': round(float(l['valor'] or 0), 2),
            'saldo_t': round(saldo, 2), 'carregado_t': round(float(l['carregado_t'] or 0), 2),
            'cancelado_t': round(float(l['cancelado_t'] or 0), 2), 'preco_t': round(float(l['preco_t'] or 0), 2),
            'tabela': (l.get('tabela') or '').strip().upper() == 'S',
            'dif_tabela': round(float(l['dif_tabela'] or 0), 2),
        }
        p['itens'].append(item)
        for k in ('toneladas', 'valor', 'saldo_t', 'carregado_t', 'cancelado_t'):
            p[k] += item[k]
    out = []
    for p in pedidos_d.values():
        for k in ('toneladas', 'saldo_t', 'carregado_t', 'cancelado_t'):
            p[k] = round(p[k], 2)
        p['valor'] = round(p['valor'], 2)
        p['preco_medio_t'] = round(p['valor'] / p['toneladas'], 2) if p['toneladas'] else None
        p['pct_carregado'] = round(min(100.0, 100 * p['carregado_t'] / p['toneladas']), 1) if p['toneladas'] else 0.0
        p['status'] = _status_pedido(p)
        # Sobra de balança: carregou quase tudo e ficou um resto pequeno (até 1 t ou 3% do pedido).
        p['residuo'] = p['status'] == 'parcial' and p['saldo_t'] <= max(1.0, 0.03 * p['toneladas'])
        datas = [n['data'] for n in p['notas'] if n['data']]
        p['ultima_nota'] = max(datas) if datas else None
        p['dias'] = (hoje - p['data']).days
        # Venda futura: nota de Simples Faturamento (fatura sem sair produto) e o produto vai por remessa.
        p['venda_futura'] = any(n['faturamento'] and not n['carregou'] for n in p['notas'])
        p['produtos'] = sorted({i['descricao'] for i in p['itens']})
        if abertos and p['status'] not in ('aberto', 'parcial', 'carregando'):
            continue
        out.append(p)
    cache.set(chave, out, 120)
    return out

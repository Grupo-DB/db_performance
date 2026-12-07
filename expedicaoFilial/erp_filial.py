"""
Leituras do SGA para a expedição da filial (só leitura, levantado em 02/12/2026).

- **Pedido da filial**: `PEDIDO.PEDFIL` = filial (1 = F07 – CD MPA), `PEDSIT = 0`
  ativo (2 = cancelado). Saldo do item = IPEDQUANT − IPEDQUANTDESP − IPEDQUANTCANC;
  IPEDPESOTOT em kg (do item inteiro).
- **Transferência para a filial**: nota emitida (`NFSIT = 1`) para o cliente 2
  ("DB POA") com CFOP de transferência: 5151 da matriz (NFFIL 0) e 6151 da UP
  ATM (NFFIL 3). Conferido com a aba ESTOQUE da planilha: o que sai num dia
  chega no seguinte. Itens em ITEMNOTAFISCAL por `INFNFCOD = NFCOD` (o INFNF é
  o NFNUM). A ATM usa códigos de produto PRÓPRIOS (FIN PÓ INT = 11658 lá, 26 na
  MPA), por isso o produto da filial guarda vários códigos.
- **Venda faturada**: mesmo filtro de venda válida da Carteira/Comissões.
- **Carga composta**: CARGAFRAC (CARFDESC "SAO LEOP - WILLIAN - 24/11") ← o
  nº da coluna "CARGA" das abas MATRIZ e CARREGAMENTO.
"""
from collections import defaultdict
from datetime import date, datetime, timedelta

from pedidosVenda import erp

CFOPS_TRANSFERENCIA = (5151, 5152, 6151, 6152)

_CIDADE = """(SELECT CI.CIDNOME FROM CIDADE CI
              WHERE CI.CIDCOD = CASE WHEN ISNULL(E.ECLICIDADE, 0) > 0 THEN E.ECLICIDADE ELSE C.CLICIDADE END)"""


def _lista(valores) -> str:
    return ','.join(str(v) for v in (erp._inteiros(valores) or [-1]))


def _data(valor):
    if isinstance(valor, datetime):
        valor = valor.date()
    if isinstance(valor, date):
        return None if valor <= erp.DATA_VAZIA else valor.isoformat()
    return valor or None


def _nome_cliente(fantasia, nome) -> str:
    return (fantasia or '').strip() or (nome or '').strip()


# ── Pedidos da filial ───────────────────────────────────────────────────────

def pedidos_abertos(filial: int, dias: int = 150) -> list[dict]:
    """Pedidos ativos da filial com saldo a despachar, já com os itens do saldo."""
    linhas = erp._rows(f"""
        SELECT P.PEDNUM pedido, P.PEDDATA data, P.PEDCLI cliente_cod, C.CLINOME razao, C.CLINOMEFANT fantasia,
               {_CIDADE} cidade, P.PEDREP repcod, R.REPNOME vendedor,
               I.IPEDESTQ cod, ES.ESTQNOME descricao,
               I.IPEDQUANT - I.IPEDQUANTDESP - ISNULL(I.IPEDQUANTCANC, 0) saldo,
               CASE WHEN I.IPEDQUANT > 0
                    THEN I.IPEDPESOTOT * (I.IPEDQUANT - I.IPEDQUANTDESP - ISNULL(I.IPEDQUANTCANC, 0)) / I.IPEDQUANT
                    ELSE 0 END peso_kg,
               I.IPEDQUANTDESP despachado
        FROM PEDIDO P
        JOIN ITEMPEDIDO I ON I.IPEDPED = P.PEDNUM
        JOIN ESTOQUE ES ON ES.ESTQCOD = I.IPEDESTQ
        JOIN CLIENTE C ON C.CLICOD = P.PEDCLI
        LEFT JOIN ENDERECOCLIENTE E ON E.ECLICLI = P.PEDCLI AND E.ECLICOD = P.PEDECLI AND P.PEDECLI > 0
        LEFT JOIN REPRESENTANTE R ON R.REPCOD = P.PEDREP
        WHERE P.PEDSIT = 0 AND P.PEDEMP = :emp AND P.PEDFIL = :fil AND P.PEDDATA >= :desde
          AND I.IPEDQUANT - I.IPEDQUANTDESP - ISNULL(I.IPEDQUANTCANC, 0) > 0.001
        ORDER BY P.PEDNUM, I.IPEDESTQ
    """, emp=erp.EMPRESA, fil=int(filial), desde=date.today() - timedelta(days=int(dias)))
    pedidos: dict[int, dict] = {}
    for l in linhas:
        p = pedidos.get(l['pedido'])
        if p is None:
            p = pedidos[l['pedido']] = {
                'pedido': l['pedido'],
                'data': _data(l['data']),
                'cliente_cod': l['cliente_cod'],
                'cliente': _nome_cliente(l['fantasia'], l['razao']),
                'cidade': (l['cidade'] or '').strip(),
                'repcod': l['repcod'],
                'vendedor': (l['vendedor'] or '').strip(),
                'parcial': False,
                'itens': [],
            }
        p['parcial'] = p['parcial'] or float(l['despachado'] or 0) > 0
        p['itens'].append({
            'cod': l['cod'],
            'descricao': (l['descricao'] or '').strip(),
            'quantidade': round(float(l['saldo'] or 0), 3),
            'peso_kg': round(float(l['peso_kg'] or 0), 3),
        })
    return list(pedidos.values())


def situacao_pedidos(numeros: list[int]) -> dict[int, dict]:
    """Situação no SGA de pedidos que saíram da lista de abertos: cancelado, despachado, notas."""
    nums = erp._inteiros(numeros)
    if not nums:
        return {}
    saida: dict[int, dict] = {}
    for lote in range(0, len(nums), 500):
        parte = nums[lote:lote + 500]
        for l in erp._rows(f"""
            SELECT P.PEDNUM pedido, P.PEDSIT sit,
                   (SELECT SUM(I.IPEDQUANT - I.IPEDQUANTDESP - ISNULL(I.IPEDQUANTCANC, 0))
                      FROM ITEMPEDIDO I WHERE I.IPEDPED = P.PEDNUM) saldo
            FROM PEDIDO P WHERE P.PEDNUM IN ({_lista(parte)})
        """):
            saida[l['pedido']] = {'sit': l['sit'], 'saldo': float(l['saldo'] or 0) > 0.001, 'notas': [], 'faturado_em': None}
        for l in erp._rows(f"""
            SELECT N.NFPED pedido, N.NFNUM num, N.NFDATA data
            FROM NOTAFISCAL N
            WHERE N.NFEMP = :emp AND N.NFSIT = 1 AND N.NFPED IN ({_lista(parte)})
            ORDER BY N.NFDATA
        """, emp=erp.EMPRESA):
            s = saida.get(l['pedido'])
            if s is not None:
                s['notas'].append(l['num'])
                s['faturado_em'] = _data(l['data'])
    return saida


def notas_dos_pedidos(numeros: list[int]) -> dict[int, list[dict]]:
    """Notas emitidas por pedido (para mostrar "faturado no SGA" ao lado da programação)."""
    nums = erp._inteiros(numeros)
    if not nums:
        return {}
    saida: dict[int, list[dict]] = defaultdict(list)
    for lote in range(0, len(nums), 500):
        for l in erp._rows(f"""
            SELECT N.NFPED pedido, N.NFNUM num, N.NFDATA data
            FROM NOTAFISCAL N
            WHERE N.NFEMP = :emp AND N.NFSIT = 1 AND N.NFPED IN ({_lista(nums[lote:lote + 500])})
        """, emp=erp.EMPRESA):
            saida[l['pedido']].append({'numero': l['num'], 'data': _data(l['data'])})
    return dict(saida)


# ── Transferências ──────────────────────────────────────────────────────────

def transferencias(filial: int, cliente_destino: int, desde: date) -> list[dict]:
    """Notas de transferência para a filial (de outra unidade), com itens e a carga."""
    linhas = erp._rows(f"""
        SELECT N.NFCOD nota, N.NFNUM numero, N.NFDATA data, N.NFFIL origem, N.NFCFOP cfop,
               F.CARFDESC carga, I.INFESTQ cod, ES.ESTQNOME descricao, I.INFQUANT quantidade
        FROM NOTAFISCAL N
        JOIN ITEMNOTAFISCAL I ON I.INFNFCOD = N.NFCOD
        JOIN ESTOQUE ES ON ES.ESTQCOD = I.INFESTQ
        LEFT JOIN ITEMCARGAFRAC IC ON IC.ICARFNFCOD = N.NFCOD
        LEFT JOIN CARGAFRAC F ON F.CARFCOD = IC.ICARFCARF
        WHERE N.NFEMP = :emp AND N.NFSIT = 1 AND N.NFCLI = :cli AND N.NFFIL <> :fil
          AND N.NFCFOP IN ({_lista(CFOPS_TRANSFERENCIA)}) AND N.NFDATA >= :desde
        ORDER BY N.NFDATA DESC, N.NFCOD
    """, emp=erp.EMPRESA, cli=int(cliente_destino), fil=int(filial), desde=desde)
    notas: dict[int, dict] = {}
    for l in linhas:
        n = notas.get(l['nota'])
        if n is None:
            n = notas[l['nota']] = {
                'nota': l['nota'], 'numero': l['numero'], 'data': _data(l['data']),
                'origem': l['origem'], 'cfop': l['cfop'], 'carga': (l['carga'] or '').strip(), 'itens': [],
            }
        n['itens'].append({'cod': l['cod'], 'descricao': (l['descricao'] or '').strip(),
                           'quantidade': round(float(l['quantidade'] or 0), 3)})
    return list(notas.values())


# ── Estoque, nomes e venda ──────────────────────────────────────────────────

def estoque_sga(filial: int) -> dict[int, float]:
    """Saldo físico do SGA por código (só para comparar com o controle da filial)."""
    return {cod: d['fisico'] for cod, d in erp.estoque(filial).items()}


def nomes_produtos(cods: list[int]) -> dict[int, str]:
    nums = erp._inteiros(cods)
    if not nums:
        return {}
    return {l['cod']: (l['nome'] or '').strip()
            for l in erp._rows(f"SELECT ESTQCOD cod, ESTQNOME nome FROM ESTOQUE WHERE ESTQCOD IN ({_lista(nums)})")}


def buscar_produtos(busca: str) -> list[dict]:
    termo = f"%{(busca or '').strip().upper()}%"
    filtro = 'ESTQNOME LIKE :t'
    params = {'t': termo}
    if (busca or '').strip().isdigit():
        filtro = '(ESTQNOME LIKE :t OR ESTQCOD = :c)'
        params['c'] = int(busca.strip())
    return [{'cod': l['cod'], 'nome': (l['nome'] or '').strip()} for l in erp._rows(
        f"SELECT TOP 30 ESTQCOD cod, ESTQNOME nome FROM ESTOQUE WHERE {filtro} ORDER BY ESTQNOME", **params)]


def vendas_por_dia(filial: int, desde: date) -> list[dict]:
    """Quantidade faturada por código e dia na filial (venda válida, como na Carteira)."""
    linhas = erp._rows("""
        SELECT INF.INFESTQ cod, CAST(NF.NFDATA AS DATE) data, SUM(INF.INFQUANT) quantidade
        FROM NOTAFISCAL NF
        JOIN ITEMNOTAFISCAL INF ON INF.INFNFCOD = NF.NFCOD
        JOIN NATUREZAOPERACAO N ON N.NOPCOD = INF.INFNOP
        JOIN ESTOQUE E ON E.ESTQCOD = INF.INFESTQ
        JOIN GRUPOALMOXARIFADO G ON G.GALMCOD = E.ESTQGALM
        WHERE NF.NFEMP = :emp AND NF.NFFIL = :fil AND NF.NFSIT = 1 AND G.GALMPRODVENDA = 'S'
          AND SUBSTRING(N.NOPFLAGNF, 1, 1) = 'S' AND SUBSTRING(N.NOPFLAGNF, 25, 1) = 'N'
          AND NF.NFSNF NOT IN (8) AND NF.NFDATA >= :desde
        GROUP BY INF.INFESTQ, CAST(NF.NFDATA AS DATE)
    """, emp=erp.EMPRESA, fil=int(filial), desde=desde)
    return [{'cod': l['cod'], 'data': _data(l['data']), 'quantidade': float(l['quantidade'] or 0)} for l in linhas]


# ── Matriz: pedidos da equipe e cargas ──────────────────────────────────────

def pedidos_matriz(repcods: list[int], desde: date) -> list[dict]:
    """
    Pedidos da equipe que saem pela matriz (aba MATRIZ). Situação como a
    planilha usa: ABERTO, EM CARREGAMENTO (carregamento pendente ou carga
    composta aberta), CARREGADO (nota emitida e sem saldo), CANCELADO.
    """
    if not erp._inteiros(repcods):
        return []
    linhas = erp._rows(f"""
        SELECT P.PEDNUM pedido, P.PEDDATA data, P.PEDSIT sit, P.PEDCLI cliente_cod, C.CLINOME razao,
               C.CLINOMEFANT fantasia, {_CIDADE} cidade, P.PEDREP repcod, R.REPNOME vendedor,
               (SELECT SUM(I.IPEDPESOTOT) FROM ITEMPEDIDO I WHERE I.IPEDPED = P.PEDNUM) peso_kg,
               (SELECT SUM(I.IPEDQUANT - I.IPEDQUANTDESP - ISNULL(I.IPEDQUANTCANC, 0))
                  FROM ITEMPEDIDO I WHERE I.IPEDPED = P.PEDNUM) saldo,
               (SELECT SUM(I.IPEDQUANTDESP) FROM ITEMPEDIDO I WHERE I.IPEDPED = P.PEDNUM) despachado
        FROM PEDIDO P
        JOIN CLIENTE C ON C.CLICOD = P.PEDCLI
        LEFT JOIN ENDERECOCLIENTE E ON E.ECLICLI = P.PEDCLI AND E.ECLICOD = P.PEDECLI AND P.PEDECLI > 0
        LEFT JOIN REPRESENTANTE R ON R.REPCOD = P.PEDREP
        WHERE P.PEDEMP = :emp AND P.PEDFIL = 0 AND P.PEDDATA >= :desde
          AND P.PEDREP IN ({_lista(repcods)}) AND P.PEDSIT IN (0, 2)
        ORDER BY P.PEDNUM
    """, emp=erp.EMPRESA, desde=desde)
    pedidos = {l['pedido']: l for l in linhas}
    notas: dict[int, list[dict]] = defaultdict(list)
    nums = list(pedidos)
    for lote in range(0, len(nums), 500):
        for n in erp._rows(f"""
            SELECT N.NFPED pedido, N.NFSIT sit, N.NFNUM num, N.NFDATA data, N.NFDATACHEGADA criado,
                   F.CARFCOD carga, F.CARFDESC carga_desc, F.CARFSIT carga_sit
            FROM NOTAFISCAL N
            LEFT JOIN ITEMCARGAFRAC IC ON IC.ICARFNFCOD = N.NFCOD
            LEFT JOIN CARGAFRAC F ON F.CARFCOD = IC.ICARFCARF
            WHERE N.NFEMP = :emp AND N.NFPED IN ({_lista(nums[lote:lote + 500])})
              AND (N.NFSIT = 1 OR (N.NFSIT = 0 AND N.NFNUM < 0))
        """, emp=erp.EMPRESA):
            notas[n['pedido']].append(n)
    saida = []
    for num, l in pedidos.items():
        ns = notas.get(num, [])
        pendente = [n for n in ns if n['sit'] == 0]
        emitidas = [n for n in ns if n['sit'] == 1]
        saldo = float(l['saldo'] or 0) > 0.001
        if l['sit'] == 2:
            situacao = 'CANCELADO'
        elif not saldo and emitidas:
            situacao = 'CARREGADO'
        elif pendente:
            situacao = 'EM_CARREGAMENTO'
        else:
            situacao = 'ABERTO'
        com_carga = [n for n in ns if n['carga']]
        ultima = com_carga[-1] if com_carga else None
        saida.append({
            'pedido': num,
            'data': _data(l['data']),
            'cliente_cod': l['cliente_cod'],
            'cliente': _nome_cliente(l['fantasia'], l['razao']),
            'cidade': (l['cidade'] or '').strip(),
            'repcod': l['repcod'],
            'vendedor': (l['vendedor'] or '').strip(),
            'peso_t': round(float(l['peso_kg'] or 0) / 1000, 3),
            'situacao': situacao,
            'parcial': saldo and float(l['despachado'] or 0) > 0,
            'carga': ultima['carga'] if ultima else None,
            'carga_desc': (ultima['carga_desc'] or '').strip() if ultima else '',
            'carregamento': abs(pendente[-1]['num']) if pendente else None,
            'notas': [n['num'] for n in emitidas],
            'faturado_em': _data(emitidas[-1]['data']) if emitidas else None,
        })
    return saida


def cargas_periodo(inicio: date, fim: date, repcods: list[int], cliente_destino: int, todas: bool = False) -> list[dict]:
    """
    Cargas compostas da matriz no período (aba CARREGAMENTO): descrição,
    motorista, clientes e peso. Por padrão só as que levam pedido da equipe ou
    transferência para a filial.
    """
    linhas = erp._rows("""
        SELECT F.CARFCOD carga, F.CARFDESC descricao, F.CARFDATA data, F.CARFSIT sit, M.MOTNOME motorista,
               N.NFCOD nota, N.NFSIT nf_sit, N.NFCLI cliente_cod, C.CLINOME razao, C.CLINOMEFANT fantasia,
               N.NFREP repcod, N.NFPESOTOT peso, N.NFFIL filial,
               (SELECT SUM(I.INFQUANT) FROM ITEMNOTAFISCAL I WHERE I.INFNFCOD = N.NFCOD) volumes
        FROM CARGAFRAC F
        LEFT JOIN MOTORISTA M ON M.MOTCOD = F.CARFMOT AND F.CARFMOT > 0
        JOIN ITEMCARGAFRAC IC ON IC.ICARFCARF = F.CARFCOD
        JOIN NOTAFISCAL N ON N.NFCOD = IC.ICARFNFCOD
        JOIN CLIENTE C ON C.CLICOD = N.NFCLI
        WHERE F.CARFDATA >= :ini AND F.CARFDATA < :fim AND N.NFEMP = :emp AND N.NFFIL = 0
          AND (N.NFSIT = 1 OR (N.NFSIT = 0 AND N.NFNUM < 0))
        ORDER BY F.CARFDATA, F.CARFCOD
    """, emp=erp.EMPRESA, ini=inicio, fim=fim + timedelta(days=1))
    reps = set(erp._inteiros(repcods))
    cargas: dict[int, dict] = {}
    for l in linhas:
        c = cargas.get(l['carga'])
        if c is None:
            c = cargas[l['carga']] = {
                'carga': l['carga'], 'descricao': (l['descricao'] or '').strip(), 'data': _data(l['data']),
                'encerrada': l['sit'] == 1, 'motorista': (l['motorista'] or '').strip(),
                'clientes': [], 'peso_t': 0.0, 'volumes': 0.0, 'transferencia': False, 'da_equipe': False,
                'faturada': True,
            }
        nome = _nome_cliente(l['fantasia'], l['razao'])
        if l['cliente_cod'] == cliente_destino:
            c['transferencia'] = True
        elif nome not in c['clientes']:
            c['clientes'].append(nome)
        c['da_equipe'] = c['da_equipe'] or l['repcod'] in reps
        c['peso_t'] = round(c['peso_t'] + float(l['peso'] or 0), 3)
        c['volumes'] = round(c['volumes'] + float(l['volumes'] or 0), 1)
        c['faturada'] = c['faturada'] and l['nf_sit'] == 1
    saida = list(cargas.values())
    if not todas:
        saida = [c for c in saida if c['da_equipe'] or c['transferencia']]
    return saida


def representantes() -> list[dict]:
    return erp.representantes()


def repcods_recentes(filial: int, dias: int = 180, minimo: int = 20, fatia: float = 0.10) -> list[int]:
    """
    Semente da equipe: vendedor com ao menos ``minimo`` pedidos na filial e
    ``fatia`` dos pedidos dele saindo por ela. Sem a fatia entravam vendedores
    da matriz com 1 ou 2 pedidos na MPA (GLAUBER, FRONTEIRA) e a aba Matriz
    passava de mil pedidos; com ela fica a equipe da planilha (02/12/2026:
    53, 54, 72, 105, 109).
    """
    return [l['rep'] for l in erp._rows("""
        SELECT PEDREP rep, COUNT(*) total, SUM(CASE WHEN PEDFIL = :fil THEN 1 ELSE 0 END) na_filial
        FROM PEDIDO
        WHERE PEDEMP = :emp AND PEDDATA >= :desde AND PEDREP > 0 AND PEDSIT IN (0, 4)
        GROUP BY PEDREP
    """, emp=erp.EMPRESA, fil=int(filial), desde=date.today() - timedelta(days=dias))
        if l['na_filial'] >= minimo and l['na_filial'] >= fatia * l['total']]


def clientes_da_equipe(repcods: list[int], desde: date) -> list[dict]:
    """
    Clientes com pedido da equipe (matriz ou filial) desde ``desde`` — a lista
    de partida do aviso de reajuste. Um por cliente, com o vendedor do pedido
    mais recente.
    """
    if not erp._inteiros(repcods):
        return []
    linhas = erp._rows(f"""
        SELECT P.PEDCLI cod, C.CLINOME razao, C.CLINOMEFANT fantasia, {_CIDADE} cidade, R.REPNOME vendedor,
               P.PEDDATA data
        FROM PEDIDO P
        JOIN CLIENTE C ON C.CLICOD = P.PEDCLI
        LEFT JOIN ENDERECOCLIENTE E ON E.ECLICLI = P.PEDCLI AND E.ECLICOD = P.PEDECLI AND P.PEDECLI > 0
        LEFT JOIN REPRESENTANTE R ON R.REPCOD = P.PEDREP
        WHERE P.PEDEMP = :emp AND P.PEDDATA >= :desde AND P.PEDREP IN ({_lista(repcods)})
        ORDER BY P.PEDDATA DESC
    """, emp=erp.EMPRESA, desde=desde)
    vistos: dict[int, dict] = {}
    for l in linhas:
        if l['cod'] in vistos or l['cod'] == 2:  # 2 = DB POA (transferência)
            continue
        vistos[l['cod']] = {
            'cliente_cod': l['cod'], 'cliente': _nome_cliente(l['fantasia'], l['razao']),
            'cidade': (l['cidade'] or '').strip(), 'vendedor': (l['vendedor'] or '').strip(),
        }
    return sorted(vistos.values(), key=lambda c: c['cliente'])

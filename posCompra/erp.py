"""
Pós Compra (17/12/2026): ordens de compra emitidas no SGA, para acompanhar entrega, nota e pagamento.

Só leitura do SGA. No SGA a ordem de compra é um PROCESSOCOMPRA com PCOSIT = 1 (0 coleta, 2/3 desclassificada
ou cancelada, 4 contrato); PCOSITAPROV 0 aguardando aprovação, 1 aprovada, 2 reprovada (fora da lista).
- Comprador = quem transformou a coleta em ordem (PCOFUNORDEM). PCOCOMPRADOR vem sempre 0.
- Item válido da ordem: IPCOPCOOC 0 ou igual à própria ordem (o resto é item desclassificado do grupo de cotação).
- Recebido = notas de entrada REGISTRADAS (NFESIT 1) ligadas aos itens por FATITEMPROCESSOCOMPRA.
  Nota só pré-lançada (NFESIT 0/3) aparece como "NF pendente", mas não conta como entrega
  (IPCOQUANTFAT já a soma — ver almoxarifado.py).
- Previsão de entrega = data do pedido (PCODATAPED) + prazo (maior IPCOPRENT dos itens, senão PCOPRENT).
  Prazo 0 = sem previsão (mais da metade das ordens).
- Aprovação (18/12/2026): APROVACAO tem uma linha por regra de alçada (APRAP → REGRAAPROVACAO) e APROVADOR as
  pessoas de cada regra. APAPROV: N = regra não se aplica (a maioria; ignorar), A aprovada, P pendente (é a vez
  dela), E em espera (sequencial: vem depois da P), R reprovada. APRAPROV do aprovador: A/P/R. Uma pessoa basta
  quando RAPAPROVMULT = 1; "APROVADOR MASTER" é usuário genérico que aparece em quase toda regra.
- Datas sempre como parâmetro: literal 'AAAA-MM-DD' vira dia/mês nesta base.
"""
from datetime import date, datetime, timedelta

from manutencaoOS.erp import ErpIndisponivel, _cacheado, _rows  # noqa: F401

CACHE = 2 * 60

_ITENS_VALIDOS = '(IP.IPCOPCOOC = 0 OR IP.IPCOPCOOC = IP.IPCOPCO)'

_SQL_ORDENS = f"""
SELECT P.PCOCOD oc, P.PCODATAORDEM emitida, P.PCOPRODSERV ps, P.PCOSITAPROV aprov, P.PCOFIL fil, FL.FILSIGLA fil_nome,
       P.PCODATAAPROV data_aprov,
       FO.FUNNOME comprador, F.FORNOME fornecedor, F.FORNOMEFANT fantasia, F.FORCNPJCPF cnpj,
       C.CIDNOME cidade, UF.ESTUF uf,
       P.PCODESCPAG cond_pag, CAST(P.PCOOBS AS varchar(4000)) obs_sga, P.PCOTOTAL total,
       NULLIF(P.PCODATAPED, '18991230') data_ped, P.PCOPRENT prent,
       IT.n_itens, IT.prent_item, IT.base_s, IT.base_p, IT.eqp, IT.n_eqp, IT.cc, IT.req,
       PRI.nome primeiro, Q.EQPNOME eqp_nome, CC.CCNOME cc_nome, FR.FUNNOME solicitante,
       NF.rec_s, NF.rec_p, NF.nfs, NF.nfs_pend
FROM PROCESSOCOMPRA P
LEFT JOIN FILIAL FL ON FL.FILCOD = P.PCOFIL
LEFT JOIN FUNCIONARIO FO ON FO.FUNCOD = P.PCOFUNORDEM
LEFT JOIN FORNECEDOR F ON F.FORCOD = P.PCOFOR
LEFT JOIN CIDADE C ON C.CIDCOD = F.FORCIDADE
LEFT JOIN ESTADO UF ON UF.ESTCOD = C.CIDEST
OUTER APPLY (
    SELECT COUNT(*) n_itens, MAX(IP.IPCOPRENT) prent_item,
           SUM(IP.IPCOTOTAL - IP.IPCOTOTALCANC) base_s, SUM((IP.IPCOQUANT - IP.IPCOQUANTCANC) * IP.IPCOUNIT) base_p,
           MIN(NULLIF(IP.IPCOEQP, 0)) eqp, COUNT(DISTINCT NULLIF(IP.IPCOEQP, 0)) n_eqp,
           MIN(NULLIF(IP.IPCOCC, 0)) cc, MIN(NULLIF(IP.IPCOFUNREQ, 0)) req
    FROM ITEMPROCESSOCOMPRA IP WHERE IP.IPCOPCO = P.PCOCOD AND {_ITENS_VALIDOS}) IT
OUTER APPLY (
    SELECT TOP 1 COALESCE(E.ESTQNOME, S.SERVNOME, '') nome
    FROM ITEMPROCESSOCOMPRA IP
    LEFT JOIN ESTOQUE E ON E.ESTQCOD = IP.IPCOITEM AND P.PCOPRODSERV = 'P'
    LEFT JOIN SERVICO S ON S.SERVCOD = IP.IPCOITEM AND P.PCOPRODSERV = 'S'
    WHERE IP.IPCOPCO = P.PCOCOD AND {_ITENS_VALIDOS} ORDER BY IP.IPCOSEQ) PRI
LEFT JOIN EQUIPAMENTO Q ON Q.EQPCOD = IT.eqp
LEFT JOIN CENTROCUSTO CC ON CC.CCCOD = IT.cc
LEFT JOIN FUNCIONARIO FR ON FR.FUNCOD = IT.req
OUTER APPLY (
    SELECT SUM(CASE WHEN N.NFESIT = 1 THEN FA.FIPCOTOTAL ELSE 0 END) rec_s,
           SUM(CASE WHEN N.NFESIT = 1 THEN FA.FIPCOQUANT * IP.IPCOUNIT ELSE 0 END) rec_p,
           STRING_AGG(CASE WHEN N.NFESIT = 1 THEN CAST(N.NFENUMNF AS varchar(20)) END, ',') nfs,
           STRING_AGG(CASE WHEN N.NFESIT IN (0, 3) THEN CAST(N.NFENUMNF AS varchar(20)) END, ',') nfs_pend
    FROM ITEMPROCESSOCOMPRA IP
    JOIN FATITEMPROCESSOCOMPRA FA ON FA.FIPCOIPCO = IP.IPCOCOD
    JOIN ITEMNOTAFISCALENTRADA INFE ON INFE.INFECOD = FA.FIPCOINFE
    JOIN NOTAFISCALENTRADA N ON N.NFECOD = INFE.INFENFE
    WHERE IP.IPCOPCO = P.PCOCOD AND {_ITENS_VALIDOS} AND N.NFESIT IN (0, 1, 3)) NF
WHERE P.PCOSIT = 1 AND {{onde}}
ORDER BY P.PCOCOD DESC
"""

_SQL_ITENS = f"""
SELECT IP.IPCOCOD id, IP.IPCOSEQ seq, IP.IPCOITEM item, COALESCE(E.ESTQNOME, S.SERVNOME, '') nome,
       IP.IPCOQUANT quant, IP.IPCOQUANTCANC quant_canc, IP.IPCOUNIT unit, IP.IPCOTOTAL total, IP.IPCOTOTALCANC total_canc,
       IP.IPCOPRENT prent, Q.EQPNOME eqp_nome, CC.CCNOME cc_nome, FR.FUNNOME solicitante,
       NF.quant_rec, NF.total_rec, NF.nfs, NF.nfs_pend
FROM ITEMPROCESSOCOMPRA IP
JOIN PROCESSOCOMPRA P ON P.PCOCOD = IP.IPCOPCO
LEFT JOIN ESTOQUE E ON E.ESTQCOD = IP.IPCOITEM AND P.PCOPRODSERV = 'P'
LEFT JOIN SERVICO S ON S.SERVCOD = IP.IPCOITEM AND P.PCOPRODSERV = 'S'
LEFT JOIN EQUIPAMENTO Q ON Q.EQPCOD = NULLIF(IP.IPCOEQP, 0)
LEFT JOIN CENTROCUSTO CC ON CC.CCCOD = NULLIF(IP.IPCOCC, 0)
LEFT JOIN FUNCIONARIO FR ON FR.FUNCOD = NULLIF(IP.IPCOFUNREQ, 0)
OUTER APPLY (
    SELECT SUM(CASE WHEN N.NFESIT = 1 THEN FA.FIPCOQUANT ELSE 0 END) quant_rec,
           SUM(CASE WHEN N.NFESIT = 1 THEN FA.FIPCOTOTAL ELSE 0 END) total_rec,
           STRING_AGG(CASE WHEN N.NFESIT = 1 THEN CAST(N.NFENUMNF AS varchar(20)) END, ',') nfs,
           STRING_AGG(CASE WHEN N.NFESIT IN (0, 3) THEN CAST(N.NFENUMNF AS varchar(20)) END, ',') nfs_pend
    FROM FATITEMPROCESSOCOMPRA FA
    JOIN ITEMNOTAFISCALENTRADA INFE ON INFE.INFECOD = FA.FIPCOINFE
    JOIN NOTAFISCALENTRADA N ON N.NFECOD = INFE.INFENFE
    WHERE FA.FIPCOIPCO = IP.IPCOCOD AND N.NFESIT IN (0, 1, 3)) NF
WHERE IP.IPCOPCO = :oc AND {_ITENS_VALIDOS}
ORDER BY IP.IPCOSEQ
"""


# Resumo da aprovação por ordem, numa consulta só para o período: OUTER APPLY linha a linha na APROVACAO
# dobrava a lista (4,7 s → 10 s); agrupado leva 0,15 s.
_SQL_APROV_RESUMO = """
SELECT A.APPCO oc, A.APCOD id, A.APAPROV sit, F.FUNNOME nome
FROM APROVACAO A
JOIN PROCESSOCOMPRA P ON P.PCOCOD = A.APPCO
LEFT JOIN APROVADOR X ON X.APRAP = A.APCOD AND A.APAPROV = 'P' AND X.APRAPROV = 'P' AND P.PCOSITAPROV = 0
LEFT JOIN FUNCIONARIO F ON F.FUNCOD = X.APRFUN
WHERE P.PCOSIT = 1 AND A.APAPROV <> 'N' AND {onde}
ORDER BY A.APCOD, X.APRCOD
"""

_SQL_APROVACOES = """
SELECT A.APCOD id, A.APAPROV sit, A.APDATAPEND pend_em, R.RAPNOME regra, R.RAPAPROVMULT mult, R.RAPSEQ seq,
       X.APRAPROV sit_pessoa, X.APRDATAAPROV quando, CAST(X.APROBS AS varchar(1000)) obs, F.FUNNOME nome
FROM APROVACAO A
LEFT JOIN REGRAAPROVACAO R ON R.RAPCOD = A.APRAP
LEFT JOIN APROVADOR X ON X.APRAP = A.APCOD
LEFT JOIN FUNCIONARIO F ON F.FUNCOD = X.APRFUN
WHERE A.APPCO = :oc AND A.APAPROV <> 'N'
ORDER BY R.RAPSEQ, A.APCOD, X.APRCOD
"""

SIT_REGRA = {'A': 'Aprovada', 'P': 'Aguardando', 'E': 'Em espera', 'R': 'Reprovada'}
SIT_PESSOA = {'A': 'Aprovou', 'P': 'Falta', 'R': 'Reprovou'}
MASTER = 'APROVADOR MASTER'


def _pessoas(lista) -> list[str]:
    """Nomes pendentes sem repetir e sem o usuário genérico (fica só se for o único)."""
    nomes = []
    for n in lista:
        n = _txt(n)
        if n and n not in nomes:
            nomes.append(n)
    reais = [n for n in nomes if n.upper() != MASTER]
    return reais or nomes


def _resumir_aprovacao(ordens_: list[dict], linhas: list[dict]) -> None:
    """Põe em cada ordem: regras que se aplicam, aprovadas, reprovadas e quem falta (só nas não aprovadas).
    A consulta repete a regra uma vez por aprovador pendente: conta pela regra (APCOD)."""
    por_oc: dict[int, dict] = {}
    for r in linhas:
        g = por_oc.setdefault(int(r['oc']), {'regras': {}, 'nomes': []})
        g['regras'][r['id']] = r['sit']
        if r.get('nome'):
            g['nomes'].append(r['nome'])
    for o in ordens_:
        g = por_oc.get(o['oc'])
        if not g:
            continue
        sits = list(g['regras'].values())
        o['aprov_regras'] = len(sits)
        o['aprov_feitas'] = sits.count('A')
        o['aprov_reprovadas'] = sits.count('R')
        o['aprov_faltam'] = [] if o['aprovada'] else _pessoas(g['nomes'])


def aprovacoes(oc: int) -> list[dict]:
    """Regras de alçada da ordem, na ordem do SGA, com quem aprovou e quem falta."""
    regras: dict[int, dict] = {}
    for r in _rows(_SQL_APROVACOES, oc=int(oc)):
        g = regras.setdefault(r['id'], {
            'regra': _txt(r['regra']) or 'Regra de aprovação', 'situacao': r['sit'],
            'situacao_nome': SIT_REGRA.get(r['sit'], r['sit']), 'basta': int(r['mult'] or 1),
            'pendente_desde': r['pend_em'].isoformat() if r.get('pend_em') else None, 'pessoas': []})
        if r.get('nome') is not None:
            # Regra já decidida: quem ficou "P" não precisou mais aprovar (não é falta).
            sp = r['sit_pessoa'] if not (r['sit_pessoa'] == 'P' and r['sit'] in ('A', 'R')) else '-'
            g['pessoas'].append({'nome': _txt(r['nome']), 'situacao': sp,
                                 'situacao_nome': SIT_PESSOA.get(sp, 'Não precisou' if sp == '-' else (sp or '')),
                                 'quando': r['quando'].isoformat() if r.get('quando') else None,
                                 'obs': _txt(r.get('obs')), 'generico': _txt(r['nome']).upper() == MASTER})
    return list(regras.values())


def _txt(v) -> str:
    return ' '.join(str(v or '').replace('\r', '\n').split()) if v is not None else ''


def _texto_longo(v) -> str:
    """Observação do SGA: linhas terminam em \\n\\r; mantém as quebras, tira as vazias."""
    linhas = [l.strip() for l in str(v or '').replace('\r', '\n').split('\n')]
    return '\n'.join(l for l in linhas if l)


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _nfs(texto) -> list[str]:
    vistos = []
    for n in str(texto or '').split(','):
        n = n.strip()
        if n and n not in vistos:
            vistos.append(n)
    return vistos


def _tag_e_nome(eqp_nome: str) -> tuple[str, str]:
    """'VEC-CS-07 - CAMINHAO DE SUPORTE PIPA' → ('VEC-CS-07', 'CAMINHAO DE SUPORTE PIPA')."""
    nome = _txt(eqp_nome)
    if ' - ' in nome:
        tag, resto = nome.split(' - ', 1)
        if len(tag) <= 20:
            return tag.strip(), resto.strip()
    return '', nome


def previsao(data_ped, prazo) -> date | None:
    try:
        prazo = int(prazo or 0)
    except (TypeError, ValueError):
        prazo = 0
    if not data_ped or prazo <= 0:
        return None
    base = data_ped.date() if isinstance(data_ped, datetime) else data_ped
    return base + timedelta(days=prazo)


def _ordem(r: dict) -> dict:
    servico = (r.get('ps') or '').strip() == 'S'
    base = _f(r.get('base_s') if servico else r.get('base_p'))
    rec = _f(r.get('rec_s') if servico else r.get('rec_p'))
    tag, eqp = _tag_e_nome(r.get('eqp_nome'))
    prazo = r.get('prent_item') or r.get('prent')
    prev = previsao(r.get('data_ped'), prazo if (prazo or 0) > 0 else r.get('prent'))
    return {
        'oc': int(r['oc']),
        'emitida': r['emitida'].isoformat() if r.get('emitida') else None,
        'tipo': 'Serviço' if servico else 'Item',
        'aprovada': int(r.get('aprov') or 0) == 1,
        # 23/12/2026: reprovadas (PCOSITAPROV 2) também vêm; a tela esconde até pedir no filtro de aprovação.
        'situacao_aprov': {1: 'aprovada', 2: 'reprovada'}.get(int(r.get('aprov') or 0), 'aguardando'),
        'aprovada_em': r['data_aprov'].isoformat() if r.get('data_aprov') and r['data_aprov'].year > 1900
                       and int(r.get('aprov') or 0) in (1, 2) else None,
        'filial': r.get('fil'),
        # PCOFIL 0 = a matriz da empresa (Caçapava do Sul); as outras pela sigla da FILIAL.
        'filial_nome': _txt(r.get('fil_nome')) or ('Matriz' if not r.get('fil') else f"Filial {r.get('fil')}"),
        'comprador': _txt(r.get('comprador')),
        'fornecedor': _txt(r.get('fornecedor')),
        # Fantasia só quando tem letra e não repete a razão social ("********" existe no cadastro).
        'fantasia': (lambda f: f if any(ch.isalpha() for ch in f) and f != _txt(r.get('fornecedor')) else '')(_txt(r.get('fantasia'))),
        'cnpj': _txt(r.get('cnpj')),
        'cidade': '/'.join(x for x in (_txt(r.get('cidade')).title(), _txt(r.get('uf'))) if x),
        'cond_pagamento': _txt(r.get('cond_pag')),
        'obs_sga': _texto_longo(r.get('obs_sga')),
        'total': round(_f(r.get('total')) or base, 2),
        'base': round(base, 2),
        'recebido': round(min(rec, base) if base else rec, 2),
        'pct_recebido': (100 if base and rec >= base - 0.005 else int(rec / base * 100)) if base else 0,
        # 18/12/2026: sem o teto, para achar ordem recebida acima do pedido
        'pct_recebido_real': round(rec / base * 100, 1) if base else 0,
        'aprov_regras': 0, 'aprov_feitas': 0, 'aprov_reprovadas': 0, 'aprov_faltam': [],
        'previsao': prev.isoformat() if prev else None,
        'n_itens': int(r.get('n_itens') or 0),
        'descricao': _txt(r.get('primeiro')),
        'tag': tag,
        'equipamento': eqp,
        'n_equipamentos': int(r.get('n_eqp') or 0),
        'centro_custo': _txt(r.get('cc_nome')),
        'solicitante': _txt(r.get('solicitante')),
        'nfs': _nfs(r.get('nfs')),
        'nfs_pendentes': _nfs(r.get('nfs_pend')),
    }


def ordens(inicio: date, fim: date, base: str = 'emissao') -> list[dict]:
    """Ordens emitidas no período (PCODATAORDEM) ou, com base='aprovacao' (23/12/2026), aprovadas/reprovadas
    no período (PCODATAAPROV) — para o comprador ver o que liberou hoje sem atualizar o SGA."""
    ini = datetime.combine(inicio, datetime.min.time())
    fim_ = datetime.combine(fim + timedelta(days=1), datetime.min.time())
    base = 'aprovacao' if base == 'aprovacao' else 'emissao'
    coluna = 'P.PCODATAAPROV' if base == 'aprovacao' else 'P.PCODATAORDEM'

    def buscar():
        onde = f'{coluna} >= :ini AND {coluna} < :fim'
        if base == 'aprovacao':
            onde += ' AND P.PCOSITAPROV IN (1, 2)'
        lista = [_ordem(r) for r in _rows(_SQL_ORDENS.format(onde=onde), ini=ini, fim=fim_)]
        _resumir_aprovacao(lista, _rows(_SQL_APROV_RESUMO.format(onde=onde), ini=ini, fim=fim_))
        return lista
    return _cacheado(f'poscompra:ordens2:{base}:{inicio.isoformat()}:{fim.isoformat()}', CACHE, buscar)


def ordem(oc: int) -> dict | None:
    """Uma ordem (qualquer data) com os itens."""
    cab = _rows(_SQL_ORDENS.format(onde='P.PCOCOD = :oc'), oc=int(oc))
    if not cab:
        return None
    o = _ordem(cab[0])
    servico = o['tipo'] == 'Serviço'
    itens = []
    for r in _rows(_SQL_ITENS, oc=int(oc)):
        quant = _f(r['quant']) - _f(r['quant_canc'])
        total = (_f(r['total']) - _f(r['total_canc'])) if servico else quant * _f(r['unit'])
        tag, eqp = _tag_e_nome(r.get('eqp_nome'))
        itens.append({
            'id': r['id'], 'seq': r['seq'], 'codigo': r['item'], 'nome': _txt(r['nome']),
            'quant': quant, 'quant_cancelada': _f(r['quant_canc']), 'unit': round(_f(r['unit']), 4),
            'total': round(total, 2),
            'quant_recebida': _f(r['quant_rec']), 'total_recebido': round(_f(r['total_rec']), 2),
            'previsao': (lambda p: p.isoformat() if p else None)(previsao(cab[0].get('data_ped'), r.get('prent'))),
            'tag': tag, 'equipamento': eqp, 'centro_custo': _txt(r.get('cc_nome')),
            'solicitante': _txt(r.get('solicitante')),
            'nfs': _nfs(r.get('nfs')), 'nfs_pendentes': _nfs(r.get('nfs_pend')),
        })
    o['itens'] = itens
    _resumir_aprovacao([o], _rows(_SQL_APROV_RESUMO.format(onde='P.PCOCOD = :oc'), oc=int(oc)))
    o['aprovacoes'] = aprovacoes(oc)
    return o


# ── Material em conserto (18/12/2026): só confere a OC digitada e busca o nome do item ──
def ordens_existentes(ocs) -> dict[int, dict]:
    """{oc: {fornecedor, comprador}} das que existem como ordem emitida (PCOSIT 1). Lista curta (as da tela)."""
    ocs = sorted({int(o) for o in ocs if o})
    if not ocs:
        return {}
    marcas = ', '.join(f':o{i}' for i in range(len(ocs)))
    sql = f"""SELECT P.PCOCOD oc, F.FORNOME fornecedor, FO.FUNNOME comprador
              FROM PROCESSOCOMPRA P
              LEFT JOIN FORNECEDOR F ON F.FORCOD = P.PCOFOR
              LEFT JOIN FUNCIONARIO FO ON FO.FUNCOD = P.PCOFUNORDEM
              WHERE P.PCOSIT = 1 AND P.PCOCOD IN ({marcas})"""
    return {int(r['oc']): {'fornecedor': _txt(r['fornecedor']), 'comprador': _txt(r['comprador'])}
            for r in _rows(sql, **{f'o{i}': o for i, o in enumerate(ocs)})}


def item_sga(codigo: int) -> dict | None:
    r = _rows('SELECT E.ESTQCOD codigo, E.ESTQNOME nome FROM ESTOQUE E WHERE E.ESTQCOD = :c', c=int(codigo))
    return {'codigo': int(r[0]['codigo']), 'nome': _txt(r[0]['nome'])} if r else None


# ── Remessa e retorno de conserto (18/12/2026) ──
# Saída para conserto = NOTAFISCAL (NFSIT 1; 2 = cancelada) com item CFOP 5915/6915; INFNUM é o id único do item.
# Retorno = NOTAFISCALENTRADA (NFESIT 1) com item CFOP 1916/2916. O retorno não aponta para a remessa
# (NFENUMNFREF/DOCREF vazios): casa-se por item + CNPJ do destinatário = CNPJ do fornecedor + data posterior.
CFOP_REMESSA = (5915, 6915)
CFOP_RETORNO = (1916, 2916)

_SQL_REMESSAS = """
SELECT I.INFNUM chave, N.NFNUM nf, N.NFDATA data, N.NFFIL fil, I.INFESTQ item, E.ESTQNOME nome, I.INFQUANT quant, I.INFTOTAL total,
       C.CLINOME fornecedor, C.CLINOMEFANT fantasia, C.CLICNPJCPF cnpj
FROM NOTAFISCAL N
JOIN ITEMNOTAFISCAL I ON I.INFNFCOD = N.NFCOD
LEFT JOIN CLIENTE C ON C.CLICOD = N.NFCLI
LEFT JOIN ESTOQUE E ON E.ESTQCOD = I.INFESTQ
WHERE N.NFSIT = 1 AND I.INFCFOP IN (5915, 6915) AND N.NFDATA >= :desde
"""

_SQL_RETORNOS = """
SELECT E.NFECOD id, E.NFENUMNF nf, E.NFEDATA data, I.INFEITEM item, I.INFEQUANT quant, F.FORCNPJCPF cnpj
FROM NOTAFISCALENTRADA E
JOIN ITEMNOTAFISCALENTRADA I ON I.INFENFE = E.NFECOD
JOIN FORNECEDOR F ON F.FORCOD = E.NFEFOR
WHERE E.NFESIT = 1 AND I.INFECFOP IN (1916, 2916) AND E.NFEDATA >= :desde
"""


def _so_digitos(v) -> str:
    return ''.join(ch for ch in str(v or '') if ch.isdigit())


def _dia(v):
    if v is None:
        return None
    return v.date() if isinstance(v, datetime) else v


def casar_retornos(remessas: list[dict], retornos: list[dict]) -> None:
    """Preenche em cada remessa `retorno_nf`, `retorno_data` e `quant_retornada`, gastando a quantidade de cada
    retorno na remessa mais antiga do mesmo item e fornecedor (CNPJ) enviada até a data do retorno."""
    sobras = {}
    for r in sorted(retornos, key=lambda x: (_dia(x['data']) or date.min)):
        sobras.setdefault((int(r['item'] or 0), _so_digitos(r['cnpj'])), []).append(
            {'nf': r['nf'], 'data': _dia(r['data']), 'resta': float(r['quant'] or 0)})
    for m in sorted(remessas, key=lambda x: (_dia(x['data']) or date.min, x['chave'])):
        m['retorno_nf'] = None
        m['retorno_data'] = None
        m['quant_retornada'] = 0.0
        falta = float(m['quant'] or 0) or 1.0
        for r in sobras.get((int(m['item'] or 0), _so_digitos(m['cnpj'])), []):
            if falta <= 1e-9:
                break
            if r['resta'] <= 1e-9 or not r['data'] or r['data'] < _dia(m['data']):
                continue
            usa = min(falta, r['resta'])
            r['resta'] -= usa
            falta -= usa
            m['quant_retornada'] += usa
            m['retorno_nf'], m['retorno_data'] = r['nf'], r['data']


def remessas_conserto(desde: date) -> list[dict]:
    """Itens enviados para conserto desde `desde`, já casados com o retorno (quando houver)."""
    ini = datetime.combine(desde, datetime.min.time())

    def buscar():
        remessas = _rows(_SQL_REMESSAS, desde=ini)
        retornos = _rows(_SQL_RETORNOS, desde=ini)
        casar_retornos(remessas, retornos)
        return [{
            'chave': int(m['chave']), 'nf': int(m['nf'] or 0), 'data': _dia(m['data']), 'filial': int(m['fil'] or 0),
            'item': int(m['item'] or 0), 'nome': _txt(m['nome']), 'quant': _f(m['quant']), 'total': round(_f(m['total']), 2),
            'fornecedor': _txt(m['fornecedor']), 'fantasia': _txt(m['fantasia']),
            'retorno_nf': int(m['retorno_nf']) if m['retorno_nf'] else None, 'retorno_data': m['retorno_data'],
            'quant_retornada': m['quant_retornada'],
        } for m in remessas]
    return _cacheado(f'poscompra:remessas:{desde.isoformat()}', CACHE, buscar)

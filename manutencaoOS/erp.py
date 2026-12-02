"""
Ordens de serviço de manutenção lidas do SGA (Minerion). SÓ LEITURA, sempre com parâmetros.

Levantamento de 02/12/2026 (o banco tem dicionário do fornecedor: DICIONARIO_TABELA / DICIONARIO_COLUNA):

* ``MANUTENCAO`` é a OS **e** a solicitação (SS = OS em MANSIT 0; MANPENDENTE 'S' = SS ainda não assumida).
  MANSIT: 0 Pendente, 1 Programada, 2 Aberta, 3 Suspensa, 4 Encerrada, 5 Cancelada.
  MANDTENCER muda de sentido: 3 = suspensão, 4 = encerramento, 5 = cancelamento.
* A OS NÃO tem equipamento: ``EQUIPAMENTOMANUTENCAO`` (EMANMAN = OS, EMANEQP 0 = só centro de custo; 1..107 por OS)
  e as tarefas em ``ITEMMANUTENCAO`` (IMANEMAN = EMANCOD). IMANMAN é legado — não usar.
* Preventiva × corretiva: ITEMMANUTENCAO.IMANCATEG — P preventiva, C corretiva, R corretiva programada, E preditiva.
* Mão de obra: ``MOBRAMANUTENCAO`` MOMTIPO 3 → MOMREF = OS; MOMTIPO 1 → MOMREF = tarefa. Horas em HH.MM (3.30 = 3h30).
* Peças: ``BAIXAESTOQUE.BESTMAN`` = OS; custo = situação 8 − situação 10 (a devolução não reduz a linha original).
* Serviço de terceiro não chega na OS (RATEIOSERVICO.RSMAN vazio em 2026).
* MANPRIOR 0/1/2 não tem domínio no SGA; 1 e 2 se comportam como urgência (mediana 1,5 h contra 7,5 h).

Armadilhas:
* Data vazia = 1899-12-30 (não NULL) → NULLIF(col, '18991230').
* Data literal com hífen é lida como dia/mês (sessão em português): datas vão SEMPRE como parâmetro ``datetime``.
* ``(:x IS NULL OR col = :x)`` derruba o plano (0,17 s → 66 s): o WHERE é montado só com os filtros presentes.
* MANCMAN aponta para classes apagadas: sempre LEFT JOIN.
* Textos (MANDESC, IMANOBS…) são ``text`` e terminam com \\n\\r.
"""
from datetime import date, datetime, timedelta

from django.core.cache import cache
from sqlalchemy import text

from pedidosVenda.erp import engine

SITUACOES = {0: 'Pendente', 1: 'Programada', 2: 'Aberta', 3: 'Suspensa', 4: 'Encerrada', 5: 'Cancelada'}
ATIVAS = (0, 1, 2, 3)
CATEGORIAS = {'P': 'Preventiva', 'C': 'Corretiva', 'R': 'Corretiva programada', 'E': 'Preditiva'}
CACHE_CURTO = 2 * 60
CACHE_LONGO = 30 * 60


class ErpIndisponivel(Exception):
    pass


def _rows(sql: str, **params) -> list[dict]:
    try:
        with engine().connect() as conn:
            return [dict(r._mapping) for r in conn.execute(text(sql), params)]
    except Exception as exc:  # ERP fora do ar, rede, timeout
        raise ErpIndisponivel(str(exc)[:200]) from exc


def _cacheado(chave, segundos, func):
    valor = cache.get(chave)
    if valor is None:
        valor = func()
        cache.set(chave, valor, segundos)
    return valor


def _txt(v) -> str:
    if v is None:
        return ''
    return str(v).replace('\x00', '').replace('\r', '').strip()


def _data(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return None if v.year < 1901 else v.isoformat()
    if isinstance(v, date):
        return None if v.year < 1901 else v.isoformat()
    return v


def _num(v, casas=2):
    return round(float(v), casas) if v is not None else None


def tag(nome: str) -> str:
    """'FCM1-MI-01 - MOINHO IMPACTO' → 'FCM1-MI-01' (o prefixo é a TAG: área-tipo-número)."""
    nome = _txt(nome)
    return nome.split(' - ', 1)[0].strip() if ' - ' in nome else nome


def area(nome: str) -> str:
    """'FCM1-MI-01 - …' → 'FCM1'; veículos/móveis = 'VEC'."""
    t = tag(nome)
    return t.split('-', 1)[0] if '-' in t else ''


def _janela(inicio: date, fim: date) -> tuple[datetime, datetime]:
    return datetime.combine(inicio, datetime.min.time()), datetime.combine(fim + timedelta(days=1), datetime.min.time())


# ── Cadastros ──────────────────────────────────────────────────────────────────

def classes() -> list[dict]:
    def buscar():
        return [{'cod': r['cod'], 'nome': _txt(r['nome'])} for r in _rows(
            'SELECT CMANCOD cod, CMANNOME nome FROM CLASSEMANUTENCAO ORDER BY CMANNOME')]
    return _cacheado('os:classes', CACHE_LONGO, buscar)


def equipamentos() -> list[dict]:
    def buscar():
        linhas = _rows("""
            SELECT q.EQPCOD cod, q.EQPNOME nome, t.TEQPNOME tipo, ISNULL(q.EQPINATIVO, 'N') inativo
            FROM EQUIPAMENTO q LEFT JOIN TIPOEQUIPAMENTO t ON t.TEQPCOD = q.EQPTEQP
            ORDER BY q.EQPNOME""")
        return [{'cod': r['cod'], 'nome': _txt(r['nome']), 'tag': tag(r['nome']), 'area': area(r['nome']),
                 'tipo': _txt(r['tipo']), 'ativo': _txt(r['inativo']) != 'S'} for r in linhas]
    return _cacheado('os:equipamentos', CACHE_LONGO, buscar)


# ── Listas ────────────────────────────────────────────────────────────────────

_SELECT_LISTA = """
SELECT {top}
       m.MANCOD os, m.MANSIT sit, m.MANCMAN classe, c.CMANNOME classe_nome, m.MANPRIOR prioridade, m.MANFIL fil,
       m.MANPENDENTE pendente,
       NULLIF(m.MANDTREQ,  '18991230') dt_req,
       NULLIF(m.MANDTPROG, '18991230') dt_prog,
       NULLIF(m.MANDTABERT,'18991230') dt_abert,
       CASE WHEN m.MANSIT IN (3,4,5) THEN NULLIF(m.MANDTENCER,'18991230') END dt_fim,
       m.MANDATAINC dt_inc,
       fr.FUNNOME req_nome, fs.FUNNOME resp_nome,
       CAST(m.MANDESC AS varchar(400)) descricao,
       eq.n_eqp, eq.eqp, q.EQPNOME eqp_nome,
       it.categs, it.n_itens, it.titulo,
       CASE WHEN EXISTS (SELECT 1 FROM MANUTENCAOPLANO p WHERE p.MPMANMAN = m.MANCOD) THEN 1 ELSE 0 END de_plano
FROM MANUTENCAO m
LEFT JOIN CLASSEMANUTENCAO c ON c.CMANCOD = m.MANCMAN
LEFT JOIN FUNCIONARIO fr ON fr.FUNCOD = m.MANFUNREQ
LEFT JOIN FUNCIONARIO fs ON fs.FUNCOD = m.MANFUNRESP
OUTER APPLY (SELECT COUNT(*) n_eqp, MIN(NULLIF(e.EMANEQP,0)) eqp
             FROM EQUIPAMENTOMANUTENCAO e WHERE e.EMANMAN = m.MANCOD) eq
LEFT JOIN EQUIPAMENTO q ON q.EQPCOD = eq.eqp
OUTER APPLY (SELECT COUNT(*) n_itens, MIN(i.IMANNOME) titulo,
                    MAX(CASE WHEN i.IMANCATEG='P' THEN 'P' ELSE '' END) + MAX(CASE WHEN i.IMANCATEG='C' THEN 'C' ELSE '' END)
                  + MAX(CASE WHEN i.IMANCATEG='R' THEN 'R' ELSE '' END) + MAX(CASE WHEN i.IMANCATEG='E' THEN 'E' ELSE '' END) categs
             FROM EQUIPAMENTOMANUTENCAO e JOIN ITEMMANUTENCAO i ON i.IMANEMAN = e.EMANCOD
             WHERE e.EMANMAN = m.MANCOD) it
WHERE {onde}
ORDER BY {ordem}
"""


def _linha_os(r: dict, agora: datetime) -> dict:
    sit = r['sit']
    inicio = r['dt_abert'] or r['dt_req'] or r['dt_inc']
    fim = r['dt_fim'] if sit in (4, 5) else None
    ref = fim or agora
    horas = (ref - inicio).total_seconds() / 3600 if inicio and inicio.year > 1900 and ref >= inicio else None
    categs = _txt(r['categs'])
    tipo = 'P' if categs == 'P' else 'C' if 'C' in categs else (categs[:1] or ('P' if r['de_plano'] else ''))
    prog = r['dt_prog']
    return {
        'os': r['os'], 'situacao': sit, 'situacao_nome': SITUACOES.get(sit, str(sit)),
        'classe': r['classe'], 'classe_nome': _txt(r['classe_nome']) or (f"(classe {r['classe']})" if r['classe'] else 'Sem classe'),
        'prioridade': r['prioridade'] or 0, 'filial': r['fil'], 'nao_assumida': _txt(r['pendente']) == 'S',
        'solicitada_em': _data(r['dt_req'] or r['dt_inc']), 'programada_para': _data(prog),
        'aberta_em': _data(r['dt_abert']), 'fim_em': _data(r['dt_fim']),
        'solicitante': _txt(r['req_nome']), 'responsavel': _txt(r['resp_nome']),
        'descricao': _txt(r['descricao']), 'titulo': _txt(r['titulo']),
        'equipamento': r['eqp'], 'equipamento_nome': _txt(r['eqp_nome']), 'tag': tag(r['eqp_nome']),
        'area': area(r['eqp_nome']), 'n_equipamentos': r['n_eqp'] or 0, 'n_tarefas': r['n_itens'] or 0,
        'tipo': tipo, 'tipo_nome': CATEGORIAS.get(tipo, 'Sem tarefa'), 'de_plano': bool(r['de_plano']),
        'horas': round(horas, 1) if horas is not None else None,
        'dias': int(horas // 24) if horas is not None else None,
        'programacao_vencida': sit in (1, 2) and prog is not None and prog.year > 1900 and prog < agora,
    }


def ativas() -> list[dict]:
    """Fila: OS pendentes, programadas, abertas e suspensas (todas, ~1.500)."""
    def buscar():
        agora = datetime.now()
        linhas = _rows(_SELECT_LISTA.format(top='', onde='m.MANSIT IN (0,1,2,3)', ordem='m.MANCOD'))
        return [_linha_os(r, agora) for r in linhas]
    return _cacheado('os:ativas', CACHE_CURTO, buscar)


def lista(inicio: date, fim: date, situacao: int | None = None, classe: int | None = None,
          equipamento: int | None = None, limite: int = 3000) -> list[dict]:
    """OS solicitadas no período. Filtros só entram no SQL quando vêm (ver armadilha do plano)."""
    ini, fim_ = _janela(inicio, fim)
    onde = ['m.MANDTREQ >= :ini AND m.MANDTREQ < :fim']
    params = {'ini': ini, 'fim': fim_}
    if situacao is not None:
        onde.append('m.MANSIT = :sit')
        params['sit'] = int(situacao)
    if classe is not None:
        onde.append('m.MANCMAN = :classe')
        params['classe'] = int(classe)
    if equipamento is not None:
        onde.append('m.MANCOD IN (SELECT e2.EMANMAN FROM EQUIPAMENTOMANUTENCAO e2 WHERE e2.EMANEQP = :eqp)')
        params['eqp'] = int(equipamento)
    sql = _SELECT_LISTA.format(top=f'TOP ({int(limite)})', onde=' AND '.join(onde), ordem='m.MANCOD DESC')
    agora = datetime.now()
    return [_linha_os(r, agora) for r in _rows(sql, **params)]


# ── Detalhe ───────────────────────────────────────────────────────────────────

def _horas_hhmm(v) -> float:
    """MOMHORAS vem em HH.MM: 3.30 = 3h30."""
    if v is None:
        return 0.0
    v = float(v)
    inteiro = int(v)
    return inteiro + round((v - inteiro) * 100) / 60


def detalhe(os_num: int) -> dict | None:
    cab = _rows("""
        SELECT m.MANCOD os, m.MANSIT sit, m.MANCMAN classe, c.CMANNOME classe_nome, m.MANPRIOR prioridade, m.MANFIL fil,
               m.MANPENDENTE pendente, NULLIF(m.MANDTREQ,'18991230') dt_req, NULLIF(m.MANDTPROG,'18991230') dt_prog,
               NULLIF(m.MANDTABERT,'18991230') dt_abert,
               CASE WHEN m.MANSIT IN (3,4,5) THEN NULLIF(m.MANDTENCER,'18991230') END dt_fim, m.MANDATAINC dt_inc,
               fr.FUNNOME req_nome, fs.FUNNOME resp_nome, cc.CCNOMECOMP cc_nome, m.MANORIGEM origem,
               CAST(m.MANDESC AS varchar(max)) descricao, NULL eqp, NULL eqp_nome, 0 n_eqp, '' categs, 0 n_itens,
               NULL titulo,
               CASE WHEN EXISTS (SELECT 1 FROM MANUTENCAOPLANO p WHERE p.MPMANMAN = m.MANCOD) THEN 1 ELSE 0 END de_plano,
               (SELECT STRING_AGG(CAST(p.MPMANPMAN AS varchar) + ' · ' + pm.PMANNOME, ' | ')
                  FROM MANUTENCAOPLANO p JOIN PLANOMANUTENCAO pm ON pm.PMANCOD = p.MPMANPMAN
                 WHERE p.MPMANMAN = m.MANCOD) planos
        FROM MANUTENCAO m
        LEFT JOIN CLASSEMANUTENCAO c ON c.CMANCOD = m.MANCMAN
        LEFT JOIN FUNCIONARIO fr ON fr.FUNCOD = m.MANFUNREQ
        LEFT JOIN FUNCIONARIO fs ON fs.FUNCOD = m.MANFUNRESP
        LEFT JOIN CENTROCUSTO cc ON cc.CCCOD = m.MANCC
        WHERE m.MANCOD = :os""", os=int(os_num))
    if not cab:
        return None
    c = cab[0]
    itens = _rows("""
        SELECT e.EMANCOD emancod, e.EMANEQP eqp, q.EQPNOME eqp_nome, cc.CCNOMECOMP cc_nome,
               NULLIF(e.EMANDATAPARADA,'18991230') parada, NULLIF(e.EMANDATARETORNO,'18991230') retorno,
               i.IMANCOD imancod, i.IMANSEQ seq, i.IMANCATEG categ, i.IMANNOME nome, i.IMANOK ok, i.IMANPMAN plano,
               CAST(i.IMANDESC AS varchar(max)) descricao, CAST(i.IMANOBS AS varchar(max)) obs,
               CAST(i.IMANCAUSA AS varchar(max)) causa, CAST(i.IMANACAO AS varchar(max)) acao
        FROM EQUIPAMENTOMANUTENCAO e
        LEFT JOIN ITEMMANUTENCAO i ON i.IMANEMAN = e.EMANCOD
        LEFT JOIN EQUIPAMENTO q ON q.EQPCOD = e.EMANEQP
        LEFT JOIN CENTROCUSTO cc ON cc.CCCOD = e.EMANCC
        WHERE e.EMANMAN = :os
        ORDER BY e.EMANCOD, i.IMANSEQ""", os=int(os_num))
    mao = _rows("""
        SELECT mo.MOMFUN fun, f.FUNNOME fun_nome, fc.FUNCNOME funcao, NULLIF(mo.MOMINICIO,'18991230') inicio,
               NULLIF(mo.MOMFIM,'18991230') fim, mo.MOMHORAS horas, mo.MOMEXTRAS extras, CAST(mo.MOMOBS AS varchar(500)) obs
        FROM MOBRAMANUTENCAO mo
        LEFT JOIN FUNCIONARIO f ON f.FUNCOD = mo.MOMFUN
        LEFT JOIN FUNCAO fc ON fc.FUNCCOD = mo.MOMFUNC
        WHERE (mo.MOMTIPO = 3 AND mo.MOMREF = :os)
           OR (mo.MOMTIPO = 1 AND mo.MOMREF IN (SELECT i.IMANCOD FROM ITEMMANUTENCAO i
                                                JOIN EQUIPAMENTOMANUTENCAO e ON e.EMANCOD = i.IMANEMAN WHERE e.EMANMAN = :os))
        ORDER BY mo.MOMINICIO""", os=int(os_num))
    pecas = _rows("""
        SELECT b.BESTGRP requisicao, b.BESTDATA data, b.BESTSIT sit, b.BESTESTQ item, es.ESTQNOME item_nome,
               CASE WHEN b.BESTSIT = 10 THEN -b.BESTQUANT ELSE b.BESTQUANT END quant,
               b.BESTCUSTOUNIT custo_unit,
               CASE WHEN b.BESTSIT = 10 THEN -b.BESTCUSTO ELSE b.BESTCUSTO END custo
        FROM BAIXAESTOQUE b
        LEFT JOIN ESTOQUE es ON es.ESTQCOD = b.BESTESTQ
        WHERE b.BESTMAN = :os AND b.BESTSIT IN (8, 10)
        ORDER BY b.BESTDATA""", os=int(os_num))

    agora = datetime.now()
    base = _linha_os(c, agora)
    equipamentos_os: dict[int, dict] = {}
    for r in itens:
        e = equipamentos_os.setdefault(r['emancod'], {
            'equipamento': r['eqp'] or None, 'equipamento_nome': _txt(r['eqp_nome']) or 'Só centro de custo',
            'tag': tag(r['eqp_nome']), 'centro_custo': _txt(r['cc_nome']),
            'parada_em': _data(r['parada']), 'retorno_em': _data(r['retorno']), 'tarefas': []})
        if r['imancod']:
            e['tarefas'].append({
                'seq': r['seq'], 'categoria': _txt(r['categ']), 'categoria_nome': CATEGORIAS.get(_txt(r['categ']), ''),
                'nome': _txt(r['nome']), 'feita': _txt(r['ok']) == 'S', 'plano': r['plano'] or None,
                'descricao': _txt(r['descricao']), 'defeito': _txt(r['obs']), 'causa': _txt(r['causa']), 'acao': _txt(r['acao'])})
    categs = {t['categoria'] for e in equipamentos_os.values() for t in e['tarefas'] if t['categoria']}
    base['tipo'] = 'P' if categs == {'P'} else 'C' if 'C' in categs else (min(categs) if categs else ('P' if base['de_plano'] else ''))
    base['tipo_nome'] = CATEGORIAS.get(base['tipo'], 'Sem tarefa')
    primeiro = next((e for e in equipamentos_os.values() if e['equipamento']), None)
    if primeiro:
        base.update({'equipamento': primeiro['equipamento'], 'equipamento_nome': primeiro['equipamento_nome'],
                     'tag': primeiro['tag'], 'area': area(primeiro['equipamento_nome'])})
    base['n_equipamentos'] = len(equipamentos_os)
    base['n_tarefas'] = sum(len(e['tarefas']) for e in equipamentos_os.values())

    mao_obra = [{'funcionario': _txt(r['fun_nome']) or f"Func. {r['fun']}", 'funcao': _txt(r['funcao']),
                 'inicio': _data(r['inicio']), 'fim': _data(r['fim']), 'horas': round(_horas_hhmm(r['horas']), 2),
                 'extras': round(_horas_hhmm(r['extras']), 2), 'obs': _txt(r['obs'])} for r in mao]
    lista_pecas = [{'requisicao': r['requisicao'], 'data': _data(r['data']), 'devolucao': r['sit'] == 10,
                    'item': r['item'], 'item_nome': _txt(r['item_nome']),
                    'quantidade': _num(r['quant'], 3), 'custo_unit': _num(r['custo_unit'], 4), 'custo': _num(r['custo'])}
                   for r in pecas]
    base.update({
        'centro_custo': _txt(c['cc_nome']), 'reprogramacao_de': c['origem'] or None, 'planos': _txt(c['planos']),
        'equipamentos': list(equipamentos_os.values()), 'mao_obra': mao_obra, 'pecas': lista_pecas,
        'custo_pecas': round(sum(p['custo'] or 0 for p in lista_pecas), 2),
        'horas_mao_obra': round(sum(m['horas'] + m['extras'] for m in mao_obra), 2),
    })
    return base


# ── Indicadores ───────────────────────────────────────────────────────────────

def encerradas(inicio: date, fim: date) -> list[dict]:
    """OS encerradas no período, com tempo, tipo, classe e equipamento (para medianas e rankings)."""
    ini, fim_ = _janela(inicio, fim)

    def buscar():
        linhas = _rows("""
            SELECT m.MANCOD os, m.MANCMAN classe, m.MANPRIOR prior,
                   NULLIF(m.MANDTREQ,'18991230') dt_req, NULLIF(m.MANDTABERT,'18991230') dt_abert, m.MANDTENCER dt_fim,
                   eq.eqp, it.categs,
                   CASE WHEN EXISTS (SELECT 1 FROM MANUTENCAOPLANO p WHERE p.MPMANMAN = m.MANCOD) THEN 1 ELSE 0 END de_plano
            FROM MANUTENCAO m
            OUTER APPLY (SELECT MIN(NULLIF(e.EMANEQP,0)) eqp FROM EQUIPAMENTOMANUTENCAO e WHERE e.EMANMAN = m.MANCOD) eq
            OUTER APPLY (SELECT MAX(CASE WHEN i.IMANCATEG='P' THEN 'P' ELSE '' END) + MAX(CASE WHEN i.IMANCATEG='C' THEN 'C' ELSE '' END)
                              + MAX(CASE WHEN i.IMANCATEG='R' THEN 'R' ELSE '' END) + MAX(CASE WHEN i.IMANCATEG='E' THEN 'E' ELSE '' END) categs
                         FROM EQUIPAMENTOMANUTENCAO e JOIN ITEMMANUTENCAO i ON i.IMANEMAN = e.EMANCOD
                         WHERE e.EMANMAN = m.MANCOD) it
            WHERE m.MANSIT = 4 AND m.MANDTENCER >= :ini AND m.MANDTENCER < :fim AND m.MANDTENCER <= GETDATE()""",
                       ini=ini, fim=fim_)
        saida = []
        for r in linhas:
            categs = _txt(r['categs'])
            tipo = 'P' if categs == 'P' else 'C' if 'C' in categs else (categs[:1] or ('P' if r['de_plano'] else ''))
            ab, req, f = r['dt_abert'], r['dt_req'], r['dt_fim']
            saida.append({
                'os': r['os'], 'classe': r['classe'], 'prioridade': r['prior'] or 0, 'equipamento': r['eqp'], 'tipo': tipo,
                'fim': f.date().isoformat() if f else None,
                'h_execucao': round((f - ab).total_seconds() / 3600, 2) if ab and f and f >= ab else None,
                'h_total': round((f - req).total_seconds() / 3600, 2) if req and f and f >= req else None,
            })
        return saida
    return _cacheado(f'os:encerradas:{inicio}:{fim}', CACHE_LONGO if fim < date.today() else CACHE_CURTO, buscar)


def mensal(inicio: date, fim: date) -> list[dict]:
    ini, fim_ = _janela(inicio, fim)

    def buscar():
        return _rows("""
            WITH base AS (
              SELECT m.MANCOD, m.MANSIT, m.MANDTREQ, m.MANDTENCER,
                     CASE WHEN EXISTS (SELECT 1 FROM MANUTENCAOPLANO p WHERE p.MPMANMAN = m.MANCOD) THEN 1 ELSE 0 END de_plano
              FROM MANUTENCAO m
              WHERE (m.MANDTREQ >= :ini AND m.MANDTREQ < :fim) OR (m.MANDTENCER >= :ini AND m.MANDTENCER < :fim)
            )
            SELECT mes, SUM(solic) solicitadas, SUM(solic_prev) preventivas, SUM(enc) encerradas, SUM(canc) canceladas
            FROM (
              SELECT FORMAT(MANDTREQ,'yyyy-MM') mes, 1 solic, de_plano solic_prev, 0 enc, 0 canc
              FROM base WHERE MANDTREQ >= :ini AND MANDTREQ < :fim
              UNION ALL
              SELECT FORMAT(MANDTENCER,'yyyy-MM'), 0, 0, CASE WHEN MANSIT = 4 THEN 1 ELSE 0 END, CASE WHEN MANSIT = 5 THEN 1 ELSE 0 END
              FROM base WHERE MANDTENCER >= :ini AND MANDTENCER < :fim AND MANSIT IN (4,5)
            ) x GROUP BY mes ORDER BY mes""", ini=ini, fim=fim_)
    return _cacheado(f'os:mensal:{inicio}:{fim}', CACHE_CURTO, buscar)


def custo_pecas_mensal(inicio: date, fim: date) -> list[dict]:
    ini, fim_ = _janela(inicio, fim)

    def buscar():
        return [{'mes': r['mes'], 'custo': _num(r['custo']), 'os': r['n']} for r in _rows("""
            SELECT FORMAT(b.BESTDATA,'yyyy-MM') mes,
                   SUM(CASE WHEN b.BESTSIT = 10 THEN -b.BESTCUSTO ELSE b.BESTCUSTO END) custo, COUNT(DISTINCT b.BESTMAN) n
            FROM BAIXAESTOQUE b
            WHERE b.BESTMAN > 0 AND b.BESTSIT IN (8,10) AND b.BESTDATA >= :ini AND b.BESTDATA < :fim
            GROUP BY FORMAT(b.BESTDATA,'yyyy-MM') ORDER BY 1""", ini=ini, fim=fim_)]
    return _cacheado(f'os:custo:{inicio}:{fim}', CACHE_CURTO, buscar)


def custo_pecas_por_equipamento(inicio: date, fim: date, limite: int = 15) -> list[dict]:
    ini, fim_ = _janela(inicio, fim)

    def buscar():
        return [{'equipamento': r['eqp'], 'equipamento_nome': _txt(r['nome']), 'tag': tag(r['nome']),
                 'custo': _num(r['custo']), 'os': r['n']} for r in _rows(f"""
            SELECT TOP ({int(limite)}) b.BESTEQP eqp, q.EQPNOME nome,
                   SUM(CASE WHEN b.BESTSIT = 10 THEN -b.BESTCUSTO ELSE b.BESTCUSTO END) custo, COUNT(DISTINCT b.BESTMAN) n
            FROM BAIXAESTOQUE b JOIN EQUIPAMENTO q ON q.EQPCOD = b.BESTEQP
            WHERE b.BESTMAN > 0 AND b.BESTEQP > 0 AND b.BESTSIT IN (8,10) AND b.BESTDATA >= :ini AND b.BESTDATA < :fim
            GROUP BY b.BESTEQP, q.EQPNOME ORDER BY custo DESC""", ini=ini, fim=fim_)]
    return _cacheado(f'os:custoeqp:{inicio}:{fim}', CACHE_CURTO, buscar)


def horas_por_mecanico(inicio: date, fim: date, limite: int = 15) -> list[dict]:
    """Horas apontadas (HH.MM convertido) por funcionário, pela data de início do apontamento."""
    ini, fim_ = _janela(inicio, fim)

    def buscar():
        return [{'funcionario': _txt(r['nome']), 'funcao': _txt(r['funcao']), 'horas': round(float(r['horas'] or 0), 1),
                 'os': r['n']} for r in _rows(f"""
            SELECT TOP ({int(limite)}) f.FUNNOME nome, MAX(fc.FUNCNOME) funcao,
                   SUM(FLOOR(mo.MOMHORAS) + (mo.MOMHORAS - FLOOR(mo.MOMHORAS)) * 100.0 / 60
                     + FLOOR(mo.MOMEXTRAS) + (mo.MOMEXTRAS - FLOOR(mo.MOMEXTRAS)) * 100.0 / 60) horas,
                   COUNT(DISTINCT CASE WHEN mo.MOMTIPO = 3 THEN mo.MOMREF END) n
            FROM MOBRAMANUTENCAO mo
            JOIN FUNCIONARIO f ON f.FUNCOD = mo.MOMFUN
            LEFT JOIN FUNCAO fc ON fc.FUNCCOD = mo.MOMFUNC
            WHERE mo.MOMTIPO IN (1, 3) AND mo.MOMINICIO >= :ini AND mo.MOMINICIO < :fim AND mo.MOMINICIO <= GETDATE()
            GROUP BY f.FUNNOME ORDER BY horas DESC""", ini=ini, fim=fim_)]
    return _cacheado(f'os:horas:{inicio}:{fim}', CACHE_CURTO, buscar)


def pendentes_preventivas() -> dict:
    """Última rodada do levantamento de pendências do SGA (foto: só muda quando alguém roda a tela no SGA)."""
    def buscar():
        linhas = _rows("""
            WITH u AS (SELECT p.*, ROW_NUMBER() OVER (PARTITION BY p.MPENEQP, p.MPENPMAN ORDER BY p.MPENCOD DESC) rn
                       FROM MANUTENCAOPENDENTE p
                       WHERE p.MPENCOD = (SELECT MAX(MPENCOD) FROM MANUTENCAOPENDENTE))
            SELECT u.MPENCOD rodada, u.MPENPMAN plano, pm.PMANNOME plano_nome, pm.PMANTPER tper, pm.PMANPER periodo,
                   pm.PMANCMAN classe, u.MPENEQP eqp, q.EQPNOME eqp_nome, ISNULL(q.EQPINATIVO,'N') inativo, u.MPENULTMAN ult_os,
                   NULLIF(u.MPENPROXDATA,'18991230') prox_data, u.MPENRESTHRKM resta, u.MPENVENCIDA vencida, u.MPENSIT os_ativa,
                   (SELECT MAX(NULLIF(m.MANDTENCER,'18991230')) FROM MANUTENCAO m WHERE m.MANCOD = u.MPENULTMAN) ult_fim
            FROM u JOIN PLANOMANUTENCAO pm ON pm.PMANCOD = u.MPENPMAN
            LEFT JOIN EQUIPAMENTO q ON q.EQPCOD = u.MPENEQP
            WHERE u.rn = 1 AND pm.PMANATIVO = 'S'""")
        hoje = date.today()
        itens = []
        for r in linhas:
            prox = r['prox_data']
            atraso_dias = (hoje - prox.date()).days if prox and prox.year > 1900 else None
            itens.append({
                'rodada': r['rodada'], 'plano': r['plano'], 'plano_nome': _txt(r['plano_nome']), 'classe': r['classe'],
                'por': {1: 'horas', 2: 'km', 3: 'dias'}.get(r['tper'], '—'), 'periodo': _num(r['periodo'], 1),
                'equipamento': r['eqp'] or None, 'equipamento_nome': _txt(r['eqp_nome']), 'tag': tag(r['eqp_nome']),
                'equipamento_inativo': _txt(r['inativo']) == 'S',
                'ultima_os': r['ult_os'] or None, 'ultima_em': _data(r['ult_fim']),
                'proxima_data': _data(prox), 'atraso_dias': atraso_dias,
                'resta': _num(r['resta'], 1), 'vencida': _txt(r['vencida']) == 'S',
                'os_ativa': {0: '', 1: 'programada', 2: 'aberta'}.get(r['os_ativa'], ''),
            })
        # A rodada não guarda data confiável (há leituras digitadas no futuro): a referência é a OS
        # encerrada mais recente que ela considerou — mostra se a foto está velha.
        agora = datetime.now().isoformat()
        datas = [i['ultima_em'] for i in itens if i['ultima_em'] and i['ultima_em'] <= agora]
        return {'rodada': itens[0]['rodada'] if itens else None, 'referencia_em': max(datas) if datas else None, 'itens': itens}
    return _cacheado('os:pendentes', CACHE_LONGO, buscar)

"""Leitura do SGA para o mural (só leitura; reaproveita manutencaoOS.erp)."""
from datetime import date, datetime, timedelta

from manutencaoOS import erp as os_erp
from manutencaoOS.erp import ErpIndisponivel, _cacheado, _rows, _txt, tag  # noqa: F401

PREFIXO = 'VEC'


def equipamentos() -> list[dict]:
    """Equipamentos pesados ativos: TAG começa por VEC (móveis: escavadeira, carregadeira, caminhão…)."""
    def buscar():
        linhas = _rows("""
            SELECT q.EQPCOD cod, q.EQPNOME nome, t.TEQPNOME tipo, q.EQPPLACA placa,
                   q.EQPPROPTERC prop, cc.CCNOME cc
            FROM EQUIPAMENTO q
            LEFT JOIN TIPOEQUIPAMENTO t ON t.TEQPCOD = q.EQPTEQP
            LEFT JOIN CENTROCUSTO cc ON cc.CCCOD = q.EQPCC
            WHERE q.EQPNOME LIKE :pref AND ISNULL(q.EQPINATIVO, 'N') <> 'S'
            ORDER BY q.EQPNOME""", pref=PREFIXO + '%')
        out = []
        for r in linhas:
            nome = _txt(r['nome'])
            out.append({'cod': r['cod'], 'tag': tag(nome),
                        'nome': nome.split(' - ', 1)[1].strip() if ' - ' in nome else nome,
                        'tipo': _txt(r['tipo']), 'placa': _txt(r['placa']),
                        'terceiro': _txt(r['prop']) == 'T', 'centro_custo': _txt(r['cc'])})
        return out
    return _cacheado('pesada:equipamentos', 30 * 60, buscar)


_SIT_OS = {0: 'Pendente', 1: 'Programada', 2: 'Aberta', 3: 'Suspensa'}


def problemas_sga() -> dict[int, list[dict]]:
    """Defeitos lançados no SGA (18/12/2026): tarefas corretivas (IMANCATEG C/R) das OS pendentes,
    programadas, abertas ou suspensas, por equipamento. O título da tarefa É o defeito ("VELOCIMETRO NAO
    FUNCIONA"); IMANOBS/IMANCAUSA quando preenchidos. IMANOK = 'S' é tarefa já feita na OS ainda aberta.
    Uma consulta só para toda a frota (~1.600 linhas, 0,3 s), no cache curto do painel de OS."""
    def buscar():
        por: dict[int, list[dict]] = {}
        for r in _rows("""
            SELECT e.EMANEQP eqp, m.MANCOD os, m.MANSIT sit, c.CMANNOME classe,
                   NULLIF(m.MANDTREQ,'18991230') dt_req, i.IMANCOD item, i.IMANOK ok, i.IMANNOME nome,
                   CAST(i.IMANOBS AS varchar(400)) obs, CAST(i.IMANCAUSA AS varchar(300)) causa
            FROM MANUTENCAO m
            JOIN EQUIPAMENTOMANUTENCAO e ON e.EMANMAN = m.MANCOD
            JOIN ITEMMANUTENCAO i ON i.IMANEMAN = e.EMANCOD
            LEFT JOIN CLASSEMANUTENCAO c ON c.CMANCOD = m.MANCMAN
            WHERE m.MANSIT IN (0,1,2,3) AND i.IMANCATEG IN ('C','R') AND e.EMANEQP > 0
            ORDER BY m.MANCOD DESC, i.IMANSEQ"""):
            titulo = (r['nome'] or '').strip()
            if not titulo:
                continue
            obs, causa = (r['obs'] or '').strip(), (r['causa'] or '').strip()
            por.setdefault(int(r['eqp']), []).append({
                'item': r['item'], 'os': r['os'], 'situacao': r['sit'], 'situacao_nome': _SIT_OS.get(r['sit'], ''),
                'classe': (r['classe'] or '').strip(), 'aberta_em': r['dt_req'], 'titulo': titulo,
                'detalhe': ' · '.join(x for x in (obs, f'Causa: {causa}' if causa and causa != obs else '') if x),
                'feito': (r['ok'] or '').strip().upper() == 'S',
            })
        return por
    return os_erp._cacheado('pesada:problemas_sga', os_erp.CACHE_CURTO, buscar)


def paradas_sga() -> dict[tuple[int, int], dict]:
    """18/12/2026: quadro "Equipamento" da OS no SGA (EQUIPAMENTOMANUTENCAO): Parada, Prev. Retorno e
    Retorno de cada equipamento. Quase nunca preenchido até dez/2026; vazio = 30/12/1899.
    Só OS ativas (MANSIT 0–3) com alguma das datas. Chave (OS, equipamento)."""
    def buscar():
        linhas = _rows("""
            SELECT e.EMANMAN os, e.EMANEQP eqp,
                   NULLIF(e.EMANDATAPARADA, '18991230') parada,
                   NULLIF(e.EMANDATAPREVRETORNO, '18991230') prev_retorno,
                   NULLIF(e.EMANDATARETORNO, '18991230') retorno
            FROM EQUIPAMENTOMANUTENCAO e JOIN MANUTENCAO m ON m.MANCOD = e.EMANMAN
            WHERE m.MANSIT IN (0, 1, 2, 3) AND e.EMANEQP > 0
              AND (e.EMANDATAPARADA > '19000102' OR e.EMANDATAPREVRETORNO > '19000102' OR e.EMANDATARETORNO > '19000102')""")
        return [{'os': r['os'], 'eqp': r['eqp'], 'parada': r['parada'], 'prev_retorno': r['prev_retorno'],
                 'retorno': r['retorno']} for r in linhas]
    lista = os_erp._cacheado('pesada:paradas_sga', os_erp.CACHE_CURTO, buscar)
    return {(int(r['os']), int(r['eqp'])): r for r in lista}


def ativas_por_equipamento(codigos: set[int]) -> dict[int, list[dict]]:
    """OS pendentes/programadas/abertas/suspensas dos equipamentos (do cache de 2 min do painel de OS).
    18/12/2026: cada OS leva também parada_em / prev_retorno_em / retorno_em do quadro do SGA."""
    try:
        paradas = paradas_sga()
    except ErpIndisponivel:
        paradas = {}
    por: dict[int, list[dict]] = {}
    for o in os_erp.ativas():
        if o['equipamento'] in codigos:
            p = paradas.get((int(o['os']), int(o['equipamento'])))
            if p:
                o = {**o, 'parada_em': p['parada'], 'prev_retorno_em': p['prev_retorno'], 'retorno_em': p['retorno']}
            por.setdefault(o['equipamento'], []).append(o)
    return por


def por_numeros(numeros: list[int]) -> dict[int, dict]:
    """Resumo das OS pelo número (situação, descrição, datas). Números são inteiros: sem injeção."""
    nums = sorted({int(n) for n in numeros if n})
    if not nums:
        return {}
    from datetime import datetime
    agora = datetime.now()
    sql = os_erp._SELECT_LISTA.format(top='', onde=f"m.MANCOD IN ({','.join(str(n) for n in nums)})", ordem='m.MANCOD')
    return {r['os']: os_erp._linha_os(r, agora) for r in _rows(sql)}


def recentes(equipamento: int, dias: int = 180) -> list[dict]:
    hoje = date.today()
    return os_erp.lista(hoje - timedelta(days=dias), hoje, equipamento=equipamento, limite=40)


def detalhe_os(numero: int):
    return os_erp.detalhe(numero)


# ── Última passagem pela oficina (17/12/2026) ───────────────────────────────────
# Classes que não são oficina: 5 lubrificação industrial, 35 abastecimento (só MDO do comboio).
CLASSES_FORA_OFICINA = (5, 35)


def ultima_oficina(codigos: set[int]) -> dict[int, str]:
    """Data (ISO) da OS encerrada mais recente de cada equipamento, no último ano. Busca sempre
    todos os VEC (um cache só para o mural e o detalhe) e devolve os pedidos."""
    nums = sorted({e['cod'] for e in equipamentos()})
    if not nums:
        return {}

    def buscar():
        desde = date.today() - timedelta(days=365)
        linhas = _rows(f"""
            SELECT e.EMANEQP eqp, MAX(m.MANDTENCER) fim
            FROM MANUTENCAO m JOIN EQUIPAMENTOMANUTENCAO e ON e.EMANMAN = m.MANCOD
            WHERE m.MANSIT = 4 AND m.MANDTENCER >= :desde AND m.MANCMAN NOT IN ({','.join(map(str, CLASSES_FORA_OFICINA))})
              AND e.EMANEQP IN ({','.join(map(str, nums))})
            GROUP BY e.EMANEQP""", desde=desde)
        return {int(r['eqp']): r['fim'].date().isoformat() for r in linhas if r['fim'] and r['fim'].year > 1900}
    todos = _cacheado('pesada:ultima_oficina', 30 * 60, buscar)
    return {c: d for c, d in todos.items() if c in codigos}


# ── Compras do equipamento (17/12/2026) ─────────────────────────────────────────
# ITEMPENDENCIACOMPRA guarda o equipamento (IPCOMEQP) e a OS (IPCOMMAN) da requisição. Regras de
# situação iguais às dos Itens Críticos (catalogos/almoxarifado.py): item 0 pendente, 1 coleta,
# 2 ordem, 3 comprado/recebido; ordem = PROCESSOCOMPRA PCOSIT 1/4, reprovada (PCOSITAPROV 2) não vale
# e item desclassificado (IPCOPCOOC ≠ 0 e ≠ o processo) também não. Produto e serviço entram.
_SQL_COMPRAS = """
    SELECT I.IPCOMCOD ipcom, I.IPCOMITEM item, PC.PCOMPRODSERV ps, PC.PCOMCOD req, PC.PCOMDATA data_req,
           I.IPCOMQUANT quant, I.IPCOMSIT sit, I.IPCOMEQP eqp, I.IPCOMMAN os, PC.PCOMPRIORIDADE prioridade,
           COALESCE(E.ESTQNOME, S.SERVNOME, '') nome, COALESCE(FR.FUNNOME, '') requisitante,
           O.PCOCOD ordem, O.PCODATAORDEM data_ordem, O.PCOSITAPROV aprov, COALESCE(O.FORNOME, '') fornecedor,
           O.IPCOQUANT quant_ordem, O.IPCOQUANTFAT quant_recebida, O.IPCOQUANTCANC quant_cancelada,
           CASE WHEN COALESCE(NULLIF(I.IPCOMPRAZO, 0), NULLIF(O.IPCOPRENT, 0), NULLIF(O.PCOPRENT, 0)) IS NOT NULL
                THEN DATEADD(day, COALESCE(NULLIF(I.IPCOMPRAZO, 0), NULLIF(O.IPCOPRENT, 0), NULLIF(O.PCOPRENT, 0)),
                             CASE WHEN I.IPCOMDATA > '19000101' THEN I.IPCOMDATA ELSE O.PCODATAPED END) END previsao
    FROM ITEMPENDENCIACOMPRA I
    JOIN PENDENCIACOMPRA PC ON PC.PCOMCOD = I.IPCOMPCOM
    LEFT JOIN ESTOQUE E ON E.ESTQCOD = I.IPCOMITEM AND PC.PCOMPRODSERV = 'P'
    LEFT JOIN SERVICO S ON S.SERVCOD = I.IPCOMITEM AND PC.PCOMPRODSERV = 'S'
    LEFT JOIN FUNCIONARIO FR ON FR.FUNCOD = COALESCE(NULLIF(I.IPCOMFUNREQ, 0), PC.PCOMFUNREQ)
    OUTER APPLY (
        SELECT TOP 1 P.PCOCOD, P.PCODATAORDEM, P.PCOSITAPROV, F.FORNOME, P.PCODATAPED, P.PCOPRENT,
               IP.IPCOQUANT, IP.IPCOQUANTFAT, IP.IPCOQUANTCANC, IP.IPCOPRENT
        FROM ITEMPROCESSOCOMPRA IP
        JOIN PROCESSOCOMPRA P ON P.PCOCOD = IP.IPCOPCO
        LEFT JOIN FORNECEDOR F ON F.FORCOD = P.PCOFOR
        WHERE IP.IPCOIPCOM = I.IPCOMCOD AND P.PCOSIT IN (1, 4) AND P.PCOSITAPROV <> 2
          AND (IP.IPCOPCOOC = 0 OR IP.IPCOPCOOC = IP.IPCOPCO)
        ORDER BY P.PCODATAORDEM DESC
    ) O
    WHERE I.IPCOMEQP = :eqp AND PC.PCOMDATA >= :desde AND I.IPCOMSIT IN (0, 1, 2, 3) AND PC.PCOMSIT IN (0, 1, 3)
      -- combustível comprado para o veículo não é peça da manutenção
      AND NOT (PC.PCOMPRODSERV = 'P' AND (I.IPCOMITEM IN ({combustiveis}) OR E.ESTQNOME LIKE 'GASOLINA%' OR E.ESTQNOME LIKE 'ETANOL%'))
    ORDER BY PC.PCOMDATA DESC, I.IPCOMCOD
"""


def compras(equipamento: int, dias: int = 120) -> list[dict]:
    """Itens de requisição feitos para o equipamento (IPCOMEQP) e em que pé está a compra.
    Pela OS (IPCOMMAN) não: há OS "guarda-chuva" (33229) com centenas de itens de outros veículos,
    e o OR derrubava a consulta para 33 s."""
    from combustivel.erp import ITENS

    from . import regras

    def buscar():
        sql = _SQL_COMPRAS.format(combustiveis=','.join(str(int(i)) for i in ITENS))
        return _rows(sql, eqp=int(equipamento), desde=date.today() - timedelta(days=dias))
    return regras.compras(_cacheado(f'pesada:compras:{equipamento}', 3 * 60, buscar), date.today())


# ── Diesel e horímetro (17/12/2026) ─────────────────────────────────────────────
def leituras_diesel(dias: int = 60) -> list[dict]:
    """Abastecimentos com horímetro: os da integração do SGA (bomba e Manager) + as entregas do
    comboio, que ficam só no Manager (situação INTERNO; no SGA a baixa é no carregamento do comboio)."""
    from django.utils import timezone

    from combustivel import erp as comb_erp
    from combustivel.models import Abastecimento
    hoje = date.today()
    desde = hoje - timedelta(days=dias)
    try:
        sga = comb_erp.leituras(desde, hoje)
    except comb_erp.ErpIndisponivel as exc:
        raise ErpIndisponivel(str(exc)) from exc
    inicio = timezone.make_aware(datetime.combine(desde, datetime.min.time()))
    internos = [{'equipamento': a['equipamento'], 'data': timezone.localtime(a['abastecido_em']).replace(tzinfo=None).isoformat(),
                 'horimetro': float(a['horimetro']) if a['horimetro'] is not None else None, 'litros': float(a['litros'])}
                for a in Abastecimento.objects.filter(situacao=Abastecimento.INTERNO, abastecido_em__gte=inicio)
                .values('equipamento', 'abastecido_em', 'horimetro', 'litros')]
    return sga + internos


# ── Foto do cadastro do SGA (17/12/2026) ────────────────────────────────────────
# EQUIPAMENTO.EQPDESENHO guarda um BMP sem compressão (até ~2 MB); em 12/2026, 23 dos 164 VEC tinham.
# Só a chave na lista: ler o BLOB de todos levaria segundos.
def com_foto_sga() -> set[int]:
    def buscar():
        return [int(r['cod']) for r in _rows(
            f"SELECT EQPCOD cod FROM EQUIPAMENTO WHERE EQPNOME LIKE '{PREFIXO}%' AND DATALENGTH(EQPDESENHO) > 100")]
    return set(_cacheado('pesada:com_foto_sga', 30 * 60, buscar))


def foto_sga(cod: int) -> bytes | None:
    linhas = _rows("SELECT EQPDESENHO foto FROM EQUIPAMENTO WHERE EQPCOD = :cod AND DATALENGTH(EQPDESENHO) > 100", cod=int(cod))
    return bytes(linhas[0]['foto']) if linhas and linhas[0]['foto'] else None

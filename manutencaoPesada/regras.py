"""Regras do mural (sem banco nem SGA: testáveis à parte)."""
import unicodedata

from .models import OPERANDO, PARADO, RESTRICAO

ATIVAS = (0, 1, 2, 3)


def _norm(t: str) -> str:
    return unicodedata.normalize('NFD', t or '').encode('ascii', 'ignore').decode().upper()


def sugestao(ativas: list[dict]) -> dict | None:
    """O SGA não tem campo de parada: a condição vem escrita na descrição da OS
    ("EQUIPAMENTO PARADO", "OPERANDO COM RESTRIÇÕES"). Parado vence restrição."""
    achada = None
    for o in sorted(ativas, key=lambda o: -o['os']):
        d = _norm(o.get('descricao', '') + ' ' + (o.get('titulo') or ''))
        if 'PARAD' in d and 'OPERANDO NORMAL' not in d:
            return {'situacao': PARADO, 'os': o['os'], 'texto': o.get('descricao') or o.get('titulo') or ''}
        if 'RESTRI' in d and achada is None:
            achada = {'situacao': RESTRICAO, 'os': o['os'], 'texto': o.get('descricao') or o.get('titulo') or ''}
    return achada


def sugestao_relevante(sug: dict | None, situacao: str) -> dict | None:
    """Só mostra a sugestão quando ela pede algo pior do que o que está marcado."""
    if not sug:
        return None
    peso = {OPERANDO: 0, RESTRICAO: 1, PARADO: 2}
    return sug if peso[sug['situacao']] > peso.get(situacao, 0) else None


def vinculadas_resolvidas(vinculadas: list[dict]) -> bool:
    """Todas as OS ligadas já encerradas/canceladas: hora de liberar o equipamento."""
    return bool(vinculadas) and all(v.get('situacao') not in ATIVAS for v in vinculadas if v.get('situacao') is not None) \
        and any(v.get('situacao') is not None for v in vinculadas)


# ── Compras do equipamento (17/12/2026) ─────────────────────────────────────────
def _n(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _iso(v) -> str | None:
    if not v or getattr(v, 'year', 1900) <= 1900:
        return None
    return v.date().isoformat() if hasattr(v, 'date') else str(v)[:10]


def compras(linhas: list[dict], hoje) -> list[dict]:
    """Uma linha por item de requisição, com a etapa em português. Recebido só fica 30 dias na lista."""
    out = []
    for r in linhas:
        sit = int(_n(r.get('sit')))
        ordem = int(r['ordem']) if r.get('ordem') else None
        previsao = _iso(r.get('previsao')) if ordem else None
        data_req = _iso(r.get('data_req'))
        pedido = _n(r.get('quant_ordem')) - _n(r.get('quant_cancelada'))
        recebido = _n(r.get('quant_recebida'))
        if sit == 2 and not ordem:
            continue                      # "em ordem" sem ordem ativa (reprovada/cancelada)
        if ordem and _n(r.get('quant_ordem')) > 0 and pedido <= 0:
            continue                      # item todo cancelado na ordem
        if sit == 3 or (ordem and pedido > 0 and recebido >= pedido):
            etapa, rotulo = 'recebido', 'Recebido'
        elif sit == 2:
            if int(_n(r.get('aprov'))) == 0:
                etapa, rotulo = 'aprovacao', 'OC aguardando aprovação'
            elif recebido > 0:
                etapa, rotulo = 'parcial', 'Entrega parcial'
            elif previsao and previsao < hoje.isoformat():
                etapa, rotulo = 'atrasada', 'OC atrasada'
            else:
                etapa, rotulo = 'ordem', 'OC emitida'
        elif sit == 1:
            etapa, rotulo = 'coleta', 'Em cotação'
        else:
            etapa, rotulo = 'requisicao', 'Requisição pendente'
        if etapa == 'recebido' and data_req and (hoje - date_fromiso(data_req)).days > 30:
            continue
        out.append({
            'requisicao': int(r['req']), 'data': data_req, 'item': int(_n(r.get('item'))),
            'servico': (r.get('ps') or '').strip() == 'S', 'nome': (r.get('nome') or '').strip() or f"Item {r.get('item')}",
            'quantidade': round(_n(r.get('quant')), 3), 'os': int(r['os']) if r.get('os') else None,
            'ordem': ordem, 'data_ordem': _iso(r.get('data_ordem')), 'fornecedor': (r.get('fornecedor') or '').strip(),
            'previsao': previsao, 'etapa': etapa, 'etapa_rotulo': rotulo,
            'urgente': int(_n(r.get('prioridade'))) == 1, 'requisitante': (r.get('requisitante') or '').strip(),
        })
    peso = {'atrasada': 0, 'aprovacao': 1, 'requisicao': 2, 'coleta': 3, 'ordem': 4, 'parcial': 5, 'recebido': 9}
    out.sort(key=lambda c: (peso[c['etapa']], c['previsao'] or '9999', -(c['requisicao'])))
    return out


def date_fromiso(s: str):
    from datetime import date
    return date.fromisoformat(s[:10])


# ── Diesel (17/12/2026) ─────────────────────────────────────────────────────────
def diesel(leituras: list[dict], equipamento: int, hoje, dias_media: int = 30, dias_barras: int = 14) -> dict:
    """Litros por dia (barras) e L/h no período: litros abastecidos depois da 1ª leitura ÷ horas que o
    horímetro andou (só pares possíveis, como em combustivel.lubrificacao)."""
    from datetime import timedelta

    from combustivel.lubrificacao import _dt, _par_ok
    ls = sorted((l for l in leituras if l.get('equipamento') == equipamento and l.get('data')), key=lambda l: _dt(l['data']))
    inicio_media = hoje - timedelta(days=dias_media - 1)
    janela = [l for l in ls if _dt(l['data']).date() >= inicio_media]
    com_hr = [l for l in janela if l.get('horimetro')]
    horas = sum(b['horimetro'] - a['horimetro'] for a, b in zip(com_hr, com_hr[1:]) if _par_ok(a, b))
    litros_hr = sum(l.get('litros') or 0 for l in com_hr[1:])
    lh = round(litros_hr / horas, 1) if horas >= 5 and litros_hr > 0 else None
    por_dia: dict[str, float] = {}
    for l in ls:
        por_dia[str(l['data'])[:10]] = por_dia.get(str(l['data'])[:10], 0.0) + (l.get('litros') or 0)
    barras = []
    for k in range(dias_barras - 1, -1, -1):
        d = (hoje - timedelta(days=k)).isoformat()
        barras.append({'dia': d, 'litros': round(por_dia.get(d, 0.0), 1)})
    return {'litros_hora': lh, 'horas': round(horas, 1) if horas else None,
            'litros': round(sum(l.get('litros') or 0 for l in janela), 1), 'dias': dias_media, 'barras': barras}


# ── Disponibilidade (17/12/2026) ────────────────────────────────────────────────
def disponibilidade(historico: list[tuple], agora, dias: int = 30) -> dict:
    """% do tempo fora de PARADO nos últimos ``dias``, pela linha do tempo da situação.
    ``historico``: [(em, situacao)] em qualquer ordem. Antes do 1º registro conta como operando
    (o mural começou em 16/12/2026), por isso a resposta diz desde quando há registro."""
    from datetime import timedelta
    inicio = agora - timedelta(days=dias)
    eventos = sorted(historico)
    sit_inicio = OPERANDO
    for em, s in eventos:
        if em <= inicio:
            sit_inicio = s
    parado = 0.0
    atual, desde = sit_inicio, inicio
    for em, s in eventos:
        if em <= inicio:
            continue
        if atual == PARADO:
            parado += (em - desde).total_seconds()
        atual, desde = s, em
    if atual == PARADO:
        parado += (agora - desde).total_seconds()
    total = (agora - inicio).total_seconds()
    return {'percentual': round(100 * (1 - parado / total), 1) if total else None, 'dias': dias,
            'horas_parado': round(parado / 3600, 1),
            'registro_desde': eventos[0][0] if eventos else None}


# ── Parado por OS aberta (17/12/2026, pedido do Gustavo: "se tiver OS aberta, considerar ele parado") ──
# Só OS na situação Aberta (MANSIT 2) aberta nos últimos DIAS_OS_PARADO dias: há OS esquecidas abertas desde
# 2022 (60 dos 164 VEC ficariam parados). É calculado, não gravado: encerrou a OS no SGA, volta a operar.
# Parado marcado à mão no Manager continua valendo; restrição + OS aberta vira parado.
DIAS_OS_PARADO = 30


def _quando(v):
    from datetime import datetime
    if v is None or v == '':
        return None
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(v)[:19])
    except ValueError:
        return None


def data_na_observacao(texto: str | None, limite=None):
    """Data que a manutenção escreve na observação da OS ("CONTINUACAO DA OS 142760 DE 10/11/2026"): é quando
    o equipamento parou de fato. A mais antiga válida, até `limite` (a abertura) e no máximo 2 anos antes."""
    import re
    from datetime import datetime, timedelta
    achadas = []
    for d, m, a in re.findall(r'(?<!\d)(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})(?!\d)', texto or ''):
        ano = int(a) + (2000 if len(a) == 2 else 0)
        try:
            dt = datetime(ano, int(m), int(d))
        except ValueError:
            continue
        if limite and (dt > limite or dt < limite - timedelta(days=730)):
            continue
        achadas.append(dt)
    return min(achadas) if achadas else None


def os_que_para(ativas: list[dict], agora) -> dict | None:
    """OS que deixa o equipamento parado, ou None.

    18/12/2026 — campo "Parada" do equipamento na OS do SGA (parada_em) manda: preenchido, o equipamento
    está parado desde ele (OS ativa em qualquer situação, sem limite de dias); "Retorno" preenchido
    (retorno_em) libera mesmo com a OS aberta. Sem Parada, vale a regra de 17/12: OS Aberta parada há até
    DIAS_OS_PARADO dias, desde a data da observação ou, sem ela, a abertura.
    Com várias, vale a que parou primeiro."""
    import re
    agora = agora.replace(tzinfo=None)
    candidatas = []
    for o in ativas or []:
        retorno = _quando(o.get('retorno_em'))
        if retorno and retorno <= agora:
            continue
        parada = _quando(o.get('parada_em'))
        aberta = _quando(o.get('aberta_em'))
        obs = (o.get('descricao') or '').strip()
        if parada:
            if parada > agora:
                continue
            desde, origem, data_obs = parada, 'parada', None
        else:
            if o.get('situacao') != 2 or not aberta:
                continue
            data_obs = data_na_observacao(obs, aberta)
            # 17/12/2026: os 30 dias contam da data da observação (quando a máquina parou), não da abertura
            if (agora - (data_obs or aberta)).days > DIAS_OS_PARADO:
                continue
            desde, origem = data_obs or aberta, 'observacao' if data_obs else 'abertura'
        cont = re.search(r'\bOS\s*(?:N[º°O.]?\s*)?(\d{4,7})', obs, re.I)
        prev = _quando(o.get('prev_retorno_em'))
        candidatas.append({'os': o['os'], 'aberta_em': aberta, 'desde': desde, 'desde_origem': origem,
                           'desde_observacao': origem == 'observacao', 'observacao': obs,
                           'previsao_retorno': prev.date() if prev else None,
                           'continuacao_de': int(cont.group(1)) if cont and 'CONTINUA' in obs.upper() else None,
                           'titulo': (o.get('titulo') or '').strip(), 'tipo_nome': o.get('tipo_nome') or ''})
    if not candidatas:
        return None
    escolhida = min(candidatas, key=lambda c: (c['desde'], c['os']))
    return {**escolhida, 'n_os': len(candidatas)}


def aplicar_os(sit: dict, os_aberta: dict | None, nome_parado: str) -> dict:
    """Situação que o mural mostra: a do Manager, ou PARADO pela OS aberta no SGA."""
    if not os_aberta or sit.get('situacao') == PARADO:
        return {**sit, 'parado_por_os': None}
    texto = f"OS {os_aberta['os']} aberta no SGA" + (f": {os_aberta['titulo']}" if os_aberta['titulo'] else '')
    return {**sit, 'situacao_manual': sit.get('situacao'), 'situacao': PARADO, 'situacao_nome': nome_parado,
            'problema': sit.get('problema') or texto, 'desde': os_aberta['desde'],
            'previsao_retorno': sit.get('previsao_retorno') or os_aberta.get('previsao_retorno'),
            'parado_por_os': os_aberta}

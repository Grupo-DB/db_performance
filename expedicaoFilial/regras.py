"""
Contas da planilha PEDIDOS_TESTE_automatizado, sem banco e sem SGA (testáveis).

- Status (coluna O de MOVIMENTOS): CANCELADO > saída marcada (ENTREGUE ou
  RETIROU) > AGENDADO (tem data prevista ou espaço da retira) > ABERTO.
- Alertas (coluna W) + dois que só existem porque agora o SGA está junto:
  faturado no SGA sem saída marcada e cancelado no SGA.
- Estoque (aba ESTOQUE): físico = saldo inicial + entradas − saídas a partir da
  data do saldo inicial; disponível = físico − agendado − sem previsão.
- Mínimo/máximo sugerido (aba DEMANDA MPA): P90 e média das últimas N semanas
  fechadas, cobertura em dias úteis, arredondado para palete cheio.
"""
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

ABERTO, AGENDADO, ENTREGUE, RETIROU, CANCELADO = 'ABERTO', 'AGENDADO', 'ENTREGUE', 'RETIROU', 'CANCELADO'
REGULAR, OCASIONAL, SOB_ENCOMENDA = 'REGULAR', 'OCASIONAL', 'SOB ENCOMENDA'


def f(valor) -> float:
    if valor is None:
        return 0.0
    return float(valor)


# ── Produtos e códigos ──────────────────────────────────────────────────────

def mapa_codigos(produtos) -> dict[int, tuple]:
    """ESTQCOD → (produto, fator). Um código pertence a um produto só."""
    mapa = {}
    for p in produtos:
        for c in p.codigos or []:
            try:
                cod = int(c['cod'] if isinstance(c, dict) else c)
                fator = f(c.get('fator', 1) if isinstance(c, dict) else 1) or 1.0
            except (TypeError, ValueError, KeyError):
                continue
            mapa.setdefault(cod, (p, fator))
    return mapa


def peso_item(item_qtd: float, produto, peso_sga_kg: float) -> float:
    """
    Peso do SGA quando houver (é o do faturamento e acerta códigos de 20 e 25 kg
    agrupados num produto só, como a MÉDIA); sem ele, o peso do cadastro da filial.
    """
    if f(peso_sga_kg) > 0:
        return round(f(peso_sga_kg), 3)
    if produto is not None and f(produto.peso_kg) > 0:
        return round(item_qtd * f(produto.peso_kg), 3)
    return 0.0


def paletes_item(item_qtd: float, produto) -> float:
    if produto is None or f(produto.un_palete) <= 0:
        return 0.0
    return round(item_qtd / f(produto.un_palete), 3)


# ── Status e alertas ────────────────────────────────────────────────────────

def status(p) -> str:
    if p.cancelado:
        return CANCELADO
    if p.data_saida:
        return RETIROU if (p.forma and p.forma.retira) else ENTREGUE
    if p.data_prevista or p.espaco_retira:
        return AGENDADO
    return ABERTO


def na_agenda(p) -> bool:
    """Linha que entra na AGENDA MUNCK (fMunck): forma do munck, data e motorista, não cancelada."""
    return bool(p.forma and p.forma.agenda_munck and p.data_prevista and p.motorista_id and not p.cancelado)


def ocupa_retira(p) -> bool:
    """fRetira: forma retira, espaço preenchido, ainda não saiu e não cancelada."""
    return bool(p.forma and p.forma.retira and p.espaco_retira and not p.data_saida and not p.cancelado)


def chave_viagem(p) -> tuple:
    return (p.data_prevista, p.motorista_id, max(1, p.viagem or 1))


@dataclass
class Totais:
    peso_kg: float = 0.0
    paletes: float = 0.0
    itens: int = 0
    pedidos: list = field(default_factory=list)


def totais_viagens(progs, totais_prog: dict) -> dict[tuple, Totais]:
    """Soma peso e paletes de cada viagem (dia + motorista + nº da viagem)."""
    viagens: dict[tuple, Totais] = defaultdict(Totais)
    for p in progs:
        if not na_agenda(p):
            continue
        t = viagens[chave_viagem(p)]
        peso, paletes, itens = totais_prog[p.pk]
        t.peso_kg += peso
        t.paletes += paletes
        t.itens += itens
        t.pedidos.append(p.pk)
    return viagens


def alertas(progs, totais_prog: dict, config, hoje: date | None = None) -> dict[int, list[str]]:
    hoje = hoje or date.today()
    viagens = totais_viagens(progs, totais_prog)
    ocupacao: dict[int, set] = defaultdict(set)
    for p in progs:
        if ocupa_retira(p):
            ocupacao[p.espaco_retira].add(p.pedido_sga or f'id{p.pk}')
    saida: dict[int, list[str]] = {}
    peso_max = f(config.munck_peso_max_kg)
    paletes_max = f(config.munck_paletes_max)
    for p in progs:
        st = status(p)
        a: list[str] = []
        if st == CANCELADO:
            saida[p.pk] = a
            continue
        if not p.pedido_sga:
            a.append('SEM Nº PEDIDO')
        itens = list(p.itens.all())
        if not itens:
            a.append('SEM PRODUTO')
        if any(i.produto_id is None for i in itens):
            a.append('PRODUTO NÃO CADASTRADO')
        if any(f(i.quantidade) <= 0 for i in itens):
            a.append('SEM QUANTIDADE')
        if p.forma and p.forma.agenda_munck and not p.data_saida and not (p.data_prevista and p.motorista_id):
            a.append('MUNCK SEM DATA/MOTORISTA')
        if p.forma and p.forma.retira and st == ABERTO:
            a.append('RETIRA SEM ESPAÇO')
        if ocupa_retira(p) and len(ocupacao[p.espaco_retira]) > 1:
            a.append('ESPAÇO COM OUTRO PEDIDO')
        if p.espaco_retira and config.espacos_retira and p.espaco_retira > config.espacos_retira:
            a.append('ESPAÇO INEXISTENTE')
        if na_agenda(p):
            v = viagens[chave_viagem(p)]
            if peso_max and v.peso_kg > peso_max + 0.001:
                a.append('VIAGEM ACIMA DO PESO')
            if paletes_max and v.paletes > paletes_max + 0.001:
                a.append('VIAGEM ACIMA DE PALETES')
        if p.pedido_sga and p.sga_situacao == 2:
            a.append('CANCELADO NO SGA')
        elif p.pedido_sga and not p.sga_saldo and not p.data_saida:
            a.append('FATURADO NO SGA — CONFIRMAR SAÍDA')
        if p.data_saida and p.pedido_sga and p.sga_saldo and p.sga_situacao == 0 and p.data_saida <= hoje - timedelta(days=3):
            a.append('SAIU, MAS O SGA AINDA TEM SALDO')
        if not p.forma and not p.data_saida:
            a.append('SEM FORMA DE ENTREGA')
        saida[p.pk] = a
    return saida


# ── Demanda e mínimo/máximo ─────────────────────────────────────────────────

def segunda(d: date) -> date:
    return d - timedelta(days=d.weekday())


def percentil_inclusivo(valores: list[float], p: float) -> float:
    """PERCENTILE do Excel (inclusivo, interpolação linear)."""
    if not valores:
        return 0.0
    v = sorted(valores)
    pos = p * (len(v) - 1)
    baixo = math.floor(pos)
    alto = math.ceil(pos)
    if baixo == alto:
        return v[int(pos)]
    return v[baixo] + (v[alto] - v[baixo]) * (pos - baixo)


def roundup(x: float) -> int:
    """ROUNDUP(x, 0) do Excel: afasta do zero."""
    return int(math.ceil(x - 1e-9)) if x >= 0 else -int(math.ceil(-x - 1e-9))


def semanas_da_demanda(hoje: date, n: int) -> list[date]:
    """As N últimas semanas FECHADAS (segunda a domingo), da mais antiga à mais recente."""
    atual = segunda(hoje)
    return [atual - timedelta(weeks=k) for k in range(n, 0, -1)]


def demanda(produtos, vendas: list[dict], config, hoje: date | None = None) -> dict[int, dict]:
    """
    Por produto: quantidade por semana, média, P90, classificação e o mínimo e
    máximo sugeridos — a aba DEMANDA MPA, recalculada com a venda do SGA.
    """
    hoje = hoje or date.today()
    semanas = semanas_da_demanda(hoje, config.semanas_demanda)
    indice = {s: i for i, s in enumerate(semanas)}
    mapa = mapa_codigos(produtos)
    por_produto: dict[int, list[float]] = {p.pk: [0.0] * len(semanas) for p in produtos}
    for v in vendas:
        par = mapa.get(v['cod'])
        if par is None or not v['data']:
            continue
        produto, fator = par
        d = v['data'] if isinstance(v['data'], date) else date.fromisoformat(v['data'])
        i = indice.get(segunda(d))
        if i is not None:
            por_produto[produto.pk][i] += v['quantidade'] * fator
    dias = max(1, config.dias_uteis_semana)
    cob_min, cob_max = f(config.cobertura_min_dias), f(config.cobertura_max_dias)
    saida = {}
    for p in produtos:
        serie = [round(x, 2) for x in por_produto[p.pk]]
        com_venda = sum(1 for x in serie if x > 0)
        media = sum(serie) / len(serie) if serie else 0.0
        p90 = percentil_inclusivo(serie, 0.9)
        media_dia = media / dias
        palete = f(p.un_palete) or 1.0
        if com_venda >= config.semanas_regular:
            classe = REGULAR
        elif com_venda >= config.semanas_ocasional:
            classe = OCASIONAL
        else:
            classe = SOB_ENCOMENDA
        if classe == REGULAR:
            minimo = roundup(p90 / dias * cob_min / palete) * palete
            maximo = roundup((minimo + media_dia * (cob_max - cob_min)) / palete) * palete
        elif classe == OCASIONAL:
            minimo = 0.0
            maximo = roundup(p90 / palete) * palete
        else:
            minimo, maximo = 0.0, None
        saida[p.pk] = {
            'semanas': serie,
            'semanas_com_venda': com_venda,
            'media_semanal': round(media, 2),
            'p90': round(p90, 2),
            'media_dia': round(media_dia, 2),
            'classificacao': classe,
            'minimo_sugerido': round(minimo, 2),
            'maximo_sugerido': None if maximo is None else round(maximo, 2),
        }
    return saida


# ── Estoque ─────────────────────────────────────────────────────────────────

def situacao_estoque(fisico: float, disponivel: float, minimo, maximo) -> str:
    if fisico < 0:
        return 'SALDO NEGATIVO'
    if disponivel < 0:
        return 'FALTA P/ PEDIDOS'
    if minimo is not None and disponivel < minimo:
        return 'ABAIXO DO MÍNIMO'
    if maximo is not None and disponivel > maximo:
        return 'ACIMA DO MÁXIMO'
    return 'OK'


def estoque(produtos, config, movimentos, progs, demanda_por_produto: dict, sga: dict[int, float] | None,
            hoje: date | None = None, semana: date | None = None) -> list[dict]:
    """
    ``movimentos``: MovimentoEstoque; ``progs``: Programacao com itens (pré-carregados).
    ``sga``: saldo físico do SGA por código (None = não deu para consultar).
    ``semana``: segunda-feira do quadro "movimento do dia" (venda × transf por dia).
    """
    hoje = hoje or date.today()
    inicio = config.data_saldo_inicial
    semana = semana or segunda(hoje)
    dias_semana = [semana + timedelta(days=k) for k in range(6)]

    def conta(d):
        return inicio is None or d >= inicio

    entradas = defaultdict(float)
    ajustes_menos = defaultdict(float)
    dia_transf = defaultdict(lambda: defaultdict(float))
    for m in movimentos:
        if m.tipo == 'AJUSTE-':
            if conta(m.data):
                ajustes_menos[m.produto_id] += f(m.quantidade)
            continue
        if conta(m.data):
            entradas[m.produto_id] += f(m.quantidade)
        if m.tipo == 'TRANSF' and m.data in dias_semana:
            dia_transf[m.produto_id][m.data] += f(m.quantidade)

    saidas = defaultdict(float)
    agendado = defaultdict(float)
    sem_previsao = defaultdict(float)
    dia_venda = defaultdict(lambda: defaultdict(float))
    # 09/12/2026: pedidos do SGA na agenda — entrada do pedido (PEDDATA; o SGA não tem previsão de entrega preenchida),
    # o que está programado para o dia e a lista dos pedidos em aberto do produto.
    dia_pedido = defaultdict(lambda: defaultdict(float))
    dia_pedido_n = defaultdict(lambda: defaultdict(set))
    dia_prog = defaultdict(lambda: defaultdict(float))
    abertos = defaultdict(list)
    for p in progs:
        st = status(p)
        if st == CANCELADO:
            continue
        por_produto = defaultdict(float)
        for i in p.itens.all():
            if i.produto_id is None:
                continue
            q = f(i.quantidade)
            por_produto[i.produto_id] += q
            if st in (ENTREGUE, RETIROU):
                if conta(p.data_saida):
                    saidas[i.produto_id] += q
                if p.data_saida in dias_semana:
                    dia_venda[i.produto_id][p.data_saida] += q
            elif st == AGENDADO:
                agendado[i.produto_id] += q
                if p.data_prevista in dias_semana:
                    dia_prog[i.produto_id][p.data_prevista] += q
            else:
                sem_previsao[i.produto_id] += q
        for prod, q in por_produto.items():
            if p.data_pedido in dias_semana:
                dia_pedido[prod][p.data_pedido] += q
                dia_pedido_n[prod][p.data_pedido].add(p.pk)
            if st in (ABERTO, AGENDADO):
                abertos[prod].append({
                    'id': p.pk, 'pedido': p.pedido_sga, 'data': p.data_pedido.isoformat() if p.data_pedido else None,
                    'cliente': p.cliente, 'cidade': p.cidade, 'quantidade': round(q, 2), 'status': st,
                    'data_prevista': p.data_prevista.isoformat() if p.data_prevista else None,
                    'faturado_sga': bool(p.pedido_sga) and not p.sga_saldo,
                })

    semanas_decorridas = max(1.0, ((hoje - inicio).days / 7) if inicio else 1.0)
    linhas = []
    for p in produtos:
        dem = demanda_por_produto.get(p.pk) or {}
        sug_min = dem.get('minimo_sugerido')
        sug_max = dem.get('maximo_sugerido')
        minimo = f(p.minimo) if p.minimo is not None else sug_min
        maximo = f(p.maximo) if p.maximo is not None else sug_max
        saida_total = saidas[p.pk] + ajustes_menos[p.pk]
        fisico = f(p.saldo_inicial) + entradas[p.pk] - saida_total
        disponivel = fisico - agendado[p.pk] - sem_previsao[p.pk]
        situacao = situacao_estoque(fisico, disponivel, minimo, maximo)
        repor = 0.0
        if minimo is not None and disponivel < minimo:
            repor = (maximo if maximo is not None else minimo) - disponivel
        palete = f(p.un_palete) or 1.0
        saldo_sga = None
        if sga is not None:
            saldo_sga = 0.0
            for c in p.codigos or []:
                cod = int(c['cod'] if isinstance(c, dict) else c)
                fator = f(c.get('fator', 1) if isinstance(c, dict) else 1) or 1.0
                saldo_sga += f(sga.get(cod, 0)) * fator
            saldo_sga = round(saldo_sga, 2)
        linhas.append({
            'produto': p.pk,
            'nome': p.nome,
            'un_palete': f(p.un_palete),
            'saldo_inicial': f(p.saldo_inicial),
            'entradas': round(entradas[p.pk], 2),
            'saidas': round(saida_total, 2),
            'fisico': round(fisico, 2),
            'agendado': round(agendado[p.pk], 2),
            'sem_previsao': round(sem_previsao[p.pk], 2),
            'disponivel': round(disponivel, 2),
            'minimo': minimo,
            'maximo': maximo,
            'minimo_manual': p.minimo is not None,
            'maximo_manual': p.maximo is not None,
            'minimo_sugerido': sug_min,
            'maximo_sugerido': sug_max,
            'classificacao': dem.get('classificacao'),
            'situacao': situacao,
            'repor': round(max(repor, 0.0), 2),
            'repor_paletes': roundup(repor / palete) if repor > 0 else 0,
            'media_semanal_saidas': round(saidas[p.pk] / semanas_decorridas, 2),
            'media_semanal_demanda': dem.get('media_semanal'),
            'saldo_sga': saldo_sga,
            'diferenca_sga': None if saldo_sga is None else round(fisico - saldo_sga, 2),
            'dias': [{'data': d.isoformat(), 'venda': round(dia_venda[p.pk][d], 2), 'transf': round(dia_transf[p.pk][d], 2),
                      'pedidos': round(dia_pedido[p.pk][d], 2), 'pedidos_n': len(dia_pedido_n[p.pk][d]),
                      'programado': round(dia_prog[p.pk][d], 2)}
                     for d in dias_semana],
            # Programados primeiro (pela data), depois os sem previsão do mais antigo ao mais novo.
            'pedidos_abertos': sorted(abertos[p.pk], key=lambda x: (x['data_prevista'] is None, x['data_prevista'] or '',
                                                                   x['data'] or '', x['pedido'] or 0)),
        })
    return linhas


def miniatura_produto(conteudo: bytes, lado: int = 800) -> tuple[bytes, str]:
    """Foto do produto reduzida (≤ `lado` px), girada pelo EXIF. PNG/WEBP com transparência ficam PNG; o resto JPEG."""
    import io
    from PIL import Image, ImageOps

    img = Image.open(io.BytesIO(conteudo))
    img = ImageOps.exif_transpose(img)
    img.thumbnail((lado, lado))
    saida = io.BytesIO()
    if img.mode in ('RGBA', 'LA', 'P') and ('transparency' in img.info or img.mode != 'P'):
        img.convert('RGBA').save(saida, 'PNG', optimize=True)
        return saida.getvalue(), 'png'
    img.convert('RGB').save(saida, 'JPEG', quality=85, optimize=True)
    return saida.getvalue(), 'jpg'


# ── Fretes ──────────────────────────────────────────────────────────────────

def frete(cidade, config) -> dict:
    """Uma linha da aba FRETES com as colunas calculadas."""
    total_munck = f(cidade.pedagio_munck) + f(cidade.retorno_munck)
    ton_padrao = f(config.frete_munck_ton_padrao) or 12
    ton_aut = f(config.frete_munck_ton_autorizado) or 14
    pedagio_ze = f(cidade.pedagio_ze) if cidade.pedagio_ze is not None else f(cidade.pedagio_munck) / 2
    total_ze = f(cidade.frete_ze) * (1 + f(config.frete_ze_acrescimo_pct) / 100) + pedagio_ze
    # Colunas K, L e M da planilha: cal/argamassa por tonelada, +10% e finaliza sem desconto (+25% sobre L).
    ze_cal_arg = total_ze / (f(config.frete_ze_ton) or 15)
    ze_mais = ze_cal_arg * (1 + f(config.frete_ze_mais_pct) / 100)
    ze_fin = ze_mais * (1 + f(config.frete_ze_fin_pct) / 100)
    munck_ton = total_munck / ton_padrao
    return {
        'munck_total': round(total_munck, 2),
        'munck_ton_padrao': round(munck_ton, 2),
        'munck_ton_autorizado': round(total_munck / ton_aut, 2),
        'ze_pedagio': round(pedagio_ze, 2),
        'ze_total': round(total_ze, 2),
        'ze_cal_arg': round(ze_cal_arg, 2),
        'ze_mais': round(ze_mais, 2),
        'ze_fin': round(ze_fin, 2),
        # "Entregas com descarga" = o preço do munck por tonelada (coluna N = F).
        'com_descarga': round(munck_ton, 2),
    }


def para_decimal(valor) -> Decimal | None:
    if valor in (None, ''):
        return None
    return Decimal(str(valor))


# ── Aba TABELA ──────────────────────────────────────────────────────────────

def frete_tabela(preco, config) -> tuple[float | None, float | None]:
    """
    (valor do frete, revenda + frete) de uma linha da tabela — colunas G e H da
    planilha: G = revenda × % (argamassa 9,86% / cal 8,64%), H = revenda + G.
    Sem preço de revenda ou sem tipo de frete, os dois ficam vazios.
    """
    if preco.preco_revenda is None or not preco.frete:
        return None, None
    pct = config.frete_pct_cal if preco.frete == 'cal' else config.frete_pct_argamassa
    valor = f(preco.preco_revenda) * f(pct) / 100
    return round(valor, 2), round(f(preco.preco_revenda) + valor, 2)


# ── Aba AVISO REAJUSTE ──────────────────────────────────────────────────────

_COD_NO_FIM = re.compile(r'^(?P<nome>.*?)[\s\-–]+(?P<cod>\d{2,7})\s*$')


def separar_cliente_codigo(texto: str) -> tuple[str, int | None]:
    """'FERRAGEM SANTOS - 15072' → ('FERRAGEM SANTOS', 15072); 'CREMA 7124' também; sem número fica o nome."""
    texto = ' '.join((texto or '').split())
    m = _COD_NO_FIM.match(texto)
    if not m or not m.group('nome').strip(' -–'):
        return texto.upper(), None
    return m.group('nome').strip(' -–').upper(), int(m.group('cod'))


# ── Aba CARREGAMENTO ────────────────────────────────────────────────────────

KG_SACO_CAPACIDADE = 20


def volumes_capacidade(carga: dict) -> float:
    """
    Quanto a carga ocupa da capacidade, em sacos. Transferência para a filial
    não conta (na planilha a linha TRANSF fica sem número). Carga cuja
    quantidade vem em toneladas (o cimento da Buenas: 15 "volumes" = 15 t)
    vira sacos de 20 kg — os 750 que a planilha lança.
    """
    if carga.get('transferencia') and not carga.get('clientes'):
        return 0.0
    volumes, peso_t = f(carga.get('volumes')), f(carga.get('peso_t'))
    if peso_t > 0 and volumes <= peso_t * 1.01:
        return round(peso_t * 1000 / KG_SACO_CAPACIDADE, 1)
    return volumes


def carregamento_por_dia(dias: list[date], cargas: list[dict], avulsas: list, capacidades: dict, padrao: int) -> list[dict]:
    """
    Por dia: capacidade (a do dia ou a padrão), o que já está carregado e a sobra
    — a conta "=3000-E2-E3-…" do topo de cada dia na planilha. Entram as cargas
    da equipe (ver volumes_capacidade) e as lançadas à mão; as outras cargas da
    matriz e as transferências não disputam esse espaço.
    """
    saida = []
    for d in dias:
        iso = d.isoformat()
        do_dia = [c for c in cargas if c.get('data') == iso and c.get('da_equipe')]
        av = [a for a in avulsas if a.data == d]
        carregado = sum(volumes_capacidade(c) for c in do_dia) + sum(f(a.volumes) for a in av)
        cap = capacidades.get(d)
        capacidade = int(cap.capacidade) if cap else int(padrao)
        saida.append({
            'data': iso,
            'capacidade': capacidade,
            'capacidade_do_dia': bool(cap),
            'observacao': cap.observacao if cap else '',
            'carregado': round(carregado, 1),
            'sobra': round(capacidade - carregado, 1),
        })
    return saida

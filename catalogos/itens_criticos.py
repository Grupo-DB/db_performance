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
- `item.somar_fabrica` (10/12/2026, por item; padrão só o almox): a projeção do item — cobertura, situação,
  sugestão e a parte dele nos somados por seção — usa GERAL + FÁBRICA. O consumo continua a saída do GERAL: no período da média ela é o que entrou na fábrica, que
  é o que a fábrica gastou mais/menos a variação do saldo dela (o mesmo ritmo, sem contar duas vezes);
- compra em andamento = a mesma do Almoxarifado (requisição/coleta/ordem, nota pendente).

Situação (a coluna "AVISO" das planilhas):
- sob_demanda: marcado "não comprar" — fica na lista, sem aviso;
- silenciado (15/12/2026): marcado "não gerar avisos" — acompanha e soma normalmente, mas não avisa
  (`situacao_real` diz o que seria);
- sem_estoque: estoque zero com consumo;
- atencao: cobertura abaixo de `atencao_dias` (planilha: "estoque < média do mês"/"< consumo de 30 dias");
- excesso: cobertura acima de `excesso_dias` (só embalagens: "> consumo de 90 dias");
- sem_consumo: não saiu nada nos últimos `base_dias` nem nos últimos 365 dias (16/12/2026: com consumo
  só no ano, a média do item é a de 365 dias — `media_12m`);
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
# 16/12/2026: peça de desgaste (revestimento, martelo) sai de tempos em tempos: sem consumo na base da lista,
# mas com consumo no ano, a média do item passa a ser a dos 365 dias (marcada `media_12m`).
ANO_DIAS = 365
SITUACOES = ('sem_estoque', 'atencao', 'ok', 'excesso', 'sem_consumo', 'sob_demanda', 'silenciado')
DIAS_NOVO = 30   # selo "Novo" no item que entrou na lista (à mão ou pelo grupo do SGA)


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
            # 16/12/2026: últimos 365 dias — reserva para a média quando a base da lista não pega consumo.
            'ano': max(0.0, round(float(g.CONS_Q[idade < ANO_DIAS].sum()), 3)),
            'ano_valor': max(0.0, round(float(g.CONS_V[idade < ANO_DIAS].sum()), 2)) if 'CONS_V' in g else 0.0,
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
    fabrica = max(0.0, _n(getattr(r, 'SALDO_FABRICA', 0.0))) if r is not None else 0.0
    somar = bool(getattr(it, 'somar_fabrica', False))
    estoque = saldo + fabrica if somar else saldo          # o estoque da projeção
    base_q = _n(cons.get('base'))
    cons_dia = base_q / lista.base_dias if lista.base_dias else 0.0
    cons_dia_valor = _n(cons.get('base_valor')) / lista.base_dias if lista.base_dias else 0.0
    media_12m = cons_dia <= 0 and _n(cons.get('ano')) > 0 and (lista.base_dias or 0) < ANO_DIAS
    if media_12m:
        cons_dia = _n(cons.get('ano')) / ANO_DIAS
        cons_dia_valor = _n(cons.get('ano_valor')) / ANO_DIAS
    cobertura = round(estoque / cons_dia, 1) if cons_dia > 0 else None
    compra = ax.resumo_compra(getattr(r, 'COMPRAS', None) if r is not None else None)
    rg = regra(it, lista)
    real = situacao(estoque, cons_dia, cobertura, rg['atencao_dias'], rg['excesso_dias'], it.nao_comprar)
    sem_aviso = bool(getattr(it, 'sem_aviso', False))
    sit = 'silenciado' if sem_aviso and real != 'sob_demanda' else real
    alvo = cons_dia * rg['atencao_dias']
    sugestao = max(0.0, alvo - estoque - compra['em_compra']) if real in ('sem_estoque', 'atencao') else 0.0
    custo = (_n(r.VALOR) / saldo if saldo > 0 else _n(getattr(r, 'CUSTO', 0.0))) if r is not None else 0.0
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
        'sem_aviso': sem_aviso,
        'situacao_real': real,
        'observacao': it.observacao,
        'observacao_por': ins.nome_usuario(it.observacao_por) if it.observacao_por_id else '',
        'observacao_em': it.observacao_em.isoformat() if it.observacao_em else None,
        'saldo': round(saldo, 3),
        'saldo_fabrica': round(_n(getattr(r, 'SALDO_FABRICA', 0.0)), 3) if r is not None else 0.0,
        'somar_fabrica': somar,
        'estoque_projecao': round(estoque, 3),
        'valor_projecao': round(_n(getattr(r, 'VALOR', 0.0)) + (fabrica * custo if somar else 0.0), 2) if r is not None else 0.0,
        # O df do almoxarifado soma as filiais e guarda só o VALOR (o CUSTO some no groupby): custo = valor ÷ saldo.
        'custo': round(_n(r.VALOR) / saldo, 4) if r is not None and saldo > 0 else round(_n(getattr(r, 'CUSTO', 0.0)), 4) if r is not None else 0.0,
        'valor': round(_n(getattr(r, 'VALOR', 0.0)), 2) if r is not None else 0.0,
        'minimo_sga': round(_n(getattr(r, 'MINIMO_SGA', getattr(r, 'MINIMO', 0.0))), 3) if r is not None else 0.0,
        'consumo_meses': cons.get('meses') or [0.0] * MESES,
        'consumo_janelas': {str(n): _n((cons.get('janelas') or {}).get(n)) for n in JANELAS},
        'media_mensal': round(cons_dia * 30, 3),
        'consumo_dia': round(cons_dia, 4),
        'consumo_dia_valor': round(cons_dia_valor, 4),
        'media_12m': media_12m,
        'cobertura_dias': cobertura,
        'situacao': sit,
        'regra': rg,
        'sugestao': round(sugestao, 3),
        'tem_foto': bool(getattr(r, 'TEM_FOTO', False)) if r is not None else False,
        'origem': getattr(it, 'origem', 'manual') or 'manual',
        'novo': _novo(it),
        'incluido_em': it.incluido_em.isoformat() if getattr(it, 'incluido_em', None) else None,
        'incluido_por': ins.nome_usuario(it.incluido_por) if getattr(it, 'incluido_por_id', None) else '',
        **compra,
    }


def _novo(it) -> bool:
    from django.utils import timezone
    ate = getattr(it, 'novo_ate', None)
    return bool(ate and ate > timezone.now())


def lista_dict(lista) -> dict:
    return {'id': lista.id, 'nome': lista.nome, 'filial': lista.filial, 'icone': lista.icone,
            'base_dias': lista.base_dias, 'atencao_dias': lista.atencao_dias, 'excesso_dias': lista.excesso_dias,
            'regras_secao': getattr(lista, 'regras_secao', None) or {}, 'ordem': lista.ordem,
            'grupos_sga': getattr(lista, 'grupos_sga', None) or [], 'codigos_fora': getattr(lista, 'codigos_fora', None) or [],
            'pessoal': bool(getattr(lista, 'dono_id', None)), 'visualizacao': getattr(lista, 'visualizacao_id', None)}


def contar(itens: list[dict]) -> dict:
    c = {s: 0 for s in SITUACOES}
    for i in itens:
        c[i['situacao']] += 1
    c['itens'] = len(itens)
    c['em_compra'] = sum(1 for i in itens if i['compras'])
    c['alerta_sem_compra'] = sum(1 for i in itens if i['situacao'] in ('sem_estoque', 'atencao') and not i['compras'])
    c['valor'] = round(sum(i['valor'] for i in itens), 2)
    c['novos'] = sum(1 for i in itens if i.get('novo'))
    return c


# ── Lista alimentada por grupo do SGA (09/12/2026) ──────────────────────────────────────────────────────

def _ativo(r) -> bool:
    """Item vivo no SGA: tem saldo, saiu algo nos últimos 90 dias (consumo do almoxarifado) ou está em compra.
    O cadastro do SGA guarda milhares de códigos mortos; esses não entram sozinhos."""
    return _n(getattr(r, 'SALDO', 0)) > 0 or _n(getattr(r, 'CONSUMO', 0)) > 0 or bool(getattr(r, 'EM_COMPRA', False))


def codigos_grupos(lista) -> list[int]:
    return [int(g['codigo']) for g in (getattr(lista, 'grupos_sga', None) or []) if str(g.get('codigo', '')).lstrip('-').isdigit()]


def candidatos(df: pd.DataFrame, pai: dict, grupos: list[int], ja: set[int], fora: set[int]) -> list[tuple[int, int]]:
    """(código, GALM) dos itens ativos dos grupos (com os subgrupos) que ainda não estão na lista nem foram tirados."""
    if df is None or df.empty or not grupos:
        return []
    filhos = ax.filhos_por_grupo(pai)
    alvo = set()
    for g in grupos:
        alvo |= ax.descendentes(int(g), filhos)
    out = []
    for r in df[df.GALM.isin(alvo)].itertuples():
        c = int(r.ESTQCOD)
        if c not in ja and c not in fora and _ativo(r):
            out.append((c, int(r.GALM)))
    return sorted(out)


def secao_sugerida(galm: int, existentes: list[tuple[int, str]], pai: dict, padrao: str = '') -> str:
    """Seção do item novo: a mais usada pelos itens da lista do mesmo grupo do SGA; senão a do grupo-pai mais
    próximo que tenha itens na lista; senão `padrao` (10/12/2026: o nome do grupo escolhido na lista — antes ficava
    sem seção e o grupo não aparecia nos prazos por seção). `existentes` = [(GALM, secao)] dos itens já na lista."""
    atual, visto = galm, set()
    while atual and atual not in visto:
        visto.add(atual)
        secoes = [s for g, s in existentes if g == atual and s]
        if secoes:
            return max(set(secoes), key=lambda x: (secoes.count(x), x))
        p = pai.get(atual)
        if not p or p == atual:
            break
        atual = p
    return padrao


def secao_do_grupo(lista, pai: dict) -> dict[int, str]:
    """GALM → nome do grupo do SGA escolhido na lista que o contém (o mais específico, se houver dois)."""
    filhos = ax.filhos_por_grupo(pai)
    out: dict[int, tuple[int, str]] = {}
    for g in (getattr(lista, 'grupos_sga', None) or []):
        try:
            cod = int(g.get('codigo'))
        except (TypeError, ValueError, AttributeError):
            continue
        desc = ax.descendentes(cod, filhos)
        for d in desc:
            if d not in out or len(desc) < out[d][0]:
                out[d] = (len(desc), str(g.get('nome') or f'Grupo {cod}'))
    return {k: v[1] for k, v in out.items()}


def preencher_secoes_vazias(lista, df: pd.DataFrame, pai: dict) -> int:
    """Itens que entraram pelo grupo sem seção (antes de 10/12/2026) ganham o nome do grupo escolhido."""
    from .models import ItemCritico

    if df is None or df.empty or not getattr(lista, 'grupos_sga', None):
        return 0
    vazios = list(lista.itens.filter(origem='grupo', secao=''))
    if not vazios:
        return 0
    galm_de = {int(c): int(g) for c, g in zip(df.ESTQCOD, df.GALM)}
    nome = secao_do_grupo(lista, pai)
    mudou = []
    for it in vazios:
        sec = nome.get(galm_de.get(it.codigo, 0), '')
        if sec:
            it.secao = sec[:60]
            mudou.append(it)
    if mudou:
        ItemCritico.objects.bulk_update(mudou, ['secao'])
    return len(mudou)


def sincronizar(lista, df: pd.DataFrame, pai: dict, grupos: list[int] | None = None, inicial: bool = False) -> int:
    """Põe na lista os itens ativos dos grupos do SGA que faltam. `inicial` (grupo acabou de ser escolhido) = sem selo
    "Novo": a carga do grupo é a base da lista, não novidade. Devolve quantos entraram."""
    from django.utils import timezone
    from .models import ItemCritico

    grupos = codigos_grupos(lista) if grupos is None else grupos
    if not grupos or df is None:
        return 0
    preencher_secoes_vazias(lista, df, pai)
    atuais = list(lista.itens.values_list('codigo', 'secao', 'ordem'))
    fora = {int(c) for c in (getattr(lista, 'codigos_fora', None) or []) if str(c).isdigit()}
    novos = candidatos(df, pai, grupos, {c for c, _, _ in atuais}, fora)
    if not novos:
        return 0
    galm_de = {int(c): int(g) for c, g in zip(df.ESTQCOD, df.GALM)}
    existentes = [(galm_de.get(c, 0), s) for c, s, _ in atuais]
    ordem = max([o for _, _, o in atuais] or [0])
    nome_grupo = secao_do_grupo(lista, pai)
    ate = None if inicial else timezone.now() + timedelta(days=DIAS_NOVO)
    objs = []
    for i, (cod, galm) in enumerate(novos, start=1):
        objs.append(ItemCritico(lista=lista, codigo=cod, secao=secao_sugerida(galm, existentes, pai, nome_grupo.get(galm, ''))[:60],
                                ordem=ordem + i, origem='grupo', novo_ate=ate))
    # Dois carregamentos ao mesmo tempo: o unique (lista, codigo) segura a duplicata.
    ItemCritico.objects.bulk_create(objs, ignore_conflicts=True)
    logger.info('itens críticos: %s itens entraram em %s pelo grupo do SGA', len(objs), lista)
    return len(objs)


def arvore_grupos(df: pd.DataFrame, grupos: pd.DataFrame) -> list[dict]:
    """Grupos do SGA para escolher na lista: só os que têm item ativo (no próprio grupo ou abaixo), em ordem de árvore."""
    nome, _, pai = ax.arvore(grupos)
    ativos_por = {}
    for r in df.itertuples():
        if _ativo(r):
            ativos_por[int(r.GALM)] = ativos_por.get(int(r.GALM), 0) + 1
    filhos = ax.filhos_por_grupo(pai)
    total = {g: sum(ativos_por.get(d, 0) for d in ax.descendentes(g, filhos)) for g in nome}

    def caminho(g):
        partes, atual, visto = [], g, set()
        while atual and atual not in visto and atual in nome:
            visto.add(atual)
            partes.append(nome[atual])
            p = pai.get(atual)
            atual = p if p and p != atual else None
        return list(reversed(partes))

    out = []
    for g in nome:
        if total.get(g):
            cam = caminho(g)
            out.append({'codigo': g, 'nome': nome[g], 'caminho': ' › '.join(cam), 'nivel': len(cam) - 1,
                        'ativos': total[g]})
    return sorted(out, key=lambda x: x['caminho'].upper())


def grupos_disponiveis(filial: int) -> list[dict]:
    df, erp, _ = ax._preparado(filial)
    return arvore_grupos(df, erp['grupos'])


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
            pares = [(i.get('estoque_projecao', i['saldo']), i['consumo_dia']) for i in conta]
            g['base'] = 'quantidade'
        else:
            pares = [(i.get('valor_projecao', i['valor']), i.get('consumo_dia_valor') or 0.0) for i in conta]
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


def listas_visiveis(usuario):
    """As listas da empresa e as pessoais de quem pede (14/12/2026); as dos outros não aparecem."""
    from django.db.models import Q

    from .models import ListaCritica

    qs = ListaCritica.objects.filter(Q(dono__isnull=True) | Q(dono_id=getattr(usuario, 'id', None)))
    # as da empresa primeiro, depois as pessoais
    return qs.order_by('dono_id', 'ordem', 'id')


def painel(hoje: date | None = None, usuario=None) -> dict:
    hoje = hoje or date.today()
    visiveis = listas_visiveis(usuario)
    df_f, pai_f, mov_f = {}, {}, {}
    desde = (pd.Timestamp(hoje).to_period('M') - (MESES - 1)).to_timestamp().date()
    desde = min(desde, hoje - timedelta(days=max(BASES)))
    for filial in sorted(set(visiveis.values_list('filial', flat=True))):
        df, erp, _ = ax._preparado(filial)
        df_f[filial] = df
        pai_f[filial] = ax.arvore(erp['grupos'])[2]
    # Itens novos dos grupos do SGA entram antes de montar (com o selo "Novo").
    for lista in [l for l in visiveis if l.grupos_sga]:  # filtro de JSON vazio varia no MySQL
        try:
            sincronizar(lista, df_f.get(lista.filial), pai_f.get(lista.filial, {}))
        except Exception:
            logger.exception('itens críticos: sincronizar %s', lista)
    listas = list(listas_visiveis(usuario).prefetch_related('itens__observacao_por', 'itens__incluido_por'))
    for filial in df_f:
        codigos = sorted({it.codigo for l in listas if l.filial == filial for it in l.itens.all()})
        mov_f[filial] = ins.preparar_movimento(ins.ler_movimento(filial, codigos, desde))
    dados = montar(listas, df_f, mov_f, hoje)
    dados['filiais'] = ax.filiais()
    dados['visualizacoes'] = visualizacoes()
    return dados


def visualizacoes() -> list[dict]:
    """15/12/2026: as visualizações (conjuntos de listas), na ordem; sempre há ao menos uma."""
    from .models import VisualizacaoCritica

    if not VisualizacaoCritica.objects.exists():
        VisualizacaoCritica.objects.get_or_create(nome='DB Matriz', defaults={'ordem': 0})
    return [{'id': v.id, 'nome': v.nome, 'ordem': v.ordem} for v in VisualizacaoCritica.objects.all()]

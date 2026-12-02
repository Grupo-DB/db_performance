"""Contas do painel de OS (funções puras: recebem as listas do erp.py e devolvem o que a tela mostra)."""
from collections import Counter, defaultdict
from statistics import median

# Faixas de idade da fila (dias desde a abertura, ou desde a solicitação se ainda não abriu).
FAIXAS = [(0, 1, 'Hoje'), (1, 7, '1 a 7 dias'), (7, 30, '8 a 30 dias'), (30, 90, '31 a 90 dias'), (90, None, 'Mais de 90 dias')]


def percentil(valores: list[float], p: float) -> float | None:
    v = sorted(x for x in valores if x is not None)
    if not v:
        return None
    k = (len(v) - 1) * p
    f = int(k)
    c = min(f + 1, len(v) - 1)
    return round(v[f] + (v[c] - v[f]) * (k - f), 2)


def faixa(dias: int | None) -> str:
    if dias is None:
        return 'Sem data'
    for ini, fim, nome in FAIXAS:
        if dias >= ini and (fim is None or dias < fim):
            return nome
    return FAIXAS[-1][2]


def fila(ativas: list[dict]) -> dict:
    """Resumo da fila ativa: por situação, classe, idade e os alertas que pedem ação."""
    por_sit = Counter(o['situacao'] for o in ativas)
    por_classe: dict[str, dict] = {}
    for o in ativas:
        c = por_classe.setdefault(o['classe_nome'], {'classe': o['classe'], 'classe_nome': o['classe_nome'],
                                                     'total': 0, 'pendente': 0, 'programada': 0, 'aberta': 0, 'suspensa': 0,
                                                     'mais_30_dias': 0})
        c['total'] += 1
        c[{0: 'pendente', 1: 'programada', 2: 'aberta', 3: 'suspensa'}[o['situacao']]] += 1
        if (o['dias'] or 0) > 30:
            c['mais_30_dias'] += 1
    idade = Counter(faixa(o['dias']) for o in ativas)
    return {
        'total': len(ativas),
        'pendentes': por_sit.get(0, 0), 'programadas': por_sit.get(1, 0), 'abertas': por_sit.get(2, 0), 'suspensas': por_sit.get(3, 0),
        'nao_assumidas': sum(1 for o in ativas if o['nao_assumida']),
        'mais_30_dias': sum(1 for o in ativas if (o['dias'] or 0) > 30),
        'programacao_vencida': sum(1 for o in ativas if o['programacao_vencida']),
        'urgentes': sum(1 for o in ativas if o['prioridade'] in (1, 2)),
        'corretivas': sum(1 for o in ativas if o['tipo'] in ('C', 'R')),
        'preventivas': sum(1 for o in ativas if o['tipo'] == 'P'),
        'por_classe': sorted(por_classe.values(), key=lambda c: -c['total']),
        'por_idade': [{'faixa': nome, 'total': idade.get(nome, 0)} for _, _, nome in FAIXAS],
    }


def tempos(encerradas: list[dict], classes: dict[int, str]) -> list[dict]:
    """Mediana e p90 do tempo de execução (abertura → encerramento) por classe. Média engana: OS esquecidas puxam para cima."""
    grupos = defaultdict(list)
    for o in encerradas:
        grupos[o['classe']].append(o)
    saida = []
    for classe, lista in grupos.items():
        ex = [o['h_execucao'] for o in lista if o['h_execucao'] is not None]
        tot = [o['h_total'] for o in lista if o['h_total'] is not None]
        saida.append({'classe': classe, 'classe_nome': classes.get(classe) or f'(classe {classe})', 'encerradas': len(lista),
                      'mediana_execucao_h': percentil(ex, .5), 'p90_execucao_h': percentil(ex, .9),
                      'mediana_total_h': percentil(tot, .5)})
    return sorted(saida, key=lambda x: -x['encerradas'])


def resumo_encerradas(encerradas: list[dict]) -> dict:
    tipos = Counter(o['tipo'] for o in encerradas)
    com_tipo = sum(v for k, v in tipos.items() if k in ('P', 'C', 'R', 'E'))
    ex = [o['h_execucao'] for o in encerradas if o['h_execucao'] is not None]
    return {
        'encerradas': len(encerradas),
        'preventivas': tipos.get('P', 0) + tipos.get('E', 0),
        'corretivas': tipos.get('C', 0) + tipos.get('R', 0),
        'pct_preventiva': round((tipos.get('P', 0) + tipos.get('E', 0)) / com_tipo * 100, 1) if com_tipo else None,
        'mediana_execucao_h': percentil(ex, .5),
        'p90_execucao_h': percentil(ex, .9),
        'urgentes': sum(1 for o in encerradas if o['prioridade'] in (1, 2)),
    }


def top_corretivas(encerradas: list[dict], ativas: list[dict], equipamentos: dict[int, dict], limite: int = 15) -> list[dict]:
    """Equipamentos com mais corretivas no período (encerradas) + quantas corretivas estão abertas agora."""
    cont = Counter(o['equipamento'] for o in encerradas if o['equipamento'] and o['tipo'] in ('C', 'R'))
    abertas = Counter(o['equipamento'] for o in ativas if o['equipamento'] and o['tipo'] in ('C', 'R'))
    saida = []
    for eqp, n in cont.most_common(limite):
        e = equipamentos.get(eqp, {})
        saida.append({'equipamento': eqp, 'tag': e.get('tag') or str(eqp), 'equipamento_nome': e.get('nome', ''),
                      'corretivas': n, 'abertas_agora': abertas.get(eqp, 0)})
    return saida


def por_area(encerradas: list[dict], ativas: list[dict], equipamentos: dict[int, dict]) -> list[dict]:
    """Área = prefixo da TAG (FCM1, FCB1, ARG1, VEC…)."""
    enc = Counter(equipamentos.get(o['equipamento'], {}).get('area') or 'Sem equipamento' for o in encerradas)
    atv = Counter(o['area'] or 'Sem equipamento' for o in ativas)
    areas = set(enc) | set(atv)
    return sorted(({'area': a, 'encerradas': enc.get(a, 0), 'ativas': atv.get(a, 0)} for a in areas),
                  key=lambda x: -(x['encerradas'] + x['ativas']))


def mensal(meses: list[dict], custos: list[dict]) -> list[dict]:
    custo = {c['mes']: c for c in custos}
    saida = []
    for m in meses:
        c = custo.get(m['mes'], {})
        saida.append({'mes': m['mes'], 'solicitadas': m['solicitadas'] or 0, 'preventivas': m['preventivas'] or 0,
                      'encerradas': m['encerradas'] or 0, 'canceladas': m['canceladas'] or 0,
                      'custo_pecas': c.get('custo') or 0.0, 'os_com_pecas': c.get('os') or 0})
    for mes, c in custo.items():
        if mes not in {m['mes'] for m in meses}:
            saida.append({'mes': mes, 'solicitadas': 0, 'preventivas': 0, 'encerradas': 0, 'canceladas': 0,
                          'custo_pecas': c['custo'] or 0.0, 'os_com_pecas': c['os'] or 0})
    return sorted(saida, key=lambda x: x['mes'])


def preventivas(pendentes: dict, ativas: list[dict]) -> dict:
    """Vencidas do levantamento do SGA + OS programadas/abertas com programação já passada."""
    itens = pendentes.get('itens', [])
    vencidas = [i for i in itens if i['vencida'] or (i['atraso_dias'] or 0) > 0]
    # Plano "ativo" num equipamento inativo ou sem OS há mais de 1 ano é cadastro velho, não atraso real.
    suspeitas = [i for i in vencidas if i['equipamento_inativo'] or (i['atraso_dias'] or 0) > 365]
    return {
        'rodada': pendentes.get('rodada'), 'referencia_em': pendentes.get('referencia_em'),
        'total_planos': len(itens), 'vencidas': len(vencidas) - len(suspeitas), 'cadastro_suspeito': len(suspeitas),
        'itens': sorted(itens, key=lambda i: (not (i['vencida'] or (i['atraso_dias'] or 0) > 0), -(i['atraso_dias'] or -99999))),
        'programacao_vencida': [o for o in ativas if o['programacao_vencida']],
    }

"""
Produção na página inicial (01/12/2026): o "Volume" do Power BI "Dashboard Produção", em toneladas.

Regra do BI (modelo exportado pelo usuário, medida MedidasProducao[Volume] com espécie TN):
- baixas de produção: SUM(IBPROQUANT × ESTQPESO / 1000) dos itens de DESTINO ('D'), BPROSIT = 1,
  pela data da baixa (BPRODATA, dia de calendário);
- britagem/rebritagem: SUM(IDTRPESOTOT) das diárias de transporte (DTRSIT = 1, IDTRTIPODEST = 1)
  pela data da diária de produção (DPRDATA1, DPRSIT = 1); a fábrica é o LOCAL pai do equipamento.
Conferido contra o BI em nov/2026: Britagem 46.798,84 t e FCM > 2 - Moagem 31.144,06 t (01–27/11).

Quais etapas contam (pedido do usuário): as mesmas do módulo de Produção do Manager
(bisGerenciais/dashboardOperacoes): calcário = etapa 6, cal = 3, argamassa = 1, fertilizante = 8,
na matriz (empresa 1, filial 0). Diferença para aquele painel: ele usa turno (07h10 às 07h10);
aqui é o dia de calendário, como no BI.
"""
from collections import defaultdict
from datetime import date, timedelta

PRODUTOS = [
    # chave, rótulo, etapa (BPROEP) ou fábrica da britagem, rota no computador, rota no app
    ('calcario', 'Calcário', 6, '/producao/calcario', '/m/calcario'),
    ('cal', 'Cal', 3, '/producao/cal', '/m/cal'),
    ('argamassa', 'Argamassa', 1, '/producao/argamassa', '/m/argamassa'),
    ('fertilizante', 'Fertilizante', 8, '/producao/homeOperacoes', '/m/producao'),
    ('britagem', 'Britagem', 'BRITAGEM', '/producao/britagem', '/m/britagem'),
    ('rebritagem', 'Rebritagem', 'REBRITAGEM', '/producao/rebritagem', '/m/rebritagem'),
]

SQL = """
SELECT CAST(BPROEP AS VARCHAR(20)) CHAVE, CAST(BPRODATA AS DATE) DATA,
       SUM(IBPROQUANT * ESTQPESO / 1000.0) TN
FROM BAIXAPRODUCAO
JOIN ITEMBAIXAPRODUCAO ON IBPROBPRO = BPROCOD AND IBPROTIPO = 'D'
JOIN ESTOQUE ON ESTQCOD = IBPROREF
JOIN ESPECIE ON ESPCOD = ESTQESP
WHERE BPROSIT = 1 AND BPROEMP = 1 AND BPROFIL = 0 AND BPROEP IN (1, 3, 6, 8)
  AND BPRODATA >= :ini AND BPRODATA < :fim
GROUP BY BPROEP, CAST(BPRODATA AS DATE)

UNION ALL

SELECT CASE WHEN L2.LOCNOME = '02 - BRI - BRITAGEM' THEN 'BRITAGEM'
            WHEN L2.LOCNOME LIKE '03 - REB - REBRITAGEM' THEN 'REBRITAGEM' END CHAVE,
       CAST(DPRDATA1 AS DATE) DATA, SUM(IDTRPESOTOT) TN
FROM ITEMDIARIATRANSP
JOIN DIARIATRANSP ON DTRCOD = IDTRDTR
JOIN EQUIPAMENTO T ON T.EQPCOD = DTREQP
JOIN EQUIPAMENTO C ON C.EQPCOD = IDTREQP
JOIN DIARIAPROD ON DPRCOD = IDTRDPR
JOIN EQUIPAMENTO E ON E.EQPCOD = DPREQP
LEFT OUTER JOIN LOCAL L1 ON L1.LOCCOD = E.EQPLOC
LEFT OUTER JOIN LOCAL L2 ON L2.LOCCOD = L1.LOCLOCPAI
WHERE DTRSIT = 1 AND IDTRTIPODEST = 1 AND DPRSIT = 1
  AND (L2.LOCNOME = '02 - BRI - BRITAGEM' OR L2.LOCNOME LIKE '03 - REB - REBRITAGEM')
  AND DPRDATA1 >= :ini AND DPRDATA1 < :fim
GROUP BY CASE WHEN L2.LOCNOME = '02 - BRI - BRITAGEM' THEN 'BRITAGEM'
              WHEN L2.LOCNOME LIKE '03 - REB - REBRITAGEM' THEN 'REBRITAGEM' END,
         CAST(DPRDATA1 AS DATE)
"""


def periodo(hoje: date) -> dict:
    """
    Até ONTEM (o dia de hoje ainda está sendo lançado). No dia 1º, "ontem" é o último dia do mês
    anterior: o card mostra o mês que acabou de fechar. Comparação: o mês anterior até o mesmo dia.
    """
    ref = hoje - timedelta(days=1)
    ini = ref.replace(day=1)
    ant_fim_mes = ini - timedelta(days=1)
    ant_ini = ant_fim_mes.replace(day=1)
    ant_ate = ant_ini.replace(day=min(ref.day, ant_fim_mes.day))
    return {'ref': ref, 'ini': ini, 'ant_ini': ant_ini, 'ant_ate': ant_ate}


def ler(hoje: date) -> dict:
    """{chave do produto: {date: t}} do mês anterior até ontem. Uma consulta, ~1 s no SGA."""
    from pedidosVenda.erp import _rows
    p = periodo(hoje)
    linhas = _rows(SQL, ini=p['ant_ini'], fim=p['ref'] + timedelta(days=1))
    por_codigo = {str(etapa): chave for chave, _, etapa, _, _ in PRODUTOS}
    dados: dict[str, dict] = defaultdict(lambda: defaultdict(float))
    for l in linhas:
        chave = por_codigo.get(str(l['CHAVE']).strip())
        if chave:
            d = l['DATA'] if isinstance(l['DATA'], date) else date.fromisoformat(str(l['DATA'])[:10])
            dados[chave][d] += float(l['TN'] or 0)
    return dados


def resumo(dados_produto: dict, p: dict) -> dict:
    def soma(a, b):
        return sum(v for d, v in dados_produto.items() if a <= d <= b)
    # Último dia do período com produção lançada (o SGA costuma receber as baixas com atraso).
    dias = [d for d, v in dados_produto.items() if p['ini'] <= d <= p['ref'] and v]
    ultimo = max(dias) if dias else None
    return {'mes': soma(p['ini'], p['ref']), 'anterior': soma(p['ant_ini'], p['ant_ate']),
            'ultimo_dia': ultimo, 'ultimo': dados_produto.get(ultimo, 0.0) if ultimo else 0.0}

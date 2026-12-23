"""Relatório de vendas e parcelas por representante (agronegócio).

Substitui o relatório que o laboratório/comercial montava à mão em planilha + PDF.
Acompanhamento de venda e de parcela, com a comissão do representante no rodapé.
A comissão incide **só sobre parcela recebida** — parcela em aberto aparece no
relatório mas não gera comissão. A taxa é **a mesma para todos os representantes** e
sai do parâmetro `AGRO_TAXA_RECEBIDO` (Comissões › Parâmetros), para poder ser mudada
sem deploy. O padrão é 5%.

Modelo validado contra o relatório manual do representante J.J. CRUZ (jul/2026), que
fechou ao centavo (R$ 149.919,00). Três regras saíram dessa conferência:

1. **O valor da linha é a PARCELA, não a nota**: `total do item / número de parcelas`.
   Mesma coisa para a quantidade. Era isso que explicava R$ 90.000 numa nota de
   R$ 180.000 com parcela 1/2.
2. **O período é a data do RECEBIMENTO da parcela**, não a da nota — por isso um
   relatório de julho lista notas de fevereiro a junho.
3. **Agrupamento**: representante da nota → cliente → parcelas.

O relatório manual conferido tinha dois erros de transcrição que aqui não acontecem:
quantidade da nota inteira onde devia ser a da parcela, e número de parcela trocado.

**Devoluções (05/10/2026).** No ERP a devolução não mexe no título: ela entra como
nota de entrada ligada ao ITEM da venda (`ITEMNOTAFISCALENTRADA.INFEINFNUM =
ITEMNOTAFISCAL.INFNUM`) e o financeiro baixa o título com um recebimento
`RECTIPO = 7`, na data e no valor da devolução — sem dinheiro entrando. Antes a
parcela contava como "recebida" por causa dessa baixa e a comissão saía sobre a
mercadoria devolvida (ex.: AGROFORTE, título 291282 em 02/10/2026: R$ 127.499,40
"recebidos", dos quais R$ 66.614,40 eram devolução). Agora:

- a baixa tipo 7 de nota que teve devolução não marca a parcela como recebida;
- o valor da parcela é o do item MENOS o que já tinha sido devolvido até a data do
  recebimento (até o fim do período, para parcela em aberto);
- devolução que chega DEPOIS de a parcela ter sido paga gera **estorno** da comissão
  daquela parte, no período da devolução (inclui o cliente que quita outro título
  com o crédito da devolução).

O tipo 7 sozinho não serve de filtro: ele também é usado em compensações sem
devolução (lote de desconto em folha, por exemplo). Por isso a exclusão vale só
para nota que tem devolução vinculada.

**Base do período (06/10/2026).** `base=recebimento` (padrão, o fechamento da
comissão) é o descrito acima. `base=emissao` filtra pela data de EMISSÃO da nota:
mostra o que foi vendido no período e quanto disso já entrou até hoje — recebida
é a parcela com recebimento em qualquer data, ou título quitado sem data no ERP
(~31 mil ITEMRECEBIMENTO sem RECEBIMENTO; sem isso viraria saldo em aberto falso).
Devoluções e estorno passam a ser os das notas emitidas no período, até hoje.
`base=ambos` junta as duas visões: parcela recebida/vencendo no período OU de nota
emitida no período (06/10/2026 — a interseção, a 1ª versão, deixava vazio o mês de
quem vende a prazo). Recebida continua sendo "recebida dentro do período".

**Cancelamentos.** Nota cancelada (`NFSIT = 2`) não tem título no ERP e o número não
é reaproveitado, então nunca gerou parcela aqui. Elas aparecem listadas por
representante, só como informação.
"""
import datetime as dt

import pandas as pd
from django.views.decorators.csrf import csrf_exempt
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from . import ajustes_parcelas
from .models import ParametroComissao
from .views import engine

# Grupos de almoxarifado do agronegócio — mesma lista de views.calculos_comissoes.
GRUPOS_ALMOX_AGRO = (1974, 1587, 1828)

# Chave do parâmetro com a taxa única de comissão sobre o recebido, e o padrão
# se ela não estiver cadastrada. Guardada como fração (0.05 = 5%), igual às outras.
PARAM_TAXA = 'AGRO_TAXA_RECEBIDO'
TAXA_PADRAO = 0.05


def _taxa_comissao() -> float:
    """Taxa em % (5.0 = 5%). Vem do parâmetro ativo; cai no padrão se não existir."""
    try:
        pc = ParametroComissao.objects.filter(chave=PARAM_TAXA, ativo=True).first()
        fracao = float(pc.taxa) if pc else TAXA_PADRAO
    except Exception:
        fracao = TAXA_PADRAO
    return round(fracao * 100, 4)


# Recebimento que conta como dinheiro: tudo, menos a baixa por devolução (tipo 7)
# em nota que teve devolução vinculada. `{rec}` é o alias da tabela RECEBIMENTO.
def _rec_valido(rec: str) -> str:
    return f"""NOT ({rec}.RECTIPO = 7 AND EXISTS (
            SELECT 1 FROM ITEMNOTAFISCAL IDV
            JOIN ITEMNOTAFISCALENTRADA EDV ON EDV.INFEINFNUM = IDV.INFNUM
            WHERE IDV.INFNFCOD = NF.NFCOD))"""


# ── Representante da comissão (07/12/2026) ──────────────────────────────────
# Master (Ildomar 34, Everton 82, Dagoberto 1 — quem é REPREPREF de alguém) não
# aparece como representante. Nota que saiu com master mas cujo cliente tem um
# representante próprio no cadastro (CLIREP) = erro de lançamento: vale o do cliente,
# e a nota entra na lista "corrigir no SGA". Nota com master e cliente do próprio
# master (ou sem representante) = venda direta: grupo à parte, fora da comissão.
# A troca só vale quando o representante do cliente também está ligado a um master
# (REPREPREF > 0: Agroforte, O Dinamarques, Zink LTDA…), que são os que a planilha de
# comissões paga. Cliente cadastrado com representante sem master (JOAO HENRIQUE ZINK
# pessoa física, MATEUS BRITTO, DANIEL MOREIRA, CYRO, inativos…) continua venda direta:
# a planilha nunca pagou essas notas (conferência de 07/12/2026: R$ 254 mil de comissão).
VENDA_DIRETA = 'VENDA DIRETA (MASTER)'

_SQL_REP_COLUNAS = """
        RN.REPNOME                           AS REP_NOTA,
        MN.REPNOME                           AS MASTER_NOTA,
        RC.REPNOME                           AS REP_CLIENTE,
        MC.REPNOME                           AS MASTER_CLIENTE,
        CASE WHEN EXISTS (SELECT 1 FROM REPRESENTANTE XM WHERE XM.REPREPREF = NF.NFREP)
             THEN 1 ELSE 0 END               AS NOTA_MASTER,
        CASE WHEN EXISTS (SELECT 1 FROM REPRESENTANTE XC WHERE XC.REPREPREF = CLI.CLIREP)
             THEN 1 ELSE 0 END               AS CLIENTE_MASTER,"""

_SQL_REP_JOINS = """
    LEFT JOIN REPRESENTANTE RN ON RN.REPCOD = NF.NFREP
    LEFT JOIN REPRESENTANTE MN ON MN.REPCOD = RN.REPREPREF
    LEFT JOIN REPRESENTANTE RC ON RC.REPCOD = CLI.CLIREP
    LEFT JOIN REPRESENTANTE MC ON MC.REPCOD = RC.REPREPREF"""


# Cadastros do SGA que são o MESMO representante na comissão: somados numa linha só.
# Juliano: a planilha paga como 101 (PUMA, ligada ao Everton) e como 102 (a pessoa, sem
# master no SGA); as notas estão no 102. Decisão do usuário em 07/12/2026: somar os dois.
# O master do grupo vale para todos os cadastros dele (senão nota com master de cliente
# do 102 cairia em venda direta pela regra acima).
REP_UNIFICADOS = {
    'PUMA REPRESENTACOES AGROPECUARIAS LTDA': 'JULIANO MARTINS SOARES (PUMA)',
    'JULIANO MARTINS SOARES': 'JULIANO MARTINS SOARES (PUMA)',
}
MASTER_UNIFICADO = {'JULIANO MARTINS SOARES (PUMA)': 'EVERTON MARQUES DORNELES'}


def _unificar(nomes: pd.Series) -> pd.Series:
    return nomes.map(lambda n: REP_UNIFICADOS.get(n, n))


def aplicar_representante(df: pd.DataFrame) -> pd.DataFrame:
    """REPRESENTANTE/MASTER da comissão + REP_CORRIGIDO (nota a corrigir no SGA) e
    VENDA_DIRETA (master atendendo cliente próprio). Ver o comentário acima."""
    df = df.copy()
    rep_nota = _unificar(_nome_rep(df['REP_NOTA']))
    rep_cli = _unificar(df['REP_CLIENTE'].fillna('').str.strip().str.upper())
    if 'MASTER_NOTA' in df:
        df['MASTER_NOTA'] = df['MASTER_NOTA'].where(~rep_nota.isin(MASTER_UNIFICADO), rep_nota.map(MASTER_UNIFICADO))
    if 'MASTER_CLIENTE' in df:
        df['MASTER_CLIENTE'] = df['MASTER_CLIENTE'].where(~rep_cli.isin(MASTER_UNIFICADO), rep_cli.map(MASTER_UNIFICADO))
    nota_master = df['NOTA_MASTER'].fillna(0).astype(int) == 1
    cli_master = df['CLIENTE_MASTER'].fillna(0).astype(int) == 1
    master_do_cli = df['MASTER_CLIENTE'].fillna('').str.strip() != '' if 'MASTER_CLIENTE' in df else rep_cli != ''
    corrigir = nota_master & (rep_cli != '') & ~cli_master & master_do_cli
    direta = nota_master & ~corrigir
    df['REP_ORIGINAL'] = rep_nota
    df['REP_CORRIGIDO'] = corrigir
    df['VENDA_DIRETA'] = direta
    df['REPRESENTANTE'] = rep_nota.where(~corrigir, rep_cli).where(~direta, VENDA_DIRETA)
    if 'MASTER_NOTA' in df:
        master_nota = df['MASTER_NOTA'].fillna('').str.strip().str.upper()
        master_cli = df['MASTER_CLIENTE'].fillna('').str.strip().str.upper()
        # Na venda direta, a coluna Master mostra QUAL master vendeu.
        df['MASTER'] = master_nota.where(~corrigir, master_cli).where(~direta, rep_nota)
    return df


# ── Mês da baixa (07/12/2026) ───────────────────────────────────────────────
# Título que vence no fim do mês e o banco baixa nos primeiros dias do mês seguinte
# conta no mês do VENCIMENTO, como a planilha de comissões faz (70 NFs / ~2,4 mi em
# 2026 caíam no mês seguinte). Vale para baixa até DIAS_COMPETENCIA dias depois do
# vencimento e em outro mês; fora disso, a data da baixa.
DIAS_COMPETENCIA = 5


def _competencia(rec: str, cr: str = 'CR') -> str:
    """Data que vale para a janela: a do vencimento quando a baixa é só o atraso do banco na virada do mês."""
    return f"""(CASE WHEN CAST({rec}.RECDATA AS DATE) > CAST({cr}.CRVENC AS DATE)
                  AND DATEDIFF(day, {cr}.CRVENC, {rec}.RECDATA) <= {DIAS_COMPETENCIA}
                  AND MONTH({rec}.RECDATA) <> MONTH({cr}.CRVENC)
             THEN CAST({cr}.CRVENC AS DATE) ELSE CAST({rec}.RECDATA AS DATE) END)"""


def competencia_py(data: dt.date | None, vencimento: dt.date | None) -> dt.date | None:
    """Mesma regra do `_competencia`, em Python (liquidações)."""
    if data is None or vencimento is None:
        return data
    if vencimento < data and (data - vencimento).days <= DIAS_COMPETENCIA and data.month != vencimento.month:
        return vencimento
    return data


def _sql(data_inicio: str, data_fim: str, base: str = 'recebimento', titulos_extra=()) -> str:
    grupos = ','.join(str(g) for g in GRUPOS_ALMOX_AGRO)
    if base == 'emissao':
        # Recebimento em qualquer data; o período é a emissão da nota.
        janela_rec = ''
        filtro_periodo = f"CAST(NF.NFDATA AS DATE) BETWEEN '{data_inicio}' AND '{data_fim}'"
    else:
        janela_rec = f"AND {_competencia('REC')} BETWEEN '{data_inicio}' AND '{data_fim}'"
        filtro_periodo = f"""(
            EXISTS (SELECT 1 FROM ITEMRECEBIMENTO IR2
                    JOIN RECEBIMENTO REC2 ON REC2.RECNUM = IR2.IRECREC
                    WHERE IR2.IRECCR = CR.CRNUM
                      AND {_competencia('REC2')} BETWEEN '{data_inicio}' AND '{data_fim}'
                      AND {_rec_valido('REC2')})
            OR CAST(CR.CRVENC AS DATE) BETWEEN '{data_inicio}' AND '{data_fim}'
      )"""
        if base == 'ambos':
            filtro_periodo = f"({filtro_periodo} OR CAST(NF.NFDATA AS DATE) BETWEEN '{data_inicio}' AND '{data_fim}')"
    if titulos_extra:
        # Baixa sem data que a gestão mandou contar numa data deste período (DecisaoBaixaSemData).
        filtro_periodo = f"({filtro_periodo} OR CR.CRNUM IN ({','.join(str(int(x)) for x in titulos_extra)}))"
    return f"""
    SELECT{_SQL_REP_COLUNAS}
        CLI.CLICOD                           AS CLIENTE_CODIGO,
        CLI.CLINOME                          AS CLIENTE_NOME,
        NF.NFNUM                             AS NOTA_FISCAL,
        INFNUM                               AS ITEM,
        CAST(NF.NFDATA AS DATE)              AS DATA_EMISSAO,
        ESTQNOME                             AS DESCRICAO,
        INFQUANT                             AS QUANT_NOTA,
        INFUNIT                              AS UNITARIO,
        INFTOTAL                             AS TOTAL_NOTA,
        D.DUPNUM                             AS TITULO,
        D.DUPPARNUM                          AS PARCELA_NUM,
        D.DUPPARTOT                          AS PARCELA_TOT,
        CAST(CR.CRVENC AS DATE)              AS VENCIMENTO,
        -- Data do recebimento DENTRO da janela: é o que caracteriza "recebida no período".
        -- (Na base emissão, em qualquer data.)
        (SELECT MAX(CAST(REC.RECDATA AS DATE)) FROM ITEMRECEBIMENTO IR
            JOIN RECEBIMENTO REC ON REC.RECNUM = IR.IRECREC
            WHERE IR.IRECCR = CR.CRNUM
              {janela_rec}
              AND {_rec_valido('REC')})
                                             AS DATA_RECEBIMENTO,
        -- Total recebido do título em qualquer data: define se ainda está em aberto.
        COALESCE((SELECT SUM(IR.IRECVALOR) FROM ITEMRECEBIMENTO IR
            WHERE IR.IRECCR = CR.CRNUM), 0)  AS RECEBIDO_TITULO,
        -- Quanto do título entrou DENTRO da janela (só recebimento válido): é isso que
        -- a parcela tem de recebido no período, não o valor cheio (04/12/2026).
        COALESCE((SELECT SUM(IR.IRECVALOR) FROM ITEMRECEBIMENTO IR
            JOIN RECEBIMENTO REC ON REC.RECNUM = IR.IRECREC
            WHERE IR.IRECCR = CR.CRNUM
              {janela_rec}
              AND {_rec_valido('REC')}), 0) AS RECEBIDO_JANELA,
        -- Forma do que entrou (04/12/2026): dinheiro x compensação (Comp/Cred, tipo 7 sem
        -- devolução) x adiantamento (tipo 5) x tipo 4 (sem banco nem caixa). Mesma janela
        -- do RECEBIDO_JANELA; na base emissão, qualquer data.
        COALESCE((SELECT SUM(IR.IRECVALOR) FROM ITEMRECEBIMENTO IR
            JOIN RECEBIMENTO REC ON REC.RECNUM = IR.IRECREC
            WHERE IR.IRECCR = CR.CRNUM AND REC.RECTIPO = 7
              {janela_rec}
              AND {_rec_valido('REC')}), 0) AS REC_COMPENSACAO,
        COALESCE((SELECT SUM(IR.IRECVALOR) FROM ITEMRECEBIMENTO IR
            JOIN RECEBIMENTO REC ON REC.RECNUM = IR.IRECREC
            WHERE IR.IRECCR = CR.CRNUM AND REC.RECTIPO = 5
              {janela_rec}), 0)              AS REC_ADIANTAMENTO,
        COALESCE((SELECT SUM(IR.IRECVALOR) FROM ITEMRECEBIMENTO IR
            JOIN RECEBIMENTO REC ON REC.RECNUM = IR.IRECREC
            WHERE IR.IRECCR = CR.CRNUM AND REC.RECTIPO = 4
              {janela_rec}), 0)              AS REC_OUTROS,
        -- Baixa por devolução (tipo 7 em nota com devolução), em qualquer data: sai da
        -- base do título, porque o valor da parcela já vem líquido da devolução.
        COALESCE((SELECT SUM(IR.IRECVALOR) FROM ITEMRECEBIMENTO IR
            JOIN RECEBIMENTO REC ON REC.RECNUM = IR.IRECREC
            WHERE IR.IRECCR = CR.CRNUM
              AND NOT {_rec_valido('REC')}), 0) AS BAIXA_DEVOLUCAO,
        CR.CRTOTAL                           AS TOTAL_TITULO,
        -- Baixa SEM DATA (item de recebimento sem cabeçalho) e o recebido que o próprio SGA mostra (23/12/2026).
        COALESCE((SELECT SUM(IR.IRECVALOR) FROM ITEMRECEBIMENTO IR
            WHERE IR.IRECCR = CR.CRNUM AND IR.IRECREC < 0), 0) AS RECEBIDO_SEM_DATA,
        (SELECT MIN(IR.IRECREC) FROM ITEMRECEBIMENTO IR
            WHERE IR.IRECCR = CR.CRNUM AND IR.IRECREC < 0)     AS LOTE_SEM_DATA,
        CR.CRTOTALREC                        AS TOTALREC_SGA,
        -- Soma dos títulos da nota: o peso desta parcela é CRTOTAL ÷ essa soma (04/12/2026).
        -- Boleto criado por carga (simples faturamento) nem sempre tem o mesmo valor.
        (SELECT SUM(CR2.CRTOTAL) FROM DUPLICATA D2
            JOIN CONTARECEBER CR2 ON CR2.CRNUM = D2.DUPNUM
            WHERE D2.DUPNFCOD = NF.NFCOD)    AS SOMA_TITULOS_NOTA,
        (SELECT COUNT(*) FROM DUPLICATA D2
            JOIN CONTARECEBER CR2 ON CR2.CRNUM = D2.DUPNUM
            WHERE D2.DUPNFCOD = NF.NFCOD)    AS QTD_TITULOS_NOTA,
        -- Total da nota (todos os itens): divisor quando falta título (boleto de carga que
        -- ainda não foi criado), para não jogar a nota inteira nos boletos que já existem.
        (SELECT SUM(I2.INFTOTAL) FROM ITEMNOTAFISCAL I2
            WHERE I2.INFNFCOD = NF.NFCOD)    AS TOTAL_NF_GERAL
    FROM NOTAFISCAL NF
    JOIN CLIENTE CLI          ON CLICOD = NF.NFCLI
    JOIN ITEMNOTAFISCAL       ON INFNFCOD = NF.NFCOD
    JOIN ESTOQUE ESTQ         ON ESTQCOD = INFESTQ
    JOIN NATUREZAOPERACAO     ON NOPCOD = INFNOP
    JOIN GRUPOALMOXARIFADO    ON GALMCOD = ESTQGALM
    {_SQL_REP_JOINS}
    JOIN DUPLICATA D          ON D.DUPNFCOD = NF.NFCOD
    JOIN CONTARECEBER CR      ON CR.CRNUM = D.DUPNUM
    WHERE NF.NFSIT = 1
      AND GALMPRODVENDA = 'S'
      AND (SUBSTRING(NOPFLAGNF,1,1) = 'S' AND SUBSTRING(NOPFLAGNF,25,1) = 'N')
      AND NF.NFSNF NOT IN (8)
      AND ESTQGALM IN ({grupos})
      AND {filtro_periodo}
    """


def _devolucoes_dos_itens(itens) -> pd.DataFrame:
    """Todas as devoluções (qualquer data) dos itens de venda listados."""
    itens = sorted({int(i) for i in itens if pd.notna(i)})
    partes = []
    for i in range(0, len(itens), 900):
        lote = ','.join(str(x) for x in itens[i:i + 900])
        partes.append(pd.read_sql(f"""
            SELECT INFE.INFEINFNUM AS ITEM, CAST(NFE.NFEDATA AS DATE) AS DATA_DEVOLUCAO,
                   INFE.INFETOTAL AS VALOR_DEVOLVIDO, INFE.INFEQUANT AS QUANT_DEVOLVIDA
            FROM ITEMNOTAFISCALENTRADA INFE
            JOIN NOTAFISCALENTRADA NFE ON NFE.NFECOD = INFE.INFENFE
            WHERE INFE.INFEINFNUM IN ({lote})
        """, engine))
    if not partes:
        return pd.DataFrame(columns=['ITEM', 'DATA_DEVOLUCAO', 'VALOR_DEVOLVIDO', 'QUANT_DEVOLVIDA'])
    dev = pd.concat(partes, ignore_index=True)
    dev['DATA_DEVOLUCAO'] = pd.to_datetime(dev['DATA_DEVOLUCAO']).dt.date
    return dev


# Nome do tipo de baixa como o SGA mostra na janela Liquidação. O ERP não tem tabela para
# isso; 0, 1, 3, 4, 6 e 9 foram deduzidos dos dados (banco, caixa, bandeira) em 04/12/2026.
TIPOS_BAIXA = {0: 'Dinheiro', 1: 'Cheque', 2: 'Dep./DOC', 3: 'Cobrança', 4: 'Tipo 4',
               5: 'Adiant.', 6: 'Cartão', 7: 'Comp/Cred', 9: 'Tipo 9'}


def _liquidacoes(titulos, data_inicio: str, data_fim: str, base: str) -> dict:
    """Liquidações de cada título, em qualquer data, como a janela Liquidação do SGA (04/12/2026).

    `no_periodo` marca a baixa que entrou no recebido desta consulta. Na base emissão vale
    qualquer data. Item de recebimento sem cabeçalho (IRECREC negativo) vem sem data e
    nunca conta. Baixa de devolução (tipo 7 em nota com devolução) vem marcada e também não conta.
    """
    titulos = sorted({int(t) for t in titulos if pd.notna(t)})
    partes = []
    for i in range(0, len(titulos), 900):
        lote = ','.join(str(x) for x in titulos[i:i + 900])
        partes.append(pd.read_sql(f"""
            SELECT IR.IRECCR AS TITULO, IR.IRECCOD AS REF_ITEM, IR.IRECREC AS REF_REC,
                   IR.IRECVALOR AS VALOR, REC.RECTIPO AS TIPO, REC.RECVALOR AS TOTAL,
                   CAST(REC.RECDATA AS DATE) AS DATA, CAST(REC.RECDATACRED AS DATE) AS CREDITO,
                   B.BANSIGLA AS BANCO, REC.RECBAN AS BANCOD, CAST(CRL.CRVENC AS DATE) AS VENCIMENTO,
                   CASE WHEN REC.RECTIPO = 7 AND EXISTS (
                        SELECT 1 FROM DUPLICATA DX
                        JOIN ITEMNOTAFISCAL IDV ON IDV.INFNFCOD = DX.DUPNFCOD
                        JOIN ITEMNOTAFISCALENTRADA EDV ON EDV.INFEINFNUM = IDV.INFNUM
                        WHERE DX.DUPNUM = IR.IRECCR) THEN 1 ELSE 0 END AS DEVOLUCAO
            FROM ITEMRECEBIMENTO IR
            LEFT JOIN RECEBIMENTO REC ON REC.RECNUM = IR.IRECREC
            LEFT JOIN BANCO B ON B.BANCOD = REC.RECBAN
            LEFT JOIN CONTARECEBER CRL ON CRL.CRNUM = IR.IRECCR
            WHERE IR.IRECCR IN ({lote})
        """, engine))
    if not partes:
        return {}
    liq = pd.concat(partes, ignore_index=True)
    ini, fim = dt.date.fromisoformat(data_inicio), dt.date.fromisoformat(data_fim)
    saida = {}
    for tit, g in liq.sort_values(['DATA', 'REF_ITEM'], na_position='first').groupby('TITULO', sort=False):
        lista = []
        for _, x in g.iterrows():
            data = x['DATA'] if pd.notna(x['DATA']) else None
            tipo = int(x['TIPO']) if pd.notna(x['TIPO']) else None
            devolucao = bool(x['DEVOLUCAO'])
            if data is None or devolucao:
                no_periodo = False
            else:
                venc = x['VENCIMENTO'] if pd.notna(x['VENCIMENTO']) else None
                comp = competencia_py(data, venc)
                no_periodo = True if base == 'emissao' else (ini <= comp <= fim)
            banco = (x['BANCO'] or '').strip() if isinstance(x['BANCO'], str) else ''
            if not banco and tipo in (0, 1):
                banco = 'CAIXA'
            lista.append({
                'data': _data_br(data), 'credito': _data_br(x['CREDITO'] if pd.notna(x['CREDITO']) else None),
                'tipo': tipo, 'tipo_nome': TIPOS_BAIXA.get(tipo, f'Tipo {tipo}') if tipo is not None else 'Sem recebimento',
                'banco': banco, 'valor': round(float(x['VALOR'] or 0), 2),
                'total': round(float(x['TOTAL']), 2) if pd.notna(x['TOTAL']) else None,
                'ref_rec': int(x['REF_REC']) if pd.notna(x['REF_REC']) else None,
                'ref_item': int(x['REF_ITEM']) if pd.notna(x['REF_ITEM']) else None,
                'devolucao': devolucao, 'no_periodo': no_periodo,
            })
        saida[int(tit)] = lista
    return saida


def _sql_devolucoes_periodo(data_inicio: str, data_fim: str, base: str = 'recebimento') -> str:
    """Devoluções do período, com quantas parcelas da venda já tinham sido pagas antes delas.

    Base emissão: devoluções (de qualquer data) das notas emitidas no período.
    """
    grupos = ','.join(str(g) for g in GRUPOS_ALMOX_AGRO)
    campo = 'NF.NFDATA' if base == 'emissao' else 'NFE.NFEDATA'
    # Ambos: devolução do período OU de nota emitida no período.
    extra = f"OR CAST(NF.NFDATA AS DATE) BETWEEN '{data_inicio}' AND '{data_fim}'" if base == 'ambos' else ''
    return f"""
    SELECT{_SQL_REP_COLUNAS}
        CLI.CLICOD                           AS CLIENTE_CODIGO,
        CLI.CLINOME                          AS CLIENTE_NOME,
        NF.NFNUM                             AS NOTA_FISCAL,
        CAST(NF.NFDATA AS DATE)              AS DATA_EMISSAO,
        NFE.NFENUMNF                         AS NOTA_DEVOLUCAO,
        CAST(NFE.NFEDATA AS DATE)            AS DATA_DEVOLUCAO,
        ESTQNOME                             AS DESCRICAO,
        INFE.INFEQUANT                       AS QUANT_DEVOLVIDA,
        INFE.INFETOTAL                       AS VALOR_DEVOLVIDO,
        (SELECT COUNT(*) FROM DUPLICATA DX WHERE DX.DUPNFCOD = NF.NFCOD) AS PARCELAS,
        (SELECT COUNT(*) FROM DUPLICATA DX WHERE DX.DUPNFCOD = NF.NFCOD AND EXISTS (
            SELECT 1 FROM ITEMRECEBIMENTO IRX JOIN RECEBIMENTO RX ON RX.RECNUM = IRX.IRECREC
            WHERE IRX.IRECCR = DX.DUPNUM AND RX.RECTIPO <> 7
              AND CAST(RX.RECDATA AS DATE) < CAST(NFE.NFEDATA AS DATE)))
                                             AS PARCELAS_PAGAS_ANTES
    FROM ITEMNOTAFISCALENTRADA INFE
    JOIN NOTAFISCALENTRADA NFE ON NFE.NFECOD = INFE.INFENFE
    JOIN ITEMNOTAFISCAL INF    ON INF.INFNUM = INFE.INFEINFNUM
    JOIN NOTAFISCAL NF         ON NF.NFCOD = INF.INFNFCOD
    JOIN CLIENTE CLI           ON CLI.CLICOD = NF.NFCLI
    JOIN ESTOQUE ESTQ          ON ESTQCOD = INF.INFESTQ
    {_SQL_REP_JOINS}
    WHERE NF.NFSIT = 1
      AND ESTQGALM IN ({grupos})
      AND (CAST({campo} AS DATE) BETWEEN '{data_inicio}' AND '{data_fim}'
           {extra})
    """


def _sql_canceladas(data_inicio: str, data_fim: str) -> str:
    grupos = ','.join(str(g) for g in GRUPOS_ALMOX_AGRO)
    return f"""
    SELECT {_SQL_REP_COLUNAS}
           CLI.CLICOD AS CLIENTE_CODIGO, CLI.CLINOME AS CLIENTE_NOME,
           NF.NFNUM AS NOTA_FISCAL, CAST(NF.NFDATA AS DATE) AS DATA_EMISSAO, INF.INFTOTAL AS VALOR
    FROM NOTAFISCAL NF
    JOIN CLIENTE CLI          ON CLI.CLICOD = NF.NFCLI
    JOIN ITEMNOTAFISCAL INF   ON INF.INFNFCOD = NF.NFCOD
    JOIN ESTOQUE ESTQ         ON ESTQCOD = INF.INFESTQ
    {_SQL_REP_JOINS}
    WHERE NF.NFSIT = 2
      AND ESTQGALM IN ({grupos})
      AND CAST(NF.NFDATA AS DATE) BETWEEN '{data_inicio}' AND '{data_fim}'
    """


def _recebido_e_saldo(df: pd.DataFrame, base: str) -> None:
    """Quanto da parcela entrou no período e quanto ainda falta (04/12/2026).

    Antes a parcela contava inteira como recebida bastando UM recebimento na janela:
    título pago aos poucos (título 186864, R$ 45.000 em 10 baixas de jul a dez/2026)
    aparecia com R$ 45.000 recebidos em cada um desses meses, e a comissão saía
    repetida. Agora a linha recebe a fração do título que entrou na janela, aplicada
    ao valor da parcela (que já vem líquido de devolução e dividido entre os itens),
    e o saldo do título aparece como em aberto. Parcela paga de uma vez dá o mesmo
    valor de antes.

    A base da fração é o total do título sem as baixas por devolução, porque o valor
    da parcela já desconta o devolvido. Juros (recebido acima do título) não aumentam
    a linha.
    """
    base_tit = (df['TOTAL_TITULO'] - df['BAIXA_DEVOLUCAO']).where(
        df['TOTAL_TITULO'] - df['BAIXA_DEVOLUCAO'] > 0.01, df['TOTAL_TITULO'])
    base_tit = base_tit.where(base_tit > 0.01, 1.0)
    if base == 'emissao':
        # Recebido em qualquer data, inclusive item de recebimento sem cabeçalho.
        entrou = df['RECEBIDO_TITULO'] - df['BAIXA_DEVOLUCAO']
    else:
        entrou = df['RECEBIDO_JANELA']
    frac_rec = (entrou / base_tit).clip(lower=0, upper=1)
    frac_saldo = ((df['TOTAL_TITULO'] - df['RECEBIDO_TITULO']) / base_tit).clip(lower=0, upper=1)
    df['VALOR_REC'] = (df['VALOR'] * frac_rec).round(2)
    df['VALOR_ABERTO'] = (df['VALOR'] * frac_saldo).round(2)
    # Quantidade na mesma proporção, para a soma do cliente continuar fechando.
    df['QUANT_REC'] = (df['QUANTIDADE'] * frac_rec).round(2)
    df['QUANT_ABERTO'] = (df['QUANTIDADE'] * frac_saldo).round(2)
    # Forma do recebido: a linha herda a mistura de baixas do título. Dinheiro é o resto
    # (inclui, na base emissão, item de recebimento sem cabeçalho, de tipo desconhecido).
    total_forma = entrou.where(entrou > 0.01, 1.0)
    for col, origem in (('REC_COMP_LINHA', 'REC_COMPENSACAO'), ('REC_ADIANT_LINHA', 'REC_ADIANTAMENTO'),
                        ('REC_OUTROS_LINHA', 'REC_OUTROS')):
        frac = (df[origem] / total_forma).clip(lower=0, upper=1) if origem in df else 0.0
        df[col] = (df['VALOR_REC'] * frac).round(2)
    df['REC_DINHEIRO_LINHA'] = (df['VALOR_REC'] - df['REC_COMP_LINHA'] - df['REC_ADIANT_LINHA']
                                - df['REC_OUTROS_LINHA']).clip(lower=0).round(2)
    df['RECEBIDA'] = df['RECEBIDA'] & (df['VALOR_REC'] > 0.004)
    # Em aberto: título com saldo. Pode ser a mesma parcela que recebeu parte no período.
    df['EM_ABERTO'] = (df['RECEBIDO_TITULO'] < df['TOTAL_TITULO'] - 0.01) & (df['VALOR_ABERTO'] > 0.004)


def _peso_parcela(df: pd.DataFrame, partot: pd.Series) -> pd.Series:
    """Fração do item que cabe a esta parcela (04/12/2026).

    Antes era sempre 1 ÷ número de parcelas. Isso erra quando os boletos da nota têm
    valores diferentes. Acontece na nota de simples faturamento, em que o boleto sai a cada
    carga (NF 776269: R$ 450 mil em 3 parcelas, a 1ª de R$ 225 mil aparecia como R$ 150 mil).
    Agora o peso é o valor do título ÷ a soma dos títulos da nota. Título que junta várias
    notas (fatura) dá o mesmo resultado de antes, porque todas as parcelas da fatura têm as
    mesmas notas. Enquanto o boleto da próxima carga não existe (menos títulos que parcelas),
    o divisor não fica menor que o total da nota: os boletos já criados ficam só com a parte deles. Sem a soma (coluna
    ausente ou zero), volta ao 1 ÷ parcelas.
    """
    igual = 1.0 / partot
    if 'SOMA_TITULOS_NOTA' not in df:
        return igual
    soma = pd.to_numeric(df['SOMA_TITULOS_NOTA'], errors='coerce')
    if 'TOTAL_NF_GERAL' in df and 'QTD_TITULOS_NOTA' in df:
        # Boleto de carga ainda não criado (menos títulos que parcelas): o divisor é o maior
        # entre a soma dos títulos e o total da nota. Com todos os títulos criados vale a
        # soma, mesmo menor que a nota (NF 776324: título único de 356 mil numa nota de 400,5 mil).
        falta = pd.to_numeric(df['QTD_TITULOS_NOTA'], errors='coerce').fillna(0) < partot
        maior = pd.concat([soma, pd.to_numeric(df['TOTAL_NF_GERAL'], errors='coerce')], axis=1).max(axis=1)
        soma = soma.where(~falta, maior)
    ok = soma.notna() & (soma > 0.01)
    return (df['TOTAL_TITULO'] / soma.where(ok, 1.0)).where(ok, igual).clip(lower=0, upper=1)


def _nome_rep(serie: pd.Series) -> pd.Series:
    nomes = serie.fillna('').str.strip().str.upper()
    return nomes.where(nomes != '', '(SEM REPRESENTANTE)')


def _data_br(valor) -> str:
    if valor is None or pd.isna(valor):
        return ''
    if isinstance(valor, str):
        return valor
    return valor.strftime('%d/%m/%Y')


# ── Baixa sem data que o SGA não reconhece (23/12/2026) ──────────────────────
# Item de recebimento sem cabeçalho (IRECREC negativo, "lote") num título que o próprio SGA
# mostra com R$ 0 recebido (CRTOTALREC = 0). Ex.: lote -17973, NF 802929 da Bageense.
# Antes o relatório contava como pago: o título saía do "em aberto" e, sem data, nunca
# entrava no recebido — sumia. Agora fica em aberto, a menos que a gestão decida usá-lo
# no cálculo (DecisaoBaixaSemData), numa data escolhida (vazia = vencimento).

def tratar_baixa_sem_data(df: pd.DataFrame, decisoes: dict, data_inicio: str, data_fim: str, base: str) -> pd.DataFrame:
    if 'RECEBIDO_SEM_DATA' not in df or not len(df):
        df['SEM_DATA_PEND'] = False
        df['SEM_DATA_USAR'] = False
        return df
    df = df.copy()
    sem_data = pd.to_numeric(df['RECEBIDO_SEM_DATA'], errors='coerce').fillna(0)
    rec_sga = pd.to_numeric(df['TOTALREC_SGA'], errors='coerce').fillna(0)
    pend = (sem_data > 0.004) & (rec_sga <= 0.01)
    usar = pend & df['TITULO'].map(lambda t: bool(decisoes.get(int(t)) and decisoes[int(t)].usar))
    df['SEM_DATA_PEND'] = pend
    df['SEM_DATA_USAR'] = usar
    fora = pend & ~usar
    df.loc[fora, 'RECEBIDO_TITULO'] = (df.loc[fora, 'RECEBIDO_TITULO'] - sem_data[fora]).clip(lower=0)
    if usar.any():
        inicio, fim = dt.date.fromisoformat(data_inicio), dt.date.fromisoformat(data_fim)
        venc = pd.to_datetime(df['VENCIMENTO'], errors='coerce').dt.date
        for i in df.index[usar]:
            d = decisoes[int(df.at[i, 'TITULO'])].data or venc[i]
            if not d:
                continue
            atual = pd.to_datetime(df.at[i, 'DATA_RECEBIMENTO'], errors='coerce')
            if base == 'emissao':
                if pd.isna(atual):
                    df.at[i, 'DATA_RECEBIMENTO'] = d
            elif inicio <= d <= fim:
                df.at[i, 'RECEBIDO_JANELA'] = float(df.at[i, 'RECEBIDO_JANELA']) + float(sem_data[i])
                df.at[i, 'REC_OUTROS'] = float(df.at[i, 'REC_OUTROS']) + float(sem_data[i])
                if pd.isna(atual) or atual.date() < d:
                    df.at[i, 'DATA_RECEBIMENTO'] = d
    return df


def lista_baixa_sem_data(df: pd.DataFrame, decisoes: dict) -> list:
    """Um item por título com baixa sem data pendente (para a tela decidir)."""
    if 'SEM_DATA_PEND' not in df or not len(df):
        return []
    pend = df[df['SEM_DATA_PEND']]
    saida = []
    for titulo, g in pend.groupby('TITULO', sort=False):
        r = g.iloc[0]
        d = decisoes.get(int(titulo))
        saida.append({
            'titulo': int(titulo), 'representante': r['REPRESENTANTE'], 'cliente': r['CLIENTE_NOME'],
            'notas': sorted({int(x) for x in g['NOTA_FISCAL']}),
            'parcela': f"{int(r['PARCELA_NUM_EXIB'])}/{int(r['PARCELA_TOT_EXIB'])}",
            'emissao': _data_br(r['DATA_EMISSAO']), 'vencimento': _data_br(r['VENCIMENTO']),
            'valor_titulo': round(float(r['TOTAL_TITULO']), 2), 'valor_sem_data': round(float(r['RECEBIDO_SEM_DATA']), 2),
            'valor_rep': round(float(g['VALOR'].sum()), 2), 'recebido_sga': round(float(r['TOTALREC_SGA'] or 0), 2),
            'lote': int(r['LOTE_SEM_DATA']) if pd.notna(r['LOTE_SEM_DATA']) else None,
            'usar': bool(d and d.usar), 'data': d.data.isoformat() if d and d.data else None,
            'observacao': d.observacao if d else '',
            'decidido_por': ((d.alterado_por or d.criado_por).get_full_name() or (d.alterado_por or d.criado_por).username)
            if d and (d.alterado_por or d.criado_por) else '',
        })
    saida.sort(key=lambda x: (x['representante'], x['vencimento'][6:] + x['vencimento'][3:5] + x['vencimento'][:2]))
    return saida


# Comissão por representante: só Admin, Master e vendasAgro (05/10/2026). Antes não
# exigia nem login — o DEFAULT_PERMISSION_CLASSES do projeto está vazio.
GRUPOS_RELATORIO = ('Admin', 'Master', 'vendasAgro')


@csrf_exempt
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def relatorio_vendas_parcelas(request):
    user = request.user
    if not (user.is_superuser or user.groups.filter(name__in=GRUPOS_RELATORIO).exists()):
        return Response({'detail': 'Acesso restrito a Admin, Master e vendasAgro.'}, status=403)
    data_inicio = request.data.get('dataInicio')
    data_fim = request.data.get('dataFim')
    if not data_inicio or not data_fim:
        return Response({'erro': 'Informe dataInicio e dataFim (AAAA-MM-DD).'}, status=400)

    filtro_rep = (request.data.get('representante') or '').strip().upper()
    # 'recebidas' (padrão) | 'abertas' | 'todas'
    situacao = (request.data.get('situacao') or 'todas').lower()
    # 'recebimento' (padrão: fechamento da comissão) | 'emissao' (vendas do período)
    # | 'ambos' (emitida E recebida/vencendo no período)
    base = (request.data.get('base') or '').lower()
    if base not in ('emissao', 'ambos'):
        base = 'recebimento'

    decisoes = ajustes_parcelas.decisoes_baixa_sem_data()
    extra = [t for t, d in decisoes.items() if d.usar and d.data and data_inicio <= d.data.isoformat() <= data_fim]
    df = pd.read_sql(_sql(data_inicio, data_fim, base, extra), engine)
    df_dev_periodo = pd.read_sql(_sql_devolucoes_periodo(data_inicio, data_fim, base), engine)
    df_canc = pd.read_sql(_sql_canceladas(data_inicio, data_fim), engine)
    taxa = _taxa_comissao()

    if not len(df) and not len(df_dev_periodo) and not len(df_canc):
        # Sem nada no SGA ainda podem existir lançamentos manuais do período (22/12/2026).
        representantes = []
        mudou = ajustes_parcelas.aplicar(representantes, data_inicio=data_inicio, data_fim=data_fim, base=base,
                                 situacao=situacao, filtro_rep=filtro_rep, taxa=taxa, venda_direta=VENDA_DIRETA)
        return Response({
            'dataInicio': data_inicio, 'dataFim': data_fim, 'base': base, 'situacao': situacao,
            'representantes': representantes, 'taxa': taxa, 'corrigir_sga': [],
            'totais': _totais_das_linhas(representantes, _totais_vazios()) if mudou else _totais_vazios(),
            'pode_ajustar': ajustes_parcelas.pode_ajustar(user),
        })

    df = aplicar_representante(df)
    df = tratar_baixa_sem_data(df, decisoes, data_inicio, data_fim, base)
    df['CLIENTE_NOME'] = df['CLIENTE_NOME'].fillna('').str.strip()
    df['DESCRICAO'] = df['DESCRICAO'].fillna('').str.strip()

    # PARCELA_TOT = 0 aparece em título sem parcelamento; tratar como 1 evita divisão por zero
    # e mantém o valor cheio na linha, que é o comportamento correto.
    partot = df['PARCELA_TOT'].fillna(1).replace(0, 1)
    df['PARCELA_TOT_EXIB'] = partot.astype(int)
    df['PARCELA_NUM_EXIB'] = df['PARCELA_NUM'].fillna(1).replace(0, 1).astype(int)
    df['RECEBIDA'] = df['DATA_RECEBIMENTO'].notna()
    if base == 'emissao':
        # Título quitado sem recebimento datável (ITEMRECEBIMENTO sem cabeçalho) também
        # é dinheiro que entrou — fica recebida, sem data.
        df['RECEBIDA'] |= df['RECEBIDO_TITULO'] >= df['TOTAL_TITULO'] - 0.01

    # Devolvido do item até a data que vale para a parcela: a do recebimento (o que foi
    # pago já era líquido da devolução) ou o fim do período, se a parcela está em aberto.
    # Devolução depois do pagamento não entra aqui: vira estorno no período dela.
    # Na base emissão o retrato é "até hoje": aberta (ou quitada sem data) desconta tudo
    # o que já voltou.
    fim_periodo = dt.date.today() if base == 'emissao' else dt.date.fromisoformat(data_fim)
    data_ref = pd.to_datetime(df['DATA_RECEBIMENTO'], errors='coerce').dt.date
    data_ref = data_ref.where(df['RECEBIDA'] & df['DATA_RECEBIMENTO'].notna(), fim_periodo)
    df['DEVOLVIDO'] = 0.0
    df['QUANT_DEVOLVIDA_NOTA'] = 0.0
    dev_itens = _devolucoes_dos_itens(df['ITEM']) if len(df) else None
    if dev_itens is not None and len(dev_itens):
        por_item = dev_itens.groupby('ITEM')
        valores, quants = [], []
        for item, ref in zip(df['ITEM'], data_ref):
            if item in por_item.groups:
                g = por_item.get_group(item)
                g = g[g['DATA_DEVOLUCAO'] <= ref]
                valores.append(float(g['VALOR_DEVOLVIDO'].sum()))
                quants.append(float(g['QUANT_DEVOLVIDA'].sum()))
            else:
                valores.append(0.0)
                quants.append(0.0)
        df['DEVOLVIDO'] = valores
        df['QUANT_DEVOLVIDA_NOTA'] = quants
    peso = _peso_parcela(df, partot)
    df['VALOR'] = ((df['TOTAL_NOTA'] - df['DEVOLVIDO']).clip(lower=0) * peso).round(2)
    df['QUANTIDADE'] = ((df['QUANT_NOTA'] - df['QUANT_DEVOLVIDA_NOTA']).clip(lower=0) * peso).round(2)
    df['DEVOLVIDO_PARCELA'] = (df['DEVOLVIDO'] * peso).round(2)
    # Item devolvido por inteiro: a parcela não tem mais o que receber nem o que comissionar.
    df = df[df['VALOR'] > 0.004].copy()
    _recebido_e_saldo(df, base)

    hoje = dt.date.today()
    venc = pd.to_datetime(df['VENCIMENTO'], errors='coerce').dt.date
    df['VENCIDA'] = df['EM_ABERTO'] & venc.notna() & (venc < hoje)

    # Estorno: devolução do período sobre parcela que já tinha sido paga antes dela.
    if len(df_dev_periodo):
        df_dev_periodo = aplicar_representante(df_dev_periodo)
        parcelas = df_dev_periodo['PARCELAS'].fillna(1).replace(0, 1)
        df_dev_periodo['BASE_ESTORNO'] = (
            df_dev_periodo['VALOR_DEVOLVIDO'] * df_dev_periodo['PARCELAS_PAGAS_ANTES'].fillna(0) / parcelas
        ).round(2)
    if len(df_canc):
        # Uma linha por item na consulta (para o representante sair igual ao das vendas); aqui, por nota.
        df_canc = (aplicar_representante(df_canc)
                   .groupby(['REPRESENTANTE', 'CLIENTE_CODIGO', 'CLIENTE_NOME', 'NOTA_FISCAL', 'DATA_EMISSAO'], as_index=False)
                   .agg(VALOR=('VALOR', 'sum')))

    if filtro_rep:
        df = df[df['REPRESENTANTE'] == filtro_rep]
    baixas_sem_data = lista_baixa_sem_data(df, decisoes)
    if filtro_rep:
        if len(df_dev_periodo):
            df_dev_periodo = df_dev_periodo[df_dev_periodo['REPRESENTANTE'] == filtro_rep]
        if len(df_canc):
            df_canc = df_canc[df_canc['REPRESENTANTE'] == filtro_rep]
    # A mesma parcela pode ter parte recebida e saldo: cada visão fica só com a sua parte.
    if situacao == 'recebidas':
        df = df[df['RECEBIDA']].copy()
        df['EM_ABERTO'] = False
        df['VENCIDA'] = False
    elif situacao == 'abertas':
        df = df[df['EM_ABERTO']].copy()
        df['RECEBIDA'] = False
    else:
        # 'todas' ainda descarta parcela que não é nem recebida na janela nem em aberto
        # (título já liquidado fora do período) — ela não pertence a este relatório.
        df = df[df['RECEBIDA'] | df['EM_ABERTO']]

    # Liquidações dos títulos que sobraram, numa consulta só (04/12/2026).
    liquidacoes = _liquidacoes(df['TITULO'], data_inicio, data_fim, base) if len(df) else {}
    totais_titulo = {int(t): float(v) for t, v in zip(df['TITULO'], df['TOTAL_TITULO'])} if len(df) else {}

    nomes = set(df['REPRESENTANTE']) if len(df) else set()
    if len(df_dev_periodo):
        nomes |= set(df_dev_periodo['REPRESENTANTE'])
    if len(df_canc):
        nomes |= set(df_canc['REPRESENTANTE'])
    vazio = df.iloc[0:0]

    representantes = []
    for nome_rep in sorted(nomes):
        direta = nome_rep == VENDA_DIRETA
        df_rep = df[df['REPRESENTANTE'] == nome_rep] if len(df) else vazio
        masters = sorted({m for m in df_rep['MASTER'] if m})
        clientes = []
        for (cod, nome_cli), df_cli in df_rep.groupby(['CLIENTE_CODIGO', 'CLIENTE_NOME'], sort=True):
            recebidas, abertas = [], []
            ordenado = df_cli.sort_values(['DATA_EMISSAO', 'NOTA_FISCAL', 'PARCELA_NUM_EXIB'])
            for _, r in ordenado.iterrows():
                base_linha = {
                    'parcela': f"{r['PARCELA_NUM_EXIB']}/{r['PARCELA_TOT_EXIB']}",
                    'nota_fiscal': int(r['NOTA_FISCAL']),
                    'data_emissao': _data_br(r['DATA_EMISSAO']),
                    'descricao': r['DESCRICAO'],
                    'quantidade': float(r['QUANTIDADE']),
                    'unitario': round(float(r['UNITARIO'] or 0), 2),
                    # Valor cheio da parcela; `valor` é o recebido no período (ou o saldo).
                    'valor_parcela': float(r['VALOR']),
                    # Parte da parcela que o cliente devolveu (já descontada de `valor`).
                    'devolvido': float(r['DEVOLVIDO_PARCELA']),
                    'vencimento': _data_br(r['VENCIMENTO']),
                    'titulo': int(r['TITULO']),
                    'item': int(r['ITEM']),
                    'parcela_num': int(r['PARCELA_NUM_EXIB']),
                    # Nota lançada no SGA com o master no lugar deste representante (corrigir lá).
                    'rep_sga': r['REP_ORIGINAL'] if r['REP_CORRIGIDO'] else None,
                }
                if r.get('SEM_DATA_PEND'):
                    base_linha['sem_data'] = {'lote': int(r['LOTE_SEM_DATA']) if pd.notna(r['LOTE_SEM_DATA']) else None,
                                              'valor': round(float(r['RECEBIDO_SEM_DATA']), 2), 'usar': bool(r['SEM_DATA_USAR'])}
                if r['RECEBIDA']:
                    linha = dict(base_linha, valor=float(r['VALOR_REC']), quantidade=float(r['QUANT_REC']),
                                 parcial=bool(r['VALOR_REC'] < r['VALOR'] - 0.01))
                    linha['rec_dinheiro'] = float(r['REC_DINHEIRO_LINHA'])
                    linha['rec_compensacao'] = float(r['REC_COMP_LINHA'])
                    linha['rec_adiantamento'] = float(r['REC_ADIANT_LINHA'])
                    linha['rec_outros'] = float(r['REC_OUTROS_LINHA'])
                    # Base emissão: título quitado sem recebimento datável no ERP.
                    linha['data_recebimento'] = _data_br(r['DATA_RECEBIMENTO']) or 'sem data'
                    linha['chave'] = ajustes_parcelas.chave_linha(r['ITEM'], r['PARCELA_NUM_EXIB'], True)
                    recebidas.append(linha)
                if r['EM_ABERTO']:
                    linha = dict(base_linha, valor=float(r['VALOR_ABERTO']), quantidade=float(r['QUANT_ABERTO']),
                                 parcial=bool(r['VALOR_ABERTO'] < r['VALOR'] - 0.01))
                    linha['vencida'] = bool(r['VENCIDA'])
                    linha['chave'] = ajustes_parcelas.chave_linha(r['ITEM'], r['PARCELA_NUM_EXIB'], False)
                    abertas.append(linha)
            clientes.append({
                'codigo': int(cod) if pd.notna(cod) else None,
                'nome': nome_cli,
                'recebidas': recebidas,
                'abertas': abertas,
                'total_recebido': round(sum(l['valor'] for l in recebidas), 2),
                'total_aberto': round(sum(l['valor'] for l in abertas), 2),
            })
        clientes.sort(key=lambda c: c['total_recebido'], reverse=True)

        rec = df_rep[df_rep['RECEBIDA']]
        ab = df_rep[df_rep['EM_ABERTO']]
        total_recebido = round(float(rec['VALOR_REC'].sum()), 2)

        # Venda direta do master: só para conferência, sem comissão.
        comissao_recebido = 0.0 if direta else round(total_recebido * taxa / 100.0, 2)

        devolucoes = []
        dev_rep = df_dev_periodo[df_dev_periodo['REPRESENTANTE'] == nome_rep] if len(df_dev_periodo) else []
        for _, d in (dev_rep.iterrows() if len(dev_rep) else []):
            devolucoes.append({
                'cliente': (d['CLIENTE_NOME'] or '').strip(),
                'nota_fiscal': int(d['NOTA_FISCAL']),
                'data_emissao': _data_br(d['DATA_EMISSAO']),
                'nota_devolucao': int(d['NOTA_DEVOLUCAO']) if pd.notna(d['NOTA_DEVOLUCAO']) else None,
                'data_devolucao': _data_br(d['DATA_DEVOLUCAO']),
                'descricao': (d['DESCRICAO'] or '').strip(),
                'quantidade': round(float(d['QUANT_DEVOLVIDA'] or 0), 2),
                'valor': round(float(d['VALOR_DEVOLVIDO'] or 0), 2),
                'parcelas_pagas_antes': int(d['PARCELAS_PAGAS_ANTES'] or 0),
                'parcelas': int(d['PARCELAS'] or 0),
                'base_estorno': float(d['BASE_ESTORNO']),
                'estorno': 0.0 if direta else round(float(d['BASE_ESTORNO']) * taxa / 100.0, 2),
            })
        estorno = round(sum(x['estorno'] for x in devolucoes), 2)

        canceladas = []
        canc_rep = df_canc[df_canc['REPRESENTANTE'] == nome_rep] if len(df_canc) else []
        for _, c in (canc_rep.iterrows() if len(canc_rep) else []):
            canceladas.append({
                'cliente': (c['CLIENTE_NOME'] or '').strip(),
                'nota_fiscal': int(c['NOTA_FISCAL']),
                'data_emissao': _data_br(c['DATA_EMISSAO']),
                'valor': round(float(c['VALOR'] or 0), 2),
            })

        representantes.append({
            'representante': nome_rep,
            'master': ' / '.join(masters),
            'venda_direta': direta,
            'notas_corrigidas': int(df_rep[df_rep['REP_CORRIGIDO']]['NOTA_FISCAL'].nunique()) if len(df_rep) else 0,
            'clientes': clientes,
            'taxa': taxa,
            # Líquida: sobre o recebido, menos o estorno das devoluções do período.
            'comissao': round(comissao_recebido - estorno, 2),
            'comissao_recebido': comissao_recebido,
            'estorno_devolucao': estorno,
            'devolucoes': devolucoes,
            'total_devolvido': round(sum(x['valor'] for x in devolucoes), 2),
            'canceladas': canceladas,
            'total_cancelado': round(sum(x['valor'] for x in canceladas), 2),
            'total_recebido': total_recebido,
            **_formas(rec),
            # Por título (chave em texto, por causa do JSON): débito e as baixas, como no SGA.
            'titulos': {
                str(t): {'debito': round(totais_titulo.get(t, 0.0), 2), 'liquidacoes': liquidacoes.get(t, [])}
                for t in sorted({int(x) for x in df_rep['TITULO']})
            } if len(df_rep) else {},
            'total_aberto': round(float(ab['VALOR_ABERTO'].sum()), 2),
            'total_vencido': round(float(ab[ab['VENCIDA']]['VALOR_ABERTO'].sum()), 2),
            'qtd_clientes': int(df_rep['CLIENTE_CODIGO'].nunique()),
            'qtd_notas': int(df_rep['NOTA_FISCAL'].nunique()),
            'qtd_parcelas_recebidas': int(len(rec)),
            'qtd_parcelas_abertas': int(len(ab)),
        })

    # 22/12/2026: ajustes manuais (editar/remover/anotar/lançar) por cima do SGA; refaz os totais de quem mudou.
    mudou = ajustes_parcelas.aplicar(representantes, data_inicio=data_inicio, data_fim=data_fim, base=base,
                             situacao=situacao, filtro_rep=filtro_rep, taxa=taxa, venda_direta=VENDA_DIRETA)

    # Venda direta por último e fora dos totais (07/12/2026).
    representantes.sort(key=lambda r: (r['venda_direta'], -r['total_recebido']))
    comissionaveis = [r for r in representantes if not r['venda_direta']]
    direta = next((r for r in representantes if r['venda_direta']), None)
    df_com = df[~df['VENDA_DIRETA']] if len(df) else df
    corrigir = []
    if len(df):
        notas = df[df['REP_CORRIGIDO']].drop_duplicates('NOTA_FISCAL').sort_values(['REP_ORIGINAL', 'DATA_EMISSAO', 'NOTA_FISCAL'])
        corrigir = [{'nota_fiscal': int(r['NOTA_FISCAL']), 'data_emissao': _data_br(r['DATA_EMISSAO']),
                     'cliente_codigo': int(r['CLIENTE_CODIGO']) if pd.notna(r['CLIENTE_CODIGO']) else None,
                     'cliente': r['CLIENTE_NOME'], 'rep_sga': r['REP_ORIGINAL'], 'representante': r['REPRESENTANTE']}
                    for _, r in notas.iterrows()]

    totais = {
            'venda_direta': {
                'recebido': direta['total_recebido'] if direta else 0.0,
                'aberto': direta['total_aberto'] if direta else 0.0,
                'notas': direta['qtd_notas'] if direta else 0,
            },
            'notas_corrigidas': len(corrigir),
            'comissao': round(sum(r['comissao'] for r in comissionaveis), 2),
            'estorno_devolucao': round(sum(r['estorno_devolucao'] for r in comissionaveis), 2),
            'devolvido': round(sum(r['total_devolvido'] for r in comissionaveis), 2),
            'devolucoes': sum(len(r['devolucoes']) for r in comissionaveis),
            'cancelado': round(sum(r['total_cancelado'] for r in comissionaveis), 2),
            'canceladas': sum(len(r['canceladas']) for r in comissionaveis),
            'recebido': round(sum(r['total_recebido'] for r in comissionaveis), 2),
            **{k: round(sum(r[k] for r in comissionaveis), 2) for k in _CHAVES_FORMA},
            'aberto': round(sum(r['total_aberto'] for r in comissionaveis), 2),
            'vencido': round(sum(r['total_vencido'] for r in comissionaveis), 2),
            'representantes': len(comissionaveis),
            'clientes': int(df_com['CLIENTE_CODIGO'].nunique()) if len(df_com) else 0,
            'notas': int(df_com['NOTA_FISCAL'].nunique()) if len(df_com) else 0,
            'parcelas_recebidas': int(df_com['RECEBIDA'].sum()) if len(df_com) else 0,
            'parcelas_abertas': int(df_com['EM_ABERTO'].sum()) if len(df_com) else 0,
    }
    return Response({
        'dataInicio': data_inicio,
        'dataFim': data_fim,
        'base': base,
        'situacao': situacao,
        'representantes': representantes,
        'taxa': taxa,
        # Notas com master no SGA em que o cliente tem representante: corrigir lá.
        'corrigir_sga': corrigir,
        # Contagens refeitas pelas linhas (os ajustes manuais mudam o que entra).
        'totais': _totais_das_linhas(representantes, totais) if mudou else totais,
        'pode_ajustar': ajustes_parcelas.pode_ajustar(user),
        'baixas_sem_data': baixas_sem_data,
    })


def _totais_das_linhas(representantes: list, totais: dict) -> dict:
    """Totais do relatório pelos representantes já ajustados (venda direta fica de fora)."""
    com = [r for r in representantes if not r.get('venda_direta')]
    direta = next((r for r in representantes if r.get('venda_direta')), None)
    linhas = [(c['codigo'] or c['nome'], l) for r in com for c in r['clientes'] for l in c['recebidas'] + c['abertas']]
    return {
        **totais,
        'venda_direta': {'recebido': direta['total_recebido'] if direta else 0.0,
                         'aberto': direta['total_aberto'] if direta else 0.0,
                         'notas': direta['qtd_notas'] if direta else 0},
        'comissao': round(sum(r['comissao'] for r in com), 2),
        'recebido': round(sum(r['total_recebido'] for r in com), 2),
        **{k: round(sum(r[k] for r in com), 2) for k in _CHAVES_FORMA},
        'aberto': round(sum(r['total_aberto'] for r in com), 2),
        'vencido': round(sum(r['total_vencido'] for r in com), 2),
        'representantes': len(com),
        'clientes': len({k for k, _ in linhas}),
        'notas': len({l['nota_fiscal'] for _, l in linhas if l['nota_fiscal']}),
        'parcelas_recebidas': sum(r['qtd_parcelas_recebidas'] for r in com),
        'parcelas_abertas': sum(r['qtd_parcelas_abertas'] for r in com),
        'ajustes': sum(1 for _, l in linhas if l.get('ajuste')) + sum(len(r.get('removidas') or []) for r in com),
    }


_CHAVES_FORMA = ('rec_dinheiro', 'rec_compensacao', 'rec_adiantamento', 'rec_outros')


def _formas(rec: pd.DataFrame) -> dict:
    """Recebido do representante separado por forma de baixa (04/12/2026)."""
    cols = ('REC_DINHEIRO_LINHA', 'REC_COMP_LINHA', 'REC_ADIANT_LINHA', 'REC_OUTROS_LINHA')
    return {k: round(float(rec[c].sum()), 2) if len(rec) else 0.0 for k, c in zip(_CHAVES_FORMA, cols)}


def _totais_vazios():
    return {
        'rec_dinheiro': 0.0, 'rec_compensacao': 0.0, 'rec_adiantamento': 0.0, 'rec_outros': 0.0,
        'comissao': 0.0, 'recebido': 0.0, 'aberto': 0.0, 'vencido': 0.0, 'representantes': 0,
        'estorno_devolucao': 0.0, 'devolvido': 0.0, 'devolucoes': 0, 'cancelado': 0.0, 'canceladas': 0,
        'clientes': 0, 'notas': 0, 'parcelas_recebidas': 0, 'parcelas_abertas': 0,
        'venda_direta': {'recebido': 0.0, 'aberto': 0.0, 'notas': 0}, 'notas_corrigidas': 0,
    }


# ── Buscar nota no SGA para o lançamento manual (23/12/2026) ─────────────────
# O comercial digita o número da nota e a tela preenche cliente, representante, item,
# quantidade, valor da parcela e datas. Vale qualquer nota de venda normal (NFSIT=1),
# mesmo fora do agro; `no_relatorio` avisa quando a parcela já vem do SGA no relatório
# (lançar à mão em cima duplicaria — o certo é Ajustar a linha).

def _sql_nota(numero: int) -> str:
    grupos = ','.join(str(g) for g in GRUPOS_ALMOX_AGRO)
    return f"""
    SELECT{_SQL_REP_COLUNAS}
        NF.NFCOD                             AS NFCOD,
        NF.NFFIL                             AS FILIAL,
        CLI.CLICOD                           AS CLIENTE_CODIGO,
        CLI.CLINOME                          AS CLIENTE_NOME,
        NF.NFNUM                             AS NOTA_FISCAL,
        CAST(NF.NFDATA AS DATE)              AS DATA_EMISSAO,
        INFNUM                               AS ITEM,
        ESTQNOME                             AS DESCRICAO,
        INFQUANT                             AS QUANT_NOTA,
        INFTOTAL                             AS TOTAL_NOTA,
        CASE WHEN GALMPRODVENDA = 'S' AND SUBSTRING(NOPFLAGNF,1,1) = 'S' AND SUBSTRING(NOPFLAGNF,25,1) = 'N'
                  AND NF.NFSNF NOT IN (8) AND ESTQGALM IN ({grupos})
             THEN 1 ELSE 0 END               AS ENTRA_RELATORIO
    FROM NOTAFISCAL NF
    JOIN CLIENTE CLI          ON CLICOD = NF.NFCLI
    JOIN ITEMNOTAFISCAL       ON INFNFCOD = NF.NFCOD
    JOIN ESTOQUE ESTQ         ON ESTQCOD = INFESTQ
    JOIN NATUREZAOPERACAO     ON NOPCOD = INFNOP
    JOIN GRUPOALMOXARIFADO    ON GALMCOD = ESTQGALM
    {_SQL_REP_JOINS}
    WHERE NF.NFSIT = 1 AND NF.NFNUM = {int(numero)}
    ORDER BY NF.NFDATA DESC, INFNUM
    """


def _sql_titulos_nota(nfcods) -> str:
    lista = ','.join(str(int(c)) for c in nfcods)
    return f"""
    SELECT D.DUPNFCOD AS NFCOD, D.DUPNUM AS TITULO, D.DUPPARNUM AS PARCELA_NUM, D.DUPPARTOT AS PARCELA_TOT,
           CAST(CR.CRVENC AS DATE) AS VENCIMENTO, CR.CRTOTAL AS TOTAL_TITULO,
           COALESCE((SELECT SUM(IR.IRECVALOR) FROM ITEMRECEBIMENTO IR WHERE IR.IRECCR = CR.CRNUM), 0) AS RECEBIDO,
           (SELECT MAX(CAST(REC.RECDATA AS DATE)) FROM ITEMRECEBIMENTO IR
               JOIN RECEBIMENTO REC ON REC.RECNUM = IR.IRECREC WHERE IR.IRECCR = CR.CRNUM) AS DATA_RECEBIMENTO
    FROM DUPLICATA D
    JOIN CONTARECEBER CR ON CR.CRNUM = D.DUPNUM
    WHERE D.DUPNFCOD IN ({lista})
    ORDER BY D.DUPNFCOD, D.DUPPARNUM
    """


def _num(v, casas=2):
    try:
        return round(float(v), casas) if v is not None and not pd.isna(v) else 0.0
    except (TypeError, ValueError):
        return 0.0


def _iso(v):
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return None
    return v.isoformat() if hasattr(v, 'isoformat') else str(v)[:10]


def buscar_nota_sga(numero: int) -> list:
    """Notas de venda com esse número (pode haver uma por filial), com itens e parcelas."""
    itens = pd.read_sql(_sql_nota(numero), engine)
    if not len(itens):
        return []
    itens = aplicar_representante(itens)
    titulos = pd.read_sql(_sql_titulos_nota(itens['NFCOD'].unique()), engine)
    notas = []
    for nfcod, g in itens.groupby('NFCOD', sort=False):
        t = titulos[titulos['NFCOD'] == nfcod]
        total_nf = float(g['TOTAL_NOTA'].sum())
        soma_titulos = float(t['TOTAL_TITULO'].sum()) if len(t) else 0.0
        partot_nota = int(t['PARCELA_TOT'].max()) if len(t) and pd.notna(t['PARCELA_TOT'].max()) else 1
        # Mesmo peso do relatório (_peso_parcela): título ÷ soma dos títulos; se faltam boletos, ÷ o maior.
        divisor = max(soma_titulos, total_nf) if len(t) < partot_nota else soma_titulos
        parcelas = []
        for _, x in t.iterrows():
            partot = int(x['PARCELA_TOT'] or 1) or 1
            parnum = int(x['PARCELA_NUM'] or 1) or 1
            peso = float(x['TOTAL_TITULO']) / divisor if divisor > 0.01 else 1.0 / partot
            recebida = float(x['RECEBIDO']) >= float(x['TOTAL_TITULO']) - 0.01
            parcelas.append({
                'parcela': f'{parnum}/{partot}', 'parcela_num': parnum, 'titulo': int(x['TITULO']),
                'vencimento': _iso(x['VENCIMENTO']), 'valor_titulo': _num(x['TOTAL_TITULO']),
                'recebido': _num(x['RECEBIDO']), 'data_recebimento': _iso(x['DATA_RECEBIMENTO']),
                'recebida': recebida, 'peso': round(min(max(peso, 0), 1), 6),
            })
        r0 = g.iloc[0]
        notas.append({
            'nota_fiscal': int(r0['NOTA_FISCAL']), 'filial': int(r0['FILIAL']) if pd.notna(r0['FILIAL']) else None,
            'data_emissao': _iso(r0['DATA_EMISSAO']), 'cliente_codigo': int(r0['CLIENTE_CODIGO']),
            'cliente': str(r0['CLIENTE_NOME'] or '').strip(), 'representante': str(r0['REPRESENTANTE'] or '').strip(),
            'total': round(total_nf, 2),
            'itens': [{
                'item': int(x['ITEM']), 'descricao': str(x['DESCRICAO'] or '').strip(), 'quantidade': _num(x['QUANT_NOTA'], 3),
                'total': _num(x['TOTAL_NOTA']), 'no_relatorio': bool(int(x['ENTRA_RELATORIO'])) and bool(parcelas),
                'chaves': [ajustes_parcelas.chave_linha(x['ITEM'], p['parcela_num'], p['recebida']) for p in parcelas],
            } for _, x in g.iterrows()],
            'parcelas': parcelas,
        })
    return notas


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def nota_sga_parcelas(request):
    if not ajustes_parcelas.pode_ajustar(request.user):
        return Response({'detail': 'Só a gestão pode lançar no relatório.'}, status=403)
    numero = str(request.query_params.get('nf') or '').strip()
    if not numero.isdigit() or len(numero) > 9:
        return Response({'detail': 'Informe o número da nota.'}, status=400)
    return Response({'notas': buscar_nota_sga(int(numero))})

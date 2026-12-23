"""Recebido x saldo da parcela no Vendas e Parcelas (04/12/2026).

Título 186864 do SGA: R$ 45.000 pagos em 10 baixas de jul a dez/2026. Antes cada mês com
baixa listava os R$ 45.000 inteiros como recebidos.

    venv/bin/python manage.py test comissoes.test_relatorio_parcelas \
        --settings=db_performance.test_settings
"""
import pandas as pd
from django.test import SimpleTestCase

from comissoes.relatorio_parcelas import _recebido_e_saldo


def _df(**kw):
    linha = dict(VALOR=45000.0, QUANTIDADE=500.0, TOTAL_TITULO=45000.0, RECEBIDO_TITULO=38324.36,
                 RECEBIDO_JANELA=10851.11, BAIXA_DEVOLUCAO=0.0, RECEBIDA=True)
    linha.update(kw)
    return pd.DataFrame([linha])


class RecebidoESaldoTests(SimpleTestCase):
    def test_titulo_pago_em_partes_conta_so_o_que_entrou_no_periodo(self):
        df = _df()
        _recebido_e_saldo(df, 'recebimento')
        r = df.iloc[0]
        self.assertAlmostEqual(r['VALOR_REC'], 10851.11)
        self.assertAlmostEqual(r['VALOR_ABERTO'], 6675.64)
        self.assertTrue(r['RECEBIDA'])
        self.assertTrue(r['EM_ABERTO'])
        self.assertAlmostEqual(r['QUANT_REC'] + r['QUANT_ABERTO'], 500 * (10851.11 + 6675.64) / 45000, places=1)

    def test_pago_de_uma_vez_fica_igual_a_antes(self):
        df = _df(RECEBIDO_TITULO=45000.0, RECEBIDO_JANELA=45000.0)
        _recebido_e_saldo(df, 'recebimento')
        self.assertAlmostEqual(df.iloc[0]['VALOR_REC'], 45000.0)
        self.assertFalse(df.iloc[0]['EM_ABERTO'])

    def test_titulo_com_varias_notas_divide_pela_fracao(self):
        # Título de 55.118,48 com várias notas; esta linha vale 3.104 e entraram 19.104 no mês.
        df = _df(VALOR=3104.0, TOTAL_TITULO=55118.48, RECEBIDO_TITULO=55118.48, RECEBIDO_JANELA=19104.0)
        _recebido_e_saldo(df, 'recebimento')
        self.assertAlmostEqual(df.iloc[0]['VALOR_REC'], round(3104 * 19104 / 55118.48, 2))

    def test_baixa_de_devolucao_sai_da_base(self):
        # Parcela líquida da devolução (60.885); a baixa tipo 7 de 66.614,40 não é dinheiro.
        df = _df(VALOR=60885.0, TOTAL_TITULO=127499.40, RECEBIDO_TITULO=127499.40,
                 RECEBIDO_JANELA=60885.0, BAIXA_DEVOLUCAO=66614.40)
        _recebido_e_saldo(df, 'recebimento')
        self.assertAlmostEqual(df.iloc[0]['VALOR_REC'], 60885.0)

    def test_juros_nao_aumentam_a_linha(self):
        df = _df(RECEBIDO_TITULO=45900.0, RECEBIDO_JANELA=45900.0)
        _recebido_e_saldo(df, 'recebimento')
        self.assertAlmostEqual(df.iloc[0]['VALOR_REC'], 45000.0)
        self.assertFalse(df.iloc[0]['EM_ABERTO'])

    def test_base_emissao_usa_o_recebido_em_qualquer_data(self):
        df = _df(RECEBIDO_JANELA=0.0)
        _recebido_e_saldo(df, 'emissao')
        self.assertAlmostEqual(df.iloc[0]['VALOR_REC'], 38324.36)


class FormaDoRecebidoTests(SimpleTestCase):
    """Dinheiro x compensação x adiantamento x tipo 4 (04/12/2026)."""

    def test_novembro_do_186864_separa_adiantamento_e_compensacao(self):
        # 03/11/2026: Adiant. 1.500 + Comp/Cred 7.378,57; nenhum dinheiro.
        df = _df(RECEBIDO_JANELA=8878.57, RECEBIDO_TITULO=38324.36,
                 REC_COMPENSACAO=7378.57, REC_ADIANTAMENTO=1500.0, REC_OUTROS=0.0)
        _recebido_e_saldo(df, 'recebimento')
        r = df.iloc[0]
        self.assertAlmostEqual(r['VALOR_REC'], 8878.57)
        self.assertAlmostEqual(r['REC_COMP_LINHA'], 7378.57)
        self.assertAlmostEqual(r['REC_ADIANT_LINHA'], 1500.0)
        self.assertAlmostEqual(r['REC_DINHEIRO_LINHA'], 0.0)

    def test_titulo_com_duas_notas_divide_a_forma_na_mesma_proporcao(self):
        # Título 291563: 9.750 em duas notas de 4.875; setembro teve Dep./DOC 2.000 e Comp 2.875 (hipotético).
        df = _df(VALOR=4875.0, TOTAL_TITULO=9750.0, RECEBIDO_TITULO=4875.0, RECEBIDO_JANELA=4875.0,
                 REC_COMPENSACAO=2875.0, REC_ADIANTAMENTO=0.0, REC_OUTROS=0.0)
        _recebido_e_saldo(df, 'recebimento')
        r = df.iloc[0]
        self.assertAlmostEqual(r['VALOR_REC'], 2437.5)
        self.assertAlmostEqual(r['REC_COMP_LINHA'], 1437.5)
        self.assertAlmostEqual(r['REC_DINHEIRO_LINHA'], 1000.0)

    def test_sem_as_colunas_tudo_e_dinheiro(self):
        df = _df()
        _recebido_e_saldo(df, 'recebimento')
        self.assertAlmostEqual(df.iloc[0]['REC_DINHEIRO_LINHA'], df.iloc[0]['VALOR_REC'])


class PesoDaParcelaTests(SimpleTestCase):
    """Boletos de valores diferentes na mesma nota (04/12/2026)."""

    def _peso(self, **kw):
        from comissoes.relatorio_parcelas import _peso_parcela
        df = pd.DataFrame([kw])
        return float(_peso_parcela(df, pd.Series([kw.get('PARTOT', 1)]).replace(0, 1)).iloc[0])

    def test_boletos_desiguais_usam_o_valor_do_titulo(self):
        # NF 776269: 450 mil em 3 parcelas, a 1ª de 225 mil.
        self.assertAlmostEqual(self._peso(TOTAL_TITULO=225000.0, SOMA_TITULOS_NOTA=450000.0, PARTOT=3), 0.5)

    def test_fatura_de_varias_notas_fica_como_antes(self):
        # Títulos 238248..51: 4 × 30 mil para as NFs 746392 (96 mil) e 746393 (24 mil).
        peso = self._peso(TOTAL_TITULO=30000.0, SOMA_TITULOS_NOTA=120000.0, PARTOT=4)
        self.assertAlmostEqual(96000 * peso, 24000.0)

    def test_sem_soma_volta_para_partes_iguais(self):
        self.assertAlmostEqual(self._peso(TOTAL_TITULO=100.0, SOMA_TITULOS_NOTA=None, PARTOT=4), 0.25)

    def test_boleto_da_proxima_carga_ainda_nao_criado(self):
        # Nota de 450 mil com só o 1º boleto (150 mil) criado: fica com 1/3, não com a nota inteira.
        peso = self._peso(TOTAL_TITULO=150000.0, SOMA_TITULOS_NOTA=150000.0, TOTAL_NF_GERAL=450000.0,
                          QTD_TITULOS_NOTA=1, PARTOT=3)
        self.assertAlmostEqual(peso, 1 / 3)

    def test_titulo_unico_menor_que_a_nota_fica_inteiro(self):
        # NF 776324: 400,5 mil, título único de 356 mil (todos os títulos criados).
        peso = self._peso(TOTAL_TITULO=356000.0, SOMA_TITULOS_NOTA=356000.0, TOTAL_NF_GERAL=400500.0,
                          QTD_TITULOS_NOTA=1, PARTOT=1)
        self.assertAlmostEqual(peso, 1.0)


class RepresentanteDaComissaoTests(SimpleTestCase):
    """Master não aparece como representante (07/12/2026)."""

    def test_troca_master_pelo_rep_do_cliente_e_venda_direta(self):
        from comissoes.relatorio_parcelas import VENDA_DIRETA, aplicar_representante
        df = pd.DataFrame([
            # nota com rep normal: fica
            {'REP_NOTA': 'Mateus', 'MASTER_NOTA': 'Ildomar', 'REP_CLIENTE': 'Mateus', 'MASTER_CLIENTE': 'Ildomar', 'NOTA_MASTER': 0, 'CLIENTE_MASTER': 0},
            # master na nota, cliente tem rep: troca (corrigir no SGA)
            {'REP_NOTA': 'Everton', 'MASTER_NOTA': None, 'REP_CLIENTE': 'Joao Zink', 'MASTER_CLIENTE': 'Everton', 'NOTA_MASTER': 1, 'CLIENTE_MASTER': 0},
            # master na nota e cliente do próprio master: venda direta
            {'REP_NOTA': 'Everton', 'MASTER_NOTA': None, 'REP_CLIENTE': 'Everton', 'MASTER_CLIENTE': None, 'NOTA_MASTER': 1, 'CLIENTE_MASTER': 1},
            # master na nota e cliente sem rep: venda direta
            {'REP_NOTA': 'Ildomar', 'MASTER_NOTA': None, 'REP_CLIENTE': None, 'MASTER_CLIENTE': None, 'NOTA_MASTER': 1, 'CLIENTE_MASTER': 0},
            # master na nota e cliente com rep SEM master (a planilha não paga): venda direta
            {'REP_NOTA': 'Ildomar', 'MASTER_NOTA': None, 'REP_CLIENTE': 'Daniel Moreira', 'MASTER_CLIENTE': None, 'NOTA_MASTER': 1, 'CLIENTE_MASTER': 0},
        ])
        r = aplicar_representante(df)
        self.assertEqual(list(r.REPRESENTANTE), ['MATEUS', 'JOAO ZINK', VENDA_DIRETA, VENDA_DIRETA, VENDA_DIRETA])
        self.assertEqual(list(r.MASTER), ['ILDOMAR', 'EVERTON', 'EVERTON', 'ILDOMAR', 'ILDOMAR'])
        self.assertEqual(list(r.REP_CORRIGIDO), [False, True, False, False, False])
        self.assertEqual(list(r.VENDA_DIRETA), [False, False, True, True, True])
        self.assertEqual(r.REP_ORIGINAL[1], 'EVERTON')


class RepresentantesUnificadosTests(SimpleTestCase):
    def test_juliano_101_e_102_numa_linha_com_master(self):
        from comissoes.relatorio_parcelas import aplicar_representante
        df = pd.DataFrame([
            {'REP_NOTA': 'PUMA REPRESENTACOES AGROPECUARIAS LTDA', 'MASTER_NOTA': 'EVERTON MARQUES DORNELES', 'REP_CLIENTE': None, 'MASTER_CLIENTE': None, 'NOTA_MASTER': 0, 'CLIENTE_MASTER': 0},
            {'REP_NOTA': 'Juliano Martins Soares', 'MASTER_NOTA': None, 'REP_CLIENTE': None, 'MASTER_CLIENTE': None, 'NOTA_MASTER': 0, 'CLIENTE_MASTER': 0},
            # nota com master e cliente do 102 (sem master no SGA): troca, porque o grupo tem master
            {'REP_NOTA': 'Everton', 'MASTER_NOTA': None, 'REP_CLIENTE': 'JULIANO MARTINS SOARES', 'MASTER_CLIENTE': None, 'NOTA_MASTER': 1, 'CLIENTE_MASTER': 0},
        ])
        r = aplicar_representante(df)
        self.assertEqual(set(r.REPRESENTANTE), {'JULIANO MARTINS SOARES (PUMA)'})
        self.assertEqual(set(r.MASTER), {'EVERTON MARQUES DORNELES'})
        self.assertEqual(list(r.REP_CORRIGIDO), [False, False, True])


class CompetenciaTests(SimpleTestCase):
    def test_baixa_do_banco_na_virada_conta_no_vencimento(self):
        from datetime import date
        from comissoes.relatorio_parcelas import competencia_py
        self.assertEqual(competencia_py(date(2026, 6, 2), date(2026, 5, 31)), date(2026, 5, 31))   # banco baixou dia 2
        self.assertEqual(competencia_py(date(2026, 6, 5), date(2026, 5, 31)), date(2026, 5, 31))   # 5 dias: ainda vale
        self.assertEqual(competencia_py(date(2026, 6, 6), date(2026, 5, 31)), date(2026, 6, 6))    # 6 dias: atraso de verdade
        self.assertEqual(competencia_py(date(2026, 5, 20), date(2026, 5, 31)), date(2026, 5, 20))  # pagou antes
        self.assertEqual(competencia_py(date(2026, 5, 29), date(2026, 5, 25)), date(2026, 5, 29))  # mesmo mês
        self.assertIsNone(competencia_py(None, date(2026, 5, 31)))


class BaixaSemDataTests(SimpleTestCase):
    """23/12/2026: NF 802929 (Bageense) — baixa sem data no lote -17973, SGA com R$ 0 recebido."""

    def _df(self, **kw):
        import datetime as dt
        linha = dict(TITULO=308875, VALOR=6840.0, QUANTIDADE=72.0, TOTAL_TITULO=6840.0, RECEBIDO_TITULO=6840.0,
                     RECEBIDO_JANELA=0.0, BAIXA_DEVOLUCAO=0.0, REC_OUTROS=0.0, RECEBIDO_SEM_DATA=6840.0,
                     LOTE_SEM_DATA=-17973, TOTALREC_SGA=0.0, VENCIMENTO=dt.date(2026, 12, 15), DATA_RECEBIMENTO=None)
        linha.update(kw)
        return pd.DataFrame([linha])

    def _rodar(self, df, decisoes, base='recebimento'):
        from comissoes.relatorio_parcelas import tratar_baixa_sem_data
        df = tratar_baixa_sem_data(df, decisoes, '2026-12-01', '2026-12-31', base)
        df['RECEBIDA'] = df['DATA_RECEBIMENTO'].notna()
        _recebido_e_saldo(df, base)
        return df.iloc[0]

    def test_sem_decisao_fica_em_aberto(self):
        r = self._rodar(self._df(), {})
        self.assertTrue(r['EM_ABERTO'])
        self.assertAlmostEqual(r['VALOR_ABERTO'], 6840.0)
        self.assertFalse(r['RECEBIDA'])

    def test_usar_conta_como_recebido_no_vencimento(self):
        from types import SimpleNamespace
        r = self._rodar(self._df(), {308875: SimpleNamespace(usar=True, data=None)})
        self.assertTrue(r['RECEBIDA'])
        self.assertAlmostEqual(r['VALOR_REC'], 6840.0)
        self.assertFalse(r['EM_ABERTO'])

    def test_usar_em_data_de_outro_mes_nao_entra_neste(self):
        import datetime as dt
        from types import SimpleNamespace
        r = self._rodar(self._df(), {308875: SimpleNamespace(usar=True, data=dt.date(2027, 1, 10))})
        self.assertFalse(r['RECEBIDA'])
        self.assertFalse(r['EM_ABERTO'])

    def test_sga_mostra_recebido_continua_como_antes(self):
        r = self._rodar(self._df(TOTALREC_SGA=6840.0), {})
        self.assertFalse(r['EM_ABERTO'])

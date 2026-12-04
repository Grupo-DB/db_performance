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

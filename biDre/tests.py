from unittest import mock

import pandas as pd
from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient

from . import dre


def _linha(mes, cod, q, rb, ct, doacao=0.0, fil=0, linha='CALCARIO'):
    return {'MESANO': mes, 'NFEMP': 1, 'NFFIL': fil, 'EMPRESA': 'DB', 'FILIAL': 'MATRIZ' if fil == 0 else f'F{fil}',
            'ESTOQUE_CODIGO': cod, 'PRODUTO': f'P{cod}', 'UNIDADE': 'TN', 'GRUPO': 'G', 'LINHA_PRODUTO': linha,
            'GRUPO_COMERCIAL': 'GC', 'LOCAL_PRODUCAO': 'L', 'QUANT': q, 'RECEITA_BRUTA': rb, 'ICMS': rb * .1,
            'PIS': 0.0, 'COFINS': 0.0, 'CUSTO_TOTAL': ct, 'DOACAO': doacao, 'PERDA': 0.0, 'NOTAS': 1}


class MedidasTests(TestCase):
    """As medidas da página Simulado do Power BI (conferidas em 08/12/2026 com Out/2026)."""

    def test_mes_encerrado_igual_ao_bi(self):
        # granel Out/2026 Matriz: CT 1.459.181,71, doação 86.917,46, sem ICMS
        df = pd.DataFrame([_linha(202610, '1', 22963.52, 1981477.22, 1459181.71, 86917.46)])
        df['ICMS'] = 7060.80
        m = dre.medidas(dre.calcular(df, {202610}, 202610, 202610))
        self.assertAlmostEqual(m['custo'], 1372264.25, places=2)
        self.assertAlmostEqual(m['bonificacao'], 86917.46, places=2)
        self.assertAlmostEqual(m['lucro_bruto'], 515234.71, places=2)
        self.assertEqual(m['mc'], 26.0)
        self.assertEqual(m['custo_medio'], 59.76)
        self.assertFalse(m['estimado'])

    def test_mes_aberto_usa_custo_medio_do_ultimo_encerrado(self):
        df = pd.DataFrame([
            _linha(202611, '1', 100, 9000, 6000),          # nov encerrado: 60/t
            _linha(202612, '1', 50, 5000, 0),              # dez aberto: 50 t x 60
            _linha(202612, '1', 10, 900, 0, fil=8),        # outra filial sem referência
        ])
        out = dre.calcular(df, {202611}, 202612, 202612)
        self.assertEqual(len(out), 2)  # o mês de referência não entra no resultado
        m = dre.medidas(out[out['EMPFIL'] == 100])
        self.assertEqual(m['custo'], 3000.0)
        self.assertTrue(m['estimado'])
        self.assertEqual(m['lucro_bruto'], 5000 - 500 - 3000)
        self.assertTrue(bool(out[out['EMPFIL'] == 108]['SEM_REF'].iloc[0]))

    def test_meses(self):
        self.assertEqual(dre.somar_meses(202612, 1), 202701)
        self.assertEqual(dre.somar_meses(202601, -1), 202512)
        self.assertEqual(dre.referencia(202612, {202610, 202611}), 202611)
        self.assertIsNone(dre.referencia(202601, {202610}))
        with self.assertRaises(ValueError):
            dre.mes_int('2026-13')


class DemonstrativoTests(TestCase):
    def setUp(self):
        self.df = pd.DataFrame([
            _linha(202610, '1', 100, 9000, 6000), _linha(202610, '2', 10, 3000, 1000, linha='CAL'),
            _linha(202611, '1', 80, 8000, 4000, fil=8),
        ])

    @mock.patch('biDre.dre.meses_encerrados', return_value={202610, 202611})
    def test_agrupa_e_filtra(self, _enc):
        with mock.patch('biDre.dre._base', return_value=self.df):
            r = dre.demonstrativo('2026-10', '2026-11', {'filial': ['MATRIZ']})
        self.assertEqual([g['chave'] for g in r['grupos']], ['CALCARIO', 'CAL'])
        self.assertEqual(r['totais']['quant'], 110)
        self.assertEqual(r['opcoes']['filial'], ['F8', 'MATRIZ'])
        self.assertEqual([m['mes'] for m in r['meses']], ['2026-10', '2026-11'])
        self.assertEqual(r['meses'][1]['quant'], 0)
        with self.assertRaises(ValueError):
            dre.demonstrativo('2023-01', '2026-12', {})


class AcessoTests(TestCase):
    @mock.patch('biDre.dre.demonstrativo', return_value={'ok': True})
    def test_grupos(self, _d):
        for grupo, esperado in (('dreBI', 200), ('Master', 200), ('Admin', 200), ('comercialBI', 403), (None, 403)):
            u = User.objects.create_user(f'u_{grupo}', password='x')
            if grupo:
                u.groups.add(Group.objects.get_or_create(name=grupo)[0])
            c = APIClient()
            c.force_authenticate(u)
            self.assertEqual(c.get('/bi/dre/').status_code, esperado, grupo)

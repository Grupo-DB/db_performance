from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient


class AcessoBiComercialTests(TestCase):
    """Módulo BI separado dos pedidos (24/11/2026): só Admin, Master e comercialBI."""

    def cliente(self, grupo=None):
        u = User.objects.create_user(f'u_{grupo}', password='x')
        if grupo:
            u.groups.add(Group.objects.get_or_create(name=grupo)[0])
        c = APIClient()
        c.force_authenticate(u)
        return c

    @mock.patch('biComercial.comercial.painel', return_value={'ok': True})
    @mock.patch('biComercial.comercial.saldo', return_value={'ok': True})
    def test_grupos(self, _saldo, _painel):
        for grupo, esperado in (('comercialBI', 200), ('Master', 200), ('Admin', 200), ('vendasGestao', 403), (None, 403)):
            c = self.cliente(grupo)
            self.assertEqual(c.get('/bi/comercial/').status_code, esperado, grupo)
            self.assertEqual(c.get('/bi/comercial/saldo-pedidos/').status_code, esperado, grupo)
        self.assertEqual(APIClient().get('/bi/comercial/').status_code in (401, 403), True)


class MesDiarioTests(TestCase):
    """Mês a mês (25/11/2026): cada dia do mês e comparação com o mesmo período do mês anterior."""

    def _df(self):
        import pandas as pd
        from . import comercial as bi
        linhas = []
        for dia, valor, t in (('2026-10-03', 100.0, 1.0), ('2026-10-20', 500.0, 5.0), ('2026-11-03', 300.0, 2.0), ('2026-11-05', 200.0, 1.0)):
            linhas.append({'FILIAL': 'F1', 'DATA': pd.Timestamp(dia), 'NOTA': len(linhas) + 1, 'NFCOD': len(linhas) + 1, 'TIPO_NF': 'S',
                           'NATUREZA': 'N', 'CLIENTE': f'C{len(linhas)}', 'CLIENTE_COD': len(linhas), 'CNPJ': '', 'CIDADE': 'X',
                           'CIDADE_FAT': 'X-RS', 'UF_FAT': 'RS', 'REPRESENTANTE': 'R', 'PRODUTO': 'P', 'ESTOQUE': '', 'ESTOQUE_COD': 1,
                           'UNIDADE': 'TN', 'GRUPO': '', 'GRUPO_GESTAO': 'G', 'SEGMENTO': 'S', 'REGIAO': 'Rg', 'QTD': t, 'TN': t,
                           'VALOR': valor, 'FAT': True, 'CARR': True})
        df = pd.DataFrame(linhas)
        df['MES'] = df.DATA.dt.strftime('%Y-%m')
        return df

    def test_dias_e_comparacao(self):
        from datetime import date
        from . import comercial as bi
        with mock.patch.object(bi, 'ler_faturamento', return_value=self._df()) as ler:
            m = bi.mes_diario('2026-11', {}, hoje=date(2026, 11, 10))
            self.assertEqual(ler.call_args_list[0].args, (date(2026, 10, 1), date(2026, 11, 30)))
            # 15/12/2026: o mesmo mês do ano anterior (2ª leitura), cortado no mesmo dia.
            self.assertEqual(ler.call_args_list[1].args, (date(2025, 11, 1), date(2025, 11, 30)))
            self.assertEqual((m['ano_anterior']['mes'], m['ano_anterior']['ate']), ('2025-11', '2025-11-10'))
            self.assertEqual(len(m['dias']), 30)
            self.assertIn('ano_anterior_valor', m['dias'][0])
            self.assertEqual((m['totais']['valor'], m['totais']['notas'], m['totais']['dias_com_venda']), (500.0, 2, 2))
            # mês corrente: outubro só até o dia 10
            self.assertEqual((m['anterior']['mesmo_periodo']['valor'], m['anterior']['mes_inteiro']['valor']), (100.0, 600.0))
            self.assertEqual((m['dias'][2]['valor'], m['dias'][2]['anterior_valor'], m['dias'][10]['futuro']), (300.0, 100.0, True))
            self.assertEqual(m['melhor_dia'], {'data': '2026-11-03', 'valor': 300.0})
            d = bi.dia_detalhe(date(2026, 11, 3), {})
            self.assertEqual((len(d['notas']), d['notas'][0]['cidade'], d['totais']['valor']), (1, 'X-RS', 300.0))
        with self.assertRaises(ValueError):
            bi.mes_diario('2026-13', {})


class OpcoesCascataTests(TestCase):
    """Filtros em cascata (01/12/2026): cada filtro respeita os outros, não a si mesmo."""

    def test_cascata(self):
        import pandas as pd
        from biComercial.comercial import FILTROS, opcoes
        df = pd.DataFrame({c: ['x'] * 3 for c in FILTROS.values()})
        df['SEGMENTO'] = ['Industrial', 'Industrial', 'Agronegocio']
        df['GRUPO_GESTAO'] = ['Cal Industrial', 'Cal Sucro', 'Calcario']
        df['PRODUTO'] = ['A', 'B', 'C']
        op = opcoes(df, FILTROS, {'segmento': ['Industrial']})
        self.assertEqual(op['grupo'], ['Cal Industrial', 'Cal Sucro'])
        self.assertEqual(op['produto'], ['A', 'B'])
        self.assertEqual(op['segmento'], ['Agronegocio', 'Industrial'])  # o próprio filtro não se restringe
        # marcado que os outros excluem continua na lista
        op = opcoes(df, FILTROS, {'segmento': ['Agronegocio'], 'produto': ['A']})
        self.assertEqual(op['produto'], ['A', 'C'])
        self.assertEqual(op['grupo'], [])


class FiltroCidadeTests(TestCase):
    """Filtro de cidade (15/12/2026): cidade de faturamento + UF, em cascata com os outros."""

    def test_cidade(self):
        import pandas as pd
        from . import comercial as bi
        df = pd.DataFrame([
            {'CIDADE_FAT': 'Caçapava do Sul', 'UF_FAT': 'RS', 'REPRESENTANTE': 'A', 'VALOR': 1.0},
            {'CIDADE_FAT': 'Bagé-RS', 'UF_FAT': 'RS', 'REPRESENTANTE': 'B', 'VALOR': 2.0},
            {'CIDADE_FAT': '', 'UF_FAT': 'RS', 'REPRESENTANTE': 'B', 'VALOR': 4.0},
        ])
        mapa_min = {k: c for k, c in bi.FILTROS.items() if k in ('cidade', 'representante')}
        self.assertEqual(bi._com_cidade(df)['CIDADE_UF'].tolist(), ['Caçapava do Sul/RS', 'Bagé-RS', ''])
        self.assertEqual(bi.filtrar(df, {'cidade': ['Bagé-RS']})['VALOR'].tolist(), [2.0])
        op = bi.opcoes(df, bi.FILTROS, {'representante': ['A']})
        self.assertEqual(op['cidade'], ['Caçapava do Sul/RS'])
        self.assertEqual(op['filial'], [])   # coluna ausente não quebra
        self.assertTrue(mapa_min)


class PainelPorCidadeTests(TestCase):
    """Excel por cidade (15/12/2026): total por cidade + clientes de cada cidade + cidade principal do cliente."""

    def test_cidades(self):
        import pandas as pd
        from datetime import date
        from . import comercial as bi
        base = {'FILIAL': 'F1', 'NOTA': 1, 'NFCOD': 1, 'TIPO_NF': 'S', 'NATUREZA': 'N', 'CLIENTE_COD': 1, 'CNPJ': '', 'CIDADE': '',
                'UF_FAT': 'RS', 'PRODUTO': 'P', 'ESTOQUE': '', 'ESTOQUE_COD': 1, 'UNIDADE': 'TN', 'GRUPO': '', 'GRUPO_GESTAO': 'G',
                'SEGMENTO': 'S', 'REGIAO': 'Rg', 'QTD': 1.0, 'TN': 1.0, 'FAT': True, 'CARR': True}
        linhas = [{**base, 'DATA': pd.Timestamp('2026-11-03'), 'CLIENTE': 'A', 'REPRESENTANTE': 'R1', 'CIDADE_FAT': 'Bagé', 'VALOR': 100.0},
                  {**base, 'DATA': pd.Timestamp('2026-12-03'), 'CLIENTE': 'B', 'REPRESENTANTE': 'R1', 'CIDADE_FAT': 'Bagé', 'VALOR': 50.0},
                  {**base, 'DATA': pd.Timestamp('2026-12-04'), 'CLIENTE': 'A', 'REPRESENTANTE': 'R1', 'CIDADE_FAT': 'Lavras do Sul', 'VALOR': 10.0}]
        df = pd.DataFrame(linhas)
        df['MES'] = df.DATA.dt.strftime('%Y-%m')
        m = bi.montar(df, df, date(2026, 11, 1), date(2026, 12, 31))
        self.assertEqual([(c['cidade'], c['valor'], c['clientes']) for c in m['cidades']], [('Bagé/RS', 150.0, 2), ('Lavras do Sul/RS', 10.0, 1)])
        self.assertEqual(m['cidades'][0]['meses'], {'2026-11': 100.0, '2026-12': 50.0})
        self.assertEqual([(c['cidade'], c['cliente']) for c in m['cidades_clientes']], [('Bagé/RS', 'A'), ('Bagé/RS', 'B'), ('Lavras do Sul/RS', 'A')])
        self.assertEqual({v['cliente']: v['cidade'] for v in m['vendas']}, {'A': 'Bagé/RS', 'B': 'Bagé/RS'})


class ClienteFilialTests(SimpleTestCase):
    """21/12/2026: filiais com o mesmo nome (Cotrijal) aparecem separadas no filtro de cliente."""

    def _df(self):
        import pandas as pd
        return pd.DataFrame({
            'CLIENTE': ['COOP X', 'COOP X', 'COOP X', 'SOZINHO'],
            'CLIENTE_COD': [1, 2, 3, 9],
            'CIDADE': ['CARAZINHO-RS', 'TIO HUGO-RS', 'TIO HUGO-RS', 'BAGE-RS'],
            'VALOR': [10.0, 20.0, 5.0, 7.0],
        })

    def test_rotulos_e_filtro(self):
        from biComercial.comercial import FILTROS, _com_cliente_filial, filtrar
        d = _com_cliente_filial(self._df())
        self.assertEqual(list(d.CLIENTE_FILIAL), ['COOP X · Carazinho/RS', 'COOP X · Tio Hugo/RS (2)', 'COOP X · Tio Hugo/RS (3)', 'SOZINHO'])
        self.assertEqual(filtrar(self._df(), {'cliente': ['COOP X · Carazinho/RS']}, FILTROS).VALOR.sum(), 10.0)
        self.assertEqual(filtrar(self._df(), {'cliente': ['COOP X']}, FILTROS).VALOR.sum(), 35.0)  # nome = todas

    def test_opcoes_tem_nome_e_filiais(self):
        from biComercial.comercial import opcoes
        df = self._df()
        for c in ('FILIAL', 'REGIAO', 'SEGMENTO', 'GRUPO_GESTAO', 'REPRESENTANTE', 'NATUREZA', 'PRODUTO', 'CIDADE_FAT', 'UF_FAT'):
            df[c] = 'x'
        o = opcoes(df)['cliente']
        self.assertIn('COOP X', o)
        self.assertIn('COOP X · Carazinho/RS', o)
        self.assertIn('SOZINHO', o)

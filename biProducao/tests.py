from datetime import date
from unittest import mock

import pandas as pd
from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient

from . import producao


def _brutos():
    """Duas baixas (uma sem consumo) e uma diária de britagem, em 03/11/2026."""
    d = pd.DataFrame([
        {'CODIGO': 'BPRO1', 'EMPRESA_FILIAL': 'DB', 'FABRICA': 'CPV > FCM > 2 - MOAGEM', 'DATA': '2026-11-03',
         'EQUIPAMENTO': 'FCM1-MG-01', 'ESTOQUE': 'CALCARIO', 'HRTOT': 24, 'HRPRO': 10, 'HROPER': 12, 'CLIMA': None, 'MATERIAL': None},
        {'CODIGO': 'BPRO2', 'EMPRESA_FILIAL': 'DB', 'FABRICA': 'CPV > FCM > 2 - MOAGEM', 'DATA': '2026-11-03',
         'EQUIPAMENTO': 'FCM1-MG-02', 'ESTOQUE': 'CALCARIO', 'HRTOT': 24, 'HRPRO': 8, 'HROPER': 8, 'CLIMA': None, 'MATERIAL': None},
        {'CODIGO': 'DPR9', 'EMPRESA_FILIAL': 'DB', 'FABRICA': 'BRITAGEM', 'DATA': '2026-11-03',
         'EQUIPAMENTO': 'BRIT-01', 'ESTOQUE': 'PEDRA', 'HRTOT': 10, 'HRPRO': 5, 'HROPER': 5, 'CLIMA': None, 'MATERIAL': None},
    ])
    return {
        'diarias': d,
        'destino': pd.DataFrame([
            {'CODIGO': 'BPRO1', 'ESTOQUE': 'CALCARIO', 'ESPECIE': 'TN', 'QUANTIDADE': 100.0, 'TN': 100.0, 'CUSTO': 0, 'CUSTO_RATEIO': None},
            {'CODIGO': 'BPRO2', 'ESTOQUE': 'CALCARIO', 'ESPECIE': 'TN', 'QUANTIDADE': 50.0, 'TN': 50.0, 'CUSTO': 0, 'CUSTO_RATEIO': None},
        ]),
        'consumo': pd.DataFrame([
            {'CODIGO': 'BPRO1', 'ESTOQUE': 'PEDRA', 'ESPECIE': 'TN', 'QUANTIDADE': 100.0, 'CUSTO': 900.0, 'CUSTO_RATEIO': 100.0},
        ]),
        'transporte': pd.DataFrame([
            {'CODIGO': 'DPR9', 'DTRDATA1': '2026-11-03 10:00', 'ESTOQUE': 'PEDRA', 'EQUIPAMENTO_TRANSPORTE': 'CF-1',
             'EQUIPAMENTO_CARGA': 'EH-1', 'VIAGEM': 7, 'PESO_TOTAL': 300.0},
        ]),
        'eventos': pd.DataFrame([
            {'CODIGO': 'BPRO1', 'EVENTO': 'ESPERANDO DEMANDA', 'EDPRHRTOT': 6.0, 'EQUIPAMENTO_CAUSA': None},
        ]),
    }


class MedidasTests(TestCase):
    def setUp(self):
        self.dados = producao.preparar(_brutos())

    def _painel(self, **kw):
        with mock.patch.object(producao, 'ler', return_value=self.dados):
            return producao.painel(date(2026, 11, 1), date(2026, 11, 30), **kw)

    def test_baixa_sem_consumo_nao_conta_e_britagem_soma(self):
        """Relacionamento do BI: fDestinoBPR só é filtrada via fOrigemBPR (BPRO2 não tem consumo)."""
        t = self._painel()['totais']
        self.assertEqual(t['volume'], 400.0)  # 100 (BPRO1) + 300 (britagem); BPRO2 fica de fora
        self.assertEqual(t['horas_operacao'], 25.0)
        self.assertEqual(t['horas_parada'], 6.0)
        self.assertEqual(t['disponibilidade'], round(1 - 6 / 58, 4))
        self.assertEqual(t['produtividade'], 16.0)
        self.assertEqual(t['custo'], 1000.0)
        self.assertEqual(t['custo_t'], 10.0)  # custo ÷ toneladas das baixas (sem britagem)

    def test_filtro_de_fabrica_e_especie_un(self):
        r = self._painel(filtros={'fabrica': ['BRITAGEM']})
        self.assertEqual(r['totais']['volume'], 300.0)
        self.assertEqual(r['britagem']['viagens'], 7)
        r = self._painel(especie='UN')
        self.assertEqual(r['totais']['volume'], 100.0)  # UN: só a quantidade das baixas

    def test_planta_e_pareto(self):
        r = self._painel()
        self.assertEqual({p['chave'] for p in r['por_planta']}, {'CPV › FCM', 'BRITAGEM'})
        self.assertEqual(r['paradas']['por_motivo'][0], {'chave': 'Esperando demanda', 'horas': 6.0, 'ocorrencias': 1, 'acumulado': 1.0})
        self.assertEqual(len(r['serie']['pontos']), 30)

    def test_periodo_de_comparacao(self):
        self.assertEqual(producao._anterior(date(2026, 11, 1), date(2026, 11, 30)), (date(2026, 10, 1), date(2026, 10, 31)))
        self.assertEqual(producao._anterior(date(2026, 12, 1), date(2026, 12, 10)), (date(2026, 11, 1), date(2026, 11, 10)))
        self.assertEqual(producao._anterior(date(2026, 1, 1), date(2026, 3, 31)), (date(2025, 10, 1), date(2025, 12, 31)))
        self.assertEqual(producao._anterior(date(2026, 11, 5), date(2026, 11, 14)), (date(2026, 10, 26), date(2026, 11, 4)))


class AcessoTests(TestCase):
    def test_so_os_grupos_da_producao(self):
        c = APIClient()
        u = User.objects.create_user('x', password='x')
        c.force_authenticate(u)
        self.assertEqual(c.get('/bi/producao/').status_code, 403)
        u.groups.add(Group.objects.get_or_create(name='GestorOperacoes')[0])
        with mock.patch.object(producao, 'ler', return_value=producao.preparar(_brutos())):
            r = c.get('/bi/producao/?desde=2026-11-01&ate=2026-11-30')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['totais']['volume'], 400.0)


class OpcoesCascataProducaoTests(TestCase):
    def test_fabrica_restringe_equipamento(self):
        import pandas as pd
        from biProducao.producao import FILTROS, opcoes_cascata
        df = pd.DataFrame({c: ['u'] * 3 for c in FILTROS.values()})
        df['PLANTA'] = ['CPV › FCM', 'CPV › FCM', 'ATM › FCB2']
        df['EQUIPAMENTO'] = ['MG-01', 'MG-02', 'EE-03']
        op = opcoes_cascata(df, FILTROS, {'planta': ['CPV › FCM']})
        self.assertEqual(op['equipamento'], ['MG-01', 'MG-02'])
        self.assertEqual(op['planta'], ['ATM › FCB2', 'CPV › FCM'])


class EstoqueCodigoGrupoTests(TestCase):
    """23/12/2026: produto com código, filtros de grupo e espécie do item."""

    def _painel(self, filtros=None):
        from biProducao import estoque
        itens = pd.DataFrame({'Cod_Estoque': [10, 20], 'Produto': ['CAL HIDRATADA', 'CALCARIO'], 'Peso': [1000.0, 1000.0],
                              'Especie': ['SC', 'TN'], 'Grupo': ['CAL', 'CALCARIO AGRICOLA']})
        pos = pd.DataFrame({'ESTOQUE_CODIGO': [10, 20], 'EMPRESA_FILIAL': ['DB', 'DB'], 'FABRICA': [1, 1],
                            'DATA': pd.to_datetime(['2026-10-01', '2026-10-01']), 'Q': [5.0, 7.0]})
        vazio = pd.DataFrame({'ESTOQUE_CODIGO': [], 'EMPRESA_FILIAL': [], 'FABRICA': [], 'DATA': pd.to_datetime([]), 'Q': [], 'TIPO': []})
        with mock.patch.object(estoque, '_cadastros', return_value=(itens, {1: 'FCM'})), \
             mock.patch.object(estoque, 'calc_do_cache', return_value=pd.DataFrame(columns=pos.columns)), \
             mock.patch.object(estoque, '_ler_movimentos', return_value=pos), \
             mock.patch.object(estoque, '_ler_fluxos', return_value={'producao': vazio, 'vendas': vazio, 'transf': vazio}):
            return estoque.painel(date(2026, 11, 1), date(2026, 11, 30), filtros)

    def test_codigo_grupo_e_filtro(self):
        d = self._painel()
        prods = {p['chave']: p for p in d['fabricas'][0]['produtos']}
        self.assertIn('10 · CAL HIDRATADA', prods)
        self.assertEqual(prods['10 · CAL HIDRATADA']['codigo'], 10)
        self.assertEqual(prods['20 · CALCARIO']['grupo'], 'CALCARIO AGRICOLA')
        self.assertEqual(d['opcoes']['grupo'], ['CAL', 'CALCARIO AGRICOLA'])
        self.assertEqual(d['opcoes']['tipo'], ['SC', 'TN'])
        f = self._painel({'grupo': ['CAL']})
        self.assertEqual(f['totais']['final'], 5.0)

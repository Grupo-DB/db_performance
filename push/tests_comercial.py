"""
    venv/bin/python manage.py test push.tests_comercial --settings=db_performance.settings_teste_projeto
"""
import datetime as dt
from unittest import mock

import pandas as pd
from django.contrib.auth.models import Group, User
from django.test import TestCase

from comissoes.models import AlertaClienteInativo, Meta, Representante
from push import avisos_comercial as ac
from push import servico
from push.models import EstadoAviso

HOJE = dt.date(2026, 11, 30)


def _lanc(dia, valor):
    return {'data': dia.strftime('%d/%m/%Y'), 'valor_produto': valor}


def _resultado():
    return {'comissoes': {
        'RODRIGO CHAVES CRUZ (FRONTEIRA)': {
            'tipo': 'Vendedor Externo CC',
            'vendas_por_grupo': {'CB': 60000.0, 'PRIMOR': 10000.0},
            'metas_por_grupo': {'CB': 50000.0, 'PRIMOR': 20000.0},
            'lancamentos': [_lanc(HOJE, 1500.5), _lanc(HOJE - dt.timedelta(days=1), 900)],
        },
        'RODRIGO CHAVES CRUZ (PLANALTO)': {
            'tipo': 'Vendedor Externo CC',
            'vendas_por_grupo': {'CB': 10000.0},
            'metas_por_grupo': {'CB': 30000.0},
            'lancamentos': [_lanc(HOJE, 499.5)],
        },
        'ILDOMAR': {
            'tipo': 'Vendedor Externo Agronegócio', 'total_vendedor': 250000.0,
            'lancamentos': [],
        },
        'VERGILINO ANTONIO DUTRA': {'tipo': 'Representante Externo Agronegócio', 'comissao': 1},
        'Comissão PRIMEX': {'tipo': 'Comissão PRIMEX CC', 'vendas_por_grupo': {'PRIMEX': 1.0}},
        'JOCELAINE FARIAS BAHU': {'tipo': 'Auxiliar Vendas Matriz CC', 'vendas_por_grupo': {'CB': 4000000.0}},
        '_debug': {},
    }}


class CasamentoTests(TestCase):
    """As regras do acompanhamento.ts (filtrarMeusDados)."""

    def test_regras_da_tela(self):
        self.assertTrue(ac._casa('RODRIGO CHAVES CRUZ (FRONTEIRA)', 'Rodrigo Chaves Cruz'))
        self.assertTrue(ac._casa('ILDOMAR', 'Ildomar Nascimento'))
        self.assertTrue(ac._casa('VERGILINO ANTONIO DUTRA', 'Virgilino Antônio Dutra'))
        self.assertTrue(ac._casa('JONATHAN S BUENO (LITORAL)', 'Jonathan Soares Bueno'))
        self.assertFalse(ac._casa('RODRIGO CHAVES CRUZ (FRONTEIRA)', 'Rodrigo Silva'))
        self.assertFalse(ac._casa('ILDOMAR', ''))

    def test_formatacao_ptbr(self):
        self.assertEqual(ac.brl(1234.5), 'R$ 1.234,50')
        self.assertEqual(ac.brl(1234567.891), 'R$ 1.234.567,89')
        self.assertEqual(ac.pct(87.25), '87,2%')


class ResumoTests(TestCase):
    def setUp(self):
        self.rodrigo = User.objects.create_user('rodrigo')
        self.ildomar = User.objects.create_user('ildomar')
        self.gestor_cc = User.objects.create_user('gestorcc')
        self.gestor_agro = User.objects.create_user('gestoragro')
        self.gestor_cc.groups.add(Group.objects.create(name='vendasConstCivil'))
        self.gestor_agro.groups.add(Group.objects.create(name='vendasAgro'))
        colab = [(self.rodrigo.pk, 'Rodrigo Chaves Cruz'), (self.ildomar.pk, 'Ildomar Nascimento'),
                 (self.gestor_cc.pk, 'Fulana Gestora')]
        for alvo, valor in [('_colaboradores', colab), ('ler_comissoes', _resultado())]:
            p = mock.patch.object(ac, alvo, return_value=valor)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(servico, '_enviar_agora')
        self.envio = p.start()
        self.addCleanup(p.stop)

    def _rodar(self):
        with self.captureOnCommitCallbacks(execute=True):
            return ac.resumo_diario_vendedores(hoje=HOJE)

    def _enviados(self):
        return [c.kwargs for c in self.envio.call_args_list]

    def test_um_push_por_vendedor_somando_carteiras(self):
        self._rodar()
        do_rodrigo = [e for e in self._enviados() if e['ids'] == [self.rodrigo.pk] and e['tag'].startswith('com-dia')]
        self.assertEqual(len(do_rodrigo), 1)
        e = do_rodrigo[0]
        # metas 50k+20k+30k = 100k; realizado 60k+10k+10k = 80k
        self.assertEqual(e['titulo'], 'Você está com 80,0% da meta do mês')
        self.assertEqual(e['corpo'], 'R$ 80.000,00 de R$ 100.000,00 · hoje R$ 2.000,00')
        self.assertEqual(e['url'], '/comissoes/acompanhamento/cc')

    def test_interna_nao_recebe_base_como_venda(self):
        with mock.patch.object(ac, '_colaboradores', return_value=[(self.gestor_cc.pk, 'Jocelaine Farias Bahu')]):
            self._rodar()
        self.assertFalse([e for e in self._enviados() if e['ids'] == [self.gestor_cc.pk] and e['tag'].startswith('com-dia')])

    def test_agro_sem_meta_mostra_vendas(self):
        self._rodar()
        e = next(e for e in self._enviados() if e['ids'] == [self.ildomar.pk])
        self.assertEqual(e['titulo'], 'Suas vendas no mês')
        self.assertEqual(e['corpo'], 'R$ 250.000,00 até hoje · hoje R$ 0,00')
        self.assertEqual(e['url'], '/comissoes-agro/acompanhamento')

    def test_meta_batida_avisa_uma_vez_por_mes(self):
        self._rodar()
        meta = [e for e in self._enviados() if 'meta' in e['titulo'].lower() and 'bat' in e['titulo'].lower()]
        # FRONTEIRA: CB 60k/50k + PRIMOR 10k/20k = 70k/70k = 100% → vendedor + gestor CC
        self.assertEqual(len(meta), 2)
        self.assertEqual({tuple(e['ids']) for e in meta}, {(self.rodrigo.pk,), (self.gestor_cc.pk,)})
        self.assertTrue(EstadoAviso.objects.filter(chave='com:meta:2026-11:RODRIGO CHAVES CRUZ (FRONTEIRA)').exists())

        self.envio.reset_mock()
        self._rodar()
        self.assertFalse([e for e in self._enviados() if 'bat' in e['titulo'].lower()])

    def test_sem_meta_por_grupo_usa_cadastro_de_metas(self):
        rep = Representante.objects.create(nome='ILDOMAR')
        Meta.objects.create(representante=rep, grupo='CB', valor=100000, data_meta=dt.date(2026, 11, 1))
        dados = {'tipo': 'Vendedor Externo CC', 'vendas_por_grupo': {'CB': 25000.0}}
        self.assertEqual(ac.meta_da_carteira('ILDOMAR', dados, ac._metas_do_mes(dt.date(2026, 11, 1))),
                         (100000.0, 25000.0))

    def test_sga_fora_nao_envia(self):
        with mock.patch.object(ac, 'ler_comissoes', side_effect=RuntimeError('sga fora')):
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(ac.resumo_diario_vendedores(hoje=HOJE), {'erro': 'sga'})
        self.envio.assert_not_called()


class InativosTests(TestCase):
    def setUp(self):
        self.vend = User.objects.create_user('vend')
        p = mock.patch.object(ac, '_colaboradores', return_value=[(self.vend.pk, 'Rodrigo Chaves Cruz')])
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(servico, '_enviar_agora')
        self.envio = p.start()
        self.addCleanup(p.stop)

    def test_so_quem_virou_inativo_na_semana(self):
        limite = HOJE - dt.timedelta(days=90)
        df = pd.DataFrame([
            {'CLIENTE_CODIGO': 1, 'CLIENTE_NOME': 'AGRO SUL', 'REPRESENTANTE': 'RODRIGO CHAVES CRUZ', 'ULTIMA_COMPRA': limite},
            {'CLIENTE_CODIGO': 2, 'CLIENTE_NOME': 'CASA X', 'REPRESENTANTE': 'RODRIGO CHAVES CRUZ',
             'ULTIMA_COMPRA': limite - dt.timedelta(days=6)},
            # inativo há mais tempo: já estava na lista
            {'CLIENTE_CODIGO': 3, 'CLIENTE_NOME': 'VELHO', 'REPRESENTANTE': 'RODRIGO CHAVES CRUZ',
             'ULTIMA_COMPRA': limite - dt.timedelta(days=30)},
            # ainda ativo
            {'CLIENTE_CODIGO': 4, 'CLIENTE_NOME': 'ATIVO', 'REPRESENTANTE': 'RODRIGO CHAVES CRUZ',
             'ULTIMA_COMPRA': HOJE - dt.timedelta(days=10)},
            # ignorado na tela
            {'CLIENTE_CODIGO': 5, 'CLIENTE_NOME': 'IGNORADO', 'REPRESENTANTE': 'RODRIGO CHAVES CRUZ', 'ULTIMA_COMPRA': limite},
        ])
        AlertaClienteInativo.objects.create(cliente_codigo='5', ignorar=True)
        with mock.patch('comissoes.clientes_inativos._consulta_ultima_compra', return_value=df):
            with self.captureOnCommitCallbacks(execute=True):
                r = ac.inativos_semanal(hoje=HOJE)
        self.assertEqual(self.envio.call_count, 1)
        e = self.envio.call_args.kwargs
        self.assertEqual(e['ids'], [self.vend.pk])
        self.assertEqual(e['titulo'], '2 clientes seus ficaram inativos')
        self.assertEqual(e['corpo'], '90 dias sem comprar: Agro Sul, Casa X')
        self.assertEqual(r['sem_usuario'], [])


class BiTests(TestCase):
    def test_fechamento(self):
        u = User.objects.create_user('dir')
        u.groups.add(Group.objects.create(name='comercialBI'))
        User.objects.create_user('outro')
        mes = {'dias': [{'data': '2026-11-30', 'faturamento': 123456.78}],
               'totais': {'faturamento': 2000000.0},
               'anterior': {'mesmo_periodo': {'faturamento': 1600000.0}}}
        rep = Representante.objects.create(nome='X')
        Meta.objects.create(representante=rep, grupo='CB', valor=4000000, data_meta=dt.date(2026, 11, 1))
        with mock.patch('biComercial.comercial.mes_diario', return_value=mes), \
                mock.patch.object(servico, '_enviar_agora') as envio:
            with self.captureOnCommitCallbacks(execute=True):
                ac.bi_fechamento_dia(hoje=HOJE)
        e = envio.call_args.kwargs
        self.assertEqual(e['ids'], [u.pk])
        self.assertEqual(e['titulo'], 'Faturamento hoje: R$ 123.456,78')
        self.assertEqual(e['corpo'], 'Mês R$ 2.000.000,00 · +25,0% vs mês anterior · 50,0% da meta')
        self.assertEqual(e['url'], '/bi/comercial')

    def test_bi_fora(self):
        with mock.patch('biComercial.comercial.mes_diario', side_effect=OSError('timeout')), \
                mock.patch.object(servico, '_enviar_agora') as envio:
            self.assertEqual(ac.bi_fechamento_dia(hoje=HOJE), {'erro': 'sga'})
        envio.assert_not_called()


class CasamentoParticulasTests(__import__('django').test.SimpleTestCase):
    def test_dos_santos_nao_casa_outra_pessoa(self):
        from push.avisos_comercial import _casa
        self.assertFalse(_casa('DARCILEI DOS SANTOS', 'Thailler Rodrigues dos Santos'))
        self.assertFalse(_casa('JOSE DA ROSA', 'José da Silva'))

    def test_regras_que_ja_casavam_continuam(self):
        from push.avisos_comercial import _casa
        self.assertTrue(_casa('DARCILEI DOS SANTOS', 'Darcilei dos Santos'))
        self.assertTrue(_casa('JONATHAN S BUENO (LITORAL)', 'Jonathan Soares Bueno'))
        self.assertTrue(_casa('VERGILINO ANTONIO DUTRA', 'Virgilino Antonio Dutra'))
        self.assertTrue(_casa('RODRIGO CHAVES CRUZ (FRONTEIRA)', 'Rodrigo Chaves Cruz'))
        self.assertTrue(_casa('DANIEL M MOREIRA (METROPOLITANA 1)', 'Daniel Marques Moreira'))

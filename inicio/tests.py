from datetime import date, timedelta
from unittest import mock

from django.utils import timezone

from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient

from . import blocos


def _usuario(nome, *grupos):
    u = User.objects.create_user(nome, password='x')
    for g in grupos:
        u.groups.add(Group.objects.get_or_create(name=g)[0])
    return u


class InicioTests(TestCase):
    def test_todas_as_consultas_rodam(self):
        """Usuário em todos os grupos: cada bloco executa a consulta de verdade (pega campo errado)."""
        todos = set()
        for b in blocos.blocos():
            todos |= b.grupos
        u = _usuario('todos', *todos)
        with self.assertLogs('inicio.blocos', level='ERROR') as log:
            blocos.logger.error('marcador')  # assertLogs exige ao menos um registro
            r = blocos.montar(u)
        self.assertEqual(r['falhas'], [], log.output)
        self.assertEqual(len(log.output), 1, log.output)

    def test_bloco_so_para_os_grupos_dele(self):
        chamados = []
        falso = blocos.Bloco('t.x', 'Teste', 'X', 'pi', '/x', '', frozenset({'GrupoX'}),
                             lambda u, g: chamados.append(u) or 3)
        with mock.patch.object(blocos, '_BLOCOS', [falso]):
            self.assertEqual(blocos.montar(_usuario('fora'))['pendencias'], [])
            r = blocos.montar(_usuario('dentro', 'GrupoX'))
        self.assertEqual(len(chamados), 1)
        self.assertEqual(r['pendencias'][0]['quantidade'], 3)

    def test_zero_some_e_falha_nao_derruba(self):
        def quebra(u, g):
            raise RuntimeError('boom')
        lista = [
            blocos.Bloco('t.zero', 'A', 'Zero', 'pi', '/a', '', frozenset(), lambda u, g: 0),
            blocos.Bloco('t.erro', 'B', 'Erro', 'pi', '/b', '', frozenset(), quebra),
            blocos.Bloco('t.ok', 'C', 'Ok', 'pi', '/c', '', frozenset(), lambda u, g: {'quantidade': 2}),
            blocos.Bloco('t.urg', 'D', 'Urg', 'pi', '/d', '', frozenset(), lambda u, g: {'quantidade': 1, 'urgente': True}),
        ]
        with mock.patch.object(blocos, '_BLOCOS', lista), self.assertLogs('inicio.blocos', level='ERROR'):
            r = blocos.montar(_usuario('u'))
        self.assertEqual([p['chave'] for p in r['pendencias']], ['t.urg', 't.ok'])
        self.assertEqual(r['falhas'], ['B'])

    def test_endpoint_exige_login_e_traz_nome(self):
        c = APIClient()
        self.assertEqual(c.get('/inicio/').status_code, 401)
        u = _usuario('fulano.tal')
        u.first_name, u.last_name = 'Fulano', 'Tal'
        u.save()
        c.force_authenticate(u)
        r = c.get('/inicio/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['nome'], 'Fulano Tal')


class IndicadoresTests(TestCase):
    def setUp(self):
        blocos.cache_inicio().clear()

    def _mes_falso(self, *a, **k):
        from django.utils import timezone
        hoje = timezone.localdate().isoformat()
        return {'totais': {'faturamento': 1500.0}, 'anterior': {'mesmo_periodo': {'faturamento': 1000.0}},
                'dias': [{'data': hoje, 'faturamento': 200.0}]}

    def test_todos_rodam_com_sga_simulado(self):
        todos = set()
        for i in blocos.indicadores():
            todos |= i.grupos
        u = _usuario('todos', *todos)
        with mock.patch('biComercial.comercial.mes_diario', self._mes_falso), \
                mock.patch('inicio.indicadores._carteiras_do_mes', return_value=[]), \
                mock.patch('comercialAgro.erp_agro.vendas',
                           return_value={'toneladas': 10.0, 'valor': 5000.0, 'clientes_atendidos': 2}), \
                mock.patch('inicio.producao.ler', return_value={'calcario': {timezone.localdate() - timedelta(days=1): 900.0}}):
            r = blocos.montar_indicadores(u, forcar=True)
        self.assertEqual(r['falhas'], [])
        calc = next(i for i in r['indicadores'] if i['chave'] == 'producao.calcario')
        self.assertEqual(calc['valor'], 900.0)
        self.assertNotIn('producao.rebritagem', [i['chave'] for i in r['indicadores']])  # zerada some
        fat = next(i for i in r['indicadores'] if i['chave'] == 'bi.faturamento')
        self.assertEqual(fat['valor'], 1500.0)
        self.assertEqual(fat['variacao'], 50.0)
        self.assertEqual(fat['formato'], 'brl')

    def test_sga_fora_some_so_o_indicador_e_cache_curto(self):
        u = _usuario('bi', 'comercialBI', 'despesasGestor')
        with mock.patch('biComercial.comercial.mes_diario', side_effect=RuntimeError('sga fora')), \
                self.assertLogs('inicio.blocos', level='ERROR'):
            r = blocos.montar_indicadores(u)
        self.assertEqual(r['falhas'], ['BI Comercial'])
        self.assertIn('despesas.mes', [i['chave'] for i in r['indicadores']])
        # Em cache: a 2ª chamada não recalcula (nem chama o SGA).
        with mock.patch('biComercial.comercial.mes_diario') as m:
            blocos.montar_indicadores(u)
        m.assert_not_called()

    def test_meta_do_vendedor_soma_as_carteiras_dele(self):
        u = _usuario('rodrigo', 'vendasConstCivil')
        linhas = [
            {'chave': 'RODRIGO FRONTEIRA', 'segmento': 'CC', 'vendas': 100.0, 'hoje': 10.0, 'objetivo': 200.0, 'realizado': 100.0, 'pct': 50},
            {'chave': 'RODRIGO PLANALTO', 'segmento': 'CC', 'vendas': 50.0, 'hoje': None, 'objetivo': 100.0, 'realizado': 50.0, 'pct': 50},
            {'chave': 'OUTRO', 'segmento': 'CC', 'vendas': 999.0, 'hoje': 1.0, 'objetivo': 999.0, 'realizado': 999.0, 'pct': 100},
        ]
        def dono(chave, colab=None):
            return [u.pk] if chave.startswith('RODRIGO') else []
        with mock.patch('inicio.indicadores._carteiras_do_mes', return_value=linhas), \
                mock.patch('push.avisos_comercial.usuarios_da_chave', dono):
            r = blocos.montar_indicadores(u, forcar=True)
        meta = next(i for i in r['indicadores'] if i['chave'] == 'comissoes.meta')
        self.assertEqual((meta['valor'], meta['meta']), (150.0, 300.0))
        self.assertEqual(meta['rota'], '/comissoes/acompanhamento/cc')
        self.assertEqual(meta['rota_m'], '/m/comissoes/acompanhamento/cc')

    def test_endpoint(self):
        c = APIClient()
        self.assertEqual(c.get('/inicio/indicadores/').status_code, 401)
        c.force_authenticate(_usuario('x'))
        r = c.get('/inicio/indicadores/?forcar=1')
        self.assertEqual(r.status_code, 200)
        self.assertIn('indicadores', r.data)


class CarteirasAssincronasTests(TestCase):
    def setUp(self):
        blocos.cache_inicio().clear()

    def test_sem_cache_dispara_uma_vez_e_responde_calculando(self):
        u1, u2 = _usuario('v1', 'vendasConstCivil'), _usuario('v2', 'vendasConstCivil')
        with mock.patch('inicio.tasks.calcular_carteiras.delay') as delay:
            r1 = blocos.montar_indicadores(u1)
            r2 = blocos.montar_indicadores(u2)
        self.assertEqual(delay.call_count, 1)  # a trava segura o 2º vendedor
        self.assertEqual(r1['calculando'], ['Comissões'])
        self.assertEqual(r2['calculando'], ['Comissões'])

    def test_task_grava_o_cache_e_solta_a_trava(self):
        from datetime import date
        from . import indicadores, tasks
        cache = blocos.cache_inicio()
        dia = date(2026, 12, 1)
        cache.add(indicadores._chave_carteiras(dia) + ':calculando', 1, 300)
        with mock.patch('push.avisos_comercial.ler_comissoes', return_value={'comissoes': {}}):
            self.assertEqual(tasks.calcular_carteiras(dia.isoformat()), 0)
        self.assertEqual(cache.get(indicadores._chave_carteiras(dia)), [])
        self.assertIsNone(cache.get(indicadores._chave_carteiras(dia) + ':calculando'))


class ProducaoTests(TestCase):
    def test_periodo_ate_ontem_e_mes_fechado_no_dia_1(self):
        from . import producao
        p = producao.periodo(date(2026, 12, 1))
        self.assertEqual((p['ini'], p['ref']), (date(2026, 11, 1), date(2026, 11, 30)))
        self.assertEqual((p['ant_ini'], p['ant_ate']), (date(2026, 10, 1), date(2026, 10, 30)))
        p = producao.periodo(date(2026, 3, 31))  # 30/03 contra 28/02
        self.assertEqual((p['ini'], p['ref'], p['ant_ate']), (date(2026, 3, 1), date(2026, 3, 30), date(2026, 2, 28)))

    def test_resumo(self):
        from . import producao
        p = producao.periodo(date(2026, 12, 3))
        dados = {date(2026, 12, 1): 10.0, date(2026, 12, 2): 5.0, date(2026, 12, 3): 99.0,
                 date(2026, 11, 1): 4.0, date(2026, 11, 2): 4.0, date(2026, 11, 3): 50.0}
        self.assertEqual(producao.resumo(dados, p),
                         {'mes': 15.0, 'anterior': 8.0, 'ultimo_dia': date(2026, 12, 2), 'ultimo': 5.0})

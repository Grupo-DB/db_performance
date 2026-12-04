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


class ResumosTests(TestCase):
    """Resumos dos BIs (inicio/resumos.py): período só para Admin/Master, acesso por grupo, corte no dia."""

    def setUp(self):
        blocos.cache_inicio().clear()

    def test_periodo(self):
        from . import resumos
        hoje = date(2026, 12, 10)
        adm, bi = _usuario('adm', 'Admin'), _usuario('bi', 'comercialBI')
        p = resumos.periodo(adm, None, None, hoje)
        self.assertEqual((p['ini'], p['ate'], p['dia']), (date(2026, 12, 1), hoje, None))
        p = resumos.periodo(adm, '2026-10', None, hoje)  # mês fechado: até o fim
        self.assertEqual((p['ini'], p['ate']), (date(2026, 10, 1), date(2026, 10, 31)))
        p = resumos.periodo(adm, None, '2026-11-15', hoje)  # só o dia: o mês vem dele
        self.assertEqual((p['ini'], p['ate'], p['dia']), (date(2026, 11, 1), date(2026, 11, 15), date(2026, 11, 15)))
        for mes, dia in (('2027-01', None), (None, '2026-12-11'), ('2026-10', '2026-11-02'), ('x', None)):
            with self.assertRaises(ValueError):
                resumos.periodo(adm, mes, dia, hoje)
        # Quem não é Admin/Master não escolhe: sempre o mês corrente.
        p = resumos.periodo(bi, '2026-10', '2026-10-05', hoje)
        self.assertEqual((p['ini'], p['ate'], p['dia']), (date(2026, 12, 1), hoje, None))

    def _mes_diario(self, mes, filtros=None, hoje=None):
        dias = [{'data': f'2026-11-{d:02d}', 'dia': d, 'semana': 'x', 'valor': 100.0 * d, 'faturamento': 90.0 * d,
                 't': 1.0, 'carregamento_t': 2.0, 'notas': 1, 'clientes': 1, 'ticket': 100.0 * d,
                 'anterior_valor': 50.0} for d in range(1, 31)]
        return {'dias': dias, 'totais': {'clientes': 7},
                'anterior': {'mes': '2026-10', 'ate': '2026-10-03',
                             'mesmo_periodo': {'valor': 300.0, 'faturamento': 270.0, 'carregamento_t': 6.0}},
                'segmentos': [{'segmento': 'CC', 'valores': [10.0] * 30}, {'segmento': 'AGRO', 'valores': [30.0] * 30}],
                'ultima_nota': '2026-11-30'}

    def test_comercial_corta_no_dia(self):
        from . import resumos
        adm = _usuario('adm', 'Admin')
        p = resumos.periodo(adm, None, '2026-11-03', date(2026, 12, 10))
        with mock.patch('biComercial.comercial.mes_diario', self._mes_diario), \
                mock.patch('push.avisos_comercial._meta_comercial_do_mes', return_value=0):
            r = resumos.comercial(p)
        self.assertEqual(r['totais']['valor'], 600.0)  # dias 1..3
        self.assertEqual(r['variacao']['valor'], 100.0)
        self.assertIsNone(r['totais']['clientes'])  # distintos não se somam por dia
        self.assertEqual(r['dia_escolhido']['valor'], 300.0)
        self.assertEqual([s['segmento'] for s in r['segmentos']], ['AGRO', 'CC'])
        self.assertEqual(r['segmentos'][0]['valor'], 90.0)
        self.assertTrue(r['dias'][3]['futuro'])
        self.assertIsNone(r['meta'])

    def test_endpoint_acesso(self):
        c = APIClient()
        self.assertEqual(c.get('/inicio/resumo/comercial/').status_code, 401)
        c.force_authenticate(_usuario('lab', 'LabOperador'))
        self.assertEqual(c.get('/inicio/resumo/comercial/').status_code, 403)
        self.assertEqual(c.get('/inicio/resumo/producao/').status_code, 403)
        self.assertEqual(c.get('/inicio/resumo/qualquer/').status_code, 403)
        c.force_authenticate(_usuario('adm', 'Admin'))
        self.assertEqual(c.get('/inicio/resumo/producao/?mes=2099-01').status_code, 400)
        with mock.patch('biProducao.producao.painel', side_effect=RuntimeError('sga fora')), \
                self.assertLogs('inicio.views', level='ERROR'):
            self.assertEqual(c.get('/inicio/resumo/producao/').status_code, 502)

    def test_producao(self):
        from . import resumos
        hoje = timezone.localdate()
        painel = {
            'comparacao': {'desde': '2026-10-01', 'ate': '2026-10-31'},
            'totais': {'volume': 200.0, 'disponibilidade': 0.9, 'produtividade': 50.0, 'horas_operacao': 4.0,
                       'horas_parada': 1.0, 'custo': 10.0, 'custo_t': 0.05, 'equipamentos': 2, 'dias': 3},
            'anterior': {'volume': 100.0, 'disponibilidade': 0.8, 'produtividade': 40.0, 'horas_parada': 2.0, 'custo_t': 0.1},
            'por_planta': [{'chave': 'CPV', 'volume': 200.0, 'disponibilidade': 0.9}],
            'por_fabrica': [{'chave': 'CPV > FCM', 'planta': 'CPV', 'etapa': 'FCM', 'volume': 200.0,
                             'disponibilidade': 0.9, 'produtividade': 50.0}],
            'paradas': {'por_motivo': [{'chave': 'Turno sem programação de produção', 'horas': 9.0, 'ocorrencias': 3},
                                       {'chave': 'Manutenção', 'horas': 1.0, 'ocorrencias': 1, 'acumulado': 1}]},
            'britagem': {'volume': 30.0, 'viagens': 3},
            'serie': {'escala': 'dia', 'pontos': [{'chave': hoje.isoformat(), 'volume': 20.0, 'horas_parada': 0,
                                                    'disponibilidade': 1, 'produtividade': 5}]},
        }
        p = resumos.periodo(_usuario('adm', 'Admin'), None, hoje.isoformat())
        carreg = [{'chave': 'FCM 01', 'volume': 30.0}, {'chave': 'FCB - FABRICA DE CAL BENEFICIADA', 'volume': 20.0},
                  {'chave': 'FCM 03', 'volume': 10.0}]
        with mock.patch('biProducao.producao.painel', return_value=painel), \
                mock.patch('biProducao.estoque.carregamento_por_fabrica', return_value=carreg):
            r = resumos.producao(p)
            agro = resumos._producao(p, 'agro')
        self.assertEqual(r['carregamento']['total'], 60.0)
        self.assertEqual([x['chave'] for x in agro['carregamento']['fabricas']], ['FCM 01', 'FCM 03'])
        self.assertEqual(r['por_planta'][0]['etapas'], [{'etapa': 'FCM', 'volume': 200.0}])  # etapas da planta, p/ o tooltip
        with mock.patch('biProducao.producao.painel', return_value=painel), \
                mock.patch('biProducao.estoque.carregamento_por_fabrica', side_effect=RuntimeError('SGA fora')):
            falhou = resumos._producao(p)
        self.assertTrue(falhou['carregamento']['erro'])
        self.assertEqual(falhou['totais']['volume'], 200.0)  # o resto do bloco não cai junto
        self.assertEqual(r['variacao']['volume'], 100.0)
        self.assertEqual(r['dia_escolhido']['volume'], 20.0)
        self.assertEqual(r['britagem']['viagens'], 3)
        self.assertEqual([x['chave'] for x in r['paradas']], ['Manutenção'])  # sem turno não é parada
        painel['totais']['volume'] = 0.0  # nada lançado ainda: sem "−100%"
        with mock.patch('biProducao.producao.painel', return_value=painel), \
                mock.patch('biProducao.estoque.carregamento_por_fabrica', return_value=[]):
            r = resumos._producao(p)
        self.assertTrue(r['sem_lancamento'])
        self.assertIsNone(r['variacao']['volume'])


class PapeisTests(TestCase):
    """Gestor vê a área; operador vê o que é dele (01/12/2026)."""

    def setUp(self):
        blocos.cache_inicio().clear()

    def test_papel_do_laboratorio_e_dos_pedidos(self):
        op = blocos.montar_indicadores(_usuario('op', 'LabOperador', 'vendasPedidos'), forcar=True)
        ge = blocos.montar_indicadores(_usuario('ge', 'LabGestor', 'vendasGestao'), forcar=True)
        papel = lambda r, c: next((i['papel'] for i in r['indicadores'] if i['chave'] == c), None)  # noqa: E731
        self.assertEqual(papel(op, 'qualidade.finalizadas'), 'operador')
        self.assertEqual(papel(ge, 'qualidade.finalizadas'), 'gestor')

    def test_pedidos_do_vendedor_so_os_dele(self):
        from pedidosVenda.models import PedidoVenda
        vend, outro, gestor = _usuario('v', 'vendasPedidos'), _usuario('o', 'vendasPedidos'), _usuario('g', 'vendasGestao')
        campos = {f.name for f in PedidoVenda._meta.fields}
        obrig = {f.name: f for f in PedidoVenda._meta.fields
                 if not f.null and not f.has_default() and not f.blank and f.name not in ('id', 'vendedor')}
        if obrig:  # modelo com campos obrigatórios demais para montar aqui: a regra fica nos outros testes
            self.skipTest(f'PedidoVenda exige {sorted(obrig)}')
        agora = timezone.now()
        for u in (vend, outro, outro):
            PedidoVenda.objects.create(vendedor=u, status='LANCADO', lancado_em=agora)
        self.assertIn('lancado_em', campos)
        r_v = blocos.montar_indicadores(vend, forcar=True)
        r_g = blocos.montar_indicadores(gestor, forcar=True)
        v = next(i for i in r_v['indicadores'] if i['chave'] == 'vendas.pedidos_mes')
        g = next(i for i in r_g['indicadores'] if i['chave'] == 'vendas.pedidos_mes')
        self.assertEqual((v['valor'], v['papel']), (1, 'operador'))
        self.assertEqual((g['valor'], g['papel']), (3, 'gestor'))


class PeriodoIndicadoresTests(TestCase):
    """O mês/dia escolhido por Admin/Master vale também para os indicadores (01/12/2026)."""

    def setUp(self):
        blocos.cache_inicio().clear()
        # Sem SGA no teste: os indicadores que o leem ficam de fora (os outros testes os cobrem com mock).
        sga = [i for i in blocos.indicadores() if i.modulo in ('Produção', 'BI Comercial', 'Comercial Agro', 'Comissões')]
        for i in sga:
            blocos._INDICADORES.remove(i)
        self.addCleanup(blocos._INDICADORES.extend, sga)

    def test_despesas_contam_ate_o_dia_escolhido(self):
        from despesas.models import Despesa
        obrig = {f.name for f in Despesa._meta.fields
                 if not f.null and not f.has_default() and not f.blank and f.name not in ('id',)}
        if obrig - {'data', 'valor', 'colaborador', 'tipo'}:
            self.skipTest(f'Despesa exige {sorted(obrig)}')
        extra = {'colaborador': 'Fulano', 'tipo': Despesa._meta.get_field('tipo').choices[0][0]
                 if Despesa._meta.get_field('tipo').choices else 'OUTROS'}
        hoje = timezone.localdate()
        ini = hoje.replace(day=1) - timedelta(days=40)
        mes = ini.replace(day=1)
        Despesa.objects.create(data=mes.replace(day=5), valor=100, **extra)
        Despesa.objects.create(data=mes.replace(day=20), valor=50, **extra)
        adm = _usuario('adm', 'Admin')
        val = lambda r: next(i for i in r['indicadores'] if i['chave'] == 'despesas.mes')  # noqa: E731
        r = blocos.montar_indicadores(adm, forcar=True, ate=mes.replace(day=10))
        self.assertEqual(val(r)['valor'], 100.0)
        self.assertEqual(val(r)['comparacao'], 'mês anterior até o mesmo dia')
        self.assertEqual(r['ate'], mes.replace(day=10).isoformat())
        r = blocos.montar_indicadores(adm, forcar=True, ate=mes.replace(day=28))
        self.assertEqual(val(r)['valor'], 150.0)

    def test_endpoint_periodo(self):
        c = APIClient()
        c.force_authenticate(_usuario('adm', 'despesasGestor', 'Admin'))
        self.assertEqual(c.get('/inicio/indicadores/?mes=2099-01').status_code, 400)
        r = c.get('/inicio/indicadores/?mes=2026-10&dia=2026-10-15&forcar=1')
        self.assertEqual(r.data['ate'], '2026-10-15')
        # Quem não é Admin/Master: o período da URL é ignorado.
        c.force_authenticate(_usuario('lab', 'LabGestor'))
        r = c.get('/inicio/indicadores/?mes=2026-10&dia=2026-10-15&forcar=1')
        self.assertEqual(r.data['ate'], timezone.localdate().isoformat())

    def test_rh_marcado_como_agora(self):
        r = blocos.montar_indicadores(_usuario('rh', 'RHGestor'), forcar=True, ate=date(2026, 10, 15))
        rh = next(i for i in r['indicadores'] if i['chave'] == 'rh.recrutamento')
        self.assertTrue(rh['agora'])


class PaginaInicialTests(TestCase):
    """Página montada pelo usuário e o grupo inicialAgro (03/12/2026)."""

    def setUp(self):
        blocos.cache_inicio().clear()

    def test_padrao_por_grupo(self):
        from . import pagina
        agro = _usuario('agro', 'inicialAgro')
        self.assertEqual(pagina.padrao(agro)[:3], [{'tipo': 'comercial', 'recorte': 'agro'},
                                                   {'tipo': 'producao', 'recorte': 'agro'}, {'tipo': 'pendencias'}])
        adm = _usuario('adm', 'Admin')
        self.assertEqual(pagina.padrao(adm)[:3], [{'tipo': 'pendencias'}, {'tipo': 'comercial', 'recorte': 'total'},
                                                  {'tipo': 'producao', 'recorte': 'total'}])
        lab = _usuario('lab', 'LabOperador')
        self.assertEqual([b['tipo'] for b in pagina.padrao(lab)], ['pendencias', 'numeros', 'atalhos'])
        self.assertNotIn('comercial', [d['tipo'] for d in pagina.disponiveis(lab)])
        rec = {d['tipo']: [r['valor'] for r in d.get('recortes', [])] for d in pagina.disponiveis(agro)}
        self.assertEqual(rec['comercial'], ['agro'])

    def test_salvar_limpa_o_que_nao_pode(self):
        c = APIClient()
        agro = _usuario('agro', 'inicialAgro')
        c.force_authenticate(agro)
        r = c.put('/inicio/pagina/', {'blocos': [
            {'tipo': 'atalhos'}, {'tipo': 'comercial', 'recorte': 'total'},  # total: não pode
            {'tipo': 'comercial', 'recorte': 'agro'}, {'tipo': 'comercial', 'recorte': 'agro'},  # repetido
            {'tipo': 'inventado'}, 'lixo', {'tipo': 'producao', 'recorte': 'agro'}]}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data['personalizada'])
        self.assertEqual(r.data['blocos'], [{'tipo': 'atalhos'}, {'tipo': 'comercial', 'recorte': 'agro'},
                                            {'tipo': 'producao', 'recorte': 'agro'}])
        self.assertEqual(c.get('/inicio/pagina/').data['blocos'][0], {'tipo': 'atalhos'})
        self.assertEqual(c.put('/inicio/pagina/', {'blocos': 'x'}, format='json').status_code, 400)
        r = c.delete('/inicio/pagina/')
        self.assertFalse(r.data['personalizada'])
        # Perdeu o grupo: o bloco salvo some da página.
        c.put('/inicio/pagina/', {'blocos': [{'tipo': 'comercial', 'recorte': 'agro'}, {'tipo': 'numeros'}]}, format='json')
        agro.groups.clear()
        self.assertEqual(c.get('/inicio/pagina/').data['blocos'], [{'tipo': 'numeros'}])

    def test_fixadas(self):
        c = APIClient()
        c.force_authenticate(_usuario('lab', 'LabOperador'))
        r = c.put('/inicio/pagina/', {'fixadas': [
            {'url': '/qualidade/analises', 'titulo': 'Análises', 'secao': 'Qualidade', 'icone': 'pi pi-list'},
            {'url': '/qualidade/analises', 'titulo': 'repetida'}, {'url': '//fora.com'},
            {'url': 'javascript:alert(1)'}, 'lixo']}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual([f['url'] for f in r.data['fixadas']], ['/qualidade/analises'])
        # Fixar não personaliza a montagem: o padrão ganha o bloco das fixadas no topo.
        self.assertFalse(r.data['personalizada'])
        self.assertEqual(r.data['blocos'][0], {'tipo': 'fixadas'})
        # Salvar os blocos não mexe nas fixadas, e restaurar o padrão as mantém.
        r = c.put('/inicio/pagina/', {'blocos': [{'tipo': 'numeros'}]}, format='json')
        self.assertEqual((r.data['blocos'], len(r.data['fixadas'])), ([{'tipo': 'numeros'}], 1))
        r = c.delete('/inicio/pagina/')
        self.assertFalse(r.data['personalizada'])
        self.assertEqual(len(r.data['fixadas']), 1)
        self.assertEqual(c.put('/inicio/pagina/', {'fixadas': 'x'}, format='json').status_code, 400)

    def test_resumo_no_recorte(self):
        from . import resumos
        c = APIClient()
        c.force_authenticate(_usuario('agro', 'inicialAgro'))
        self.assertEqual(c.get('/inicio/resumo/comercial/?recorte=total').status_code, 403)
        visto = {}

        def mes_diario(mes, filtros=None, hoje=None):
            visto['filtros'] = filtros
            return ResumosTests._mes_diario(None, mes, filtros, hoje)

        with mock.patch('biComercial.comercial.mes_diario', mes_diario), \
                mock.patch('push.avisos_comercial._meta_comercial_do_mes', return_value=1000):
            r = c.get('/inicio/resumo/comercial/')  # sem recorte: o único que ele pode (agro)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(visto['filtros'], {'grupo': ['Calcario', 'Oxido']})
        self.assertEqual((r.data['recorte'], r.data['recorte_rotulo']), ('agro', 'Agro e Óxidos'))
        self.assertIsNone(r.data['meta'])  # meta da empresa não vale num recorte
        with mock.patch('biProducao.producao.painel', side_effect=RuntimeError) as painel, \
                self.assertLogs('inicio.views', level='ERROR'):
            c.get('/inicio/resumo/producao/')
        self.assertEqual(painel.call_args.kwargs['filtros'], {'planta': ['CPV › FCM']})
        adm = _usuario('adm', 'Admin')
        self.assertEqual(resumos.recorte_de(adm, 'comercial', None), 'total')
        self.assertEqual(resumos.recortes_permitidos(adm, 'producao'), ['total', 'agro'])

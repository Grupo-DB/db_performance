from datetime import date
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APITestCase

from . import erp, regras


def _os(n, sit=2, dias=5, tipo='C', classe=1, eqp=10, area='FCM1', prior=0, vencida=False, nao_assumida=False):
    return {'os': n, 'situacao': sit, 'classe': classe, 'classe_nome': 'INDUSTRIAL MECANICA' if classe == 1 else 'ELETRICA',
            'dias': dias, 'tipo': tipo, 'equipamento': eqp, 'area': area, 'prioridade': prior,
            'programacao_vencida': vencida, 'nao_assumida': nao_assumida}


def _enc(n, h, tipo='C', classe=1, eqp=10, prior=0):
    return {'os': n, 'classe': classe, 'prioridade': prior, 'equipamento': eqp, 'tipo': tipo, 'fim': '2026-11-10',
            'h_execucao': h, 'h_total': None if h is None else h + 1}


class RegrasTests(TestCase):
    def test_percentil_e_mediana_nao_sao_puxados_pelas_esquecidas(self):
        horas = [1, 2, 2, 3, 40000]          # uma OS esquecida aberta anos
        self.assertEqual(regras.percentil(horas, .5), 2)
        self.assertIsNone(regras.percentil([], .5))

    def test_horas_hhmm(self):
        self.assertAlmostEqual(erp._horas_hhmm(3.30), 3.5)
        self.assertAlmostEqual(erp._horas_hhmm(1.45), 1.75)
        self.assertEqual(erp._horas_hhmm(None), 0)

    def test_tag_e_area(self):
        self.assertEqual(erp.tag('FCM1-MI-01 - MOINHO IMPACTO'), 'FCM1-MI-01')
        self.assertEqual(erp.area('VEC-PF-06 - PERFURATRIZ'), 'VEC')
        self.assertEqual(erp.area(''), '')

    def test_fila(self):
        ativas = [_os(1, sit=0, dias=0, nao_assumida=True), _os(2, sit=2, dias=45, prior=1), _os(3, sit=1, dias=3, vencida=True, tipo='P'),
                  _os(4, sit=3, dias=200, classe=2)]
        f = regras.fila(ativas)
        self.assertEqual((f['total'], f['pendentes'], f['programadas'], f['abertas'], f['suspensas']), (4, 1, 1, 1, 1))
        self.assertEqual(f['mais_30_dias'], 2)
        self.assertEqual(f['programacao_vencida'], 1)
        self.assertEqual(f['urgentes'], 1)
        self.assertEqual(f['nao_assumidas'], 1)
        self.assertEqual(f['por_classe'][0]['total'], 3)
        self.assertEqual({x['faixa']: x['total'] for x in f['por_idade']}['Mais de 90 dias'], 1)

    def test_resumo_e_tempos(self):
        enc = [_enc(1, 2, 'P'), _enc(2, 4, 'C'), _enc(3, 6, 'R', classe=2), _enc(4, None, '')]
        r = regras.resumo_encerradas(enc)
        self.assertEqual((r['preventivas'], r['corretivas']), (1, 2))
        self.assertAlmostEqual(r['pct_preventiva'], 33.3)
        t = regras.tempos(enc, {1: 'MEC', 2: 'ELE'})
        self.assertEqual(t[0]['classe_nome'], 'MEC')
        self.assertEqual(t[0]['mediana_execucao_h'], 3)

    def test_top_corretivas_conta_so_corretivas(self):
        enc = [_enc(1, 1, 'C', eqp=10), _enc(2, 1, 'C', eqp=10), _enc(3, 1, 'P', eqp=10), _enc(4, 1, 'C', eqp=20)]
        top = regras.top_corretivas(enc, [_os(9, eqp=10)], {10: {'tag': 'FCM1-MI-01', 'nome': 'X'}})
        self.assertEqual(top[0], {'equipamento': 10, 'tag': 'FCM1-MI-01', 'equipamento_nome': 'X', 'corretivas': 2, 'abertas_agora': 1})

    def test_preventivas_separa_cadastro_velho(self):
        pend = {'rodada': 1, 'referencia_em': None, 'itens': [
            {'vencida': True, 'atraso_dias': 10, 'equipamento_inativo': False},
            {'vencida': True, 'atraso_dias': 900, 'equipamento_inativo': False},
            {'vencida': False, 'atraso_dias': 5, 'equipamento_inativo': True},
            {'vencida': False, 'atraso_dias': -3, 'equipamento_inativo': False}]}
        p = regras.preventivas(pend, [_os(1, vencida=True)])
        self.assertEqual((p['vencidas'], p['cadastro_suspeito']), (1, 2))
        self.assertEqual(len(p['programacao_vencida']), 1)


class ViewsTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('pcm', password='x')
        self.user.groups.add(Group.objects.get_or_create(name='ManutencaoPainel')[0])
        self.estranho = User.objects.create_user('x', password='x')
        ativas = [_os(1, dias=40), _os(2, sit=0, dias=1)]
        for o in ativas:
            o.update({'classe_nome': 'MEC', 'situacao_nome': 'Aberta'})
        for alvo, valor in {
            'ativas': ativas, 'encerradas': [_enc(5, 2)], 'classes': [{'cod': 1, 'nome': 'MEC'}],
            'equipamentos': [{'cod': 10, 'nome': 'FCM1-MI-01 - M', 'tag': 'FCM1-MI-01', 'area': 'FCM1', 'tipo': '', 'ativo': True}],
            'mensal': [{'mes': '2026-11', 'solicitadas': 3, 'preventivas': 1, 'encerradas': 2, 'canceladas': 0}],
            'custo_pecas_mensal': [{'mes': '2026-11', 'custo': 100.0, 'os': 1}],
            'custo_pecas_por_equipamento': [], 'horas_por_mecanico': [],
            'pendentes_preventivas': {'rodada': 1, 'referencia_em': None, 'itens': []},
            'lista': [], 'detalhe': None,
        }.items():
            patch(f'manutencaoOS.erp.{alvo}', return_value=valor).start()
        self.addCleanup(patch.stopall)

    def test_acesso(self):
        self.client.force_authenticate(self.estranho)
        self.assertEqual(self.client.get('/manutencaoOS/painel/').status_code, 403)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get('/manutencaoOS/painel/').status_code, (401, 403))

    def test_painel(self):
        self.client.force_authenticate(self.user)
        r = self.client.get('/manutencaoOS/painel/?inicio=2026-01-01&fim=2026-12-01')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['fila']['total'], 2)
        self.assertEqual(r.data['mensal'][0]['custo_pecas'], 100.0)
        self.assertEqual(r.data['inicio'], date(2026, 1, 1))

    def test_ordens_filtros_e_detalhe(self):
        self.client.force_authenticate(self.user)
        r = self.client.get('/manutencaoOS/ordens/?situacao=9&classe=1&equipamento=abc')
        self.assertEqual(r.status_code, 200)
        kwargs = erp.lista.call_args.kwargs
        self.assertEqual((kwargs['situacao'], kwargs['classe'], kwargs['equipamento']), (None, 1, None))
        self.assertEqual(self.client.get('/manutencaoOS/ordens/123/').status_code, 404)
        self.assertEqual(self.client.get('/manutencaoOS/ativas/').data['ordens'][0]['os'], 1)

    def test_sga_fora_vira_503(self):
        self.client.force_authenticate(self.user)
        with patch('manutencaoOS.erp.ativas', side_effect=erp.ErpIndisponivel('timeout')):
            self.assertEqual(self.client.get('/manutencaoOS/painel/').status_code, 503)

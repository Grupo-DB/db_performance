from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APITestCase

from . import regras
from .models import HistoricoSituacao, SituacaoEquipamento, VinculoOS

EQPS = [
    {'cod': 10, 'tag': 'VEC-EH-01', 'nome': 'ESCAVADEIRA', 'tipo': 'ESCAVADEIRA', 'placa': '', 'terceiro': False, 'centro_custo': 'MINA'},
    {'cod': 11, 'tag': 'VEC-PC-02', 'nome': 'PA CARREGADEIRA', 'tipo': 'CARREGADEIRA', 'placa': '', 'terceiro': False, 'centro_custo': 'MINA'},
    {'cod': 12, 'tag': 'VEC-CB-03', 'nome': 'CAMINHAO', 'tipo': 'CAMINHAO', 'placa': 'ABC1D23', 'terceiro': True, 'centro_custo': 'MINA'},
]


def _os(n, eqp=10, sit=2, desc='', tipo='C'):
    return {'os': n, 'situacao': sit, 'situacao_nome': 'Aberta', 'descricao': desc, 'titulo': '', 'tipo': tipo,
            'tipo_nome': 'Corretiva', 'classe_nome': 'AUTOMOTIVA', 'equipamento': eqp, 'tag': 'VEC', 'dias': 2,
            'prioridade': 0, 'solicitada_em': None, 'aberta_em': None, 'programada_para': None, 'fim_em': None,
            'responsavel': ''}


class RegrasTests(TestCase):
    def test_sugestao_parado_vence_restricao(self):
        s = regras.sugestao([_os(1, desc='OPERANDO COM RESTRIÇÕES'), _os(2, desc='Equipamento parado - motor')])
        self.assertEqual((s['situacao'], s['os']), ('PARADO', 2))
        s = regras.sugestao([_os(1, desc='OPERANDO COM RESTRICOES')])
        self.assertEqual(s['situacao'], 'RESTRICAO')
        self.assertIsNone(regras.sugestao([_os(1, desc='OPERANDO NORMAL'), _os(2, desc='troca de óleo')]))

    def test_sugestao_relevante_so_quando_piora(self):
        s = {'situacao': 'RESTRICAO', 'os': 1, 'texto': ''}
        self.assertIsNotNone(regras.sugestao_relevante(s, 'OPERANDO'))
        self.assertIsNone(regras.sugestao_relevante(s, 'RESTRICAO'))
        self.assertIsNone(regras.sugestao_relevante(s, 'PARADO'))

    def test_vinculadas_resolvidas(self):
        self.assertFalse(regras.vinculadas_resolvidas([]))
        self.assertFalse(regras.vinculadas_resolvidas([{'situacao': 4}, {'situacao': 2}]))
        self.assertTrue(regras.vinculadas_resolvidas([{'situacao': 4}, {'situacao': 5}]))
        self.assertFalse(regras.vinculadas_resolvidas([{'situacao': None}]))


@patch('manutencaoPesada.erp.equipamentos', return_value=EQPS)
@patch('manutencaoPesada.erp.ativas_por_equipamento', return_value={10: [_os(500, desc='EQUIPAMENTO PARADO')]})
@patch('manutencaoPesada.erp.por_numeros', side_effect=lambda nums: {n: _os(n, sit=4 if n == 900 else 2) for n in nums})
@patch('manutencaoPesada.erp.recentes', return_value=[_os(400, sit=4)])
class ApiTests(APITestCase):
    def setUp(self):
        self.editor = User.objects.create_user('editor', password='x')
        self.editor.groups.add(Group.objects.get_or_create(name='ManutencaoPesada')[0])
        self.leitor = User.objects.create_user('leitor', password='x')
        self.leitor.groups.add(Group.objects.get_or_create(name='ManutencaoPesadaMural')[0])
        self.fora = User.objects.create_user('fora', password='x')

    def test_permissoes(self, *_):
        self.client.force_authenticate(self.fora)
        self.assertEqual(self.client.get('/manutencaoPesada/mural/').status_code, 403)
        self.client.force_authenticate(self.leitor)
        r = self.client.get('/manutencaoPesada/mural/')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.data['pode_editar'])
        r = self.client.put('/manutencaoPesada/equipamentos/10/situacao/', {'situacao': 'PARADO', 'problema': 'x'}, format='json')
        self.assertEqual(r.status_code, 403)

    def test_mural_sugere_e_conta(self, *_):
        self.client.force_authenticate(self.editor)
        r = self.client.get('/manutencaoPesada/mural/')
        self.assertEqual(r.data['total'], 3)
        self.assertEqual(r.data['resumo']['OPERANDO'], 3)
        e10 = next(e for e in r.data['equipamentos'] if e['cod'] == 10)
        self.assertEqual(e10['sugestao']['situacao'], 'PARADO')
        self.assertEqual(e10['os_ativas'], 1)
        self.assertTrue(r.data['pode_editar'])

    def test_situacao_vinculo_e_historico(self, *_):
        self.client.force_authenticate(self.editor)
        r = self.client.put('/manutencaoPesada/equipamentos/10/situacao/', {'situacao': 'PARADO', 'problema': ''}, format='json')
        self.assertEqual(r.status_code, 400)          # parado sem problema
        r = self.client.put('/manutencaoPesada/equipamentos/10/situacao/',
                            {'situacao': 'PARADO', 'problema': 'Bomba hidráulica', 'previsao_retorno': '2026-12-20'}, format='json')
        self.assertEqual(r.status_code, 200)
        r = self.client.post('/manutencaoPesada/equipamentos/10/vinculos/', {'os': 500, 'observacao': 'troca da bomba'}, format='json')
        self.assertEqual(r.status_code, 201)
        r = self.client.post('/manutencaoPesada/equipamentos/10/vinculos/', {'os': 500}, format='json')
        self.assertEqual(r.status_code, 400)          # repetida
        m = self.client.get('/manutencaoPesada/mural/').data
        e10 = next(e for e in m['equipamentos'] if e['cod'] == 10)
        self.assertEqual(e10['situacao'], 'PARADO')
        self.assertIsNone(e10['sugestao'])           # já está parado: sugestão some
        self.assertEqual([v['os'] for v in e10['vinculadas']], [500])
        self.assertEqual(m['resumo']['PARADO'], 1)
        d = self.client.get('/manutencaoPesada/equipamentos/10/').data
        self.assertTrue(d['ativas'][0]['vinculada'])
        self.assertEqual(len(d['historico']), 2)
        # liberar: volta a operar e a previsão some
        r = self.client.put('/manutencaoPesada/equipamentos/10/situacao/', {'situacao': 'OPERANDO', 'problema': ''}, format='json')
        s = SituacaoEquipamento.objects.get(equipamento=10)
        self.assertEqual((s.situacao, s.previsao_retorno), ('OPERANDO', None))
        vid = VinculoOS.objects.get(equipamento=10).id
        self.assertEqual(self.client.delete(f'/manutencaoPesada/equipamentos/10/vinculos/{vid}/').status_code, 204)
        self.assertEqual(HistoricoSituacao.objects.filter(equipamento=10).count(), 4)

    def test_vinculadas_resolvidas_no_mural(self, *_):
        self.client.force_authenticate(self.editor)
        self.client.put('/manutencaoPesada/equipamentos/11/situacao/', {'situacao': 'RESTRICAO', 'problema': 'freio'}, format='json')
        self.client.post('/manutencaoPesada/equipamentos/11/vinculos/', {'os': 900}, format='json')
        e11 = next(e for e in self.client.get('/manutencaoPesada/mural/').data['equipamentos'] if e['cod'] == 11)
        self.assertTrue(e11['vinculadas_resolvidas'])

    def test_equipamento_inexistente(self, *_):
        self.client.force_authenticate(self.editor)
        self.assertEqual(self.client.get('/manutencaoPesada/equipamentos/999/').status_code, 404)

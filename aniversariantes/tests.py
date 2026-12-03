from datetime import date

from django.contrib.auth.models import Group, User
from rest_framework.test import APITestCase

from aprendizes.tests import criar_colaborador

from .models import Evento, Homenageado
from .regras import aniversarios_no_periodo, semestre_de


class RegrasTests(APITestCase):
    def test_aniversario_no_periodo_e_29_de_fevereiro(self):
        self.assertEqual(aniversarios_no_periodo(date(2016, 10, 7), date(2026, 7, 1), date(2026, 12, 31)),
                         [(date(2026, 10, 7), 10)])
        self.assertEqual(aniversarios_no_periodo(date(2016, 3, 7), date(2026, 7, 1), date(2026, 12, 31)), [])
        # Admitido no próprio ano: 0 anos não entra.
        self.assertEqual(aniversarios_no_periodo(date(2026, 8, 1), date(2026, 7, 1), date(2026, 12, 31)), [])
        self.assertEqual(aniversarios_no_periodo(date(2020, 2, 29), date(2026, 1, 1), date(2026, 6, 30)),
                         [(date(2026, 2, 28), 6)])
        self.assertEqual(semestre_de(date(2026, 12, 15)), (date(2026, 7, 1), date(2026, 12, 31)))
        self.assertEqual(semestre_de(date(2026, 6, 10)), (date(2026, 1, 1), date(2026, 6, 30)))


class AniversariantesTests(APITestCase):
    def setUp(self):
        u = User.objects.create_user('rh', password='x')
        u.groups.add(Group.objects.create(name='RHGestor'))
        self.client.force_authenticate(u)
        r = self.client.post('/aniversariantes/eventos/', {'data': '2026-12-15'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.evento = Evento.objects.get()

    def test_evento_nasce_com_semestre_e_nome(self):
        self.assertEqual(self.evento.nome, 'Almoço dos aniversariantes')
        self.assertEqual((self.evento.periodo_inicio, self.evento.periodo_fim), (date(2026, 7, 1), date(2026, 12, 31)))

    def test_sem_grupo_do_rh_nao_entra(self):
        self.client.force_authenticate(User.objects.create_user('outro', password='x'))
        self.assertEqual(self.client.get('/aniversariantes/eventos/').status_code, 403)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get('/aniversariantes/eventos/').status_code, (401, 403))

    def test_sugestao_adicionar_e_resumo(self):
        dez = criar_colaborador('Maria da Silva', date(2016, 10, 7))
        criar_colaborador('Fora do Período', date(2016, 3, 7))
        criar_colaborador('Sem Admissão')
        inativo = criar_colaborador('Inativo', date(2010, 9, 1))
        inativo.situacao = False
        inativo.save()
        r = self.client.get(f'/aniversariantes/eventos/{self.evento.id}/sugestoes/')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual([(s['nome'], s['anos']) for s in r.data['sugestoes']], [('Maria da Silva', 10)])
        self.assertEqual(r.data['sugestoes'][0]['setor'], 'Pátio')  # campo ambiente = "Setor" na tela
        self.assertEqual(r.data['sem_admissao'], 1)

        # Anos é manual: o RH pode corrigir o que a sugestão trouxe.
        r = self.client.post(f'/aniversariantes/eventos/{self.evento.id}/adicionar/',
                             {'itens': [{'colaborador': dez.id, 'anos': 11}, {'colaborador': dez.id, 'anos': 10}]}, format='json')
        self.assertEqual((r.data['criados'], r.data['ignorados']), (1, 1))
        h = Homenageado.objects.get()
        self.assertEqual((h.nome, h.anos, h.data_admissao), ('Maria da Silva', 11, date(2016, 10, 7)))
        r = self.client.get(f'/aniversariantes/eventos/{self.evento.id}/sugestoes/')
        self.assertEqual(r.data['sugestoes'], [])

        # Lançamento à mão, sem cadastro.
        r = self.client.post('/aniversariantes/homenageados/', {
            'evento': self.evento.id, 'nome': ' João Externo ', 'anos': 5, 'tamanho_camiseta': 'gg'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual((r.data['nome'], r.data['tamanho_camiseta']), ('João Externo', 'GG'))

        r = self.client.post('/aniversariantes/homenageados/', {'evento': self.evento.id, 'colaborador': dez.id,
                                                                'nome': 'Maria', 'anos': 10}, format='json')
        self.assertEqual(r.status_code, 400)
        r = self.client.post('/aniversariantes/homenageados/', {'evento': self.evento.id, 'nome': 'X', 'anos': 0}, format='json')
        self.assertEqual(r.status_code, 400)

        r = self.client.post('/aniversariantes/homenageados/marcar/', {'ids': [h.id], 'campo': 'brinde_pedido'}, format='json')
        self.assertEqual(r.data['atualizados'], 1)
        r = self.client.get(f'/aniversariantes/eventos/{self.evento.id}/resumo/')
        self.assertEqual(r.data['homenageados'], 2)
        self.assertEqual([(g['anos'], g['quantidade'], g['tamanhos']) for g in r.data['por_anos']],
                         [(5, 1, {'GG': 1}), (11, 1, {})])
        self.assertEqual((r.data['brindes_a_pedir'], r.data['camisetas_a_pedir'], r.data['sem_tamanho']), (1, 2, 1))

    def test_busca_de_colaborador(self):
        criar_colaborador('Ana Paula Souza', date(2020, 1, 2))
        r = self.client.get('/aniversariantes/eventos/colaboradores/?q=paula')
        self.assertEqual([(c['nome'], c['data_admissao']) for c in r.data], [('Ana Paula Souza', date(2020, 1, 2))])

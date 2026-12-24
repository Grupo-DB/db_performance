from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient

from .models import PainelTv

CONFIG = {'versao': 1, 'telas': [{'id': 't1', 'nome': 'Estoque', 'duracao': 30, 'blocos': []}]}


class PainelTvTests(TestCase):
    def setUp(self):
        self.gestor = User.objects.create_user('gustavo')
        self.gestor.groups.add(Group.objects.get_or_create(name='comprasGestor')[0])
        self.almox = User.objects.create_user('balcao')
        self.almox.groups.add(Group.objects.get_or_create(name='comprasAlmoxarife')[0])
        self.fora = User.objects.create_user('fora')

    def cli(self, u):
        c = APIClient(); c.force_authenticate(u); return c

    def test_gestor_cria_edita_apaga(self):
        r = self.cli(self.gestor).post('/catalogos/tv/paineis/', {'nome': 'TV almox', 'config': CONFIG}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        pk = r.data['id']
        cfg = {**CONFIG, 'tema': 'escuro'}
        r = self.cli(self.gestor).put(f'/catalogos/tv/paineis/{pk}/', {'nome': 'TV 2', 'config': cfg}, format='json')
        self.assertEqual(r.data['nome'], 'TV 2')
        self.assertEqual(PainelTv.objects.get(pk=pk).config['tema'], 'escuro')
        self.assertEqual(self.cli(self.gestor).delete(f'/catalogos/tv/paineis/{pk}/').status_code, 204)

    def test_almoxarife_so_ve(self):
        p = PainelTv.objects.create(nome='TV', config=CONFIG)
        c = self.cli(self.almox)
        r = c.get('/catalogos/tv/paineis/')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.data['pode_editar'])
        self.assertEqual(r.data['paineis'][0]['telas'], 1)
        self.assertEqual(c.get(f'/catalogos/tv/paineis/{p.id}/').data['config'], CONFIG)
        self.assertEqual(c.put(f'/catalogos/tv/paineis/{p.id}/', {'nome': 'x', 'config': CONFIG}, format='json').status_code, 403)
        self.assertEqual(c.post('/catalogos/tv/paineis/', {'nome': 'x', 'config': CONFIG}, format='json').status_code, 403)

    def test_fora_do_suprimentos_e_validacao(self):
        self.assertEqual(self.cli(self.fora).get('/catalogos/tv/paineis/').status_code, 403)
        r = self.cli(self.gestor).post('/catalogos/tv/paineis/', {'nome': ' ', 'config': CONFIG}, format='json')
        self.assertEqual(r.status_code, 400)
        r = self.cli(self.gestor).post('/catalogos/tv/paineis/', {'nome': 'x', 'config': {'a': 1}}, format='json')
        self.assertEqual(r.status_code, 400)

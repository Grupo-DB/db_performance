from datetime import date

from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Galpao


class GalpoesApiTests(TestCase):
    def setUp(self):
        self.g = Galpao.objects.create(nome='Teste', largura_m=35, comprimento_m=93, altura_cumeeira_m=14,
                                       altura_beiral_m=6, densidade_kg_m3=1900)
        self.medidor = User.objects.create_user('medidor', password='x')
        self.medidor.groups.add(Group.objects.get_or_create(name='Galpoes')[0])
        self.gestor = User.objects.create_user('gestor', password='x')
        self.gestor.groups.add(Group.objects.get_or_create(name='GestorOperacoes')[0])
        self.outro = User.objects.create_user('outro', password='x')
        self.c = APIClient()

    def test_sem_grupo_nao_entra(self):
        self.c.force_authenticate(self.outro)
        self.assertEqual(self.c.get('/galpoes/galpoes/').status_code, 403)
        self.c.force_authenticate(None)
        self.assertIn(self.c.get('/galpoes/medicoes/').status_code, (401, 403))

    def test_medidor_salva_medicao_mas_nao_muda_o_galpao(self):
        self.c.force_authenticate(self.medidor)
        r = self.c.post('/galpoes/medicoes/', {
            'galpao': self.g.id, 'data': date(2026, 12, 14).isoformat(),
            'desenho': [{'tipo': 'pilha', 'pontos': [[10, 20]], 'altura': 8}],
            'volume_m3': '1234.5', 'toneladas': '2345.55', 'area_m2': '300', 'ocupacao_pct': '12.3',
        }, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data['criado_por'], self.medidor.id)
        self.assertEqual(self.c.patch(f'/galpoes/galpoes/{self.g.id}/', {'largura_m': 30}, format='json').status_code, 403)
        g = self.c.get('/galpoes/galpoes/').data[0]
        self.assertEqual(str(g['ultima_medicao']['toneladas']), '2345.55')

    def test_desenho_invalido(self):
        self.c.force_authenticate(self.medidor)
        r = self.c.post('/galpoes/medicoes/', {'galpao': self.g.id, 'data': '2026-12-14',
                                               'desenho': [{'tipo': 'xpto', 'pontos': []}]}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_gestor_ajusta_beiral(self):
        self.c.force_authenticate(self.gestor)
        r = self.c.patch(f'/galpoes/galpoes/{self.g.id}/', {'altura_beiral_m': 7}, format='json')
        self.assertEqual(r.status_code, 200)
        r = self.c.patch(f'/galpoes/galpoes/{self.g.id}/', {'altura_beiral_m': 20}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_contorno_quatro_cantos(self):
        self.c.force_authenticate(self.gestor)
        ok = [[-30.5, -53.4], [-30.51, -53.39], [-30.52, -53.4], [-30.51, -53.41]]
        self.assertEqual(self.c.patch(f'/galpoes/galpoes/{self.g.id}/', {'contorno': ok}, format='json').status_code, 200)
        self.assertEqual(self.c.patch(f'/galpoes/galpoes/{self.g.id}/', {'contorno': ok[:3]}, format='json').status_code, 400)

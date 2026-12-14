from datetime import date

from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient

import io
from unittest.mock import patch

from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile

from . import ia_fotos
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


def _foto():
    b = io.BytesIO()
    Image.new('RGB', (40, 30), (120, 110, 100)).save(b, 'JPEG')
    return SimpleUploadedFile('g.jpg', b.getvalue(), content_type='image/jpeg')


class FotosIATests(TestCase):
    def setUp(self):
        self.g = Galpao.objects.create(nome='T', largura_m=35, comprimento_m=93, altura_cumeeira_m=14,
                                       altura_beiral_m=3, densidade_kg_m3=1900, cobertura='DUAS_AGUAS')
        self.u = User.objects.create_user('m', password='x')
        self.u.groups.add(Group.objects.get_or_create(name='Galpoes')[0])
        self.c = APIClient()
        self.c.force_authenticate(self.u)

    def test_normaliza_corta_no_galpao_e_na_cobertura(self):
        r = ia_fotos.normalizar({'legivel': True, 'confianca': 'media', 'observacao': 'ok', 'pilhas': [
            {'tipo': 'pilha', 'x': 50, 'y': -5, 'x2': 0, 'y2': 0, 'altura': 30, 'raio': 0, 'descricao': 'fora'},
            {'tipo': 'crista', 'x': 30, 'y': 10, 'x2': 30, 'y2': 200, 'altura': 6, 'raio': 0, 'descricao': 'leira'},
            {'tipo': 'camada', 'x': 17.5, 'y': 50, 'x2': 17.5, 'y2': 50, 'altura': 2, 'raio': 99, 'descricao': 'chão'},
            {'tipo': 'xpto', 'x': 1, 'y': 1, 'x2': 1, 'y2': 1, 'altura': 2, 'raio': 0, 'descricao': ''},
        ]}, self.g)
        self.assertTrue(r['legivel'])
        self.assertEqual(len(r['desenho']), 3)
        p = r['desenho'][0]
        self.assertEqual(p['pontos'], [[35.0, 0.0]])
        self.assertEqual(p['altura'], 2.0)   # junto ao muro: beiral 3 − folga 1
        self.assertEqual(r['desenho'][1]['pontos'][1], [30.0, 93.0])
        self.assertEqual(r['desenho'][2]['raio'], 30.0)

    def test_teto_duas_aguas(self):
        self.assertAlmostEqual(ia_fotos._teto(self.g, 17.5), 13.0)
        self.assertAlmostEqual(ia_fotos._teto(self.g, 8.75), 7.5)

    def test_ler_fotos_e_anexar(self):
        sug = {'legivel': True, 'desenho': [{'tipo': 'pilha', 'pontos': [[10, 10]], 'altura': 5}], 'itens': [], 'confianca': 'media', 'observacao': ''}
        with patch('galpoes.ia_fotos.ler_fotos', return_value=sug) as m:
            r = self.c.post('/galpoes/medicoes/ler-fotos/', {'galpao': self.g.id, 'fotos': [_foto(), _foto()], 'pontos': ['INICIO', 'FIM']}, format='multipart')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(m.call_args[0][1], ['INICIO', 'FIM'])
        med = self.c.post('/galpoes/medicoes/', {'galpao': self.g.id, 'data': '2026-12-14', 'desenho': sug['desenho']}, format='json').data
        r = self.c.post(f'/galpoes/medicoes/{med["id"]}/fotos/', {'fotos': [_foto()], 'pontos': ['FIM']}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data[0]['ponto'], 'FIM')
        self.assertEqual(len(self.c.get(f'/galpoes/medicoes/?galpao={self.g.id}').data[0]['fotos']), 1)

    def test_sem_ia_configurada_responde_503(self):
        with patch('galpoes.ia_fotos.ler_fotos', side_effect=ia_fotos.FalhaLeitura('não configurada')):
            r = self.c.post('/galpoes/medicoes/ler-fotos/', {'galpao': self.g.id, 'fotos': [_foto()]}, format='multipart')
        self.assertEqual(r.status_code, 503)

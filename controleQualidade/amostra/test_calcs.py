"""Contagens do painel de Qualidade (amostra/calcs e analise/calcs) — 04/12/2026.

Os dois endpoints serializavam todas as amostras/análises só para contar (21 s e 44 s em
produção). Agora contam no banco; este teste garante que a resposta é a mesma de antes.

    venv/bin/python manage.py test controleQualidade.amostra.test_calcs \
        --settings=db_performance.settings_teste_projeto
"""
from datetime import date

import pandas as pd
from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from controleQualidade.amostra.models import Amostra
from controleQualidade.analise.models import Analise


class CalcsPainelQualidadeTests(TestCase):
    def setUp(self):
        dados = [
            # finalidade, material, fornecedor, local_coleta
            ('Controle de Qualidade', 'Calcário', 'DB', 'Fábrica I'),
            ('Controle de Qualidade', 'Calcário', 'DB', 'Fábrica I'),
            ('Controle de Qualidade', 'Cal', 'DB ATM', 'Silo 06'),
            ('Teste', 'Argamassa', None, 'Fábrica Argamassa'),
            (None, 'Areia', '', None),
            ('', 'Areia', 'Lac', 'Monte'),
        ]
        for i, (fin, mat, forn, loc) in enumerate(dados, 1):
            am = Amostra.objects.create(laboratorio='Matriz', material=mat, numero=f'x 00.{i:04d}',
                                        data_entrada=date(2026, 12, 1), finalidade=fin,
                                        fornecedor=forn, local_coleta=loc)
            Analise.objects.create(amostra=am, estado='PENDENTE', finalizada=i % 2 == 0,
                                   aprovada=i <= 2, laudo=i == 3)
        self.cli = APIClient()
        self.cli.force_authenticate(User.objects.create_user('lab', password='x'))

    def test_amostra_calcs_igual_ao_value_counts_de_antes(self):
        r = self.cli.get('/amostra/amostra/calcs/')
        self.assertEqual(r.status_code, 200)
        dados = r.json()
        df = pd.DataFrame(list(Amostra.objects.values('finalidade', 'material', 'fornecedor', 'local_coleta')))
        for campo in ('finalidade', 'material', 'fornecedor', 'local_coleta'):
            antes = {k: int(v) for k, v in df[campo].value_counts().to_dict().items()}
            self.assertEqual(dados[f'total_por_{campo}'], antes, campo)
            contagens = list(dados[f'total_por_{campo}'].values())
            self.assertEqual(contagens, sorted(contagens, reverse=True), f'{campo} fora de ordem')
        self.assertEqual(dados['total_amostras'], 6)

    def test_analise_calcs_contagens(self):
        r = self.cli.get('/analise/analise/calcs/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['total_aprovadas'], 2)
        self.assertEqual(r.json()['total_abertas'], 3)
        self.assertEqual(r.json()['total_laudos'], 1)

    def test_numero_de_consultas_nao_cresce_com_os_registros(self):
        with CaptureQueriesContext(connection) as antes:
            self.cli.get('/amostra/amostra/calcs/')
            self.cli.get('/analise/analise/calcs/')
        for i in range(20):
            am = Amostra.objects.create(laboratorio='Matriz', material='Cal', numero=f'y 00.{i:04d}',
                                        data_entrada=date(2026, 12, 2), finalidade='Teste')
            Analise.objects.create(amostra=am, estado='PENDENTE')
        with CaptureQueriesContext(connection) as depois:
            self.cli.get('/amostra/amostra/calcs/')
            self.cli.get('/analise/analise/calcs/')
        self.assertEqual(len(depois), len(antes))

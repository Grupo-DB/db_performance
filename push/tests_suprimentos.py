"""
    venv/bin/python manage.py test push.tests_suprimentos --settings=db_performance.settings_teste_projeto
"""
from unittest import mock

import pandas as pd
from django.contrib.auth.models import Group, User
from django.test import TestCase

from catalogos.models import PainelInsumosSetor
from push import avisos_suprimentos as av
from push import servico
from push.models import EstadoAviso


def _df(linhas):
    """Recorte do df de almoxarifado._preparado com as colunas que os avisos leem."""
    base = {'ESTQCOD': 0, 'ESTQNOME': '', 'ABAIXO': False, 'COMPRAS': None}
    return pd.DataFrame([{**base, **l} for l in linhas])


class SuprimentosTests(TestCase):
    def setUp(self):
        self.comprador = User.objects.create_user('comp')
        self.comprador.groups.add(Group.objects.create(name='comprasComprador'))
        self.almox = User.objects.create_user('almox')
        self.almox.groups.add(Group.objects.create(name='comprasAlmoxarife'))
        self.outro = User.objects.create_user('outro')
        p = mock.patch.object(servico, '_enviar_agora')
        self.envio = p.start()
        self.addCleanup(p.stop)

    def enviados(self):
        return [c.kwargs for c in self.envio.call_args_list]

    def rodar(self, task, df):
        with mock.patch.object(av, '_itens_almoxarifado', return_value=df), \
                self.captureOnCommitCallbacks(execute=True):
            return task()

    # ── Estoque abaixo do mínimo ──
    def test_minimo_avisa_so_ao_entrar(self):
        df = _df([{'ESTQCOD': 1, 'ESTQNOME': 'Parafuso', 'ABAIXO': True},
                  {'ESTQCOD': 2, 'ESTQNOME': 'Correia', 'ABAIXO': False}])
        self.assertEqual(self.rodar(av.estoque_abaixo_minimo, df), 1)
        e = self.enviados()[0]
        self.assertEqual(sorted(e['ids']), sorted([self.comprador.pk, self.almox.pk]))
        self.assertEqual(e['titulo'], '1 item abaixo do mínimo')
        self.assertIn('Parafuso', e['corpo'])

        # dia seguinte, igual: não repete
        self.assertEqual(self.rodar(av.estoque_abaixo_minimo, df), 0)
        self.assertEqual(self.envio.call_count, 1)

        # Correia entra, Parafuso sai: só Correia
        df2 = _df([{'ESTQCOD': 1, 'ESTQNOME': 'Parafuso', 'ABAIXO': False},
                   {'ESTQCOD': 2, 'ESTQNOME': 'Correia', 'ABAIXO': True}])
        self.assertEqual(self.rodar(av.estoque_abaixo_minimo, df2), 1)
        self.assertIn('Correia', self.enviados()[-1]['corpo'])
        self.assertFalse(EstadoAviso.objects.filter(chave='sup:min:1').exists())

        # Parafuso volta a cair: avisa de novo
        self.assertEqual(self.rodar(av.estoque_abaixo_minimo, df), 1)

    def test_minimo_resume_corpo(self):
        df = _df([{'ESTQCOD': i, 'ESTQNOME': f'Item {i}', 'ABAIXO': True} for i in range(1, 6)])
        self.rodar(av.estoque_abaixo_minimo, df)
        e = self.enviados()[0]
        self.assertEqual(e['titulo'], '5 itens abaixo do mínimo')
        self.assertTrue(e['corpo'].endswith('e mais 2'))

    def test_sga_fora_nao_mexe_no_estado(self):
        EstadoAviso.objects.create(chave='sup:min:9')
        with mock.patch.object(av, '_itens_almoxarifado', side_effect=OSError('Login timeout')):
            self.assertEqual(av.estoque_abaixo_minimo(), 0)
        self.assertTrue(EstadoAviso.objects.filter(chave='sup:min:9').exists())
        self.assertEqual(self.envio.call_count, 0)

    # ── Compras atrasadas ──
    def test_compra_atrasada_uma_vez_por_ordem(self):
        compras = [{'ordem': 143002, 'requisicao': 10, 'atrasada': True, 'fornecedor': 'ACME'},
                   {'ordem': None, 'requisicao': 11, 'atrasada': False, 'fornecedor': ''}]
        df = _df([{'ESTQCOD': 1, 'ESTQNOME': 'Rolamento', 'COMPRAS': compras},
                  {'ESTQCOD': 2, 'ESTQNOME': 'Retentor', 'COMPRAS': [compras[0]]}])  # mesma OC, 2 itens
        self.assertEqual(self.rodar(av.compras_atrasadas, df), 1)
        e = self.enviados()[0]
        self.assertEqual(e['ids'], [self.comprador.pk])  # almoxarife fica de fora
        self.assertEqual(e['titulo'], '1 compra com entrega atrasada')
        self.assertIn('OC 143002 (ACME)', e['corpo'])
        self.assertEqual(self.rodar(av.compras_atrasadas, df), 0)

    # ── Insumos críticos por painel de setor ──
    def test_insumos_por_chefe(self):
        chefe = User.objects.create_user('chefe')
        p1 = PainelInsumosSetor.objects.create(nome='Calcinação')
        p1.responsaveis.add(chefe)
        p2 = PainelInsumosSetor.objects.create(nome='Ensaque')
        p2.responsaveis.add(chefe, self.outro)
        PainelInsumosSetor.objects.create(nome='Sem chefe')

        def painel(filial, qual=None, **kw):
            return {'itens': {
                p1.pk: [{'codigo': 5, 'nome': 'Lenha', 'situacao': 'abaixo'},
                        {'codigo': 6, 'nome': 'Cavaco', 'situacao': 'atencao'}],
                p2.pk: [{'codigo': 7, 'nome': 'Saco 20kg', 'situacao': 'abaixo'}],
            }.get(qual.pk, [])}

        with mock.patch('catalogos.almox_insumos.painel', side_effect=painel) as m, \
                self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(av.insumos_criticos(), 2)
        self.assertEqual(m.call_count, 2)  # painel sem chefe nem é lido
        por_id = {e['ids'][0]: e for e in self.enviados()}
        self.assertEqual(por_id[chefe.pk]['titulo'], '2 insumos críticos no setor')
        self.assertIn('Lenha (Calcinação)', por_id[chefe.pk]['corpo'])
        self.assertEqual(por_id[self.outro.pk]['titulo'], '1 insumo crítico no setor')
        self.assertEqual(por_id[self.outro.pk]['url'], '/catalogos/insumos')

        # mesmo estado no outro dia: nada
        with mock.patch('catalogos.almox_insumos.painel', side_effect=painel), \
                self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(av.insumos_criticos(), 0)
        self.assertEqual(self.envio.call_count, 2)

    def test_insumos_painel_com_erro_preserva_estado(self):
        chefe = User.objects.create_user('chefe')
        p = PainelInsumosSetor.objects.create(nome='Calcinação')
        p.responsaveis.add(chefe)
        EstadoAviso.objects.create(chave=f'sup:ins:{p.pk}:5')
        with mock.patch('catalogos.almox_insumos.painel', side_effect=RuntimeError('sga fora')):
            self.assertEqual(av.insumos_criticos(), 0)
        self.assertTrue(EstadoAviso.objects.filter(chave=f'sup:ins:{p.pk}:5').exists())

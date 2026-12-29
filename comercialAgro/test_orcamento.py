"""29/12/2026 — frete/espalhação na cotação e orçamento ao cliente (comercialAgro/orcamento.py)."""
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient

from .models import OrcamentoAgro, Produtor, VendedorAgro

PRODUTOS = [{'cod': 1, 'descricao': 'CALCARIO DOLOMITICO GRANEL', 'unidade': 'TN', 'preco_padrao': 90.0, 'preco_cliente': False}]
CLIENTE_SGA = {'nome': 'USINA PAMPA SUL S.A.', 'documento': '04.739.720/0002-05', 'inscricao_estadual': '3440010076',
               'endereco': 'KM 3 TRIGOLANDIA', 'numero': 'S/N', 'complemento': '', 'bairro': 'SEIVAL', 'cep': '',
               'cidade': 'CANDIOTA-RS'}


@mock.patch('comercialAgro.custos.custo_medio', return_value=None)
@mock.patch('comercialAgro.erp_agro.financeiro', return_value={'vencido': 0, 'bloqueado': False})
@mock.patch('comercialAgro.erp_agro.produtos', return_value=PRODUTOS)
@mock.patch('pedidosVenda.erp.detalhar_cliente', return_value=CLIENTE_SGA)
class OrcamentoTests(TestCase):
    def setUp(self):
        self.vend_user = User.objects.create_user('paulo', first_name='Paulo')
        self.vend = VendedorAgro.objects.create(user=self.vend_user, carteira='C2', repcods=[82])
        self.gestor = User.objects.create_user('lucas')
        self.gestor.groups.add(Group.objects.get_or_create(name='agroGestor')[0])
        self.outro_user = User.objects.create_user('ana')
        VendedorAgro.objects.create(user=self.outro_user, carteira='C3', repcods=[83])
        self.p = Produtor.objects.create(nome='Pampa Sul', cliente_sga=630, cadastro='CADASTRADO', origem='SGA', vendedor=self.vend)

    def cli(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def _cotacao(self, **extra):
        r = self.cli(self.vend_user).post('/comercialAgro/cotacoes/', {
            'produtor': self.p.id, 'produto_cod': 1, 'volume_t': '300', 'retirada': '2027-01-10', 'preco': '90',
            'prazo_dias': 30, **extra}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        return r.data

    def test_frete_espalhacao_vao_ao_gestor_e_ao_orcamento(self, *_):
        c = self._cotacao(frete_t='80', espalhacao_t='50')
        self.assertEqual((c['status'], c['frete_t'], c['espalhacao_t'], c['n_orcamentos']), ('AGUARDANDO', '80.00', '50.00', 0))
        v = self.cli(self.vend_user)
        # Antes do gestor não há orçamento.
        self.assertEqual(v.post(f"/comercialAgro/cotacoes/{c['id']}/orcamentos/", {}, format='json').status_code, 400)
        self.cli(self.gestor).post(f"/comercialAgro/cotacoes/{c['id']}/decidir/", {'acao': 'aprovar'})
        r = v.post(f"/comercialAgro/cotacoes/{c['id']}/orcamentos/", {'validade_dias': 30, 'forma_pagamento': 'Boleto',
                                                                        'observacao': 'Entrega em janeiro'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        d = r.data['dados']
        # Conta da planilha: 300 × 90 = 27.000; (80 + 50) × 300 = 39.000.
        self.assertEqual((d['total_produto'], d['total_servicos'], d['total_geral']), (27000.0, 39000.0, 66000.0))
        self.assertEqual((d['cliente']['cidade'], d['cliente']['uf'], d['cliente']['inscricao_estadual']), ('CANDIOTA', 'RS', '3440010076'))
        self.assertEqual((d['condicao'], d['validade_dias'], r.data['codigo'][-5:]), ('30 dias', 30, '/2026'))
        # Numeração sequencial e lista congelada.
        r2 = v.post(f"/comercialAgro/cotacoes/{c['id']}/orcamentos/", {}, format='json')
        self.assertEqual(r2.data['numero'], r.data['numero'] + 1)
        lista = v.get(f"/comercialAgro/cotacoes/{c['id']}/orcamentos/").data
        self.assertEqual(len(lista), 2)
        self.assertEqual(v.get(f"/comercialAgro/cotacoes/{c['id']}/").data['n_orcamentos'], 2)

    def test_contraproposta_usa_preco_do_gestor(self, *_):
        c = self._cotacao(frete_t='80')
        self.cli(self.gestor).post(f"/comercialAgro/cotacoes/{c['id']}/decidir/",
                                   {'acao': 'contrapropor', 'preco': '95', 'prazo': 60, 'condicao': ''})
        r = self.cli(self.vend_user).post(f"/comercialAgro/cotacoes/{c['id']}/orcamentos/", {}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual((r.data['dados']['preco_t'], r.data['dados']['prazo_dias'], r.data['dados']['espalhacao_t']), (95.0, 60, None))

    def test_outro_vendedor_nao_emite_e_validade_invalida(self, *_):
        c = self._cotacao()
        self.cli(self.gestor).post(f"/comercialAgro/cotacoes/{c['id']}/decidir/", {'acao': 'aprovar'})
        r = self.cli(self.outro_user).post(f"/comercialAgro/cotacoes/{c['id']}/orcamentos/", {}, format='json')
        self.assertIn(r.status_code, (403, 404))
        r = self.cli(self.vend_user).post(f"/comercialAgro/cotacoes/{c['id']}/orcamentos/", {'validade_dias': 0}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(OrcamentoAgro.objects.count(), 0)

    def test_frete_negativo_recusado(self, *_):
        r = self.cli(self.vend_user).post('/comercialAgro/cotacoes/', {
            'produtor': self.p.id, 'produto_cod': 1, 'volume_t': '10', 'retirada': '2027-01-10', 'preco': '90',
            'prazo_dias': 0, 'frete_t': '-5'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('frete_t', r.data)

from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from . import regras
from .models import Contato, Cotacao, NotificacaoAgro, Produtor, VendedorAgro

PRODUTOS = [{'cod': 1, 'descricao': 'CALCARIO AGRICOLA GRANEL', 'unidade': 'TN', 'preco_padrao': 92.0, 'preco_cliente': False}]


class RegrasTests(SimpleTestCase):
    def test_potencial(self):
        self.assertEqual(regras.potencial(850, Decimal('2.0'), 4), 425.0)
        self.assertEqual(regras.potencial(850, 2, 0), 0.0)
        self.assertIsNone(regras.potencial(None, 2, 4))

    def test_a_vista_e_desconto(self):
        # Protótipo: R$ 86 em 90 dias a 1,2% a.m. ≈ R$ 82,98; padrão 92 → 9,8% efetivo.
        self.assertEqual(regras.a_vista(86, 90), 82.98)
        self.assertEqual(regras.desconto_pct(86, 92), 6.5)
        self.assertEqual(regras.desconto_efetivo(86, 90, 92), 9.8)

    def test_aprovacao(self):
        self.assertTrue(regras.precisa_aprovacao(95, 0, 92))  # começamos com todas
        with mock.patch.object(regras, 'APROVAR_TODAS', False):
            self.assertFalse(regras.precisa_aprovacao(92, 0, 92))
            self.assertTrue(regras.precisa_aprovacao(92, 30, 92))  # prazo come o preço

    def test_escolher_pedido_e_prazo_ate(self):
        self.assertEqual(regras.prazo_ate(date(2027, 3, 1), date(2027, 1, 30)), 30)
        self.assertEqual(regras.prazo_ate(date(2027, 1, 1), date(2027, 1, 30)), 0)
        self.assertEqual(regras.escolher_pedido([{'numero': 5, 'volume_t': 1}], 99)['numero'], 5)
        dois = [{'numero': 5, 'volume_t': 40}, {'numero': 6, 'volume_t': 120.02}]
        self.assertEqual(regras.escolher_pedido(dois, 120)['numero'], 6)
        self.assertIsNone(regras.escolher_pedido(dois, 70))

    def test_prazo_e_conferencia(self):
        self.assertEqual([regras.prazo_em_dias(t) for t in ('1', '', '30', '15/30/45', 'x')], [0, 0, 30, 45, None])
        a = {'cliente': 10, 'produto': 1, 'volume_t': 400, 'preco': 90.0, 'prazo': 60}
        self.assertEqual(regras.conferir(a, dict(a)), [])
        dif = regras.conferir(a, {**a, 'prazo': 90})
        self.assertEqual(dif, [{'campo': 'prazo', 'aprovado': 60.0, 'lancado': 90.0}])


class MargemTests(SimpleTestCase):
    def test_margem_a_vista_e_com_prazo(self):
        self.assertEqual(regras.margem(86, 0, 60, 0), {'margem_t': 26.0, 'pct': 30.2})
        # 90 dias: 86 vira 82,98 à vista; 0,5% de impostos sai antes do custo
        self.assertEqual(regras.margem(86, 90, 60, 0.5), {'margem_t': 22.57, 'pct': 27.2})
        self.assertIsNone(regras.margem(86, 0, None))


CUSTO = {'custo_t': 60.0, 'mes': '2026-11', 'quant_t': 19816.17, 'preco_medio_t': 84.35, 'deducoes_pct': 0.0}


@mock.patch('comercialAgro.custos.custo_medio', return_value=CUSTO)
@mock.patch('comercialAgro.erp_agro.media_preco', return_value=None)
@mock.patch('comercialAgro.erp_agro.financeiro', return_value={'vencido': 0, 'bloqueado': False})
@mock.patch('comercialAgro.erp_agro.produtos', return_value=PRODUTOS)
class CustoNaCotacaoTests(TestCase):
    """Custo médio do DRE para gestor e vendedores; o interno não vê custo."""

    def test_so_o_gestor_ve(self, *_):
        vend_user = User.objects.create_user('paulo')
        VendedorAgro.objects.create(user=vend_user, repcods=[82])
        gestor = User.objects.create_user('lucas')
        gestor.groups.add(Group.objects.get_or_create(name='agroGestor')[0])
        interno = User.objects.create_user('rai')
        interno.groups.add(Group.objects.get_or_create(name='agroInterno')[0])
        p = Produtor.objects.create(nome='Ernesto')
        clientes = {}
        for u in (vend_user, gestor, interno):
            clientes[u.username] = APIClient()
            clientes[u.username].force_authenticate(u)
        r = clientes['paulo'].post('/comercialAgro/cotacoes/', {'produtor': p.id, 'produto_cod': 1, 'volume_t': '400',
                                                                'retirada': '2027-05-15', 'preco': '86', 'prazo_dias': 0},
                                   format='json')
        cid = r.data['id']
        d = clientes['lucas'].get(f'/comercialAgro/cotacoes/{cid}/').data
        self.assertEqual((d['custo']['custo_t'], d['margem']), (60.0, {'margem_t': 26.0, 'pct': 30.2}))
        fila = clientes['lucas'].get('/comercialAgro/cotacoes/?modo=aprovacao').data
        self.assertEqual(fila[0]['margem']['margem_t'], 26.0)
        d = clientes['paulo'].get(f'/comercialAgro/cotacoes/{cid}/').data
        self.assertEqual(d['margem'], {'margem_t': 26.0, 'pct': 30.2})
        self.assertEqual(clientes['paulo'].get('/comercialAgro/cotacoes/').data[0]['custo']['custo_t'], 60.0)
        self.assertEqual(clientes['paulo'].get('/comercialAgro/produtos/').data[0]['custo']['custo_t'], 60.0)
        self.assertNotIn('custo', clientes['rai'].get(f'/comercialAgro/cotacoes/{cid}/').data)
        self.assertNotIn('custo', clientes['rai'].get('/comercialAgro/cotacoes/?modo=fila').data[0] if
                         clientes['rai'].get('/comercialAgro/cotacoes/?modo=fila').data else {})
        self.assertNotIn('custo', clientes['rai'].get('/comercialAgro/produtos/').data[0])
        serie = {'meses': [CUSTO], 'total': {'meses': 1, 'quant_t': 19816.17, 'custo_t': 60.0, 'preco_medio_t': 84.35}}
        with mock.patch('comercialAgro.custos.historico', return_value=serie):
            self.assertEqual(clientes['paulo'].get('/comercialAgro/custos/1/').data, serie)
            self.assertEqual(clientes['rai'].get('/comercialAgro/custos/1/').status_code, 403)


@mock.patch('comercialAgro.custos.custo_medio', return_value=None)
@mock.patch('comercialAgro.erp_agro.financeiro', return_value={'vencido': 0, 'bloqueado': False})
@mock.patch('comercialAgro.erp_agro.produtos', return_value=PRODUTOS)
class FluxoTests(TestCase):
    def setUp(self):
        self.vend_user = User.objects.create_user('paulo', first_name='Paulo')
        self.vend = VendedorAgro.objects.create(user=self.vend_user, carteira='C2 · Centro', repcods=[82])
        self.gestor = User.objects.create_user('lucas')
        self.gestor.groups.add(Group.objects.get_or_create(name='agroGestor')[0])
        self.interno = User.objects.create_user('rai')
        self.interno.groups.add(Group.objects.get_or_create(name='agroInterno')[0])
        self.outro = User.objects.create_user('nada')

    def cli(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def test_sem_perfil_nao_entra(self, *_):
        self.assertEqual(self.cli(self.outro).get('/comercialAgro/eu/').status_code, 403)

    def test_contato_exige_proximo_passo(self, *_):
        p = Produtor.objects.create(nome='Ernesto')
        r = self.cli(self.vend_user).post('/comercialAgro/contatos/', {
            'produtor': p.id, 'tipo': 'VISITA', 'data_hora': '2026-11-19T14:32:00-03:00', 'resultado': 'INTERESSADO',
            'proximo_passo': ' ', 'proximo_data': '2026-12-09'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('proximo_passo', r.data)

    def test_fluxo_completo(self, *_):
        v = self.cli(self.vend_user)
        r = v.post('/comercialAgro/produtores/', {'nome': 'Ernesto Weber', 'tipo': 'PRODUTOR', 'area_ha': '850',
                                                  'dose_t_ha': '2', 'ciclo_anos': 4, 'culturas': ['Soja', 'Banana']},
                   format='json')
        self.assertEqual(r.status_code, 201, r.data)
        pid = r.data['id']
        self.assertEqual((r.data['potencial_t'], r.data['culturas'], r.data['origem']), (425.0, ['Soja'], 'PROSPECT'))

        r = v.post('/comercialAgro/cotacoes/', {'produtor': pid, 'produto_cod': 1, 'volume_t': '400',
                                                'retirada': '2027-05-15', 'preco': '86', 'prazo_dias': 90,
                                                'justificativa': 'Concorrente a 84 posto'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        cid = r.data['id']
        self.assertEqual((r.data['status'], r.data['preco_padrao'], r.data['retirada']), ('AGUARDANDO', '92.00', '2027-05-01'))
        self.assertIn('Prospect', r.data['pendencia_credito'])

        # Vendedor não decide; gestor contrapropõe; vendedor aceita.
        self.assertEqual(v.post(f'/comercialAgro/cotacoes/{cid}/decidir/', {'acao': 'aprovar'}).status_code, 403)
        g = self.cli(self.gestor)
        r = g.post(f'/comercialAgro/cotacoes/{cid}/decidir/', {'acao': 'contrapropor', 'preco': '89', 'prazo': 60,
                                                               'condicao': 'SINAL30', 'recado': 'Ofereça a coleta'})
        self.assertEqual(r.data['status'], 'CONTRAPROPOSTA')
        r = v.post(f'/comercialAgro/cotacoes/{cid}/responder/', {'aceitar': True}, format='json')
        # Aceitar a contraproposta já é o pedido confirmado: vai direto para a fila do interno.
        self.assertEqual((r.data['status'], r.data['preco_final'], r.data['prazo_final']), ('CONFIRMADA', '89.00', 60))
        self.assertEqual(NotificacaoAgro.objects.filter(usuario=self.interno, tipo='CONFIRMADA').count(), 1)

        # Interno: cadastro do prospect antes do pedido.
        i = self.cli(self.interno)
        fila = i.get('/comercialAgro/fila/').data
        self.assertEqual([len(fila['cadastros']), len(fila['pedidos'])], [1, 1])
        self.assertEqual(i.post(f'/comercialAgro/cotacoes/{cid}/lancar/', {'pedido': 10530}).status_code, 400)
        with mock.patch('comercialAgro.erp_agro.cliente', return_value={'nome': 'ERNESTO WEBER'}):
            r = i.post(f'/comercialAgro/produtores/{pid}/cadastrado/', {'cliente_sga': 48213})
        self.assertEqual(r.data['cadastro'], 'CADASTRADO')

        lido = {'numero': 10530, 'cliente': 48213, 'prazo': 90, 'prazo_texto': '90', 'situacao': 0,
                'itens': [{'produto': 1, 'descricao': 'x', 'toneladas': 400.0, 'preco': 89.0}]}
        with mock.patch('comercialAgro.erp_agro.pedido', return_value=lido):
            r = i.post(f'/comercialAgro/cotacoes/{cid}/lancar/', {'pedido': 10530})
        self.assertEqual((r.data['status'], r.data['divergente']), ('LANCADA', True))
        self.assertEqual(r.data['conferencia']['diferencas'][0]['campo'], 'prazo')
        with mock.patch('comercialAgro.erp_agro.pedido', return_value={**lido, 'prazo': 60}):
            r = i.post(f'/comercialAgro/cotacoes/{cid}/conferir/')
        self.assertFalse(r.data['divergente'])
        self.assertIsNotNone(r.data['corrigido_em'])

    def test_bonificacao_e_calagem(self, *_):
        """15/12/2026: preço 90 com 5 de bonificação = efetivo 85; nota com mais volume; calagem gravada."""
        v = self.cli(self.vend_user)
        p = Produtor.objects.create(nome='Ernesto')
        base = {'produtor': p.id, 'produto_cod': 1, 'volume_t': '85', 'retirada': '2027-05-15', 'preco': '92', 'prazo_dias': 0}
        self.assertEqual(v.post('/comercialAgro/cotacoes/', {**base, 'bonificacao': '92'}, format='json').status_code, 400)
        self.assertEqual(v.post('/comercialAgro/cotacoes/', {**base, 'bonificacao': '-1'}, format='json').status_code, 400)
        calc = {'metodo': 'camg', 'nc': 6.81, 'texto': 'Calagem Ca/Mg: 6,81 t/ha'}
        r = v.post('/comercialAgro/cotacoes/', {**base, 'bonificacao': '5', 'calagem': calc}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        # 92 é o padrão; com 5 de bonificação o efetivo é 87 → vai para o gestor.
        self.assertEqual((r.data['status'], r.data['preco_liquido'], r.data['volume_bonificado'], r.data['volume_nota']),
                         ('AGUARDANDO', '87.00', '4.89', '89.89'))
        self.assertEqual(r.data['calagem'], calc)
        # 16/12/2026: complemento (planilha do Lucas) = 85 × 5 ÷ 92 = 4,62 t; efetivo 92² ÷ 97 = 87,26.
        r = v.post('/comercialAgro/cotacoes/', {**base, 'bonificacao': '5', 'bonificacao_tipo': 'COMPLEMENTO'}, format='json')
        self.assertEqual((r.data['bonificacao_tipo'], r.data['volume_bonificado'], r.data['preco_liquido']), ('COMPLEMENTO', '4.62', '87.26'))
        self.assertEqual(v.post('/comercialAgro/cotacoes/', {**base, 'bonificacao': '5', 'bonificacao_tipo': 'X'}, format='json').status_code, 400)
        r = v.patch(f'/comercialAgro/produtores/{p.id}/', {'area_pivo_ha': '120.5', 'area_arrendada_ha': '300', 'sementeira': True}, format='json')
        self.assertEqual((r.status_code, r.data['area_pivo_ha'], r.data['area_arrendada_ha'], r.data['sementeira']), (200, '120.5', '300.0', True))
        r = v.post('/comercialAgro/cotacoes/', base, format='json')
        self.assertEqual((r.data['bonificacao'], r.data['volume_bonificado'], r.data['preco_liquido']), ('0.00', '0.00', '92.00'))
        r = v.post('/comercialAgro/contatos/', {
            'produtor': p.id, 'tipo': 'VISITA', 'data_hora': '2026-11-19T14:32:00-03:00', 'resultado': 'INTERESSADO',
            'proximo_passo': 'Ligar', 'proximo_data': '2026-12-09', 'calagem': calc}, format='json')
        self.assertEqual((r.status_code, r.data.get('calagem')), (201, calc))

    def test_bonificacao_base_e_edicao(self, *_):
        """16/12/2026: bonificação sobre o preço de referência (90) e cotação editável até o cliente fechar."""
        v = self.cli(self.vend_user)
        p = Produtor.objects.create(nome='Ernesto')
        base = {'produtor': p.id, 'produto_cod': 1, 'volume_t': '100', 'retirada': '2027-05-15', 'preco': '92', 'prazo_dias': 0}
        # Complemento sobre 90: 100 × 9 ÷ 90 = 10 t; efetivo 92 × 100 ÷ 110 = 83,64
        r = v.post('/comercialAgro/cotacoes/', {**base, 'bonificacao': '9', 'bonificacao_tipo': 'COMPLEMENTO', 'bonificacao_base': '90'}, format='json')
        self.assertEqual((r.status_code, r.data['volume_bonificado'], r.data['preco_liquido'], r.data['status']), (201, '10.00', '83.64', 'AGUARDANDO'))
        cid = r.data['id']
        # + bonificação sobre 90: 100 × 9 ÷ 81 = 11,11 t
        r = v.post(f'/comercialAgro/cotacoes/{cid}/editar/', {**base, 'bonificacao': '9', 'bonificacao_tipo': 'MAIS', 'bonificacao_base': '90'}, format='json')
        self.assertEqual((r.status_code, r.data['volume_bonificado'], r.data['status']), (200, '11.11', 'AGUARDANDO'), r.data)
        self.assertIsNotNone(r.data['editada_em'])
        # contraproposta do gestor; o vendedor edita → volta para o gestor (APROVAR_TODAS) e a contra cai
        self.cli(self.gestor).post(f'/comercialAgro/cotacoes/{cid}/decidir/', {'acao': 'contrapropor', 'preco': 91, 'prazo': 0}, format='json')
        r = v.post(f'/comercialAgro/cotacoes/{cid}/editar/', {**base, 'volume_t': '120', 'bonificacao': '0'}, format='json')
        self.assertEqual((r.data['status'], r.data['contra_preco'], r.data['volume_t'], r.data['bonificacao']), ('AGUARDANDO', None, '120.00', '0.00'))
        self.cli(self.gestor).post(f'/comercialAgro/cotacoes/{cid}/decidir/', {'acao': 'aprovar'}, format='json')
        self.assertEqual(self.cli(self.outro).post(f'/comercialAgro/cotacoes/{cid}/editar/', base, format='json').status_code, 403)
        v.post(f'/comercialAgro/cotacoes/{cid}/confirmar/', {}, format='json')
        self.assertEqual(v.post(f'/comercialAgro/cotacoes/{cid}/editar/', base, format='json').status_code, 400)

    def test_parcelas(self, *_):
        """15/12/2026: parcelas com o dia de cada uma; prazo médio no à vista; conferência pelo último vencimento."""
        from datetime import timedelta
        from django.utils import timezone
        v = self.cli(self.vend_user)
        p = Produtor.objects.create(nome='Ernesto', cliente_sga=48213)
        hoje = timezone.localdate()
        d1, d2, d3 = (hoje + timedelta(days=n) for n in (30, 60, 91))
        base = {'produtor': p.id, 'produto_cod': 1, 'volume_t': '100', 'retirada': '2027-05-15', 'preco': '92', 'prazo_dias': 0}
        self.assertEqual(v.post('/comercialAgro/cotacoes/', {**base, 'parcelas': [str(d1)]}, format='json').status_code, 400)
        self.assertEqual(v.post('/comercialAgro/cotacoes/', {**base, 'parcelas': [str(d1), str(d1)]}, format='json').status_code, 400)
        self.assertEqual(v.post('/comercialAgro/cotacoes/', {**base, 'parcelas': [str(hoje - timedelta(days=1)), str(d1)]}, format='json').status_code, 400)
        r = v.post('/comercialAgro/cotacoes/', {**base, 'parcelas': [str(d3), str(d1), str(d2)], 'data_pagamento': str(d1)}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual((r.data['parcelas'], r.data['prazo_dias'], r.data['data_pagamento']), ([str(d1), str(d2), str(d3)], 60, None))
        from .models import Cotacao
        from . import vinculo
        c = Cotacao.objects.get(pk=r.data['id'])
        c.pedido_sga = 1
        ped = {'numero': 1, 'cliente': 48213, 'prazo': 91, 'prazo_texto': '30/60/91', 'situacao': 0, 'data': hoje,
               'itens': [{'produto': 1, 'descricao': 'x', 'toneladas': 100.0, 'preco': 92.0}]}
        with mock.patch('comercialAgro.erp_agro.pedido', return_value=ped):
            self.assertIsNone(vinculo.conferir_pedido(c))
        self.assertFalse(c.divergente, c.conferencia)

    def test_data_de_pagamento_confirmacao_e_vinculo_automatico(self, *_):
        from datetime import timedelta
        from django.utils import timezone
        from . import vinculo
        hoje = timezone.localdate()
        p = Produtor.objects.create(nome='Boa Vista', cliente_sga=10, cadastro='CADASTRADO', origem='SGA', vendedor=self.vend)
        v, g, i = self.cli(self.vend_user), self.cli(self.gestor), self.cli(self.interno)
        base = {'produtor': p.id, 'produto_cod': 1, 'volume_t': '120', 'retirada': '2027-05-15', 'preco': '92'}

        # Data no passado e prazo fora da lista são recusados; data válida vira o prazo em dias.
        self.assertEqual(v.post('/comercialAgro/cotacoes/', {**base, 'data_pagamento': str(hoje - timedelta(days=1))}, format='json').status_code, 400)
        self.assertEqual(v.post('/comercialAgro/cotacoes/', {**base, 'prazo_dias': 45}, format='json').status_code, 400)
        alvo = hoje + timedelta(days=45)
        r = v.post('/comercialAgro/cotacoes/', {**base, 'prazo_dias': 0, 'data_pagamento': str(alvo)}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        cid = r.data['id']
        self.assertEqual((r.data['prazo_dias'], r.data['data_pagamento']), (45, str(alvo)))
        self.assertEqual(NotificacaoAgro.objects.filter(usuario=self.gestor, tipo='NOVA').count(), 1)

        # Gestor aprova → vendedor avisado para confirmar; interno ainda não vê.
        self.assertEqual(g.post(f'/comercialAgro/cotacoes/{cid}/decidir/', {'acao': 'aprovar'}).data['status'], 'APROVADA')
        self.assertTrue(NotificacaoAgro.objects.filter(usuario=self.vend_user, tipo='APROVADA').exists())
        with mock.patch('comercialAgro.erp_agro.pedidos_do_cliente', return_value=[]):
            self.assertEqual(len(i.get('/comercialAgro/fila/').data['pedidos']), 0)
        self.assertEqual(i.post(f'/comercialAgro/cotacoes/{cid}/lancar/', {'pedido': 777}).status_code, 400)

        # Outro vendedor não confirma; o dono confirma → fila do interno + aviso.
        outro = VendedorAgro.objects.create(user=User.objects.create_user('julio'), repcods=[34])
        self.assertEqual(self.cli(outro.user).post(f'/comercialAgro/cotacoes/{cid}/confirmar/').status_code, 404)
        r = v.post(f'/comercialAgro/cotacoes/{cid}/confirmar/', {'confirmar': True}, format='json')
        self.assertEqual(r.data['status'], 'CONFIRMADA')
        self.assertTrue(NotificacaoAgro.objects.filter(usuario=self.interno, tipo='CONFIRMADA').exists())

        # O interno lança no SGA; o app acha o pedido e vincula sozinho (prazo conta da data do pedido).
        lido = {'numero': 9001, 'cliente': 10, 'data': hoje, 'prazo': 44, 'prazo_texto': '44', 'situacao': 0,
                'itens': [{'produto': 1, 'descricao': 'x', 'toneladas': 120.0, 'preco': 92.0}]}
        with mock.patch('comercialAgro.erp_agro.pedidos_do_cliente', return_value=[{'numero': 9001, 'volume_t': 120.0}]), \
                mock.patch('comercialAgro.erp_agro.pedido', return_value=lido):
            self.assertEqual(vinculo.vincular_pendentes()['vinculadas'], 1)
        c = Cotacao.objects.get(pk=cid)
        self.assertEqual((c.status, c.pedido_sga, c.vinculo_automatico, c.divergente), ('LANCADA', 9001, True, False))
        self.assertTrue(NotificacaoAgro.objects.filter(usuario=self.vend_user, tipo='LANCADA').exists())

        # Sino: lista só os meus e marca como lido.
        r = v.get('/comercialAgro/notificacoes/')
        self.assertEqual({n['tipo'] for n in r.data}, {'APROVADA', 'LANCADA'})
        self.assertEqual(v.post('/comercialAgro/notificacoes/marcar_como_lido/', {'notificacao_ids': 'todas'}, format='json').data['marcadas'], 2)
        self.assertEqual(self.cli(self.outro).get('/comercialAgro/notificacoes/').data, [])

    def test_varios_pedidos_ficam_para_o_interno_escolher(self, *_):
        from django.utils import timezone
        from . import vinculo
        p = Produtor.objects.create(nome='Boa Vista', cliente_sga=10, cadastro='CADASTRADO', origem='SGA')
        c = Cotacao.objects.create(produtor=p, vendedor=self.vend, produto_cod=1, produto_nome='x', volume_t=50,
                                   retirada=date(2027, 5, 1), preco=90, prazo_dias=0, status='CONFIRMADA',
                                   confirmada_em=timezone.now())
        cand = [{'numero': 1, 'volume_t': 30.0}, {'numero': 2, 'volume_t': 80.0}]
        with mock.patch('comercialAgro.erp_agro.pedidos_do_cliente', return_value=cand):
            self.assertEqual(vinculo.vincular_pendentes()['vinculadas'], 0)
        c.refresh_from_db()
        self.assertEqual((c.status, [x['numero'] for x in c.candidatos]), ('CONFIRMADA', [1, 2]))

    def test_recusa_exige_motivo_e_listas_por_papel(self, *_):
        p = Produtor.objects.create(nome='Boa Vista', cliente_sga=10, cadastro='CADASTRADO', origem='SGA')
        Cotacao.objects.create(produtor=p, vendedor=self.vend, produto_cod=1, produto_nome='x', volume_t=10,
                               retirada=date(2027, 5, 1), preco=90, prazo_dias=0)
        outro_v = VendedorAgro.objects.create(user=User.objects.create_user('julio'), repcods=[34])
        c2 = Cotacao.objects.create(produtor=p, vendedor=outro_v, produto_cod=1, produto_nome='x', volume_t=10,
                                    retirada=date(2027, 5, 1), preco=90, prazo_dias=0)
        self.assertEqual(len(self.cli(self.vend_user).get('/comercialAgro/cotacoes/').data), 1)
        self.assertEqual(len(self.cli(self.gestor).get('/comercialAgro/cotacoes/?modo=aprovacao').data), 2)
        r = self.cli(self.gestor).post(f'/comercialAgro/cotacoes/{c2.id}/decidir/', {'acao': 'recusar'})
        self.assertEqual(r.status_code, 400)

    def test_painel(self, *_):
        p = Produtor.objects.create(nome='A', coleta_oferecida=True)
        Contato.objects.create(produtor=p, vendedor=self.vend, data_hora='2026-11-19T10:00:00-03:00',
                               resultado='INTERESSADO', proximo_passo='Ligar', proximo_data=date(2026, 11, 20))
        with mock.patch('comercialAgro.erp_agro.pedidos', return_value=[]):
            r = self.cli(self.gestor).get('/comercialAgro/painel/?semana=2026-11-19')
        self.assertEqual((r.data['contatos'], r.data['coletas_solo'], r.data['prospects_novos']), (1, 1, 1))
        self.assertEqual(r.data['por_vendedor'][0], {'nome': 'Paulo', 'contatos': 1})
        self.assertEqual(self.cli(self.vend_user).get('/comercialAgro/painel/').status_code, 403)

    def test_cadastro_de_vendedor_mantem_o_grupo(self, *_):
        g = self.cli(self.gestor)
        r = g.post('/comercialAgro/vendedores/', {'user': self.outro.id, 'repcods': ['34', 34, 82], 'carteira': 'C1'}, format='json')
        self.assertEqual((r.status_code, r.data['repcods']), (201, [34, 82]))
        self.assertTrue(self.outro.groups.filter(name='agroVendedor').exists())
        g.patch(f"/comercialAgro/vendedores/{r.data['id']}/", {'ativo': False}, format='json')
        self.assertFalse(self.outro.groups.filter(name='agroVendedor').exists())
        r = g.post(f"/comercialAgro/vendedores/{r.data['id']}/meta/", {'ano': 2026, 'toneladas': '30000'})
        self.assertEqual(r.data['metas'][0]['toneladas'], '30000.0')


class VendedoresComissoesTests(TestCase):
    def test_casa_por_nome_e_email(self):
        from comissoes.models import Representante
        gestor = User.objects.create_user('lucas')
        gestor.groups.add(Group.objects.get_or_create(name='agroGestor')[0])
        u_email = User.objects.create_user('everton', email='everton@x.com')
        Representante.objects.create(nome='Everton Marques Dorneles', segmento='AGRO', email='EVERTON@x.com')
        Representante.objects.create(nome='Rodrigo Chaves Cruz', segmento='CC')
        sga = [{'cod': 82, 'nome': 'EVERTON MARQUES DORNELES', 'inativo': 'N'},
               {'cod': 38, 'nome': 'RODRIGO CHAVES CRUZ (FRONTEIRA)', 'inativo': 'N'},
               {'cod': 42, 'nome': 'RODRIGO CHAVES CRUZ (PLANALTO)', 'inativo': 'N'},
               {'cod': 9, 'nome': 'RODRIGO CHAVES CRUZ', 'inativo': 'S'}]
        c = APIClient()
        c.force_authenticate(gestor)
        with mock.patch('pedidosVenda.erp.representantes', return_value=sga):
            r = c.get('/comercialAgro/vendedores/comissoes/')
        ev, ro = r.data
        self.assertEqual((ev['nome'], ev['agro'], ev['user'], ev['repcods']), ('Everton Marques Dorneles', True, u_email.id, [82]))
        self.assertEqual((ro['agro'], ro['user'], ro['repcods']), (False, None, [38, 42]))


class CenarioMercadoTests(TestCase):
    def setUp(self):
        self.gestor = User.objects.create_user('lucas')
        self.gestor.groups.add(Group.objects.get_or_create(name='agroGestor')[0])
        self.vend = User.objects.create_user('paulo')
        VendedorAgro.objects.create(user=self.vend, repcods=[82])

    def cli(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def test_gestor_salva_e_vendedor_le(self):
        r = self.cli(self.vend).get('/comercialAgro/mercado/cenario/')
        self.assertEqual((r.status_code, r.data['t_ha'], r.data['ciclo_anos']), (200, 0.25, 4))
        novo = {'t_ha': 0.3, 'dose_t_ha': 2.5, 'ciclo_anos': 5, 'culturas': ['Soja', 'Milho'], 'sem_duplo': False, 'crescimento_pct': 12}
        self.assertEqual(self.cli(self.vend).put('/comercialAgro/mercado/cenario/', novo, format='json').status_code, 403)
        r = self.cli(self.gestor).put('/comercialAgro/mercado/cenario/', novo, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        r = self.cli(self.vend).get('/comercialAgro/mercado/cenario/')
        self.assertEqual((r.data['t_ha'], r.data['culturas'], r.data['sem_duplo'], r.data['atualizado_por']),
                         (0.3, ['Soja', 'Milho'], False, 'lucas'))

    def test_sem_tabela_usa_padrao(self):
        from django.db import DatabaseError
        with mock.patch('comercialAgro.models.CenarioMercado.atual', side_effect=DatabaseError('no such table')):
            r = self.cli(self.vend).get('/comercialAgro/mercado/cenario/')
        self.assertEqual((r.status_code, r.data['t_ha'], r.data['pendente']), (200, 0.25, True))

    def test_valida(self):
        r = self.cli(self.gestor).put('/comercialAgro/mercado/cenario/', {'t_ha': 'x', 'dose_t_ha': 2, 'ciclo_anos': 0,
                                                                          'culturas': ['Banana'], 'crescimento_pct': 10}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(set(r.data), {'t_ha', 'ciclo_anos', 'culturas'})


class ComprasClienteTests(TestCase):
    """Histórico completo de compras do cliente no cartão da Prospecção (07/12/2026)."""

    LINHAS = [
        {'pedido': 2, 'data': date(2026, 11, 30), 'filial': 0, 'vendedor': 'EVERTON ', 'produto': 'CALCARIO GRANEL',
         'unidade': 'TN', 'quantidade': 150, 'unitario': 115, 'valor': 17250, 'toneladas': 150, 'saldo_t': 149, 'agro': 1},
        {'pedido': 2, 'data': date(2026, 11, 30), 'filial': 0, 'vendedor': 'EVERTON', 'produto': 'ARGAMASSA',
         'unidade': 'SC', 'quantidade': 100, 'unitario': 20, 'valor': 2000, 'toneladas': 2, 'saldo_t': -1, 'agro': 0},
        {'pedido': 1, 'data': date(2024, 3, 1), 'filial': 0, 'vendedor': None, 'produto': 'CALCARIO GRANEL',
         'unidade': 'TN', 'quantidade': 500, 'unitario': 80, 'valor': 40000, 'toneladas': 500, 'saldo_t': 0, 'agro': 1},
    ]

    def test_resumo_por_ano_e_itens(self):
        from . import erp_agro
        with mock.patch.object(erp_agro.base, '_rows', return_value=self.LINHAS), \
                mock.patch.object(erp_agro.base, '_limpar', side_effect=lambda x: x):
            d = erp_agro.compras_cliente(73)
        self.assertEqual(len(d['itens']), 3)
        self.assertEqual(d['ultima_compra'], date(2026, 11, 30))
        self.assertEqual(d['primeira_compra'], date(2024, 3, 1))
        a26 = d['anos'][0]
        self.assertEqual((a26['ano'], a26['pedidos'], a26['toneladas'], a26['toneladas_agro']), (2026, 1, 152, 150))
        self.assertEqual(a26['valor_agro'], 17250)
        self.assertEqual(d['itens'][1]['saldo_t'], 0.0)  # saldo negativo do SGA vira zero
        self.assertEqual(d['itens'][0]['vendedor'], 'EVERTON')
        # sem a propriedade nas linhas (endereço do cadastro): local 0 e textos vazios
        self.assertEqual((d['itens'][0]['local_cod'], d['itens'][0]['local_nome']), (0, ''))

    def test_propriedade_de_entrega(self):
        from . import erp_agro
        linha = {**self.LINHAS[0], 'local_cod': 773, 'local_nome': ' BACARAÍ ', 'local_cidade': 'CRUZ ALTA-RS ', 'local_ie': '0341080160'}
        with mock.patch.object(erp_agro.base, '_rows', return_value=[linha]), \
                mock.patch.object(erp_agro.base, '_limpar', side_effect=lambda x: x):
            i = erp_agro.compras_cliente(18)['itens'][0]
        self.assertEqual((i['local_cod'], i['local_nome'], i['local_cidade'], i['local_ie']), (773, 'BACARAÍ', 'CRUZ ALTA-RS', '0341080160'))

    def test_saldo_antigo_nao_conta(self):
        from . import erp_agro
        antigo = [{**self.LINHAS[2], 'saldo_t': 300}]
        with mock.patch.object(erp_agro.base, '_rows', return_value=antigo), \
                mock.patch.object(erp_agro.base, '_limpar', side_effect=lambda x: x):
            self.assertEqual(erp_agro.compras_cliente(73)['itens'][0]['saldo_t'], 0.0)

    def test_rota_exige_cliente_do_sga(self):
        u = User.objects.create_user('gestor2')
        u.groups.add(Group.objects.get_or_create(name='agroGestor')[0])
        c = APIClient()
        c.force_authenticate(u)
        p = Produtor.objects.create(nome='Prospect')
        self.assertEqual(c.get(f'/comercialAgro/produtores/{p.id}/compras/').status_code, 400)
        p.cliente_sga = 73
        p.save()
        from . import erp_agro
        with mock.patch.object(erp_agro, 'compras_cliente', return_value={'itens': [], 'anos': []}) as f:
            r = c.get(f'/comercialAgro/produtores/{p.id}/compras/')
        self.assertEqual(r.status_code, 200, r.data)
        f.assert_called_once_with(73)


class VendasDetalheTests(SimpleTestCase):
    """08/12/2026: mês a mês × ano anterior (até o mesmo dia), principais clientes e produtos."""

    def _ped(self, n, cli, d, t):
        return {'pedido': n, 'cliente': cli, 'nome': f'C{cli}', 'data': d, 'toneladas': t, 'valor': t * 100,
                'saldo_t': 0.0, 'carregando': False}

    def test_detalhe(self):
        from . import erp_agro
        atual = [self._ped(1, 7, date(2026, 1, 10), 30), self._ped(2, 8, date(2026, 3, 5), 50), self._ped(3, 7, date(2026, 3, 9), 20)]
        anterior = [self._ped(9, 7, date(2025, 2, 1), 40), self._ped(10, 7, date(2025, 12, 20), 100)]

        def ped(reps, desde, ate):
            return anterior if desde.year == 2025 and ate.year == 2026 and desde.month == 1 and desde.day == 1 else (
                atual if desde == date(2026, 1, 1) else [])
        with mock.patch.object(erp_agro, 'pedidos', side_effect=ped), \
                mock.patch.object(erp_agro, 'vendas_por_produto', return_value=[]):
            d = erp_agro.vendas([1], 2026, date(2026, 12, 8), detalhe=True)
            simples = erp_agro.vendas([1], 2026, date(2026, 12, 8))
        self.assertEqual([m['toneladas'] for m in d['mensal']][:3], [30, 0, 70])
        self.assertEqual(d['mensal'][11]['anterior_t'], 100)
        self.assertEqual(d['anterior_periodo_t'], 40)   # 20/12/2025 fica fora (depois de 08/12)
        self.assertEqual(d['anterior_total_t'], 140)
        self.assertEqual([(c['cliente'], c['toneladas'], c['pedidos']) for c in d['clientes']], [(7, 50, 2), (8, 50, 1)])
        self.assertNotIn('mensal', simples)


class CarregadoTests(SimpleTestCase):
    """14/12/2026: carregado pelas notas, regras do BI, filtrado pelos REPCOD do vendedor."""

    def _df(self):
        import pandas as pd
        from biComercial import comercial as bi
        nat_ok, nat_fora = bi.NATUREZAS_PADRAO[5], 'Remessa Para Conserto (5.915)'
        linhas = [  # (data, natureza, rep, segmento, t, valor, fat, carr, nfcod)
            ('2026-02-10', nat_ok, 34, 'Agronegocio', 100.0, 9000.0, True, True, 1),
            ('2026-02-11', nat_ok, 34, 'Construcao Civil', 10.0, 2000.0, True, True, 2),
            ('2026-03-01', nat_ok, 34, 'Agronegocio', 50.0, 4500.0, False, True, 3),     # só carregamento
            ('2026-03-02', nat_fora, 34, 'Agronegocio', 999.0, 1.0, True, True, 4),      # natureza fora do BI
            ('2026-03-03', nat_ok, 77, 'Agronegocio', 500.0, 1.0, True, True, 5),        # outro representante
            ('2026-04-01', nat_ok, 34, 'Agronegocio', 7.0, 700.0, True, False, 6),       # faturou, não carregou
        ]
        return pd.DataFrame([{'DATA': pd.Timestamp(d), 'NATUREZA': n, 'REP_COD': r, 'SEGMENTO': s, 'TN': t,
                              'VALOR': v, 'FAT': f, 'CARR': c, 'NFCOD': nf, 'TIPO_NF': 'S', 'MES': d[:7], 'QTD': t,
                              'REPRESENTANTE': f'REP {r}', 'CLIENTE': f'CLI {nf}', 'FILIAL': 'MATRIZ', 'REGIAO': '',
                              'GRUPO_GESTAO': 'CALCARIO', 'PRODUTO': 'Calcario', 'UNIDADE': 'TN', 'NATUREZA_': n}
                             for d, n, r, s, t, v, f, c, nf in linhas])

    def test_soma_como_o_bi(self):
        from . import erp_agro
        with mock.patch('biComercial.comercial.ler_faturamento', return_value=self._df()):
            r = erp_agro.carregado([34], 2026, date(2026, 12, 14))
        self.assertEqual(r['toneladas'], 160.0)
        self.assertEqual(r['agro_t'], 150.0)
        self.assertEqual(r['notas'], 3)
        self.assertEqual(r['notas_agro'], 2)
        self.assertEqual(r['valor'], 16200.0)
        self.assertEqual(r['valor_agro'], 14200.0)   # só o segmento Agronegócio, como a linha da tabela do BI   # todas as notas do rep nas naturezas do BI, como "Vendas realizadas"
        self.assertEqual(r['mensal'][1]['toneladas'], 110.0)
        self.assertEqual(r['mensal'][2]['toneladas'], 50.0)
        # painel "como o BI": só o segmento Agronegócio, pela mesma montar() do BI
        self.assertEqual(r['bi']['totais']['valor'], 14200.0)
        self.assertEqual(r['bi']['totais']['carregamento_t'], 150.0)
        self.assertEqual(r['bi']['totais']['faturamento'], 9700.0)
        self.assertEqual(r['bi']['meses'], ['2026-02', '2026-03', '2026-04'])
        self.assertEqual({v['cliente'] for v in r['bi']['vendas']}, {'CLI 1', 'CLI 3', 'CLI 6'})

    def test_sem_codigo_nao_le_o_sga(self):
        from . import erp_agro
        with mock.patch('biComercial.comercial.ler_faturamento') as ler:
            r = erp_agro.carregado([], 2026, date(2026, 12, 14))
        ler.assert_not_called()
        self.assertEqual(r['toneladas'], 0.0)

    def test_toda_a_equipe_soma_todos_os_representantes(self):
        from . import erp_agro
        with mock.patch('biComercial.comercial.ler_faturamento', return_value=self._df()):
            r = erp_agro.carregado(None, 2026, date(2026, 12, 14))
        self.assertEqual(r['toneladas'], 660.0)     # o rep 77 entra
        self.assertEqual(r['valor_agro'], 14201.0)

    def test_pedidos_sem_filtro_de_representante(self):
        from . import erp_agro
        from django.core.cache import cache
        cache.clear()
        with mock.patch('pedidosVenda.erp._rows', return_value=[]) as rows:
            erp_agro.pedidos(None, date(2026, 1, 1), date(2027, 1, 1))
            self.assertNotIn('PEDREP IN', rows.call_args[0][0])
            erp_agro.pedidos([34], date(2026, 1, 1), date(2027, 1, 1))
            self.assertIn('PEDREP IN (34)', rows.call_args[0][0])


class PrecoPadrao90Tests(SimpleTestCase):
    """16/12/2026: preço padrão da cotação = R$ 90/t; o preço próprio do cliente continua."""

    def test_produtos(self):
        from comercialAgro import erp_agro
        cat = [{'cod': 1, 'descricao': 'CALCARIO GRANEL', 'unidade': 'TN', 'grupo_cod': next(iter(regras.GRUPOS_AGRO)),
                'preco_tabela': 95, 'preco_cliente': False},
               {'cod': 2, 'descricao': 'CALCARIO FILLER', 'unidade': 'TN', 'grupo_cod': next(iter(regras.GRUPOS_AGRO)),
                'preco_tabela': 88, 'preco_cliente': True}]
        with mock.patch.object(erp_agro.base, 'catalogo', return_value=cat), mock.patch.object(erp_agro, '_sem_tabela', return_value=[]):
            out = {p['cod']: (p['preco_padrao'], p['preco_sga']) for p in erp_agro.produtos(0, 5)}
        self.assertEqual(out, {1: (90.0, 95.0), 2: (88.0, 88.0)})


@mock.patch('comercialAgro.geo.car_no_ponto', return_value={'codigo': 'RS-123-ABC'})
class VisitaOfflineTests(TestCase):
    """16/12/2026: visita guardada no celular sem internet e enviada depois."""

    def setUp(self):
        self.u = User.objects.create_user('paulo')
        self.v = VendedorAgro.objects.create(user=self.u, repcods=[82])
        self.c = APIClient()
        self.c.force_authenticate(self.u)

    def _visita(self, **extra):
        return {'id_offline': 'v-1', 'contato': {
            'tipo': 'VISITA', 'data_hora': '2026-12-16T08:30:00-03:00', 'latitude': '-28.640000', 'longitude': '-53.600000',
            'resultado': 'RELACIONAMENTO', 'proximo_passo': 'Voltar com laudo', 'proximo_data': '2026-12-30',
            'observacao': 'Sem sinal na lavoura'}, **extra}

    def test_prospect_novo_com_car_e_reenvio_sem_duplicar(self, car):
        corpo = self._visita(novo={'id_offline': 'p-1', 'nome': 'João da Coxilha', 'municipio': 'Cruz Alta'},
                             perfil={'area_ha': '320', 'culturas': ['Soja']})
        r = self.c.post('/comercialAgro/contatos/offline/', corpo, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(r.data['produtor']['car_codigo'], 'RS-123-ABC')
        p = Produtor.objects.get(nome='João da Coxilha')
        self.assertEqual((p.area_ha, p.culturas, p.vendedor, p.cadastro), (Decimal('320.0'), ['Soja'], self.v, 'PROSPECT'))
        c = Contato.objects.get()
        self.assertEqual((c.autor, str(c.latitude), c.data_hora.day), (self.u, '-28.640000', 16))
        # 2º envio do mesmo id: devolve a mesma visita
        r2 = self.c.post('/comercialAgro/contatos/offline/', corpo, format='json')
        self.assertEqual((r2.status_code, r2.data['ja_enviada']), (200, True))
        self.assertEqual(Contato.objects.count(), 1)
        # outra visita offline ao mesmo prospect novo: mesmo produtor
        r3 = self.c.post('/comercialAgro/contatos/offline/', {**corpo, 'id_offline': 'v-2'}, format='json')
        self.assertEqual(r3.status_code, 201)
        self.assertEqual(Produtor.objects.count(), 1)

    def test_erro_de_regra_nao_deixa_produtor_pela_metade(self, car):
        corpo = self._visita(novo={'id_offline': 'p-9', 'nome': 'Sem passo'})
        corpo['contato']['proximo_passo'] = ''
        r = self.c.post('/comercialAgro/contatos/offline/', corpo, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Produtor.objects.exists())

    def test_cliente_do_sga_e_carteira(self, car):
        with mock.patch('comercialAgro.erp_agro.cliente', return_value={
                'cod': 77, 'nome': 'Fazenda X', 'fantasia': '', 'documento': '1', 'cidade': 'CRUZ ALTA - RS', 'celular': ''}):
            r = self.c.post('/comercialAgro/contatos/offline/', self._visita(cliente_sga=77), format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(Produtor.objects.get().cliente_sga, 77)
        with mock.patch('comercialAgro.erp_agro.carteira_offline', return_value=[{'cod': 77, 'nome': 'Fazenda X'}, {'cod': 78, 'nome': 'Y'}]):
            r = self.c.get('/comercialAgro/produtores/offline/')
        self.assertEqual(len(r.data['produtores']), 1)
        self.assertEqual([c['produtor'] for c in r.data['sga']], [Produtor.objects.get().id, None])

    def test_sga_fora_volta_503(self, car):
        with mock.patch('comercialAgro.erp_agro.cliente', side_effect=OSError('timeout')):
            r = self.c.post('/comercialAgro/contatos/offline/', self._visita(cliente_sga=77), format='json')
        self.assertEqual(r.status_code, 503)
        self.assertFalse(Contato.objects.exists())


class ImoveisDoProdutorTests(TestCase):
    """22/12/2026: cliente com várias propriedades — vários imóveis do CAR no mesmo produtor."""

    def setUp(self):
        from .models import ImovelCar
        self.u = User.objects.create_user('paulo')
        VendedorAgro.objects.create(user=self.u, repcods=[82])
        self.c = APIClient()
        self.c.force_authenticate(self.u)
        geo = {'type': 'MultiPolygon', 'coordinates': [[[[-53.6, -28.6], [-53.5, -28.6], [-53.5, -28.5], [-53.6, -28.6]]]]}
        for cod, ibge in (('RS-1-A', 4306106), ('RS-1-B', 4306106), ('RS-2-C', 4302808)):
            ImovelCar.objects.create(codigo=cod, municipio_ibge=ibge, municipio='X', area_ha=300, latitude=-28.6, longitude=-53.6, geometria=geo)
        self.p = Produtor.objects.create(nome='João', car_codigo='RS-1-A', vendedor=VendedorAgro.objects.get())

    def test_principal_entra_na_lista_e_liga_mais(self):
        from .models import ImovelProdutor
        self.assertEqual(list(ImovelProdutor.objects.values_list('codigo', flat=True)), ['RS-1-A'])
        r = self.c.post(f'/comercialAgro/produtores/{self.p.id}/imoveis/', {'codigo': 'RS-2-C'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual([i['codigo'] for i in r.data['imoveis']], ['RS-1-A', 'RS-2-C'])
        self.assertIn('geometria', r.data['imoveis'][0])
        # visita em outra fazenda troca o principal, mas as antigas continuam
        self.p.car_codigo = 'RS-1-B'
        self.p.save()
        r = self.c.get(f'/comercialAgro/produtores/{self.p.id}/imoveis/')
        self.assertEqual((r.data['principal'], len(r.data['imoveis'])), ('RS-1-B', 3))
        # 29/12/2026: a fazenda pode ter vários clientes (família) — ligar outro não tira o João
        outro = Produtor.objects.create(nome='Maria', vendedor=VendedorAgro.objects.get())
        self.c.post(f'/comercialAgro/produtores/{outro.id}/imoveis/', {'codigo': 'RS-1-A'}, format='json')
        self.c.post(f'/comercialAgro/produtores/{outro.id}/imoveis/', {'codigo': 'RS-1-A'}, format='json')  # repetido não duplica
        self.assertEqual(sorted(ImovelProdutor.objects.filter(codigo='RS-1-A').values_list('produtor__nome', flat=True)), ['João', 'Maria'])
        # desligar o principal promove o próximo
        r = self.c.post(f'/comercialAgro/produtores/{self.p.id}/imoveis/', {'codigo': 'RS-1-B', 'remover': True}, format='json')
        self.p.refresh_from_db()
        self.assertEqual((self.p.car_codigo, [i['codigo'] for i in r.data['imoveis']]), ('RS-1-A', ['RS-1-A', 'RS-2-C']))


class ImovelVariosClientesTests(TestCase):
    """29/12/2026: família com cadastros separados comprando para a mesma fazenda."""

    def test_prospeccao_lista_todos_e_situacao_do_melhor(self):
        from datetime import timedelta as td
        from unittest import mock
        from django.utils import timezone as tz
        from .models import BuscaCarMunicipio, ImovelCar
        u = User.objects.create_user('paulo')
        v = VendedorAgro.objects.create(user=u, repcods=[82])
        c = APIClient(); c.force_authenticate(u)
        geo = {'type': 'MultiPolygon', 'coordinates': [[[[-53.6, -28.6], [-53.5, -28.6], [-53.5, -28.5], [-53.6, -28.6]]]]}
        ImovelCar.objects.create(codigo='RS-9-F', municipio_ibge=4306106, municipio='X', area_ha=300, latitude=-28.6, longitude=-53.6, geometria=geo)
        BuscaCarMunicipio.objects.create(municipio_ibge=4306106, area_minima=5, total=1)
        pai = Produtor.objects.create(nome='Pai', car_codigo='RS-9-F', vendedor=v, cliente_sga=10)
        filho = Produtor.objects.create(nome='Filho', vendedor=v, cliente_sga=11)
        c.post(f'/comercialAgro/produtores/{filho.id}/imoveis/', {'codigo': 'RS-9-F'}, format='json')
        hoje = tz.localdate()
        with mock.patch('comercialAgro.views.erp_agro.ultimas_compras', return_value={10: hoje - td(days=900), 11: hoje - td(days=20)}), \
             mock.patch('comercialAgro.views.geo.mapa_lavoura', return_value=None):
            r = c.get('/comercialAgro/prospeccao/', {'municipio': 4306106, 'min_ha': 5})
        self.assertEqual(r.status_code, 200, r.data)
        im = r.data['imoveis'][0]
        self.assertEqual(im['situacao'], 'cliente')          # o filho comprou há 20 dias
        self.assertEqual(im['produtor']['nome'], 'Filho')     # o melhor vem primeiro
        self.assertEqual([p['nome'] for p in im['produtores']], ['Filho', 'Pai'])
        self.assertEqual(im['produtores'][1]['situacao'], 'ex_cliente')


class PedidosAcompanhamentoTests(TestCase):
    """23/12/2026 — aba Pedidos (acompanhamento pedido a pedido do SGA)."""

    LINHA = {'pedido': 140687, 'data': date(2026, 12, 18), 'sit': 0, 'bloq': 'N', 'repcod': 82, 'vendedor': 'PAULO',
             'cliente': 15843, 'nome': 'JORGE', 'fantasia': 'LAERTON', 'documento': '1', 'cidade_cliente': 'INDEPENDENCIA-RS',
             'local_cod': 0, 'local_nome': 'VL SAO MIGUEL', 'local_cidade': 'INDEPENDENCIA-RS', 'prazo_texto': '30', 'obs': None,
             'resp_frete': 1, 'seq': 1, 'produto': 4, 'descricao': 'CALCARIO AGRICOLA DB - BIG BAG', 'unidade': 'TN',
             'toneladas': 40, 'valor': 4600, 'saldo_t': 0.5, 'carregado_t': 39.5, 'cancelado_t': 0, 'preco_t': 115,
             'tabela': 'N', 'dif_tabela': -8}

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.vend_user = User.objects.create_user('paulo')
        VendedorAgro.objects.create(user=self.vend_user, carteira='C2', repcods=[82])

    def _rows(self, linhas, notas):
        def f(sql, **_):
            return [dict(n) for n in notas] if 'FROM NOTAFISCAL' in sql else [dict(l) for l in linhas]
        return f

    def test_status_residuo_e_notas(self):
        from . import erp_agro
        cancel = {**self.LINHA, 'pedido': 2, 'sit': 2, 'saldo_t': 40, 'carregado_t': 0}
        aberto = {**self.LINHA, 'pedido': 3, 'saldo_t': 40, 'carregado_t': 0}
        nota = {'pedido': 140687, 'cod': 9, 'num': 807723, 'sit': 1, 'emitida': date(2026, 12, 22), 'criado': date(2026, 12, 22),
                'placa': 'JBS-2J91', 'motorista': 'JAIRO', 'peso': 39.5, 'total': 4542.5,
                'natureza': 'SIMPLES FATURAMENTO', 'flag': 'SN' + 'N' * 30, 'nop': 5}
        carreg = {**nota, 'pedido': 3, 'num': -900, 'sit': 0}
        with mock.patch('pedidosVenda.erp._rows', side_effect=self._rows([self.LINHA, cancel, aberto], [nota, carreg])):
            r = {p['pedido']: p for p in erp_agro.acompanhamento_pedidos([82], date(2026, 12, 1), date(2026, 12, 24), hoje=date(2026, 12, 23))}
        self.assertEqual(r[140687]['status'], 'parcial')
        self.assertTrue(r[140687]['residuo'])
        self.assertEqual(r[140687]['notas'][0]['num'], 807723)
        self.assertTrue(r[140687]['notas'][0]['faturamento'])
        self.assertTrue(r[140687]['venda_futura'])    # Simples Faturamento: faturou sem carregar
        self.assertEqual(r[140687]['prazo'], 30)
        self.assertEqual(r[2]['status'], 'cancelado')
        self.assertEqual(r[2]['saldo_t'], 0)          # cancelado não tem saldo a carregar
        self.assertEqual(r[3]['status'], 'carregando')
        self.assertEqual(r[3]['carregamentos_pendentes'][0]['num'], 900)

    def test_abertos_so_com_saldo(self):
        from . import erp_agro
        feito = {**self.LINHA, 'pedido': 5, 'saldo_t': 0, 'carregado_t': 40}
        with mock.patch('pedidosVenda.erp._rows', side_effect=self._rows([self.LINHA, feito], [])):
            r = erp_agro.acompanhamento_pedidos([82], None, None, abertos=True, hoje=date(2026, 12, 23))
        self.assertEqual([p['pedido'] for p in r], [140687])

    def test_view_liga_cotacao_e_valida_periodo(self):
        p = Produtor.objects.create(nome='Jorge')
        vend = VendedorAgro.objects.get(user=self.vend_user)
        Cotacao.objects.create(produtor=p, vendedor=vend, produto_cod=4, produto_nome='x', volume_t=40, preco=115,
                               retirada=date(2026, 12, 1), prazo_dias=30, status='LANCADA', pedido_sga=140687)
        c = APIClient(); c.force_authenticate(self.vend_user)
        with mock.patch('comercialAgro.erp_agro.acompanhamento_pedidos', return_value=[{'pedido': 140687, 'status': 'aberto'}]) as m:
            r = c.get('/comercialAgro/pedidos/?inicio=2026-12-01&fim=2026-12-23')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['pedidos'][0]['cotacao']['pedido_sga'], 140687)
        self.assertEqual(m.call_args.args[0], [82])   # vendedor vê só os códigos dele
        self.assertEqual(c.get('/comercialAgro/pedidos/?inicio=2026-13-01').status_code, 400)

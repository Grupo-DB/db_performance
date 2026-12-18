from datetime import date, datetime
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient

from . import erp, views
from .models import AcompanhamentoOC


def _linha(**kw):
    base = dict(oc=145000, emitida=datetime(2026, 12, 16, 10, 11), ps='P', aprov=1, fil=3, comprador='JONATAN',
                fornecedor='CAL CORADASSI LTDA', fantasia='********', cnpj='14.101.044/0001-12', cidade='ALMIRANTE TAMANDARE',
                uf='PR', cond_pag='45 dias Direto', obs_sga='repor estoque\n\r\n\rate 18/12\n\r', total=26656.0,
                data_ped=datetime(2026, 12, 16), prent=0, n_itens=1, prent_item=5, base_s=0, base_p=26656.0,
                eqp=None, n_eqp=0, cc=None, req=None, primeiro='CAL VIRGEM', eqp_nome='VEC-CS-07 - CAMINHAO PIPA',
                cc_nome='', solicitante='', rec_s=0, rec_p=8092.0, nfs='16513,16513', nfs_pend=None)
    base.update(kw)
    return base


class ErpTests(TestCase):
    def test_monta_ordem(self):
        o = erp._ordem(_linha())
        self.assertEqual(o['tipo'], 'Item')
        self.assertEqual(o['pct_recebido'], 30)
        self.assertEqual(o['nfs'], ['16513'])
        self.assertEqual(o['previsao'], '2026-12-21')
        self.assertEqual(o['fantasia'], '')
        self.assertEqual(o['cidade'], 'Almirante Tamandare/PR')
        self.assertEqual(o['obs_sga'], 'repor estoque\nate 18/12')
        self.assertEqual((o['tag'], o['equipamento']), ('VEC-CS-07', 'CAMINHAO PIPA'))

    def test_servico_usa_valor_e_recebido_total(self):
        o = erp._ordem(_linha(ps='S', base_s=850.0, base_p=1.0, rec_s=850.0, rec_p=0))
        self.assertEqual((o['tipo'], o['pct_recebido'], o['recebido']), ('Serviço', 100, 850.0))

    def test_sem_prazo_sem_previsao(self):
        self.assertIsNone(erp._ordem(_linha(prent_item=0, prent=0))['previsao'])
        self.assertEqual(erp._ordem(_linha(prent_item=0, prent=10))['previsao'], '2026-12-26')

    def test_periodo(self):
        hoje = date(2026, 12, 17)
        self.assertEqual(views.periodo({}, hoje), (date(2026, 12, 1), hoje))
        self.assertEqual(views.periodo({'inicio': '2026-12-10', 'fim': '2026-12-01'}, hoje), (date(2026, 12, 1), date(2026, 12, 10)))
        ini, fim = views.periodo({'inicio': '2020-01-01', 'fim': '2026-12-17'}, hoje)
        self.assertEqual((fim - ini).days, views.MAX_DIAS)


class AprovacaoTests(TestCase):
    """18/12/2026: alçadas do SGA (APROVACAO/APROVADOR)."""

    def test_resumo_conta_por_regra_e_tira_master(self):
        o = erp._ordem(_linha(aprov=0))
        linhas = [
            {'oc': o['oc'], 'id': 1, 'sit': 'A', 'nome': None},
            {'oc': o['oc'], 'id': 2, 'sit': 'P', 'nome': 'RYAN'},
            {'oc': o['oc'], 'id': 2, 'sit': 'P', 'nome': 'APROVADOR MASTER'},
            {'oc': o['oc'], 'id': 3, 'sit': 'E', 'nome': None},
        ]
        erp._resumir_aprovacao([o], linhas)
        self.assertEqual((o['aprov_feitas'], o['aprov_regras'], o['aprov_faltam']), (1, 3, ['RYAN']))

    def test_aprovada_nao_lista_falta(self):
        o = erp._ordem(_linha(aprov=1))
        erp._resumir_aprovacao([o], [{'oc': o['oc'], 'id': 1, 'sit': 'P', 'nome': 'RYAN'}])
        self.assertEqual(o['aprov_faltam'], [])

    def test_regra_decidida_quem_sobrou_nao_e_falta(self):
        linhas = [{'id': 9, 'sit': 'A', 'pend_em': None, 'regra': '104 - Pesadas', 'mult': 1, 'seq': 1,
                   'sit_pessoa': 'A', 'quando': None, 'obs': '', 'nome': 'BRUNO'},
                  {'id': 9, 'sit': 'A', 'pend_em': None, 'regra': '104 - Pesadas', 'mult': 1, 'seq': 1,
                   'sit_pessoa': 'P', 'quando': None, 'obs': None, 'nome': 'APROVADOR MASTER'}]
        with mock.patch.object(erp, '_rows', return_value=linhas):
            r = erp.aprovacoes(1)
        self.assertEqual([p['situacao_nome'] for p in r[0]['pessoas']], ['Aprovou', 'Não precisou'])


class ViewTests(TestCase):
    def setUp(self):
        self.c = APIClient()
        self.comprador = User.objects.create_user('ari', password='x')
        self.comprador.groups.add(Group.objects.get_or_create(name='comprasComprador')[0])
        self.leitor = User.objects.create_user('cli', password='x')
        self.leitor.groups.add(Group.objects.get_or_create(name='comprasClientes')[0])
        self.outro = User.objects.create_user('zé', password='x')

    @mock.patch.object(erp, 'ordens', return_value=[erp._ordem(_linha())])
    def test_lista_junta_acompanhamento(self, _):
        AcompanhamentoOC.objects.create(oc=145000, pagamento='BOLETO 28 DD', observacao='ok')
        self.c.force_authenticate(self.comprador)
        r = self.c.get('/poscompra/ordens/?inicio=2026-12-01&fim=2026-12-17')
        self.assertEqual(r.status_code, 200)
        o = r.data['ordens'][0]
        self.assertEqual((o['pagamento'], o['observacao']), ('BOLETO 28 DD', 'ok'))
        self.assertEqual(r.data['compradores'], ['JONATAN'])
        self.assertTrue(r.data['pode_editar'])

    def test_sem_grupo_nao_ve(self):
        self.c.force_authenticate(self.outro)
        self.assertEqual(self.c.get('/poscompra/ordens/').status_code, 403)

    def test_grava_so_o_que_veio(self):
        self.c.force_authenticate(self.comprador)
        r = self.c.put('/poscompra/ordens/145000/acompanhamento/', {'pagamento': ' PIX '}, format='json')
        self.assertEqual(r.status_code, 200)
        self.c.put('/poscompra/ordens/145000/acompanhamento/', {'observacao': 'chegou metade'}, format='json')
        a = AcompanhamentoOC.objects.get(oc=145000)
        self.assertEqual((a.pagamento, a.observacao, a.atualizado_por), ('PIX', 'chegou metade', self.comprador))

    def test_leitor_nao_edita(self):
        self.c.force_authenticate(self.leitor)
        r = self.c.put('/poscompra/ordens/145000/acompanhamento/', {'pagamento': 'PIX'}, format='json')
        self.assertEqual(r.status_code, 403)

    @mock.patch.object(erp, 'ordem', return_value=None)
    def test_ordem_inexistente(self, _):
        self.c.force_authenticate(self.comprador)
        self.assertEqual(self.c.get('/poscompra/ordens/1/').status_code, 404)

    @mock.patch.object(erp, 'ordens', return_value=[erp._ordem(_linha())])
    def test_previsao_personalizada(self, _):
        """18/12/2026: previsão editável; vazia volta à do SGA."""
        self.c.force_authenticate(self.comprador)
        url = '/poscompra/ordens/145000/acompanhamento/'
        r = self.c.put(url, {'previsao': '2027-01-05'}, format='json')
        self.assertEqual((r.status_code, r.data['previsao_manual']), (200, '2027-01-05'))
        o = self.c.get('/poscompra/ordens/?inicio=2026-12-01&fim=2026-12-17').data['ordens'][0]
        self.assertEqual((o['previsao'], o['previsao_sga'], o['previsao_manual']), ('2027-01-05', '2026-12-21', '2027-01-05'))
        self.assertEqual(self.c.put(url, {'previsao': '05/01/2027'}, format='json').status_code, 400)
        self.c.put(url, {'previsao': ''}, format='json')
        o = self.c.get('/poscompra/ordens/?inicio=2026-12-01&fim=2026-12-17').data['ordens'][0]
        self.assertEqual((o['previsao'], o['previsao_manual']), ('2026-12-21', None))
        self.assertEqual(AcompanhamentoOC.objects.get(oc=145000).pagamento, '')


class IntegracaoAlmoxTests(TestCase):
    """18/12/2026: previsão/observação do Pós Compra nas compras do Estoque Mínimo e Itens Críticos."""

    def test_aplica_na_compra_com_ordem(self):
        from . import integracao
        AcompanhamentoOC.objects.create(oc=144067, observacao='fornecedor confirmou', pagamento='PIX',
                                        previsao_manual=date(2026, 12, 10))
        dados = {'itens': [{'codigo': 28149, 'compras': [
            {'requisicao': 76625, 'etapa': 'ordem', 'ordem': 144067, 'previsao': None, 'atrasada': False, 'detalhe': ''},
            {'requisicao': 76700, 'etapa': 'requisicao', 'ordem': None, 'previsao': None, 'atrasada': False, 'detalhe': ''},
        ]}]}
        integracao.aplicar(dados, hoje=date(2026, 12, 18))
        c, r = dados['itens'][0]['compras']
        self.assertEqual((c['previsao'], c['previsao_sga'], c['previsao_manager'], c['atrasada'], c['detalhe']),
                         ('2026-12-10', None, True, True, 'entrega atrasada'))
        self.assertEqual((c['obs_oc'], c['pagamento_oc']), ('fornecedor confirmou', 'PIX'))
        self.assertNotIn('obs_oc', r)

    def test_sem_acompanhamento_mantem_o_sga(self):
        from . import integracao
        dados = [{'compras': [{'requisicao': 1, 'etapa': 'ordem', 'ordem': 9, 'previsao': '2026-12-01',
                               'atrasada': True, 'detalhe': 'entrega parcial, entrega atrasada'}]}]
        integracao.aplicar(dados, hoje=date(2026, 12, 18))
        c = dados[0]['compras'][0]
        self.assertEqual((c['previsao'], c['previsao_sga'], c['previsao_manager'], c['atrasada'], c['obs_oc']),
                         ('2026-12-01', '2026-12-01', False, True, ''))

    def test_previsao_manager_tira_o_atraso(self):
        from . import integracao
        AcompanhamentoOC.objects.create(oc=9, previsao_manual=date(2026, 12, 30))
        dados = {'compras': [{'requisicao': 1, 'etapa': 'ordem', 'ordem': 9, 'previsao': '2026-12-01',
                              'atrasada': True, 'detalhe': 'entrega parcial, entrega atrasada'}]}
        integracao.aplicar(dados, hoje=date(2026, 12, 18))
        c = dados['compras'][0]
        self.assertEqual((c['previsao'], c['atrasada'], c['detalhe']), ('2026-12-30', False, 'entrega parcial'))


class ConsertoTests(TestCase):
    """18/12/2026: material enviado para conserto."""

    def setUp(self):
        self.u = User.objects.create_user('comp', password='x')
        self.u.groups.add(Group.objects.create(name='comprasComprador'))
        self.leitor = User.objects.create_user('leitor', password='x')
        self.leitor.groups.add(Group.objects.create(name='comprasClientes'))
        self.c = APIClient()
        self.c.force_authenticate(self.u)
        p = mock.patch.object(erp, 'ordens_existentes', side_effect=lambda ocs: {
            o: {'fornecedor': 'HIDRAUSUL', 'comprador': 'JESSE'} for o in ocs if o == 145137})
        p.start()
        self.addCleanup(p.stop)

    def test_inclui_edita_recebe_e_exclui(self):
        r = self.c.post('/poscompra/consertos/', {'codigo': '28149', 'nome': 'MOTOR 15CV', 'fornecedor': 'REBOB OESTE',
                                                   'data_envio': '2026-12-05', 'previsao': '2026-12-20', 'oc': '145137'},
                        format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.json()['situacao'], r.json()['oc_ok']), ('enviado', True))
        pk = r.json()['id']
        r = self.c.patch(f'/poscompra/consertos/{pk}/', {'situacao': 'servico', 'oc': '99'}, format='json')
        self.assertEqual((r.json()['situacao_nome'], r.json()['oc'], r.json()['oc_ok']), ('Realizando serviço', 99, False))
        r = self.c.patch(f'/poscompra/consertos/{pk}/', {'situacao': 'recebido'}, format='json')
        self.assertEqual(r.json()['recebido_em'], date.today().isoformat())
        self.assertEqual(self.c.get('/poscompra/consertos/').json()['itens'], [])
        self.assertEqual(len(self.c.get('/poscompra/consertos/?todos=1').json()['itens']), 1)
        self.assertEqual(self.c.delete(f'/poscompra/consertos/{pk}/').status_code, 204)

    def test_validacoes(self):
        self.assertEqual(self.c.post('/poscompra/consertos/', {'fornecedor': 'X'}, format='json').status_code, 400)
        self.assertEqual(self.c.post('/poscompra/consertos/', {'nome': 'A', 'previsao': '20/12/26'}, format='json').status_code, 400)
        self.assertEqual(self.c.post('/poscompra/consertos/', {'nome': 'A', 'situacao': 'xx'}, format='json').status_code, 400)
        r = self.c.post('/poscompra/consertos/', {'codigo': 'P-1'}, format='json')
        self.assertEqual((r.status_code, r.json()['nome']), (201, 'P-1'))

    def test_leitor_nao_altera(self):
        c = APIClient()
        c.force_authenticate(self.leitor)
        self.assertEqual(c.get('/poscompra/consertos/').status_code, 200)
        self.assertEqual(c.post('/poscompra/consertos/', {'nome': 'A'}, format='json').status_code, 403)

    def test_sga_fora_nao_derruba_lista(self):
        self.c.post('/poscompra/consertos/', {'nome': 'A', 'oc': '145137'}, format='json')
        with mock.patch.object(erp, 'ordens_existentes', side_effect=erp.ErpIndisponivel('x')):
            r = self.c.get('/poscompra/consertos/').json()
        self.assertEqual((r['sga_ok'], r['itens'][0]['oc_ok']), (False, None))

    def test_conferir_oc(self):
        self.assertEqual(self.c.get('/poscompra/conferir-oc/?oc=145137').json()['fornecedor'], 'HIDRAUSUL')
        self.assertFalse(self.c.get('/poscompra/conferir-oc/?oc=1').json()['existe'])

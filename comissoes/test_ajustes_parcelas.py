"""Ajustes manuais no Vendas e Parcelas (22/12/2026).

    venv/bin/python manage.py test comissoes.test_ajustes_parcelas --settings=db_performance.test_settings
"""
import copy
import datetime as dt

from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient

from comercialAgro.models import AjusteParcelaComissao
from comissoes import ajustes_parcelas as aj


def _linha(item, valor, recebida=True, **kw):
    l = {'parcela': '1/1', 'nota_fiscal': 100 + item, 'data_emissao': '01/12/2026', 'descricao': 'CALCARIO',
         'quantidade': 10.0, 'unitario': valor / 10, 'valor_parcela': valor, 'devolvido': 0.0, 'vencimento': '20/12/2026',
         'titulo': 9, 'item': item, 'parcela_num': 1, 'rep_sga': None, 'valor': valor, 'parcial': False,
         'chave': aj.chave_linha(item, 1, recebida)}
    if recebida:
        l.update(rec_dinheiro=valor, rec_compensacao=0.0, rec_adiantamento=0.0, rec_outros=0.0, data_recebimento='10/12/2026')
    else:
        l['vencida'] = False
    l.update(kw)
    return l


def _reps():
    return [{'representante': 'ZE', 'master': 'M', 'venda_direta': False, 'clientes': [
        {'codigo': 1, 'nome': 'CLIENTE A', 'recebidas': [_linha(1, 1000.0), _linha(2, 500.0)], 'abertas': [_linha(3, 300.0, False)],
         'total_recebido': 1500.0, 'total_aberto': 300.0}],
        'taxa': 5.0, 'estorno_devolucao': 0.0, 'total_recebido': 1500.0, 'total_aberto': 300.0, 'total_vencido': 0.0,
        'comissao': 75.0, 'comissao_recebido': 75.0, 'rec_dinheiro': 1500.0, 'rec_compensacao': 0.0,
        'rec_adiantamento': 0.0, 'rec_outros': 0.0, 'qtd_clientes': 1, 'qtd_notas': 3,
        'qtd_parcelas_recebidas': 2, 'qtd_parcelas_abertas': 1}]


def _aplicar(reps, **kw):
    args = dict(data_inicio='2026-12-01', data_fim='2026-12-31', base='recebimento', situacao='todas', filtro_rep='',
                taxa=5.0, venda_direta='VENDA DIRETA (MASTER)')
    args.update(kw)
    return aj.aplicar(reps, **args)


class AplicarTests(TestCase):
    def test_sem_ajuste_nada_muda(self):
        reps = _reps()
        antes = copy.deepcopy(reps)
        self.assertFalse(_aplicar(reps))
        antes[0]['removidas'] = []
        self.assertEqual(reps, antes)

    def test_editar_valor_refaz_comissao_e_formas(self):
        AjusteParcelaComissao.objects.create(chave=aj.chave_linha(1, 1, True), valor=800, observacao='desconto combinado')
        reps = _reps()
        self.assertTrue(_aplicar(reps))
        r = reps[0]
        l = r['clientes'][0]['recebidas'][0]
        self.assertEqual((l['valor'], l['rec_dinheiro'], l['ajuste']['observacao']), (800.0, 800.0, 'desconto combinado'))
        self.assertEqual((r['total_recebido'], r['comissao'], r['rec_dinheiro']), (1300.0, 65.0, 1300.0))

    def test_remover_vai_para_removidas(self):
        AjusteParcelaComissao.objects.create(chave=aj.chave_linha(2, 1, True), removida=True, observacao='nota de outro rep')
        reps = _reps()
        _aplicar(reps)
        r = reps[0]
        self.assertEqual(len(r['clientes'][0]['recebidas']), 1)
        self.assertEqual((r['removidas'][0]['nota_fiscal'], r['total_recebido']), (102, 1000.0))

    def test_mover_para_outro_representante(self):
        AjusteParcelaComissao.objects.create(chave=aj.chave_linha(1, 1, True), representante='MARIA')
        reps = _reps()
        _aplicar(reps)
        nomes = {r['representante']: r for r in reps}
        self.assertEqual((nomes['ZE']['total_recebido'], nomes['MARIA']['total_recebido'], nomes['MARIA']['comissao']), (500.0, 1000.0, 50.0))
        self.assertEqual(nomes['MARIA']['clientes'][0]['nome'], 'CLIENTE A')

    def test_lancamento_manual_so_no_periodo(self):
        AjusteParcelaComissao.objects.create(representante='ZE', cliente='CLIENTE NOVO', valor=2000, recebida=True,
                                             data_recebimento=dt.date(2026, 12, 15), descricao='Acerto', observacao='pago em espécie')
        AjusteParcelaComissao.objects.create(representante='ZE', cliente='X', valor=999, recebida=True, data_recebimento=dt.date(2026, 11, 15))
        reps = _reps()
        _aplicar(reps)
        r = reps[0]
        self.assertEqual((r['total_recebido'], r['comissao'], r['rec_outros']), (3500.0, 175.0, 2000.0))
        novo = next(c for c in r['clientes'] if c['nome'] == 'CLIENTE NOVO')
        self.assertTrue(novo['recebidas'][0]['ajuste']['manual'])
        # Só em aberto: o recebido manual não entra
        reps = _reps()
        _aplicar(reps, situacao='abertas')
        self.assertFalse(any(c['nome'] == 'CLIENTE NOVO' for c in reps[0]['clientes']))


class ApiTests(TestCase):
    def setUp(self):
        self.gestor = User.objects.create_user('gestor')
        self.gestor.groups.add(Group.objects.create(name='Master'))
        self.rep = User.objects.create_user('rep')
        self.rep.groups.add(Group.objects.create(name='vendasAgro'))
        self.c = APIClient()

    def test_so_gestao_ajusta_e_um_por_linha(self):
        self.c.force_authenticate(self.rep)
        r = self.c.post('/comissoes/ajustes_parcelas/', {'chave': '1-1-R', 'observacao': 'x'}, format='json')
        self.assertEqual(r.status_code, 403)
        self.c.force_authenticate(self.gestor)
        r = self.c.post('/comissoes/ajustes_parcelas/', {'chave': '1-1-R', 'observacao': 'primeira'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        r = self.c.post('/comissoes/ajustes_parcelas/', {'chave': '1-1-R', 'valor': '10.00'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        a = AjusteParcelaComissao.objects.get()
        self.assertEqual((a.observacao, float(a.valor)), ('primeira', 10.0))
        self.assertEqual(self.c.delete(f'/comissoes/ajustes_parcelas/{a.id}/').status_code, 204)

    def test_manual_exige_valor_data_e_representante(self):
        self.c.force_authenticate(self.gestor)
        r = self.c.post('/comissoes/ajustes_parcelas/', {'cliente': 'X', 'valor': '100'}, format='json')
        self.assertEqual(r.status_code, 400)
        r = self.c.post('/comissoes/ajustes_parcelas/', {'cliente': 'X', 'valor': '100', 'representante': 'ZE',
                                                              'data_recebimento': '2026-12-10'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)


class NotaSgaPermissaoTests(TestCase):
    """23/12/2026: busca da nota no SGA para o lançamento manual (o SGA em si não é chamado aqui)."""
    def test_so_gestao_e_numero_valido(self):
        from django.contrib.auth.models import Group, User
        from rest_framework.test import APIClient
        c = APIClient()
        c.force_authenticate(User.objects.create_user('rep', password='x'))
        self.assertEqual(c.get('/comissoes/ajustes_parcelas/nota_sga/?nf=1').status_code, 403)
        u = User.objects.create_user('gestao', password='x')
        u.groups.add(Group.objects.create(name='comissoesAgroAjuste'))
        c.force_authenticate(u)
        self.assertEqual(c.get('/comissoes/ajustes_parcelas/nota_sga/?nf=abc').status_code, 400)

"""
manage.py test expedicaoFilial.tests --settings=db_performance.test_settings

As contas de mínimo/máximo são conferidas com os números da aba DEMANDA MPA da
planilha PEDIDOS_TESTE_automatizado (MULTIPLO USO 1120/2240, GROSSA 2240/4736).
"""
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from . import regras, sincronizacao
from .serializers import fotos_dos_produtos
from .models import (AvisoReajuste, CapacidadeCarregamento, CargaAvulsa, ConfigFilial, FormaEntrega, FreteCidade,
                     InfoEntregaCliente, ItemProgramacao, MovimentoEstoque, Motorista, PrecoTabela, ProdutoFilial,
                     Programacao, Reajuste, nome_usuario)

SEGUNDA = date(2026, 11, 2)  # 26 semanas fechadas: 04/05 a 01/11, como na planilha
MULTIPLO = [2170, 2410, 2700, 792, 2092, 1680, 1470, 2060, 750, 2650, 1310, 1500, 3160, 1540, 910, 2570, 0, 1310,
            1390, 2590, 1070, 1050, 750, 3290, 2768, 2460]
GROSSA = [2628, 4640, 4378, 5678, 2288, 2884, 5240, 4032, 3159, 6296, 5199, 2758, 2120, 4968, 5272, 3848, 3502, 5482,
          2392, 4336, 6632, 3424, 3616, 2328, 4244, 4152]


def _vendas(cod, serie):
    semanas = regras.semanas_da_demanda(SEGUNDA, 26)
    # Divide a semana em dois dias para provar que soma por semana.
    out = []
    for s, q in zip(semanas, serie):
        out.append({'cod': cod, 'data': s.isoformat(), 'quantidade': q / 2})
        out.append({'cod': cod, 'data': (s + timedelta(days=3)).isoformat(), 'quantidade': q / 2})
    return out


class Base(TestCase):
    def setUp(self):
        self.config = ConfigFilial.objects.create(filial=1, nome='CD MPA', data_saldo_inicial=date(2026, 11, 23))
        self.munck = FormaEntrega.objects.create(filial=1, nome='MUNCK', agenda_munck=True)
        self.retira = FormaEntrega.objects.create(filial=1, nome='RETIRA', retira=True)
        self.prodocimo = FormaEntrega.objects.create(filial=1, nome='PRODOCIMO')
        self.jamerson = Motorista.objects.create(filial=1, nome='JAMERSON')
        self.multiplo = ProdutoFilial.objects.create(filial=1, nome='MULTIPLO USO', codigos=[{'cod': 24222, 'fator': 1}],
                                                     peso_kg=20, un_palete=80, saldo_inicial=1363)
        self.grossa = ProdutoFilial.objects.create(filial=1, nome='GROSSA C/ FIBRA',
                                                   codigos=[{'cod': 29905, 'fator': 1}, {'cod': 2716, 'fator': 1}],
                                                   peso_kg=25, un_palete=64, saldo_inicial=1766)
        self.balde = ProdutoFilial.objects.create(filial=1, nome='FIN BD 3KG',
                                                  codigos=[{'cod': 17187, 'fator': 1}, {'cod': 17726, 'fator': 6},
                                                           {'cod': 32729, 'fator': 1}],
                                                  peso_kg=3, un_palete=120, saldo_inicial=114)

    def prog(self, pedido=None, itens=(), **kw):
        p = Programacao.objects.create(filial=1, pedido_sga=pedido, manual=pedido is None, cliente=kw.pop('cliente', 'X'), **kw)
        for produto, qtd in itens:
            ItemProgramacao.objects.create(programacao=p, produto=produto, quantidade=qtd,
                                           peso_kg=Decimal(str(qtd * float(produto.peso_kg))) if produto else 0)
        return p


class RegrasTest(Base):
    def test_minimo_maximo_igual_planilha(self):
        vendas = _vendas(24222, MULTIPLO) + _vendas(29905, GROSSA)
        d = regras.demanda([self.multiplo, self.grossa], vendas, self.config, hoje=SEGUNDA)
        self.assertEqual(d[self.multiplo.pk]['p90'], 2734)
        self.assertEqual(d[self.multiplo.pk]['classificacao'], regras.REGULAR)
        self.assertEqual((d[self.multiplo.pk]['minimo_sugerido'], d[self.multiplo.pk]['maximo_sugerido']), (1120, 2240))
        self.assertEqual((d[self.grossa.pk]['minimo_sugerido'], d[self.grossa.pk]['maximo_sugerido']), (2240, 4736))

    def test_fator_do_codigo_e_semana_atual_fora(self):
        vendas = [{'cod': 17726, 'data': '2026-10-27', 'quantidade': 2},       # 2 caixas = 12 baldes
                  {'cod': 17187, 'data': '2026-11-02', 'quantidade': 99}]      # semana atual: não entra
        d = regras.demanda([self.balde], vendas, self.config, hoje=SEGUNDA)
        self.assertEqual(d[self.balde.pk]['semanas'][-1], 12)
        self.assertEqual(sum(d[self.balde.pk]['semanas']), 12)
        self.assertEqual(d[self.balde.pk]['classificacao'], regras.SOB_ENCOMENDA)
        self.assertIsNone(d[self.balde.pk]['maximo_sugerido'])

    def test_status(self):
        p = self.prog(1, forma=self.munck)
        self.assertEqual(regras.status(p), regras.ABERTO)
        p.data_prevista = date(2026, 12, 3)
        self.assertEqual(regras.status(p), regras.AGENDADO)
        p.data_saida = date(2026, 12, 3)
        self.assertEqual(regras.status(p), regras.ENTREGUE)
        p.forma = self.retira
        self.assertEqual(regras.status(p), regras.RETIROU)
        p.cancelado = True
        self.assertEqual(regras.status(p), regras.CANCELADO)

    def test_alertas_viagem_e_retira(self):
        dia = date(2026, 12, 3)
        a = self.prog(100, [(self.grossa, 576)], forma=self.munck, data_prevista=dia, motorista=self.jamerson, viagem=1)
        b = self.prog(101, [(self.multiplo, 80)], forma=self.munck, data_prevista=dia, motorista=self.jamerson, viagem=1)
        c = self.prog(None, [(self.multiplo, 10)], forma=self.munck)
        r1 = self.prog(102, [(self.multiplo, 10)], forma=self.retira, espaco_retira=4)
        r2 = self.prog(103, [(self.multiplo, 10)], forma=self.retira, espaco_retira=4)
        r3 = self.prog(104, [(self.multiplo, 10)], forma=self.retira)
        progs = list(Programacao.objects.all())
        totais = {p.pk: (sum(float(i.peso_kg) for i in p.itens.all()),
                         sum(regras.paletes_item(float(i.quantidade), i.produto) for i in p.itens.all()), p.itens.count())
                  for p in progs}
        al = regras.alertas(progs, totais, self.config)
        # 576 GROSSA = 14,4 t e 9 paletes; + 80 MULTIPLO = 16 t e 10 paletes: passa do peso, não dos paletes.
        self.assertIn('VIAGEM ACIMA DO PESO', al[a.pk])
        self.assertNotIn('VIAGEM ACIMA DE PALETES', al[b.pk])
        self.assertIn('SEM Nº PEDIDO', al[c.pk])
        self.assertIn('MUNCK SEM DATA/MOTORISTA', al[c.pk])
        self.assertIn('ESPAÇO COM OUTRO PEDIDO', al[r1.pk])
        self.assertIn('ESPAÇO COM OUTRO PEDIDO', al[r2.pk])
        self.assertIn('RETIRA SEM ESPAÇO', al[r3.pk])

    def test_alerta_faturado_no_sga(self):
        p = self.prog(200, [(self.multiplo, 1)], forma=self.prodocimo, sga_situacao=0, sga_saldo=False)
        al = regras.alertas([p], {p.pk: (20, 0.01, 1)}, self.config)
        self.assertIn('FATURADO NO SGA — CONFIRMAR SAÍDA', al[p.pk])

    def test_estoque(self):
        MovimentoEstoque.objects.create(filial=1, produto=self.multiplo, data=date(2026, 11, 24), tipo='TRANSF', quantidade=800)
        MovimentoEstoque.objects.create(filial=1, produto=self.multiplo, data=date(2026, 11, 20), tipo='TRANSF', quantidade=999)  # antes do saldo
        MovimentoEstoque.objects.create(filial=1, produto=self.multiplo, data=date(2026, 11, 25), tipo='AJUSTE-', quantidade=3)
        self.prog(1, [(self.multiplo, 80)], forma=self.munck, data_prevista=date(2026, 11, 24), data_saida=date(2026, 11, 24))
        self.prog(2, [(self.multiplo, 750)], forma=self.munck, data_prevista=date(2026, 11, 25))
        self.prog(3, [(self.multiplo, 100)], forma=self.munck)
        self.prog(4, [(self.multiplo, 5000)], forma=self.munck, cancelado=True)
        progs = list(Programacao.objects.prefetch_related('itens'))
        movs = list(MovimentoEstoque.objects.all())
        dem = {self.multiplo.pk: {'minimo_sugerido': 1300, 'maximo_sugerido': 2240, 'classificacao': 'REGULAR'}}
        linhas = {l['nome']: l for l in regras.estoque([self.multiplo], self.config, movs, progs, dem,
                                                       {24222: 2000}, hoje=date(2026, 11, 30), semana=date(2026, 11, 23))}
        m = linhas['MULTIPLO USO']
        self.assertEqual(m['fisico'], 1363 + 800 - 80 - 3)
        self.assertEqual(m['agendado'], 750)
        self.assertEqual(m['sem_previsao'], 100)
        self.assertEqual(m['disponivel'], 2080 - 850)
        self.assertEqual(m['situacao'], 'ABAIXO DO MÍNIMO')
        self.assertEqual(m['repor'], 2240 - 1230)
        self.assertEqual(m['repor_paletes'], 13)
        self.assertEqual(m['diferenca_sga'], 80)
        dia24 = next(d for d in m['dias'] if d['data'] == '2026-11-24')
        self.assertEqual((dia24['venda'], dia24['transf']), (80, 800))

    def test_agenda_com_pedidos_do_sga(self):
        self.prog(10, [(self.multiplo, 300)], data_pedido=date(2026, 11, 24))                       # entrou terça, sem previsão
        self.prog(11, [(self.multiplo, 200)], data_pedido=date(2026, 11, 24), forma=self.munck,
                  data_prevista=date(2026, 11, 26))                                                     # programado quinta
        self.prog(12, [(self.multiplo, 50)], data_pedido=date(2026, 11, 25), forma=self.munck,
                  data_prevista=date(2026, 11, 25), data_saida=date(2026, 11, 25))                      # já saiu
        self.prog(13, [(self.multiplo, 999)], data_pedido=date(2026, 11, 24), cancelado=True)
        progs = list(Programacao.objects.prefetch_related('itens'))
        m = regras.estoque([self.multiplo], self.config, [], progs, {}, None, hoje=date(2026, 11, 30), semana=date(2026, 11, 23))[0]
        dias = {d['data']: d for d in m['dias']}
        self.assertEqual((dias['2026-11-24']['pedidos'], dias['2026-11-24']['pedidos_n']), (500, 2))
        self.assertEqual((dias['2026-11-25']['pedidos'], dias['2026-11-25']['venda']), (50, 50))
        self.assertEqual(dias['2026-11-26']['programado'], 200)
        self.assertEqual([x['pedido'] for x in m['pedidos_abertos']], [11, 10])   # programado primeiro, sem previsão depois
        self.assertEqual(m['pedidos_abertos'][1]['status'], 'ABERTO')

    def test_frete_igual_planilha(self):
        # Arroio do Sal: D=2257,59 F=188,13 E=161,26 | J=1424,74 K=94,98 L=104,48 M=130,60
        c = FreteCidade(municipio='Arroio do Sal', pedagio_munck=Decimal('82.8'), retorno_munck=Decimal('2174.79'),
                        frete_ze=Decimal('1246.25'))
        r = regras.frete(c, self.config)
        self.assertEqual(r['munck_total'], 2257.59)
        self.assertEqual(r['munck_ton_padrao'], 188.13)
        self.assertEqual(r['munck_ton_autorizado'], 161.26)
        self.assertEqual(r['ze_total'], 1424.74)
        self.assertEqual(r['ze_cal_arg'], 94.98)
        self.assertEqual(r['ze_mais'], 104.48)
        self.assertEqual(r['ze_fin'], 130.6)


PEDIDOS_SGA = [{
    'pedido': 138553, 'data': '2026-11-18', 'cliente_cod': 55, 'cliente': 'GUAJUVIRAS', 'cidade': 'CANOAS',
    'repcod': 53, 'vendedor': 'JONATHAN', 'parcial': False,
    'itens': [{'cod': 24222, 'descricao': 'MULTIPLO', 'quantidade': 52.0, 'peso_kg': 1040.0},
              {'cod': 17726, 'descricao': 'BALDE CX6', 'quantidade': 2.0, 'peso_kg': 36.0},
              {'cod': 99999, 'descricao': 'NOVO', 'quantidade': 1.0, 'peso_kg': 10.0}],
}]


class ApiTest(Base):
    def setUp(self):
        super().setUp()
        self.op = User.objects.create_user('op', password='x')
        self.op.groups.add(Group.objects.create(name='filialOperador'))
        self.gestor = User.objects.create_user('gestor', password='x')
        self.gestor.groups.add(Group.objects.create(name='filialGestor'))
        self.outro = User.objects.create_user('outro', password='x')
        self.c = APIClient()
        self.c.force_authenticate(self.op)

    def _sinc(self, pedidos=PEDIDOS_SGA, situacao=None):
        with mock.patch('expedicaoFilial.erp_filial.pedidos_abertos', return_value=pedidos), \
             mock.patch('expedicaoFilial.erp_filial.situacao_pedidos', return_value=situacao or {}):
            return sincronizacao.sincronizar(1, forcar=True)

    def test_permissao(self):
        c = APIClient()
        c.force_authenticate(self.outro)
        self.assertEqual(c.get('/expedicaoFilial/eu/').status_code, 403)
        # Operador lê cadastro, não grava.
        self.assertEqual(self.c.get('/expedicaoFilial/produtos/').status_code, 200)
        self.assertEqual(self.c.post('/expedicaoFilial/motoristas/', {'nome': 'z'}).status_code, 403)
        g = APIClient()
        g.force_authenticate(self.gestor)
        r = g.post('/expedicaoFilial/motoristas/', {'nome': 'zeca'})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data['nome'], 'ZECA')

    def test_sincroniza_cria_e_acompanha(self):
        self._sinc()
        p = Programacao.objects.get(pedido_sga=138553)
        itens = {i.estq_cod: i for i in p.itens.all()}
        self.assertEqual(itens[17726].quantidade, 12)          # 2 caixas × 6
        self.assertEqual(itens[17726].produto, self.balde)
        self.assertIsNone(itens[99999].produto)
        self.assertEqual(itens[24222].peso_kg, Decimal('1040'))  # peso do SGA
        # Programa e o vendedor muda a quantidade: itens acompanham, programação fica.
        p.forma, p.data_prevista, p.motorista = self.munck, date(2026, 12, 3), self.jamerson
        p.save()
        novo = [{**PEDIDOS_SGA[0], 'itens': [{'cod': 24222, 'descricao': 'MULTIPLO', 'quantidade': 60.0, 'peso_kg': 1200.0}]}]
        self._sinc(novo)
        p.refresh_from_db()
        self.assertEqual(p.forma, self.munck)
        self.assertEqual([float(i.quantidade) for i in p.itens.all()], [60.0])
        # Faturado no SGA: some dos abertos, fica sem saldo e a nota anotada; a saída não é marcada sozinha.
        self._sinc([], {138553: {'sit': 0, 'saldo': False, 'notas': [806001], 'faturado_em': '2026-12-03'}})
        p.refresh_from_db()
        self.assertFalse(p.sga_saldo)
        self.assertEqual(p.sga_nota, '806001')
        self.assertIsNone(p.data_saida)

    def test_itens_nao_mudam_depois_da_saida(self):
        self._sinc()
        p = Programacao.objects.get(pedido_sga=138553)
        p.data_saida = date(2026, 12, 3)
        p.save()
        self._sinc([{**PEDIDOS_SGA[0], 'itens': [{'cod': 24222, 'descricao': 'M', 'quantidade': 1.0, 'peso_kg': 20.0}]}])
        self.assertEqual(p.itens.count(), 3)

    def test_lista_programa_e_alertas(self):
        self._sinc()
        with mock.patch('expedicaoFilial.erp_filial.pedidos_abertos', return_value=PEDIDOS_SGA):
            r = self.c.get('/expedicaoFilial/programacoes/?sincronizar=1')
        self.assertEqual(r.status_code, 200)
        d = r.data['resultados'][0]
        self.assertEqual(d['status'], 'ABERTO')
        self.assertIn('PRODUTO NÃO CADASTRADO', d['alertas'])
        self.assertIn('SEM FORMA DE ENTREGA', d['alertas'])
        # Pedido do SGA: cliente não se edita, programação sim.
        r = self.c.patch(f"/expedicaoFilial/programacoes/{d['id']}/",
                         {'cliente': 'OUTRO', 'forma': self.retira.pk, 'espaco_retira': 3}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['cliente'], 'GUAJUVIRAS')
        self.assertEqual(r.data['status'], 'AGENDADO')
        r = self.c.patch(f"/expedicaoFilial/programacoes/{d['id']}/", {'espaco_retira': 31}, format='json')
        self.assertEqual(r.status_code, 400)
        # Não apaga pedido do SGA.
        self.assertEqual(self.c.delete(f"/expedicaoFilial/programacoes/{d['id']}/").status_code, 400)

    def test_manual_e_vincular(self):
        r = self.c.post('/expedicaoFilial/programacoes/', {
            'cliente': 'EREDITA', 'forma': self.munck.pk, 'data_prevista': '2026-12-04', 'motorista': self.jamerson.pk,
            'viagem': 2, 'itens': [{'produto': self.grossa.pk, 'quantidade': 256}]}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertIn('SEM Nº PEDIDO', r.data['alertas'])
        self.assertEqual(r.data['peso_kg'], 6400)
        manual = r.data['id']
        self._sinc()
        with mock.patch('expedicaoFilial.erp_filial.pedidos_abertos', return_value=PEDIDOS_SGA), \
             mock.patch('expedicaoFilial.erp_filial.situacao_pedidos', return_value={}):
            r = self.c.post(f'/expedicaoFilial/programacoes/{manual}/vincular-pedido/', {'pedido_sga': 138553}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertFalse(Programacao.objects.filter(pk=manual).exists())
        p = Programacao.objects.get(pedido_sga=138553)
        self.assertEqual((p.forma, p.viagem, p.motorista), (self.munck, 2, self.jamerson))

    def test_lote_saida(self):
        a = self.prog(1, [(self.multiplo, 10)], forma=self.munck)
        b = self.prog(2, [(self.multiplo, 10)], forma=self.munck)
        r = self.c.post('/expedicaoFilial/programacoes/lote/', {'ids': [a.pk, b.pk], 'campos': {'data_saida': '2026-12-02'}}, format='json')
        self.assertEqual(r.data['alterados'], 2)
        self.assertEqual(Programacao.objects.filter(data_saida=date(2026, 12, 2)).count(), 2)

    def test_agenda_e_retira(self):
        dia = date(2026, 12, 1)
        self.prog(1, [(self.grossa, 576)], forma=self.munck, data_prevista=dia, motorista=self.jamerson, viagem=1)
        self.prog(2, [(self.multiplo, 10)], forma=self.retira, espaco_retira=5)
        self.prog(3, [(self.multiplo, 10)], forma=self.munck)
        r = self.c.get('/expedicaoFilial/agenda/?inicio=2026-11-30')
        self.assertEqual(r.status_code, 200)
        terca = r.data['dias'][1]
        v1 = terca['motoristas'][0]['viagens'][0]
        self.assertEqual((v1['peso_kg'], v1['paletes'], v1['situacao']), (14400, 9, 'OK'))
        self.assertEqual(len(r.data['pendentes']), 1)
        r = self.c.get('/expedicaoFilial/retira/')
        self.assertTrue(r.data['espacos'][4]['ocupado'])
        self.assertEqual(r.data['livres'], 29)

    def test_receber_transferencia(self):
        nota = {'nota': 434725, 'numero': 806182, 'data': '2026-12-01', 'origem': 3, 'cfop': 6151, 'carga': 'TRANSF',
                'itens': [{'cod': 24222, 'descricao': 'M', 'quantidade': 80.0},
                          {'cod': 17725, 'descricao': 'CX', 'quantidade': 2.0}]}
        with mock.patch('expedicaoFilial.erp_filial.transferencias', return_value=[nota]):
            r = self.c.post('/expedicaoFilial/transferencias/receber/', {'nota': 434725, 'data': '2026-12-02'}, format='json')
            self.assertEqual(r.status_code, 400)          # 17725 sem produto
            self.assertEqual(r.data['sem_produto'][0]['cod'], 17725)
            r = self.c.post('/expedicaoFilial/transferencias/receber/',
                            {'nota': 434725, 'data': '2026-12-02', 'vincular': {'17725': self.balde.pk}}, format='json')
            self.assertEqual(r.status_code, 200, r.data)
            r = self.c.post('/expedicaoFilial/transferencias/receber/', {'nota': 434725}, format='json')
            self.assertEqual(r.status_code, 400)          # já recebida
            lista = self.c.get('/expedicaoFilial/transferencias/').data['notas']
        self.assertEqual(lista[0]['situacao'], 'RECEBIDA')
        self.assertEqual(MovimentoEstoque.objects.filter(nota_sga=434725).count(), 2)
        self.assertEqual(MovimentoEstoque.objects.get(produto=self.balde).quantidade, 2)  # vinculado com fator 1
        r = self.c.post('/expedicaoFilial/transferencias/desfazer/', {'nota': 434725}, format='json')
        self.assertEqual(r.data['removidos'], 2)

    def test_estoque_sem_sga(self):
        with mock.patch('expedicaoFilial.erp_filial.vendas_por_dia', side_effect=Exception('fora')), \
             mock.patch('expedicaoFilial.erp_filial.estoque_sga', side_effect=Exception('fora')):
            r = self.c.get('/expedicaoFilial/estoque/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.data['avisos']), 2)
        self.assertIsNone(r.data['linhas'][0]['saldo_sga'])

    def test_imagem_do_produto(self):
        import io, shutil, tempfile
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings
        pasta = tempfile.mkdtemp()
        try:
            with override_settings(MEDIA_ROOT=pasta):
                buf = io.BytesIO()
                Image.new('RGB', (2000, 1000), (200, 10, 10)).save(buf, 'JPEG')
                url = f'/expedicaoFilial/produtos/{self.multiplo.pk}/imagem/'
                foto = lambda: SimpleUploadedFile('saco.jpg', buf.getvalue(), content_type='image/jpeg')
                self.assertEqual(self.c.post(url, {'arquivo': foto()}, format='multipart').status_code, 403)  # operador não
                g = APIClient()
                g.force_authenticate(self.gestor)
                r = g.post(url, {'arquivo': foto()}, format='multipart')
                self.assertEqual(r.status_code, 200, r.data)
                self.assertTrue(r.data['imagem_url'].endswith('.jpg'))
                self.multiplo.refresh_from_db()
                self.assertEqual(Image.open(self.multiplo.imagem.path).size, (800, 400))
                bad = SimpleUploadedFile('x.jpg', b'nada', content_type='image/jpeg')
                self.assertEqual(g.post(url, {'arquivo': bad}, format='multipart').status_code, 400)
                with mock.patch('expedicaoFilial.erp_filial.vendas_por_dia', return_value=[]), \
                     mock.patch('expedicaoFilial.erp_filial.estoque_sga', return_value={}):
                    linha = next(l for l in self.c.get('/expedicaoFilial/estoque/').data['linhas'] if l['produto'] == self.multiplo.pk)
                self.assertEqual((linha['imagem'], linha['imagem_origem']), (r.data['imagem_url'], 'filial'))
                self.assertTrue(linha['imagem'].startswith('/media/expedicao_filial/produtos/'))
                caminho = self.multiplo.imagem.path
                self.assertEqual(g.delete(url).status_code, 200)
                import os
                self.assertFalse(os.path.exists(caminho))
        finally:
            shutil.rmtree(pasta, ignore_errors=True)

    def test_foto_do_catalogo_do_comercial(self):
        from pedidosVenda.models import FotoProduto
        FotoProduto.objects.create(codigos=[24222], descricao='Múltiplo uso', imagem='pedidosVenda/produtos/a.jpg',
                                   miniatura='pedidosVenda/produtos/a_mini.jpg')
        f = fotos_dos_produtos([self.multiplo, self.grossa])
        self.assertEqual(f[self.multiplo.pk], {'imagem': '/media/pedidosVenda/produtos/a.jpg',
                                               'miniatura': '/media/pedidosVenda/produtos/a_mini.jpg', 'origem': 'comercial'})
        self.assertNotIn(self.grossa.pk, f)
        r = self.c.get('/expedicaoFilial/produtos/')
        por_nome = {p['nome']: p['foto'] for p in r.data}
        self.assertEqual(por_nome['MULTIPLO USO']['miniatura'], '/media/pedidosVenda/produtos/a_mini.jpg')
        self.assertIsNone(por_nome['GROSSA C/ FIBRA'])

    def test_codigo_repetido_em_dois_produtos(self):
        g = APIClient()
        g.force_authenticate(self.gestor)
        r = g.patch(f'/expedicaoFilial/produtos/{self.multiplo.pk}/', {'codigos': [{'cod': 29905}]}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_info_entrega_aparece(self):
        InfoEntregaCliente.objects.create(filial=1, cliente='GUAJUVIRAS', observacao='TEM EMPILHADEIRA')
        self._sinc()
        with mock.patch('expedicaoFilial.erp_filial.pedidos_abertos', return_value=PEDIDOS_SGA):
            r = self.c.get('/expedicaoFilial/programacoes/')
        self.assertEqual(r.data['resultados'][0]['info_entrega'], ['TEM EMPILHADEIRA'])


class ComandoTest(TestCase):
    def test_carrega_planilha(self):
        call_command('carregar_dados_filial', '--sem-sga', verbosity=0)
        self.assertEqual(ProdutoFilial.objects.count(), 37)
        fin = ProdutoFilial.objects.get(nome='FIN PÓ INT')
        self.assertEqual({c['cod'] for c in fin.codigos}, {26, 11658})
        self.assertEqual(FormaEntrega.objects.filter(agenda_munck=True).count(), 2)
        self.assertEqual(FreteCidade.objects.count(), 19)
        c = ConfigFilial.objects.get(filial=1)
        self.assertEqual(c.data_saldo_inicial, date(2026, 11, 23))
        self.assertIn('10 paletes', c.regras_frete_munck)
        # Rodar de novo não duplica.
        call_command('carregar_dados_filial', '--sem-sga', verbosity=0)
        self.assertEqual(ProdutoFilial.objects.count(), 37)


class PrecosReajusteCarregamentoTest(Base):
    """Abas TABELA, AVISO REAJUSTE e CARREGAMENTO (07/12/2026)."""

    def setUp(self):
        super().setUp()
        self.op = User.objects.create_user('op', password='x')
        self.op.groups.add(Group.objects.create(name='filialOperador'))
        self.gestor = User.objects.create_user('gestor', password='x')
        self.gestor.groups.add(Group.objects.create(name='filialGestor'))
        self.c = APIClient()
        self.c.force_authenticate(self.op)
        self.g = APIClient()
        self.g.force_authenticate(self.gestor)

    def test_frete_da_tabela_igual_planilha(self):
        # COLANTE AC-I: revenda 15,01 → G14 = 1,479986 e H14 = 16,489986.
        p = PrecoTabela(preco_revenda=Decimal('15.01'), frete='argamassa')
        self.assertEqual(regras.frete_tabela(p, self.config), (1.48, 16.49))
        p.frete = 'cal'
        self.assertEqual(regras.frete_tabela(p, self.config)[0], round(15.01 * 0.0864, 2))
        self.assertEqual(regras.frete_tabela(PrecoTabela(preco_revenda=None, frete='cal'), self.config), (None, None))

    def test_preco_so_gestor_grava(self):
        dados = {'linha': 'primex', 'produto': ' colante  ac-i ', 'preco_revenda': '15.01', 'frete': 'argamassa'}
        self.assertEqual(self.c.post('/expedicaoFilial/precos/', dados).status_code, 403)
        r = self.g.post('/expedicaoFilial/precos/', dados)
        self.assertEqual(r.status_code, 201)
        self.assertEqual((r.data['produto'], r.data['linha']), ('COLANTE AC-I', 'PRIMEX'))
        self.assertEqual(r.data['revenda_com_frete'], 16.49)
        self.assertEqual(self.c.get('/expedicaoFilial/precos/').status_code, 200)

    def test_separar_codigo(self):
        self.assertEqual(regras.separar_cliente_codigo('FERRAGEM SANTOS - 15072'), ('FERRAGEM SANTOS', 15072))
        self.assertEqual(regras.separar_cliente_codigo('CREMA 7124'), ('CREMA', 7124))
        self.assertEqual(regras.separar_cliente_codigo('UNIVERSO  -10624'), ('UNIVERSO', 10624))
        self.assertEqual(regras.separar_cliente_codigo('AGUAS BELAS - ZETA'), ('AGUAS BELAS - ZETA', None))

    def test_aviso_marca_quem_e_quando(self):
        rj = self.g.post('/expedicaoFilial/reajustes/', {'nome': 'Reajuste jan/2027'}).data
        self.assertEqual(self.c.post('/expedicaoFilial/reajustes/', {'nome': 'x'}).status_code, 403)
        a = self.c.post('/expedicaoFilial/avisos-reajuste/', {'reajuste': rj['id'], 'cliente': 'kastello'}).data
        self.assertFalse(a['avisado'])
        r = self.c.patch(f"/expedicaoFilial/avisos-reajuste/{a['id']}/", {'avisado': True}, format='json')
        self.assertTrue(r.data['avisado'])
        self.assertIsNotNone(r.data['avisado_em'])
        self.assertEqual(r.data['avisado_por_nome'], nome_usuario(self.op))
        r = self.c.post('/expedicaoFilial/avisos-reajuste/marcar/', {'ids': [a['id']], 'avisado': False}, format='json')
        self.assertEqual(r.data['alterados'], 1)
        self.assertIsNone(AvisoReajuste.objects.get(pk=a['id']).avisado_em)
        lista = self.c.get('/expedicaoFilial/reajustes/').data
        self.assertEqual((lista[0]['total'], lista[0]['avisados']), (1, 0))

    def test_trazer_clientes_nao_repete(self):
        rj = Reajuste.objects.create(filial=1, nome='R')
        AvisoReajuste.objects.create(reajuste=rj, cliente='KASTELLO', cliente_cod=2669)
        clientes = [{'cliente_cod': 2669, 'cliente': 'KASTELLO', 'cidade': 'POA', 'vendedor': 'JAK'},
                    {'cliente_cod': 864, 'cliente': 'FMA', 'cidade': 'POA', 'vendedor': 'JAK'}]
        with mock.patch('expedicaoFilial.erp_filial.clientes_da_equipe', return_value=clientes):
            r = self.c.post(f'/expedicaoFilial/reajustes/{rj.pk}/trazer-clientes/', {'meses': 6}, format='json')
        self.assertEqual(r.data, {'criados': 1, 'encontrados': 2})
        self.assertEqual(rj.avisos.count(), 2)

    def test_carregamento_por_dia(self):
        # Semana de 16/11 da aba CARREGAMENTO: cimento 750 + 1600 + 640, TRANSF sem número.
        seg = date(2026, 11, 16)
        cargas = [
            {'data': '2026-11-16', 'volumes': 15, 'peso_t': 15, 'da_equipe': True, 'clientes': ['CIMENTO GUAIBA']},
            {'data': '2026-11-16', 'volumes': 1600, 'peso_t': 32, 'da_equipe': True, 'clientes': ['A']},
            {'data': '2026-11-16', 'volumes': 640, 'peso_t': 15, 'da_equipe': True, 'clientes': ['B']},
            {'data': '2026-11-16', 'volumes': 1280, 'peso_t': 32, 'da_equipe': False, 'transferencia': True, 'clientes': []},
            {'data': '2026-11-16', 'volumes': 999, 'peso_t': 20, 'da_equipe': False, 'clientes': ['C']},  # outra equipe
        ]
        self.assertEqual(regras.volumes_capacidade(cargas[0]), 750)
        self.assertEqual(regras.volumes_capacidade(cargas[3]), 0)
        avulsa = CargaAvulsa(filial=1, data=seg, descricao='X', volumes=Decimal('10'))
        cap = {seg + timedelta(days=1): CapacidadeCarregamento(filial=1, data=seg + timedelta(days=1), capacidade=3750)}
        dias = regras.carregamento_por_dia([seg, seg + timedelta(days=1)], cargas, [avulsa], cap, 3000)
        self.assertEqual((dias[0]['carregado'], dias[0]['sobra']), (3000, 0))
        self.assertEqual((dias[1]['capacidade'], dias[1]['sobra'], dias[1]['capacidade_do_dia']), (3750, 3750, True))

    def test_capacidade_do_dia_e_volta_ao_padrao(self):
        r = self.c.put('/expedicaoFilial/matriz/capacidade/', {'data': '2026-12-01', 'capacidade': 3750}, format='json')
        self.assertEqual(r.data['capacidade'], 3750)
        self.assertEqual(CapacidadeCarregamento.objects.get().capacidade, 3750)
        self.c.put('/expedicaoFilial/matriz/capacidade/', {'data': '2026-12-01', 'capacidade': ''}, format='json')
        self.assertFalse(CapacidadeCarregamento.objects.exists())
        with mock.patch('expedicaoFilial.erp_filial.cargas_periodo', return_value=[]):
            self.c.post('/expedicaoFilial/cargas-avulsas/', {'data': '2026-12-01', 'descricao': 'cimento', 'volumes': 750})
            r = self.c.get('/expedicaoFilial/matriz/cargas/?inicio=2026-12-01&fim=2026-12-02')
        self.assertEqual(r.data['carregamento'][0]['carregado'], 750)
        self.assertEqual(r.data['carregamento'][0]['sobra'], 2250)
        self.assertEqual(r.data['avulsas'][0]['descricao'], 'CIMENTO')

    def test_lotacao_vem_da_configuracao(self):
        cfg = ConfigFilial.objects.get_or_create(filial=1)[0]
        cfg.lotacao_carreta_t, cfg.lotacao_caminhao_t = Decimal('30'), Decimal('14.5')
        cfg.save()
        with mock.patch('expedicaoFilial.erp_filial.cargas_periodo', return_value=[]) as cp:
            self.c.get('/expedicaoFilial/matriz/cargas/?inicio=2026-12-01&fim=2026-12-02')
        self.assertEqual(cp.call_args.kwargs['lotacoes'], {1: 30.0, 2: 14.5})

    def test_carga_avulsa_guarda_veiculo(self):
        r = self.c.post('/expedicaoFilial/cargas-avulsas/', {'data': '2026-12-01', 'descricao': 'cimento', 'volumes': 750,
                                                            'veiculo': 'caminhao'})
        self.assertEqual((r.status_code, r.data['veiculo']), (201, 'caminhao'), r.data)

    def test_foto_do_produto_pelo_esquema(self):
        import io, shutil, tempfile
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings
        from pedidosVenda.models import FotoProduto
        pasta = tempfile.mkdtemp()
        try:
            with override_settings(MEDIA_ROOT=pasta):
                buf = io.BytesIO()
                Image.new('RGB', (1200, 900), (10, 120, 200)).save(buf, 'JPEG')
                foto = lambda: SimpleUploadedFile('bag.jpg', buf.getvalue(), content_type='image/jpeg')
                url = '/expedicaoFilial/matriz/foto-produto/'
                self.assertEqual(self.c.post(url, {'codigo': 9001, 'arquivo': foto()}, format='multipart').status_code, 403)
                r = self.g.post(url, {'codigo': 9001, 'descricao': 'BIG BAG', 'arquivo': foto()}, format='multipart')
                self.assertEqual(r.status_code, 200, r.data)
                self.assertEqual(FotoProduto.objects.get().codigos, [9001])
                r2 = self.g.post(url, {'codigo': 9001, 'arquivo': foto()}, format='multipart')  # troca a mesma
                self.assertEqual((r2.status_code, FotoProduto.objects.count()), (200, 1))
        finally:
            shutil.rmtree(pasta, ignore_errors=True)

    def test_esquema_da_carga_traz_produtos_com_foto(self):
        from pedidosVenda.models import FotoProduto
        FotoProduto.objects.create(codigos=[2743], imagem='pedidosVenda/produtos/c.jpg', miniatura='pedidosVenda/produtos/c_mini.jpg')
        itens = {435672: [{'codigo': 2743, 'produto': 'CAL HIDRATADA', 'quantidade': 400.0, 'peso_kg': 8000.0},
                          {'codigo': 1, 'produto': 'OUTRO', 'quantidade': 10.0, 'peso_kg': 200.0}]}
        cab = [{'carga': 51945, 'descricao': 'SAO LEOPOLDO', 'entregas': []}]
        with mock.patch('expedicaoFilial.erp_filial.itens_carga', return_value=itens), \
                mock.patch('expedicaoFilial.erp_filial.cargas_periodo', return_value=cab) as cp:
            r = self.c.get('/expedicaoFilial/matriz/cargas/51945/')
        self.assertEqual(cp.call_args.kwargs['carga'], 51945)
        self.assertEqual(r.data['carga']['descricao'], 'SAO LEOPOLDO')
        self.assertEqual(r.status_code, 200)
        lista = r.data['itens']['435672']
        self.assertEqual(lista[0]['miniatura'], '/media/pedidosVenda/produtos/c_mini.jpg')
        self.assertIsNone(lista[1]['miniatura'])


class ComandoPrecosTest(TestCase):
    def test_carrega_tabela_e_aviso(self):
        call_command('carregar_dados_filial', '--sem-sga', verbosity=0)
        self.assertEqual(PrecoTabela.objects.count(), 33)
        colante = PrecoTabela.objects.get(produto='COLANTE AC-I INTERIOR')
        self.assertEqual((colante.linha, colante.frete, colante.preco_revenda), ('PRIMEX', 'argamassa', Decimal('15.01')))
        rj = Reajuste.objects.get()
        self.assertEqual(rj.avisos.filter(avisado=True).count(), 64)
        self.assertEqual(rj.avisos.get(cliente='FERRAGEM SANTOS').cliente_cod, 15072)
        call_command('carregar_dados_filial', '--sem-sga', verbosity=0)
        self.assertEqual(PrecoTabela.objects.count(), 33)
        self.assertEqual(Reajuste.objects.count(), 1)


# ── Foto da tabela de preços pelo nome (09/12/2026) ──
from expedicaoFilial.serializers import _palavras, foto_por_nome  # noqa: E402

_FOTOS_PRECO = [(_palavras(d), {'d': d}) for d in [
    'PRIMEX CONTRAPISO 25 KG', 'PRIMEX ARV-III REVESTIMENTO 20 KG', 'PRIMEX ARV-I MÉDIA 25 KG',
    'PRIMEX ARV-II GROSSA C/ FIBRAS 25 KG', 'PRIMEX MULTICHAPISCO 20 KG', 'PRIMEX COLANTE AC-II 20 KG',
    'PRIMEX COLANTE AC-III 20 KG', 'FINALIZA MASSA ACABAMENTO EM PASTA BALDE 25 KG',
    'FINALIZA MASSA ACABAMENTO EM PASTA SACO 15 KG', 'FINALIZA MASSA CORRIDA EM PASTA SACO 15 KG',
    'PRIMOR CAL VIRGEM CV-C 20 KG', 'PRIMOR SELEÇÃO CAL VIRGEM CV-C 20 KG', 'PRIMOR CAL HIDRATADA CH-I 20 KG',
    'PRIMOR CAL HIDRATADA CH-II 20 KG',
]]


def _casar(linha, produto, emb):
    f = foto_por_nome(linha, produto, emb, _FOTOS_PRECO)
    return f and f['d']


class FotoPrecoPorNomeTest(SimpleTestCase):
    def test_casa_pelo_nome_e_peso(self):
        self.assertEqual(_casar('PRIMEX', 'MEDIA ARV-I', '25KG'), 'PRIMEX ARV-I MÉDIA 25 KG')
        self.assertEqual(_casar('PRIMEX', 'GROSSA C/ FIBRA ARV-II', '25KG'), 'PRIMEX ARV-II GROSSA C/ FIBRAS 25 KG')
        self.assertEqual(_casar('PRIMEX', 'ARV-III', '20KG'), 'PRIMEX ARV-III REVESTIMENTO 20 KG')
        self.assertEqual(_casar('PRIMEX', 'MULTI CHAPISCO COLHER', '20KG'), 'PRIMEX MULTICHAPISCO 20 KG')
        self.assertEqual(_casar('PRIMEX', 'COLANTE AC-II EXTERIOR', '20KG'), 'PRIMEX COLANTE AC-II 20 KG')
        self.assertEqual(_casar('FINALIZA', 'MASSA ACABAMENTO EXTERNA EM PASTA', '25KG'),
                         'FINALIZA MASSA ACABAMENTO EM PASTA BALDE 25 KG')
        self.assertEqual(_casar('FINALIZA', 'MASSA ACABAMENTO EXTERNA EM PASTA', '15KG'),
                         'FINALIZA MASSA ACABAMENTO EM PASTA SACO 15 KG')

    def test_cal_sem_embalagem(self):
        self.assertEqual(_casar('PRIMOR', 'CAL HIDRATADA CHII', ''), 'PRIMOR CAL HIDRATADA CH-II 20 KG')
        self.assertEqual(_casar('PRIMOR', 'CAL VIRGEM SELEÇÃO', ''), 'PRIMOR SELEÇÃO CAL VIRGEM CV-C 20 KG')
        self.assertEqual(_casar('PRIMOR', 'CAL VIRGEM COMUM CV-C', ''), 'PRIMOR CAL VIRGEM CV-C 20 KG')

    def test_sem_foto_nao_inventa(self):
        # só a marca em comum não basta (era o "Contrapiso" para Assentamento e Piso)
        self.assertIsNone(_casar('PRIMEX', 'ASSENTAMENTO DE ALVENARIA AAV', '25KG'))
        self.assertIsNone(_casar('PRIMEX', 'PISO 5MPA', '25KG'))
        # peso diferente não casa (balde de 3 kg)
        self.assertIsNone(_casar('FINALIZA', 'MASSA ACABAMENTO EXTERNA EM PASTA', '3KG'))

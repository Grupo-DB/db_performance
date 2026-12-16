"""Itens críticos (08/12/2026)."""
import importlib
from datetime import date

import pandas as pd
from django.contrib.auth.models import Group, User
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient
from unittest import mock

from catalogos import almox_insumos as ins
from catalogos import almoxarifado as a
from catalogos import itens_criticos as ic
from catalogos.models import ItemCritico, ListaCritica
from catalogos.test_almoxarifado import GRUPOS, item

HOJE = date(2026, 12, 8)


def mov(*linhas):
    """(item, 'AAAA-MM-DD', quantidade consumida) — vira saída tipo 2 (quantidade negativa no SGA)."""
    return ins.preparar_movimento(pd.DataFrame([{'ESTQ': e, 'DIA': pd.Timestamp(d), 'TIPO': 2, 'QUANT': -q, 'VALOR': -q}
                                                for e, d, q in linhas]))


class SituacaoTests(SimpleTestCase):
    def test_regras(self):
        s = ic.situacao
        self.assertEqual(s(10, 1, 10, 30, None, True), 'sob_demanda')
        self.assertEqual(s(10, 0, None, 30, None, False), 'sem_consumo')
        self.assertEqual(s(0, 1, 0, 30, None, False), 'sem_estoque')
        self.assertEqual(s(20, 1, 20, 30, None, False), 'atencao')
        self.assertEqual(s(40, 1, 40, 30, None, False), 'ok')
        self.assertEqual(s(100, 1, 100, 30, 90, False), 'excesso')
        self.assertEqual(s(100, 1, 100, 30, None, False), 'ok')     # lista sem excesso


class ConsumoTests(SimpleTestCase):
    def test_meses_e_janelas(self):
        m = mov((1, '2026-12-08', 5), (1, '2026-11-20', 10), (1, '2026-10-01', 7), (1, '2025-12-15', 3), (2, '2026-12-01', 1))
        c = ic.consumo_por_item(m, HOJE, 90)
        self.assertEqual(c[1]['meses'][-1], 5)          # dez/26 até hoje
        self.assertEqual(c[1]['meses'][-2], 10)
        self.assertEqual(c[1]['meses'][0], 0)           # jan/26 (12 meses: jan..dez de 2026)
        self.assertEqual(c[1]['janelas'], {15: 5, 30: 15, 60: 15, 90: 22})
        self.assertEqual(c[1]['base'], 22)

    def test_devolucao_nao_fica_negativa(self):
        m = mov((1, '2026-12-08', -4), (1, '2026-12-01', 1))
        self.assertEqual(ic.consumo_por_item(m, HOJE, 30)[1]['janelas'][15], 0)


class MontarTests(TestCase):
    def setUp(self):
        df = a.preparar_itens(pd.DataFrame([item(1, 12, 30, 0), item(4, 12, 0, 0), item(7, 12, 500, 0)]), GRUPOS)
        a.juntar_compras(df, {4: [{'etapa': 'ordem', 'etapa_rotulo': 'Ordem de compra', 'ordem': 99, 'requisicao': 1,
                                   'detalhe': '', 'quantidade': 10.0}]})
        a.juntar_fotos(df, set())
        self.df = df
        self.lista = ListaCritica.objects.create(nome='Lub', base_dias=30, atencao_dias=30, excesso_dias=90)
        for c in (1, 4, 7, 9):
            ItemCritico.objects.create(lista=self.lista, codigo=c, nao_comprar=(c == 9))

    def test_lista(self):
        m = mov((1, '2026-12-01', 60), (4, '2026-12-01', 30), (7, '2026-12-01', 30))
        d = ic.montar([self.lista], {0: self.df}, {0: m}, HOJE)
        itens = {i['codigo']: i for i in d['listas'][0]['itens']}
        self.assertEqual(itens[1]['situacao'], 'atencao')        # 30 ÷ 2/dia = 15 dias < 30
        self.assertEqual(itens[1]['cobertura_dias'], 15)
        self.assertEqual(itens[1]['custo'], 10.0)                # valor ÷ saldo (o df não guarda o CUSTO)
        self.assertEqual(itens[1]['sugestao'], 30)                # cobrir 30 dias = 60 − 30
        self.assertEqual(itens[4]['situacao'], 'sem_estoque')
        self.assertEqual(itens[4]['sugestao'], 20)                # 30 − 0 − 10 em compra
        self.assertTrue(itens[4]['compra_texto'].startswith('Ordem de compra 99'))
        self.assertEqual(itens[7]['situacao'], 'excesso')         # 500 dias
        self.assertFalse(itens[9]['existe'])
        self.assertEqual(itens[9]['situacao'], 'sob_demanda')
        r = d['listas'][0]['resumo']
        self.assertEqual((r['atencao'], r['sem_estoque'], r['excesso'], r['alerta_sem_compra']), (1, 1, 1, 1))

    def test_media_12m_quando_a_base_nao_pega(self):
        # 16/12/2026: revestimento sem saída nos últimos 30 dias mas com 73 no ano → média de 365 dias, não "sem consumo".
        m = mov((1, '2026-12-01', 60), (4, '2026-06-10', 73), (7, '2025-01-05', 30))
        d = ic.montar([self.lista], {0: self.df}, {0: m}, HOJE)
        itens = {i['codigo']: i for i in d['listas'][0]['itens']}
        self.assertFalse(itens[1]['media_12m'])
        self.assertTrue(itens[4]['media_12m'])
        self.assertEqual((itens[4]['consumo_dia'], itens[4]['situacao']), (0.2, 'sem_estoque'))
        self.assertEqual((itens[7]['media_12m'], itens[7]['situacao']), (False, 'sem_consumo'))   # nada no último ano

    def test_sem_aviso_acompanha_mas_nao_avisa(self):
        # 15/12/2026: "marcar para um item não gerar avisos" — situação real guardada, sugestão e somas seguem.
        ItemCritico.objects.filter(lista=self.lista, codigo__in=(1, 4)).update(sem_aviso=True)
        m = mov((1, '2026-12-01', 60), (4, '2026-12-01', 30), (7, '2026-12-01', 30))
        d = ic.montar([self.lista], {0: self.df}, {0: m}, HOJE)
        itens = {i['codigo']: i for i in d['listas'][0]['itens']}
        self.assertEqual((itens[1]['situacao'], itens[1]['situacao_real']), ('silenciado', 'atencao'))
        self.assertEqual(itens[1]['sugestao'], 30)
        self.assertEqual((itens[4]['situacao'], itens[4]['situacao_real']), ('silenciado', 'sem_estoque'))
        r = d['listas'][0]['resumo']
        self.assertEqual((r['atencao'], r['sem_estoque'], r['silenciado'], r['alerta_sem_compra']), (0, 0, 2, 0))


class MigrationSemeiaTests(TestCase):
    def test_semeia_as_quatro_listas(self):
        from django.apps import apps
        mig = importlib.import_module('catalogos.migrations.0020_itens_criticos')
        mig.semear(apps, None)
        self.assertEqual(list(ListaCritica.objects.values_list('nome', 'filial')),
                         [('Lubrificantes', 0), ('Correia em V', 0), ('Embalagens e insumos · Matriz', 0),
                          ('Embalagens e insumos · ATM', 3)])
        self.assertEqual(ItemCritico.objects.filter(lista__nome='Correia em V', nao_comprar=True).count(), 29)
        self.assertTrue(ItemCritico.objects.filter(codigo=20965, observacao='EM O.C 142240').exists())


class ApiTests(TestCase):
    def setUp(self):
        self.gestor = User.objects.create_user('g')
        self.gestor.groups.add(Group.objects.create(name='comprasGestor'))
        self.comprador = User.objects.create_user('c')
        self.comprador.groups.add(Group.objects.create(name='comprasComprador'))
        self.fora = User.objects.create_user('f')
        self.lista = ListaCritica.objects.create(nome='Lub')
        self.item = ItemCritico.objects.create(lista=self.lista, codigo=282)

    def cli(self, u):
        c = APIClient()
        c.force_authenticate(u)
        return c

    def test_painel_acesso(self):
        with mock.patch.object(ic, 'painel', return_value={'listas': []}):
            self.assertEqual(self.cli(self.fora).get('/catalogos/erp/almoxarifado/criticos/').status_code, 403)
            r = self.cli(self.comprador).get('/catalogos/erp/almoxarifado/criticos/')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.data['pode_editar'])

    def test_observacao_e_estrutura(self):
        url = f'/catalogos/erp/almoxarifado/criticos/itens/{self.item.pk}/'
        r = self.cli(self.comprador).patch(url, {'observacao': 'EM O.C 1'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.item.refresh_from_db()
        self.assertEqual((self.item.observacao, self.item.observacao_por), ('EM O.C 1', self.comprador))
        self.assertEqual(self.cli(self.comprador).patch(url, {'nao_comprar': True}, format='json').status_code, 403)
        self.assertEqual(self.cli(self.gestor).patch(url, {'nao_comprar': True}, format='json').status_code, 200)
        self.assertEqual(self.cli(self.comprador).delete(url).status_code, 403)

    def test_incluir_e_lista(self):
        c = self.cli(self.gestor)
        r = c.post('/catalogos/erp/almoxarifado/criticos/itens/', {'lista': self.lista.pk, 'codigo': 300}, format='json')
        self.assertEqual(r.status_code, 201)
        r = c.post('/catalogos/erp/almoxarifado/criticos/itens/', {'lista': self.lista.pk, 'codigo': 300}, format='json')
        self.assertEqual(r.status_code, 400)
        r = c.patch(f'/catalogos/erp/almoxarifado/criticos/listas/{self.lista.pk}/', {'atencao_dias': 60, 'excesso_dias': 30}, format='json')
        self.assertEqual(r.status_code, 400)                      # excesso ≤ atenção
        r = c.patch(f'/catalogos/erp/almoxarifado/criticos/listas/{self.lista.pk}/', {'atencao_dias': 45, 'excesso_dias': 120, 'base_dias': 365}, format='json')
        self.assertEqual((r.status_code, r.data['excesso_dias']), (200, 120))
        r = c.post('/catalogos/erp/almoxarifado/criticos/listas/', {'nome': 'Rolamentos', 'filial': 0}, format='json')
        self.assertEqual(r.status_code, 201)


class EmbalagensResumoTests(SimpleTestCase):
    from catalogos import embalagens_resumo as er

    GRUPOS = pd.DataFrame([
        {'GALMCOD': 1, 'GALMNOME': 'MATERIA PRIMA / EMBALAGEM', 'GALMGALMPAI': 0},
        {'GALMCOD': 2, 'GALMNOME': 'EMBALAGEM', 'GALMGALMPAI': 1},
        {'GALMCOD': 3, 'GALMNOME': 'PAPEL', 'GALMGALMPAI': 2},
        {'GALMCOD': 4, 'GALMNOME': 'ARGAMASSA', 'GALMGALMPAI': 3},
        {'GALMCOD': 5, 'GALMNOME': 'PALLETS (USADO)', 'GALMGALMPAI': 2},
        {'GALMCOD': 6, 'GALMNOME': 'FILME STRECH', 'GALMGALMPAI': 2},
        {'GALMCOD': 9, 'GALMNOME': 'EMBALAGEM', 'GALMGALMPAI': 8},     # outro "EMBALAGEM", fora da árvore
    ])

    def test_classifica_tipo_e_produto(self):
        c = self.er.classificar(self.GRUPOS)
        self.assertEqual(c[4], ('Papel', 'Argamassa'))
        self.assertEqual(c[5], ('Palete', 'Geral'))
        self.assertEqual(c[6], ('Filme Stretch', 'Geral'))
        self.assertNotIn(9, c)

    def test_montar_por_filial(self):
        c = self.er.classificar(self.GRUPOS)
        itens = pd.DataFrame([{'ESTQCOD': 10, 'ESTQNOME': 'SACO', 'ESTQGALM': 4, 'ESPSIGLA': 'UN'},
                              {'ESTQCOD': 11, 'ESTQNOME': 'PALETE', 'ESTQGALM': 5, 'ESPSIGLA': 'PC'}])
        baixas = pd.DataFrame([{'ESTQ': 10, 'FIL': 0, 'MES': 202601, 'QUANT': 100, 'CUSTO': 50},
                               {'ESTQ': 11, 'FIL': 3, 'MES': 202601, 'QUANT': 2, 'CUSTO': 30},
                               {'ESTQ': 10, 'FIL': 0, 'MES': 202501, 'QUANT': 100, 'CUSTO': 40}])
        rec = {(202601, 0): 1000.0, (202601, 3): 100.0, (202501, 0): 800.0}
        hoje = date(2026, 3, 10)
        d = self.er.montar(baixas, itens, c, rec, 2026, hoje)
        jan = d['meses'][12]
        self.assertEqual((jan['custo'], jan['receita']), (80.0, 1100.0))
        self.assertIsNone(d['meses'][15]['custo'])                      # abril/26 ainda não chegou
        self.assertTrue(d['meses'][14]['aberto'])
        self.assertEqual(d['totais']['comparavel']['ate_mes'], 2)
        self.assertEqual(d['top_itens'][0]['unitario'], 0.5)
        m = self.er.montar(baixas, itens, c, rec, 2026, hoje, filial=0)
        self.assertEqual(m['meses'][12]['pct'], 5.0)                     # 50 ÷ 1000 — receita só da Matriz
        self.assertEqual(m['por_tipo'][0]['variacao'], 25.0)            # 50 × 40 no mesmo período
        f = self.er.por_filial(baixas, rec, 2026, {0: 'Matriz', 3: 'ATM'})
        self.assertEqual([(x['nome'], x['pct']) for x in f], [('Matriz', 5.0), ('ATM', 30.0)])


class PrazosPorItemESecaoTests(TestCase):
    def setUp(self):
        self.lista = ListaCritica.objects.create(nome='Emb', base_dias=30, atencao_dias=30, excesso_dias=90,
                                                 regras_secao={'Big Bag': {'atencao_dias': 60, 'excesso_dias': 0}})
        self.gestor = User.objects.create_user('g2')
        self.gestor.groups.add(Group.objects.get_or_create(name='comprasGestor')[0])

    def test_item_secao_lista(self):
        lista = ItemCritico.objects.create(lista=self.lista, codigo=1, secao='Papel')
        secao = ItemCritico.objects.create(lista=self.lista, codigo=2, secao='Big Bag')
        item = ItemCritico.objects.create(lista=self.lista, codigo=3, secao='Big Bag', atencao_dias=15, excesso_dias=40)
        self.assertEqual((ic.regra(lista, self.lista)['atencao_dias'], ic.regra(lista, self.lista)['excesso_dias']), (30, 90))
        r = ic.regra(secao, self.lista)
        self.assertEqual((r['atencao_dias'], r['excesso_dias'], r['origem_atencao'], r['origem_excesso']), (60, None, 'secao', 'secao'))
        r = ic.regra(item, self.lista)
        self.assertEqual((r['atencao_dias'], r['excesso_dias'], r['origem_atencao']), (15, 40, 'item'))

    def test_situacao_usa_o_prazo_do_item(self):
        df = a.preparar_itens(pd.DataFrame([item(5, 12, 40, 0)]), GRUPOS)
        a.juntar_compras(df, {})
        a.juntar_fotos(df, set())
        ItemCritico.objects.create(lista=self.lista, codigo=5, secao='Big Bag')    # 40 dias < 60 da seção
        d = ic.montar([self.lista], {0: df}, {0: mov((5, '2026-12-01', 30))}, HOJE)
        it = d['listas'][0]['itens'][0]
        self.assertEqual((it['cobertura_dias'], it['situacao'], it['sugestao']), (40, 'atencao', 20))

    def test_api(self):
        c = APIClient()
        c.force_authenticate(self.gestor)
        it = ItemCritico.objects.create(lista=self.lista, codigo=9)
        url = f'/catalogos/erp/almoxarifado/criticos/itens/{it.pk}/'
        self.assertEqual(c.patch(url, {'atencao_dias': 45, 'excesso_dias': 20}, format='json').status_code, 400)
        r = c.patch(url, {'atencao_dias': 45, 'excesso_dias': ''}, format='json')
        self.assertEqual((r.status_code, r.data['atencao_dias'], r.data['excesso_dias']), (200, 45, None))
        url_l = f'/catalogos/erp/almoxarifado/criticos/listas/{self.lista.pk}/'
        r = c.patch(url_l, {'regras_secao': {'Papel': {'atencao_dias': 20, 'excesso_dias': ''}, 'Vazia': {}}}, format='json')
        self.assertEqual((r.status_code, r.data['regras_secao']), (200, {'Papel': {'atencao_dias': 20}}))
        r = c.patch(url_l, {'regras_secao': {'Papel': {'atencao_dias': 50, 'excesso_dias': 40}}}, format='json')
        self.assertEqual(r.status_code, 400)


class CoberturaDoGrupoTests(SimpleTestCase):
    def it(self, secao, saldo, dia, un='UN', nc=False, existe=True, sit='ok', valor=0.0, dia_valor=0.0):
        return {'secao': secao, 'saldo': saldo, 'consumo_dia': dia, 'unidade': un, 'nao_comprar': nc, 'existe': existe, 'situacao': sit,
                'valor': valor, 'consumo_dia_valor': dia_valor}

    def test_soma_por_secao(self):
        from types import SimpleNamespace as NS
        lista = NS(atencao_dias=30, excesso_dias=90, regras_secao={'Big Bag': {'atencao_dias': 60}})
        itens = [self.it('Big Bag', 0, 2, sit='sem_estoque'), self.it('Big Bag', 100, 1), self.it('Big Bag', 50, 5, nc=True),
                 self.it('Areia', 10, 1, 'TN', valor=1000, dia_valor=50), self.it('Areia', 10, 1, 'KG', valor=200, dia_valor=10),
                 self.it('', 5, 1)]
        g = {x['secao']: x for x in ic.grupos_secao(itens, lista)}
        self.assertEqual(list(g), ['Big Bag', 'Areia'])                       # sem seção não entra
        bb = g['Big Bag']
        self.assertEqual((bb['somados'], bb['saldo'], bb['cobertura_dias'], bb['situacao'], bb['alertas']), (2, 100, 33.3, 'atencao', 1))
        self.assertEqual(bb['base'], 'quantidade')
        ar = g['Areia']                                                        # TN + KG: soma em valor
        self.assertEqual((ar['unidades_mistas'], ar['base'], ar['saldo'], ar['cobertura_dias'], ar['situacao']), (True, 'valor', 1200, 20.0, 'atencao'))

    def test_sobra_de_um_item_nao_cobre_os_outros(self):
        from types import SimpleNamespace as NS
        lista = NS(atencao_dias=30, excesso_dias=None, regras_secao={})
        itens = [self.it('E', 10000, 1), self.it('E', 0, 1, sit='sem_estoque'), self.it('E', 500, 0)]   # 1 item sobrando, 1 zerado, 1 parado
        g = ic.grupos_secao(itens, lista)[0]
        self.assertEqual((g['saldo'], g['cobertura_dias']), (365, 182.5))

    def test_lista_toda(self):
        g = ic.somar_conjunto([self.it('', 30, 1), self.it('A', 0, 1, sit='sem_estoque')], 30, None)
        self.assertEqual((g['cobertura_dias'], g['situacao'], g['alertas'], g['itens']), (15.0, 'atencao', 1, 2))


class GrupoDoSgaTests(TestCase):
    """09/12: a lista acompanha grupos do SGA — item ativo novo entra sozinho, com o selo "Novo"."""

    def setUp(self):
        df = a.preparar_itens(pd.DataFrame([
            item(1, 12, 5, 0),     # já na lista
            item(2, 11, 0, 0),     # morto: sem saldo, sem consumo, sem compra
            item(3, 11, 0, 0),     # sem saldo, mas em compra
            item(5, 12, 3, 0),     # tirado à mão
            item(6, 12, 1, 0),     # novo, mesmo grupo do item 1
        ]), GRUPOS)
        a.juntar_compras(df, {3: [{'etapa': 'ordem', 'etapa_rotulo': 'Ordem', 'ordem': 1, 'requisicao': 1,
                                   'detalhe': '', 'quantidade': 1.0}]})
        self.df, self.pai = df, a.arvore(GRUPOS)[2]
        self.lista = ListaCritica.objects.create(nome='Ferramentas', grupos_sga=[{'codigo': 10, 'nome': 'FERRAMENTAS'}],
                                                 codigos_fora=[5])
        ItemCritico.objects.create(lista=self.lista, codigo=1, secao='Chaves')

    def test_entra_so_item_ativo_que_falta(self):
        self.assertEqual(ic.sincronizar(self.lista, self.df, self.pai), 2)
        novos = {i.codigo: i for i in self.lista.itens.filter(origem='grupo')}
        self.assertEqual(set(novos), {3, 6})
        self.assertEqual(novos[6].secao, 'Chaves')          # mesma seção dos itens do grupo 12
        self.assertEqual(novos[3].secao, 'FERRAMENTAS')      # grupo 11 sem item na lista: nome do grupo escolhido
        self.assertTrue(ic._novo(novos[6]))
        self.assertEqual(ic.sincronizar(self.lista, self.df, self.pai), 0)

    def test_sem_secao_ganha_o_nome_do_grupo(self):
        # Itens que entraram antes de 10/12 sem seção passam a aparecer nos prazos por seção.
        ItemCritico.objects.create(lista=self.lista, codigo=3, secao='', origem='grupo')
        ItemCritico.objects.create(lista=self.lista, codigo=9, secao='', origem='manual')
        ic.sincronizar(self.lista, self.df, self.pai)
        self.assertEqual(self.lista.itens.get(codigo=3).secao, 'FERRAMENTAS')
        self.assertEqual(self.lista.itens.get(codigo=9).secao, '')      # incluído à mão: fica como está

    def test_api_secao_nos_sem_secao(self):
        g = User.objects.create_user('g3')
        g.groups.add(Group.objects.get_or_create(name='comprasGestor')[0])
        c = APIClient()
        c.force_authenticate(g)
        ItemCritico.objects.create(lista=self.lista, codigo=21, secao='')
        ItemCritico.objects.create(lista=self.lista, codigo=22, secao='Chaves')
        r = c.patch(f'/catalogos/erp/almoxarifado/criticos/listas/{self.lista.pk}/', {'secao_sem_secao': 'FERRAMENTAS'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertGreaterEqual(r.data['secionados'], 1)
        self.assertEqual(self.lista.itens.get(codigo=21).secao, 'FERRAMENTAS')
        self.assertEqual(self.lista.itens.get(codigo=22).secao, 'Chaves')          # quem já tinha seção fica
        self.assertFalse(self.lista.itens.filter(secao='').exists())

    def test_api_remover_secao(self):
        g = User.objects.create_user('g2')
        g.groups.add(Group.objects.create(name='comprasGestor'))
        c = APIClient()
        c.force_authenticate(g)
        ItemCritico.objects.create(lista=self.lista, codigo=6, secao='Chaves')
        ItemCritico.objects.create(lista=self.lista, codigo=3, secao='Outra')
        self.lista.regras_secao = {'Chaves': {'atencao_dias': 10}, 'Outra': {'atencao_dias': 20}}
        self.lista.save()
        r = c.patch(f'/catalogos/erp/almoxarifado/criticos/listas/{self.lista.pk}/', {'remover_secoes': ['Chaves']}, format='json')
        self.assertEqual((r.status_code, r.data['removidos']), (200, 2))
        self.lista.refresh_from_db()
        self.assertEqual(sorted(self.lista.itens.values_list('codigo', flat=True)), [3])
        self.assertEqual(self.lista.codigos_fora, [1, 5, 6])            # não voltam pelo grupo
        self.assertEqual(self.lista.regras_secao, {'Outra': {'atencao_dias': 20}})

    def test_carga_inicial_sem_selo(self):
        ic.sincronizar(self.lista, self.df, self.pai, inicial=True)
        self.assertFalse(any(ic._novo(i) for i in self.lista.itens.all()))

    def test_montar_marca_novo(self):
        ic.sincronizar(self.lista, self.df, self.pai)
        a.juntar_fotos(self.df, set())
        d = ic.montar([self.lista], {0: self.df}, {}, HOJE)['listas'][0]
        itens = {i['codigo']: i for i in d['itens']}
        self.assertEqual((itens[1]['novo'], itens[6]['novo'], itens[6]['origem']), (False, True, 'grupo'))
        self.assertEqual(d['resumo']['novos'], 2)

    def test_arvore_so_com_ativos(self):
        arv = {g['codigo']: g for g in ic.arvore_grupos(self.df, GRUPOS)}
        self.assertEqual(arv[10]['ativos'], 4)               # 1, 3, 5, 6 (o 2 é morto)
        self.assertEqual(arv[12]['caminho'], 'FERRAMENTAS › MANUAIS › CHAVES')
        self.assertNotIn(30, arv)

    def test_api_tirar_incluir_e_escolher_grupo(self):
        g = User.objects.create_user('g')
        g.groups.add(Group.objects.create(name='comprasGestor'))
        c = APIClient()
        c.force_authenticate(g)
        um = self.lista.itens.get(codigo=1)
        self.assertEqual(c.delete(f'/catalogos/erp/almoxarifado/criticos/itens/{um.pk}/').status_code, 204)
        self.lista.refresh_from_db()
        self.assertEqual(self.lista.codigos_fora, [1, 5])
        r = c.post('/catalogos/erp/almoxarifado/criticos/itens/', {'lista': self.lista.pk, 'codigo': 5}, format='json')
        self.assertEqual(r.status_code, 201)
        self.lista.refresh_from_db()
        self.assertEqual(self.lista.codigos_fora, [1])
        self.assertTrue(ic._novo(self.lista.itens.get(codigo=5)))

        nova = ListaCritica.objects.create(nome='Chaves')
        with mock.patch.object(a, '_preparado', return_value=(self.df, {'grupos': GRUPOS}, {})):
            r = c.patch(f'/catalogos/erp/almoxarifado/criticos/listas/{nova.pk}/', {'grupos_sga': [12]}, format='json')
            self.assertEqual((r.status_code, r.data['entraram']), (200, 3))   # 1, 5, 6
            self.assertEqual(r.data['grupos_sga'], [{'codigo': 12, 'nome': 'CHAVES'}])
            self.assertFalse(any(ic._novo(i) for i in nova.itens.all()))
            r = c.patch(f'/catalogos/erp/almoxarifado/criticos/listas/{nova.pk}/', {'grupos_sga': [999]}, format='json')
            self.assertEqual(r.status_code, 400)
            r = c.get('/catalogos/erp/almoxarifado/criticos/grupos/?filial=0')
            self.assertEqual(r.status_code, 200)
            self.assertIn(10, [x['codigo'] for x in r.data['grupos']])


class SomarFabricaTests(TestCase):
    """10/12/2026: flag por ITEM que faz a projeção dele contar GERAL + FÁBRICA (padrão: só o almox)."""
    def setUp(self):
        df = a.preparar_itens(pd.DataFrame([item(1, 12, 30, 0), item(2, 12, 0, 0)]), GRUPOS)
        a.juntar_compras(df, {})
        a.juntar_fotos(df, set())
        df['SALDO_FABRICA'] = [40.0 if c == 1 else 10.0 for c in df.ESTQCOD]
        self.df = df
        self.lista = ListaCritica.objects.create(nome='Emb', base_dias=30, atencao_dias=30)
        self.it = {c: ItemCritico.objects.create(lista=self.lista, codigo=c, secao='Sacos') for c in (1, 2)}
        self.mov = mov((1, '2026-12-01', 60), (2, '2026-12-01', 60))

    def itens(self):
        d = ic.montar([self.lista], {0: self.df}, {0: self.mov}, HOJE)
        return {i['codigo']: i for i in d['listas'][0]['itens']}, d['listas'][0]

    def test_padrao_so_o_almox(self):
        it, _ = self.itens()
        self.assertEqual((it[1]['cobertura_dias'], it[1]['sugestao'], it[1]['saldo_fabrica'], it[1]['somar_fabrica']), (15, 30, 40, False))
        self.assertEqual(it[2]['situacao'], 'sem_estoque')

    def test_flag_do_item_so_vale_para_ele(self):
        self.it[1].somar_fabrica = True
        self.it[1].save()
        self.lista.somar_fabrica = True                           # a flag antiga da lista não vale mais
        self.lista.save()
        it, l = self.itens()
        self.assertEqual(it[1]['saldo'], 30)                      # o GERAL continua aparecendo como antes
        self.assertEqual(it[1]['estoque_projecao'], 70)
        self.assertEqual((it[1]['cobertura_dias'], it[1]['situacao'], it[1]['sugestao']), (35, 'ok', 0))
        self.assertEqual((it[2]['estoque_projecao'], it[2]['situacao']), (0, 'sem_estoque'))   # item 2 sem a flag
        self.assertEqual(l['grupos'][0]['saldo'], 70)              # a seção soma a projeção de cada item (70 + 0)

    def test_api_salva_a_flag_do_item(self):
        g = User.objects.create_user('g')
        g.groups.add(Group.objects.create(name='comprasGestor'))
        c = APIClient()
        c.force_authenticate(g)
        r = c.patch(f'/catalogos/erp/almoxarifado/criticos/itens/{self.it[1].pk}/', {'somar_fabrica': True}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data['somar_fabrica'])
        self.it[1].refresh_from_db()
        self.assertTrue(self.it[1].somar_fabrica)
        comp = User.objects.create_user('c')
        comp.groups.add(Group.objects.create(name='comprasComprador'))
        c.force_authenticate(comp)
        r = c.patch(f'/catalogos/erp/almoxarifado/criticos/itens/{self.it[1].pk}/', {'somar_fabrica': False}, format='json')
        self.assertEqual(r.status_code, 403)                       # como prazos e "não comprar": só quem edita a lista


class ListasPessoaisTests(TestCase):
    """14/12/2026: cada usuário com as próprias listas; observação compartilhada por compra."""

    def setUp(self):
        g = Group.objects.create(name='comprasComprador')
        self.ana = User.objects.create_user('ana')
        self.ana.groups.add(g)
        self.bia = User.objects.create_user('bia')
        self.bia.groups.add(g)
        self.fora = User.objects.create_user('fora')
        self.empresa = ListaCritica.objects.create(nome='Lub')

    def cli(self, u):
        c = APIClient()
        c.force_authenticate(u)
        return c

    def test_cria_e_mexe_so_na_propria(self):
        a = self.cli(self.ana)
        r = a.post('/catalogos/erp/almoxarifado/criticos/listas/', {'nome': 'Meus filtros', 'pessoal': True}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertTrue(r.data['pessoal'])
        lista = ListaCritica.objects.get(pk=r.data['id'])
        self.assertEqual(lista.dono, self.ana)
        # comprador não cria lista da empresa
        self.assertEqual(a.post('/catalogos/erp/almoxarifado/criticos/listas/', {'nome': 'X'}, format='json').status_code, 403)
        # inclui, muda seção e tira item da própria lista (sem ser do grupo de editar)
        r = a.post('/catalogos/erp/almoxarifado/criticos/itens/', {'lista': lista.pk, 'codigo': 500}, format='json')
        self.assertEqual(r.status_code, 201)
        url = f'/catalogos/erp/almoxarifado/criticos/itens/{r.data["id"]}/'
        self.assertEqual(a.patch(url, {'secao': 'FILTROS'}, format='json').status_code, 200)
        # a outra pessoa não vê nem mexe
        b = self.cli(self.bia)
        self.assertEqual(b.patch(url, {'observacao': 'x'}, format='json').status_code, 404)
        self.assertEqual(b.delete(f'/catalogos/erp/almoxarifado/criticos/listas/{lista.pk}/').status_code, 404)
        self.assertEqual(b.post('/catalogos/erp/almoxarifado/criticos/itens/', {'lista': lista.pk, 'codigo': 1}, format='json').status_code, 404)
        self.assertEqual(b.get('/catalogos/erp/almoxarifado/minhas-listas/').data, [])
        r = a.get('/catalogos/erp/almoxarifado/minhas-listas/')
        self.assertEqual([(l['nome'], [i['codigo'] for i in l['itens']]) for l in r.data], [('Meus filtros', [500])])
        self.assertEqual(a.delete(url).status_code, 204)
        self.assertEqual(a.delete(f'/catalogos/erp/almoxarifado/criticos/listas/{lista.pk}/').status_code, 204)

    def test_painel_mostra_empresa_e_as_proprias(self):
        ListaCritica.objects.create(nome='Da Ana', dono=self.ana)
        ListaCritica.objects.create(nome='Da Bia', dono=self.bia)
        self.assertEqual([l.nome for l in ic.listas_visiveis(self.ana)], ['Lub', 'Da Ana'])
        self.assertEqual([l.nome for l in ic.listas_visiveis(self.bia)], ['Lub', 'Da Bia'])
        self.assertTrue(ic.lista_dict(ListaCritica.objects.get(nome='Da Ana'))['pessoal'])
        with mock.patch.object(ic, 'painel', return_value={'listas': []}) as p:
            self.cli(self.ana).get('/catalogos/erp/almoxarifado/criticos/')
        self.assertEqual(p.call_args.kwargs['usuario'], self.ana)

    def test_observacao_da_compra_compartilhada(self):
        url = '/catalogos/erp/almoxarifado/compras/observacoes/'
        self.assertEqual(self.cli(self.fora).get(url).status_code, 403)
        r = self.cli(self.ana).put(url, {'requisicao': 77051, 'codigo': 318, 'texto': ' fornecedor prometeu 20/12 '}, format='json')
        self.assertEqual((r.status_code, r.data['chave'], r.data['obs']['texto']), (200, '77051:318', 'fornecedor prometeu 20/12'))
        r = self.cli(self.bia).get(url)
        self.assertEqual(r.data['77051:318']['autor'], 'ana')
        self.cli(self.bia).put(url, {'requisicao': 77051, 'codigo': 318, 'texto': 'chega dia 22'}, format='json')
        self.assertEqual(self.cli(self.ana).get(url).data['77051:318']['autor'], 'bia')
        self.cli(self.ana).put(url, {'requisicao': 77051, 'codigo': 318, 'texto': ''}, format='json')
        self.assertEqual(self.cli(self.ana).get(url).data, {})
        self.assertEqual(self.cli(self.ana).put(url, {'requisicao': 'x', 'codigo': 1, 'texto': 'a'}, format='json').status_code, 400)


class VisualizacoesTests(TestCase):
    """15/12/2026: visualizações (conjuntos de listas): cada unidade monta a sua sem mexer nas outras."""

    def setUp(self):
        self.gestor = User.objects.create_user('g')
        self.gestor.groups.add(Group.objects.create(name='comprasGestor'))
        self.comprador = User.objects.create_user('c')
        self.comprador.groups.add(Group.objects.create(name='comprasComprador'))

    def cli(self, u):
        c = APIClient()
        c.force_authenticate(u)
        return c

    def test_criar_mover_apagar(self):
        from .models import VisualizacaoCritica
        base = '/catalogos/erp/almoxarifado/criticos/visualizacoes/'
        padrao = ic.visualizacoes()[0]
        self.assertEqual(padrao['nome'], 'DB Matriz')
        g = self.cli(self.gestor)
        self.assertEqual(self.cli(self.comprador).post(base, {'nome': 'ATM'}, format='json').status_code, 403)
        self.assertEqual(g.post(base, {'nome': 'db matriz'}, format='json').status_code, 400)
        r = g.post(base, {'nome': 'ATM'}, format='json')
        self.assertEqual(r.status_code, 201)
        atm = r.data['id']
        # lista nova sem visualização vai para a primeira; com, para a escolhida
        r1 = g.post('/catalogos/erp/almoxarifado/criticos/listas/', {'nome': 'Lub matriz'}, format='json')
        r2 = g.post('/catalogos/erp/almoxarifado/criticos/listas/', {'nome': 'Embalagens ATM', 'filial': 3, 'visualizacao': atm}, format='json')
        self.assertEqual((r1.data['visualizacao'], r2.data['visualizacao']), (padrao['id'], atm))
        # pessoal de quem não edita também escolhe a visualização
        r3 = self.cli(self.comprador).post('/catalogos/erp/almoxarifado/criticos/listas/', {'nome': 'Minha', 'pessoal': True, 'visualizacao': atm}, format='json')
        self.assertEqual(r3.data['visualizacao'], atm)
        self.assertEqual(g.post('/catalogos/erp/almoxarifado/criticos/listas/', {'nome': 'X', 'visualizacao': 999}, format='json').status_code, 400)
        # não apaga com lista da empresa dentro; mover a lista libera
        self.assertEqual(g.delete(f'{base}{atm}/').status_code, 400)
        g.patch(f'/catalogos/erp/almoxarifado/criticos/listas/{r2.data["id"]}/', {'visualizacao': padrao['id']}, format='json')
        self.assertEqual(g.patch(f'{base}{atm}/', {'nome': 'UP ATM'}, format='json').data['nome'], 'UP ATM')
        self.assertEqual(g.delete(f'{base}{atm}/').status_code, 204)
        self.assertEqual(ListaCritica.objects.get(pk=r3.data['id']).visualizacao_id, padrao['id'])   # a pessoal volta para a primeira
        self.assertEqual(g.delete(f'{base}{padrao["id"]}/').status_code, 400)                          # tem lista da empresa
        self.assertEqual(VisualizacaoCritica.objects.count(), 1)

from datetime import date, datetime
from unittest import mock

import pandas as pd
from django.contrib.auth.models import Group, User
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from catalogos import posicao_estoque as pe

GRUPOS = pd.DataFrame([
    # cod, nome, pai, bloq, servico
    (10, 'MECANICA', 0, 'N', 'N'),
    (11, 'ROLAMENTOS', 10, 'N', 'N'),
    (12, 'FILTROS', 10, 'S', 'N'),       # bloqueado: fora
    (13, 'SERVICO TERCEIRO', 10, 'N', 'S'),  # serviço, mas o pai não: entra (regra OR do SGA)
    (20, 'SERVICOS', 0, 'N', 'S'),
    (21, 'MAO DE OBRA', 20, 'N', 'S'),   # serviço em toda a cadeia: fora
    (30, 'ELETRICA', 0, 'N', 'N'),
], columns=['GALMCOD', 'GALMNOME', 'GALMGALMPAI', 'GALMBLOQ', 'GALMSERVICO'])


def _linha(cod, nome, grupo=11, gnome='ROLAMENTOS', estoque=10.0, custo=2.0, minimo=1.0, loc1='ALMOX CENTRAL',
           loc2='A', baixa=None, ultima='2026-12-01', tipo=0):
    return {'GALMCOD': grupo, 'GALMNOME': gnome, 'ESTQCOD': cod, 'ESTQNOME': nome, 'REF': 'R' + str(cod),
            'ESPSIGLA': 'UN', 'MARCA': None, 'FILIAL': 0, 'TIPO': tipo, 'ESTOQUEMIN': minimo, 'ESTOQUE': estoque, 'CUSTO': custo,
            'BAIXA_PENDENTE': baixa, 'ALMOXARIFADO': loc1, 'PRATELEIRA': loc2, 'COLUNA': None, 'BOX': None,
            'ULTIMA_ALTERACAO': pd.Timestamp(ultima)}


class GruposTest(SimpleTestCase):
    def test_filtro_pega_descendentes_como_o_sga(self):
        nos = pe.arvore(GRUPOS)
        self.assertEqual(pe.grupos_do_filtro(10, nos), {10, 11, 13})
        self.assertEqual(pe.grupos_do_filtro(20, nos), set())
        self.assertEqual(pe.grupos_do_filtro(11, nos), {11})

    def test_opcoes_tem_caminho_e_tiram_bloqueado(self):
        ops = {g['codigo']: g for g in pe.opcoes_grupos(pe.arvore(GRUPOS))}
        self.assertNotIn(12, ops)
        self.assertEqual(ops[11]['caminho'], 'MECANICA › ROLAMENTOS')
        self.assertEqual(ops[11]['nivel'], 1)


class AgruparTest(SimpleTestCase):
    def test_soma_posicoes_do_mesmo_item_e_media_do_custo(self):
        df = pd.DataFrame([_linha(1, 'ROLAMENTO 6205', estoque=10, custo=2, baixa=1),
                           _linha(1, 'ROLAMENTO 6205', estoque=5, custo=4, baixa=2),   # posição FÁBRICA
                           _linha(2, 'ROLAMENTO 6206', estoque=-3, custo=1)])
        g = pe.agrupar(df).set_index('ESTQCOD')
        self.assertEqual(g.loc[1, 'ESTOQUE'], 15)
        self.assertEqual(g.loc[1, 'CUSTO'], 3)
        self.assertEqual(g.loc[1, 'TOTAL'], 10 * 2 + 5 * 4)
        self.assertEqual(g.loc[1, 'BAIXA_PENDENTE'], 3)
        self.assertTrue(g.loc[2, 'NEGATIVO'])

    def test_custo_negativo_e_fabricado_absurdo_viram_vazio(self):
        g = pe.agrupar(pd.DataFrame([
            _linha(1, 'MASSA FINA', custo=-168707.43, tipo=1), _linha(2, 'MULTICHAPISCO', custo=4.8e8, tipo=1),
            _linha(3, 'CAL HIDRATADA', custo=152.31, tipo=1), _linha(4, 'EIXO CARDAN', custo=26772.59, tipo=0),
        ])).set_index('ESTQCOD')
        self.assertTrue(g.loc[1, 'CUSTO_INVALIDO'])
        self.assertTrue(g.loc[2, 'CUSTO_INVALIDO'])
        self.assertFalse(g.loc[3, 'CUSTO_INVALIDO'])
        self.assertFalse(g.loc[4, 'CUSTO_INVALIDO'])   # peça cara do almoxarifado é legítima

    def test_custo_lixo_entra_no_total_como_no_sga(self):
        g = pe.agrupar(pd.DataFrame([_linha(1, 'X', estoque=10, custo=-3.0, tipo=1), _linha(2, 'Y', custo=5)]))
        x = g.set_index('ESTQCOD')
        self.assertTrue(x.loc[1, 'CUSTO_INVALIDO'])       # marcado na tela…
        self.assertEqual(x.loc[1, 'TOTAL'], -30)          # …mas soma, igual ao relatório do SGA
        self.assertEqual(g['TOTAL'].sum(min_count=1), 20)

    def test_totais_trazem_o_valor_sem_os_invalidos(self):
        df = pd.DataFrame([_linha(1, 'X', estoque=10, custo=-3.0, tipo=1), _linha(2, 'Y', custo=5)])
        with mock.patch.object(pe, '_linhas', return_value=df), mock.patch.object(pe, '_grupos_df', return_value=GRUPOS), \
                mock.patch.object(pe.ax, 'filiais', return_value=[]):
            t = pe.posicao(0, None)['totais']
        self.assertEqual((t['valor'], t['valor_sem_invalidos'], t['custo_invalido']), (20.0, 50.0, 1))


class FiltrarTest(SimpleTestCase):
    def setUp(self):
        self.nos = pe.arvore(GRUPOS)
        self.g = pe.agrupar(pd.DataFrame([
            _linha(1, 'ROLAMENTO 6205', estoque=10, custo=2),
            _linha(2, 'Correia ÁRVORE', grupo=30, gnome='ELETRICA', estoque=-1, custo=50, loc1='ALMOX 2'),
            _linha(3, 'ROLAMENTO 6300', grupo=12, gnome='FILTROS', estoque=100, custo=1),
        ]))

    def test_filtros(self):
        f = lambda **k: list(pe.filtrar_ordenar(self.g, self.nos, **k)['ESTQCOD'])
        self.assertEqual(f(galm=10), [1])                 # 3 está em grupo bloqueado
        self.assertEqual(f(item='2'), [2])                # número = código exato
        self.assertEqual(f(item='arvore correia'), [2])   # palavras sem acento, em qualquer ordem
        self.assertEqual(f(local='almox 2'), [2])
        self.assertEqual(f(negativo=True), [2])

    def test_ordem_padrao_e_total_desc_e_as_opcoes_do_sga(self):
        f = lambda **k: list(pe.filtrar_ordenar(self.g, self.nos, **k)['ESTQCOD'])
        self.assertEqual(f(), [3, 1, 2])
        self.assertEqual(f(ordem=['codigo']), [1, 2, 3])
        self.assertEqual(f(ordem=['grupo']), [2, 3, 1])   # ELETRICA, FILTROS, ROLAMENTOS


class SqlTest(SimpleTestCase):
    def test_hoje_nao_refaz_movimentos(self):
        sql = pe.montar_sql(0, None)
        self.assertNotIn('DEP', sql)
        self.assertIn('Q.QESTQFIL = :fil', sql)

    def test_data_passada_desconta_movimentos_da_mesma_posicao(self):
        sql = pe.montar_sql(None, datetime(2026, 12, 1))
        self.assertIn('MESTQDATA >= :depois', sql)
        self.assertIn('D.MESTQTIPO = Q.QESTQTIPO AND D.MESTQREF = Q.QESTQREF', sql)
        self.assertIn('- COALESCE(D.QUANT, 0)', sql)
        self.assertNotIn(':fil', sql)


class EndpointTest(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.almox = User.objects.create_user('balcao')
        self.almox.groups.add(Group.objects.get_or_create(name='comprasAlmoxarife')[0])
        self.pesada = User.objects.create_user('pesada')
        self.pesada.groups.add(Group.objects.get_or_create(name='comprasPesada')[0])

    def test_acesso_e_parametros(self):
        url = '/catalogos/erp/almoxarifado/posicao/'
        with mock.patch('catalogos.posicao_estoque.posicao', return_value={'itens': []}) as p:
            self.api.force_authenticate(self.pesada)
            self.assertEqual(self.api.get(url).status_code, 403)
            self.api.force_authenticate(self.almox)
            r = self.api.get(url, {'filial': '1', 'data': '2026-11-30', 'grupo': '10', 'negativo': '1',
                                   'ordem': 'grupo,xx,codigo', 'item': 'rol'})
            self.assertEqual(r.status_code, 200)
            p.assert_called_once_with(1, date(2026, 11, 30), galm=10, item='rol', local='', negativo=True,
                                      ordem=['grupo', 'codigo'])
            self.assertEqual(self.api.get(url, {'data': '30/11'}).status_code, 400)

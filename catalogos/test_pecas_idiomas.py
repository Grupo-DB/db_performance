"""Catálogo bilíngue (português + inglês) — 04/12/2026.

    venv/bin/python manage.py test catalogos.test_pecas_idiomas --settings=db_performance.test_settings
"""
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase

from catalogos import pecas_oficina as po
from catalogos.models import (CatalogoPecas, ConjuntoPecas, ItemKitPecas, ItemSolicitacaoPecas, KitPecas,
                              PecaCatalogo, SolicitacaoPecas)

# Como o manual da Wolf: a tabela em português e, depois, a mesma em inglês.
WOLF = [('1', 'WA-668', '6', 'PARAFUSO'), ('2', 'WA-665', '6', 'ARRUELA'), ('3', 'WA-2840', '1', 'ADAPTADOR'),
        ('4', 'WA-2839', '1', 'PORCA'),
        ('1', 'WA-668', '6', 'BOLT'), ('2', 'WA-665', '6', 'LOCKWASHER'), ('3', 'WA-2840', '1', 'ADAPTER'),
        ('4', 'WA-2839', '1', 'NUT')]


class JuntarIdiomasTests(TestCase):
    def test_importacao_tira_a_tabela_traduzida(self):
        linhas = [{'fig': f, 'codigo': c, 'qtd': q, 'descricao': d, 'nota': '', 'faixas': [], 'ver': ''}
                  for f, c, q, d in WOLF]
        r = po.juntar_idiomas(linhas)
        self.assertEqual([(p['codigo'], p['descricao'], p['nota']) for p in r],
                         [('WA-668', 'PARAFUSO', 'EN: BOLT'), ('WA-665', 'ARRUELA', 'EN: LOCKWASHER'),
                          ('WA-2840', 'ADAPTADOR', 'EN: ADAPTER'), ('WA-2839', 'PORCA', 'EN: NUT')])

    def test_fica_a_linha_em_portugues_mesmo_se_vier_depois(self):
        linhas = [{'fig': f, 'codigo': c, 'qtd': q, 'descricao': d, 'nota': '', 'faixas': []}
                  for f, c, q, d in [('1', 'A-1', '1', 'REDUCTION'), ('2', 'A-2', '1', 'PARAFUSO'),
                                     ('1', 'A-1', '1', 'REDUÇÃO'), ('2', 'A-2', '1', 'BOLT')]]
        self.assertEqual([(p['codigo'], p['descricao'], p['nota']) for p in po.juntar_idiomas(linhas)],
                         [('A-2', 'PARAFUSO', 'EN: BOLT'), ('A-1', 'REDUÇÃO', 'EN: REDUCTION')])

    def test_randon_com_uma_repeticao_nao_junta(self):
        """Mesma figura/código em duas linhas num conjunto comum não é tradução."""
        linhas = [{'fig': '1', 'codigo': '218004461', 'qtd': '01', 'descricao': 'CAPO', 'nota': '', 'faixas': []},
                  {'fig': '2', 'codigo': '218004412', 'qtd': '01', 'descricao': 'CARCACA', 'nota': '', 'faixas': []},
                  {'fig': '3', 'codigo': '218004500', 'qtd': '02', 'descricao': 'TAMPA', 'nota': '', 'faixas': []},
                  {'fig': '1', 'codigo': '218004461', 'qtd': '01', 'descricao': 'CAPO COMPLETO', 'nota': '', 'faixas': []}]
        self.assertEqual(po.juntar_idiomas(linhas), linhas)

    def test_faixa_de_serie_diferente_nao_e_traducao(self):
        linhas = [{'fig': '1', 'codigo': 'X-1', 'qtd': '1', 'descricao': 'A', 'nota': '', 'faixas': [[1, 10]]},
                  {'fig': '2', 'codigo': 'X-2', 'qtd': '1', 'descricao': 'B', 'nota': '', 'faixas': []},
                  {'fig': '1', 'codigo': 'X-1', 'qtd': '1', 'descricao': 'A NOVO', 'nota': '', 'faixas': [[11, 20]]},
                  {'fig': '2', 'codigo': 'X-2', 'qtd': '1', 'descricao': 'B', 'nota': '', 'faixas': []}]
        self.assertEqual(po.juntar_idiomas(linhas), linhas)

    def test_catalogo_gravado_junta_e_move_solicitacoes_e_kits(self):
        cat = CatalogoPecas.objects.create(nome='PERFURATRIZ WOLF', fabricante='Wolf')
        cj = ConjuntoPecas.objects.create(catalogo=cat, codigo='W-1', nome='PERFURATRIZ', pagina=6)
        pecas = [PecaCatalogo.objects.create(conjunto=cj, fig=f, codigo=c, quantidade=q, descricao=d, ordem=i)
                 for i, (f, c, q, d) in enumerate(WOLF)]
        lockwasher = pecas[5]
        sol = SolicitacaoPecas.objects.create(catalogo=cat, solicitante=User.objects.create_user('chefe'))
        item = ItemSolicitacaoPecas.objects.create(solicitacao=sol, peca=lockwasher, codigo='WA-665', descricao='LOCKWASHER', quantidade=1)
        kit = KitPecas.objects.create(nome='Revisão', catalogo=cat)
        item_kit = ItemKitPecas.objects.create(kit=kit, peca=lockwasher, codigo='WA-665', descricao='LOCKWASHER')

        call_command('juntar_idiomas_pecas', cat.id, stdout=open('/dev/null', 'w'))  # sem --aplicar: nada muda
        self.assertEqual(cj.pecas.count(), 8)

        r = po.juntar_idiomas_catalogo(cat, aplicar=True)
        self.assertEqual((r['linhas_removidas'], r['referencias_movidas']), (4, 2))
        self.assertEqual([(p.codigo, p.descricao, p.nota, p.ordem) for p in cj.pecas.all()],
                         [('WA-668', 'PARAFUSO', 'EN: BOLT', 0), ('WA-665', 'ARRUELA', 'EN: LOCKWASHER', 1),
                          ('WA-2840', 'ADAPTADOR', 'EN: ADAPTER', 2), ('WA-2839', 'PORCA', 'EN: NUT', 3)])
        item.refresh_from_db(); item_kit.refresh_from_db()
        self.assertEqual((item.peca_id, item_kit.peca_id), (pecas[1].id, pecas[1].id))
        # Rodar de novo não muda nada nem repete o "EN:".
        self.assertEqual(po.juntar_idiomas_catalogo(cat, aplicar=True)['linhas_removidas'], 0)
        self.assertEqual(cj.pecas.get(codigo='WA-665').nota, 'EN: LOCKWASHER')
        # A busca acha pelo nome em inglês, pela nota.
        self.assertEqual([p['codigo'] for p in po.buscar(cat, 'lockwasher')], ['WA-665'])

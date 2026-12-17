"""
    venv/bin/python manage.py test push.tests_qualidade --settings=db_performance.test_settings
"""
import datetime as dt
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase

from avaliacoes.management.models import Ambiente, Area, Cargo, Colaborador, Empresa, Filial, Setor
from controleQualidade.amostra.models import Amostra, ProdutoAmostra
from controleQualidade.analise.models import Analise
from push import avisos_qualidade, servico
from push.models import EstadoAviso

HOJE = dt.date(2026, 12, 17)


def iso(dias):
    return (HOJE + dt.timedelta(days=dias)).isoformat()


class RompimentosPushTests(TestCase):
    def setUp(self):
        p = mock.patch.object(servico, '_enviar_agora')
        self.envio = p.start()
        self.addCleanup(p.stop)
        empresa = Empresa.objects.create(nome='DB', cnpj='1', endereco='r', cidade='c', estado='RS', codigo='01')
        filial = Filial.objects.create(empresa=empresa, nome='Matriz', cnpj='1', endereco='r', cidade='c',
                                       estado='RS', codigo='01')
        area = Area.objects.create(empresa=empresa, filial=filial, nome='Lab')
        setor = Setor.objects.create(empresa=empresa, filial=filial, area=area, nome='CQ')
        ambiente = Ambiente.objects.create(empresa=empresa, filial=filial, area=area, setor=setor, nome='Lab')
        cargo = Cargo.objects.create(empresa=empresa, filial=filial, area=area, setor=setor, ambiente=ambiente,
                                     nome='Laboratorista')
        base = dict(empresa=empresa, filial=filial, setor=setor, area=area, cargo=cargo, ambiente=ambiente)
        self.lab = User.objects.create_user('janice')
        Colaborador.objects.create(nome='Janice', user=self.lab, laboratorio='Matriz', **base)
        self.fora = User.objects.create_user('vendedor')
        Colaborador.objects.create(nome='Vendedor', user=self.fora, laboratorio='', **base)
        self.prod = ProdutoAmostra.objects.create(nome='PRIMEX', material='argamassa')
        self.n = 0

    def analise(self, material='Argamassa', **campos):
        self.n += 1
        am = Amostra.objects.create(laboratorio='Matriz', material=material, numero=f'arg 00.{self.n:04d}',
                                    produto_amostra=self.prod)
        return Analise.objects.create(amostra=am, estado='PENDENTE', **campos)

    def enviados(self):
        k = [c.kwargs for c in self.envio.call_args_list]
        return [(e['ids'], e['titulo'], e['corpo'], e['url'], e['tag']) for e in k]

    def rodar(self, hoje=HOJE):
        with self.captureOnCommitCallbacks(execute=True):
            return avisos_qualidade.rompimentos_do_dia(hoje)

    def test_regras_iguais_ao_sino(self):
        a = self.analise(
            variacao_dimensional={'l0': {'data': iso(-7)}, 'l1': {'data': iso(-6)},
                                  'l7': {'data': iso(3000)}},            # L7 concluído (data > 300 dias)
            flexao={'moldagem': {'data': iso(-28)}, 'concluido_argamassa_28': False},
            compressao={'concluido_argamassa_28': True},                # base vem da flexão, mas concluída
            substrato={'data_moldagem': iso(-28) + 'T03:00:00.000Z', 'concluido_28': False},
        )
        alertas = {(x['ensaio'], x['dias']) for x in avisos_qualidade.rompimentos_da_analise(a, HOJE)}
        self.assertIn(('Var. Dimensional L1', -6), alertas)
        self.assertNotIn('Var. Dimensional L7', {e for e, _ in alertas})
        self.assertIn(('Var. Dimensional L28', 21), alertas)
        self.assertIn(('Flexão 28d', 0), alertas)
        self.assertNotIn('Compressão 28d', {e for e, _ in alertas})
        self.assertIn(('Substrato 28d', 0), alertas)
        # Cimento: compressão 7d e 28d pela moldagem da flexão.
        c = self.analise(material='Cimento', flexao={'moldagem': {'data': iso(-7)}})
        self.assertEqual({x['ensaio'] for x in avisos_qualidade.rompimentos_da_analise(c, HOJE)},
                         {'Flexão 28d', 'Compressão 7d', 'Compressão 28d'})

    def test_um_push_por_rompimento_de_hoje_so_para_o_laboratorio(self):
        a = self.analise(flexao={'moldagem': {'data': iso(-28)}},
                         compressao={'moldagem': {'data': iso(-28)}},
                         capilaridade={'data_moldagem': iso(-27)})     # amanhã: ainda não
        # Flexão e compressão de hoje + o fim da cura (argamassa: moldagem + 28 = hoje).
        self.assertEqual(self.rodar(), 3)
        envios = self.enviados()
        self.assertEqual(len(envios), 3)
        self.assertEqual(sum(e[1].startswith('Fim da cura hoje') for e in envios), 1)
        ids, titulo, corpo, url, tag = envios[0]
        self.assertEqual(list(ids), [self.lab.pk])
        self.assertTrue(titulo.startswith('Rompimento hoje'))
        self.assertIn('Amostra arg 00.0001', corpo)
        self.assertIn('PRIMEX', corpo)
        self.assertEqual(url, f'/controleQualidade/analise/{a.id}')
        # Rodar de novo (13:20) não repete.
        self.assertEqual(self.rodar(), 0)
        # No dia seguinte a capilaridade vence hoje; as de ontem continuam sem repetir.
        self.assertEqual(self.rodar(HOJE + dt.timedelta(days=1)), 1)

    def test_vencido_antigo_nao_dispara_e_concluir_limpa(self):
        a = self.analise(flexao={'moldagem': {'data': iso(-60)}})        # venceu há 32 dias
        self.assertEqual(self.rodar(), 0)
        self.assertTrue(EstadoAviso.objects.filter(chave__startswith='cq:romp:').exists())
        a.flexao = {'moldagem': {'data': iso(-60)}, 'concluido_argamassa_28': True}
        a.compressao = {'concluido_argamassa_28': True}
        a.save()
        self.rodar()
        self.assertFalse(EstadoAviso.objects.filter(chave__startswith='cq:romp:').exists())

    def test_marcado_depois_da_data_avisa_uma_vez(self):
        self.rodar()                                                     # primeira execução
        self.analise(substrato={'data_moldagem': iso(-29)})              # lançado hoje, venceu ontem
        self.assertEqual(self.rodar(), 1)
        self.assertTrue(self.enviados()[-1][1].startswith('Rompimento vencido'))
        self.assertEqual(self.rodar(), 0)

    def test_fim_da_cura_no_dia(self):
        self.analise(material='Areia', data_moldagem=HOJE - dt.timedelta(days=28))
        self.assertEqual(self.rodar(), 1)
        self.assertTrue(self.enviados()[0][1].startswith('Fim da cura hoje'))

    def test_finalizada_nao_avisa(self):
        self.analise(finalizada=True, flexao={'moldagem': {'data': iso(-28)}})
        self.assertEqual(self.rodar(), 0)

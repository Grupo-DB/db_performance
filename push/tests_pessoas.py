"""
    venv/bin/python manage.py test push.tests_pessoas --settings=db_performance.settings_teste_projeto
"""
import datetime as dt
import itertools
from unittest import mock

from django.contrib.auth.models import Group, User
from django.db import models
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from push import servico

_seq = itertools.count(1)


def fazer(modelo, **valores):
    """Cria o registro preenchendo os campos obrigatórios (FKs inclusive, recursivo)."""
    for f in modelo._meta.concrete_fields:
        if f.name in valores or f.attname in valores or f.primary_key:
            continue
        if f.null or f.has_default() or getattr(f, 'auto_now', False) or getattr(f, 'auto_now_add', False):
            continue
        if isinstance(f, models.OneToOneField) and f.remote_field.parent_link:
            continue
        if f.is_relation:
            alvo = f.related_model
            valores[f.name] = User.objects.create(username=f'u{next(_seq)}') if alvo is User else fazer(alvo)
        elif f.choices:
            valores[f.name] = f.choices[0][0]
        elif isinstance(f, (models.CharField, models.TextField)):
            valores[f.name] = f'x{next(_seq)}'[: f.max_length or 50]
        elif isinstance(f, models.JSONField):
            valores[f.name] = {}
        elif isinstance(f, models.DateTimeField):
            valores[f.name] = timezone.now()
        elif isinstance(f, models.DateField):
            valores[f.name] = timezone.localdate()
        elif isinstance(f, (models.IntegerField, models.DecimalField, models.FloatField)):
            valores[f.name] = next(_seq)
        elif isinstance(f, models.BooleanField):
            valores[f.name] = False
    return modelo.objects.create(**valores)


class Base(TestCase):
    def setUp(self):
        p = mock.patch.object(servico, '_enviar_agora')
        self.envio = p.start()
        self.addCleanup(p.stop)
        self.rh = User.objects.create_user('rh')
        Group.objects.get_or_create(name='RHGestor')[0].user_set.add(self.rh)

    def enviados(self):
        return [c.kwargs for c in self.envio.call_args_list]


class AvaliacaoTests(Base):
    def setUp(self):
        super().setUp()
        from avaliacoes.management.models import Avaliado, Avaliador
        self.chefe = User.objects.create_user('chefe')
        self.joao = User.objects.create_user('joao')
        self.avaliador = fazer(Avaliador, user=self.chefe, nome='Chefe')
        self.avaliado = fazer(Avaliado, user=self.joao, nome='João')

    def test_feedback_avisa_avaliado_so_na_virada(self):
        from avaliacoes.management.models import Avaliacao
        with self.captureOnCommitCallbacks(execute=True):
            a = Avaliacao.objects.create(avaliador=self.avaliador, avaliado=self.avaliado, perguntasRespostas={})
        self.assertEqual(self.envio.call_count, 0)

        api = APIClient()
        api.force_authenticate(self.chefe)
        with self.captureOnCommitCallbacks(execute=True):
            a.feedback = True
            a.save()
        self.assertEqual(self.envio.call_count, 1)
        e = self.enviados()[0]
        self.assertEqual(e['ids'], [self.joao.pk])
        self.assertIn('Chefe', e['corpo'])

        with self.captureOnCommitCallbacks(execute=True):
            a.observacoes = 'mais'
            a.save()
        self.assertEqual(self.envio.call_count, 1)

    def test_pendentes_semanal_um_push_por_avaliador(self):
        from push.avisos_pessoas import avaliacoes_pendentes_semanal
        fim = timezone.localdate() + dt.timedelta(days=5)
        periodo = mock.Mock(dataFim=fim)
        pendentes = mock.Mock()
        pendentes.count.return_value = 3
        with mock.patch('avaliacoes.management.tasks._periodo_vigente', return_value=periodo), \
             mock.patch('avaliacoes.management.vinculos.avaliadores_com_pendencias',
                        return_value=[(self.avaliador, pendentes)]), \
             self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(avaliacoes_pendentes_semanal(), 1)
        e = self.enviados()[0]
        self.assertEqual(e['ids'], [self.chefe.pk])
        self.assertIn('3 avaliação(ões)', e['corpo'])
        self.assertIn(f'{fim:%d/%m}', e['corpo'])

    def test_pendentes_fora_do_periodo_nao_envia(self):
        from avaliacoes.datacalc.models import Periodo
        from push.avisos_pessoas import avaliacoes_pendentes_semanal
        with mock.patch('avaliacoes.management.tasks._periodo_vigente', side_effect=Periodo.DoesNotExist):
            self.assertEqual(avaliacoes_pendentes_semanal(), 0)
        self.assertEqual(self.envio.call_count, 0)


class VagaTests(Base):
    def test_vaga_aberta_e_mudanca_de_status(self):
        from recrutamento.models import Vaga
        with self.captureOnCommitCallbacks(execute=True):
            v = Vaga.objects.create(descricao='Operador de britagem', requisitante='Produção')
        self.assertEqual(self.enviados()[-1]['titulo'], 'Vaga aberta')
        self.assertEqual(self.enviados()[-1]['ids'], [self.rh.pk])
        self.assertEqual(self.enviados()[-1]['url'], '/recrutamento/vagas')

        with self.captureOnCommitCallbacks(execute=True):
            v.observacoes = 'x'
            v.save()
        self.assertEqual(self.envio.call_count, 1)

        with self.captureOnCommitCallbacks(execute=True):
            v.status = Vaga.STATUS_CONCLUIDA
            v.save()
        self.assertEqual(self.envio.call_count, 2)
        self.assertEqual(self.enviados()[-1]['titulo'], 'Vaga concluída')

    def test_vaga_importada_nao_avisa(self):
        from recrutamento.models import Vaga
        with self.captureOnCommitCallbacks(execute=True):
            Vaga.objects.create(descricao='Legado', id_legado=77)
        self.assertEqual(self.envio.call_count, 0)


class DesligamentoTests(Base):
    def test_task_classificada_avisa_rh(self):
        from recrutamento.models import Desligamento, FormularioDesligamento
        from recrutamento.tasks import classificar_formulario_desligamento
        d = fazer(Desligamento, nome='Maria')
        f = FormularioDesligamento.objects.create(desligamento=d, formulario='FUNCIONARIO', respostas={'x': 1})

        def classificar(form):
            form.classificacao = {'motivos': ['Salário']}
            return True
        with mock.patch('recrutamento.views.aplicar_classificacao', side_effect=classificar), \
             self.captureOnCommitCallbacks(execute=True):
            classificar_formulario_desligamento.run(f.pk)
        e = self.enviados()[-1]
        self.assertEqual(e['ids'], [self.rh.pk])
        self.assertEqual(e['titulo'], 'Desligamento: Maria')
        self.assertIn('Salário', e['corpo'])

    def test_falha_da_ia_nao_avisa(self):
        from recrutamento.models import Desligamento, FormularioDesligamento
        from recrutamento.tasks import classificar_formulario_desligamento
        d = fazer(Desligamento, nome='Maria')
        f = FormularioDesligamento.objects.create(desligamento=d, formulario='GESTOR')
        with mock.patch('recrutamento.views.aplicar_classificacao', return_value=False), \
             mock.patch.object(classificar_formulario_desligamento, 'retry', side_effect=RuntimeError('retry')):
            with self.assertRaises(RuntimeError):
                classificar_formulario_desligamento.run(f.pk)
        self.assertEqual(self.envio.call_count, 0)


class UniformeTests(Base):
    def setUp(self):
        super().setUp()
        from avaliacoes.management.models import Colaborador
        from uniformes.models import Campanha, ItemPedido, Pedido, Peca
        self.ze = User.objects.create_user('ze')
        colab = fazer(Colaborador, user=self.ze, nome='Zé')
        camp = Campanha.objects.create(nome='Inverno/2026', ano=2026)
        self.pedido = Pedido.objects.create(campanha=camp, colaborador=colab, nome='Zé', genero='M', modalidade='GANHA')
        peca = fazer(Peca)
        self.i1 = ItemPedido.objects.create(pedido=self.pedido, peca=peca, tamanho='M')
        self.i2 = ItemPedido.objects.create(pedido=self.pedido, peca=peca, tamanho='G')

    def test_item_entregue_um_a_um(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.i1.entregue = True
            self.i1.save()
        e = self.enviados()[-1]
        self.assertEqual(e['ids'], [self.ze.pk])
        self.assertIn('Ainda há peças', e['corpo'])
        with self.captureOnCommitCallbacks(execute=True):
            self.i1.entrega_obs = 'ok'
            self.i1.save()
        self.assertEqual(self.envio.call_count, 1)

    def test_entrega_em_lote(self):
        from push.avisos_pessoas import uniforme_entregue
        from uniformes.models import ItemPedido
        n = ItemPedido.objects.filter(pedido=self.pedido).update(entregue=True)
        with self.captureOnCommitCallbacks(execute=True):
            uniforme_entregue(self.pedido, n)
        e = self.enviados()[-1]
        self.assertIn('2 peça(s)', e['corpo'])
        self.assertNotIn('Ainda há', e['corpo'])

    def test_sem_login_nao_envia(self):
        from push.avisos_pessoas import uniforme_entregue
        self.pedido.colaborador = None
        with self.captureOnCommitCallbacks(execute=True):
            uniforme_entregue(self.pedido, 1)
        self.assertEqual(self.envio.call_count, 0)

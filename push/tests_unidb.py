"""
    venv/bin/python manage.py test push.tests_unidb --settings=db_performance.settings_teste_projeto
"""
import datetime as dt
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from avaliacoes.management.models import Ambiente, Area, Cargo, Colaborador, Empresa, Filial, Setor
from push import avisos_unidb, servico
from unidb.models import Aluno, ConviteAvaliacaoTreinamento, Curso, Matricula, Turma


class UnidbPushTests(TestCase):
    def setUp(self):
        p = mock.patch.object(servico, '_enviar_agora')
        self.envio = p.start()
        self.addCleanup(p.stop)

        empresa = Empresa.objects.create(nome='DB', cnpj='1', endereco='r', cidade='c', estado='RS', codigo='01')
        filial = Filial.objects.create(empresa=empresa, nome='Matriz', cnpj='1', endereco='r', cidade='c',
                                       estado='RS', codigo='01')
        area = Area.objects.create(empresa=empresa, filial=filial, nome='Adm')
        setor = Setor.objects.create(empresa=empresa, filial=filial, area=area, nome='TI')
        ambiente = Ambiente.objects.create(empresa=empresa, filial=filial, area=area, setor=setor, nome='Esc')
        cargo = Cargo.objects.create(empresa=empresa, filial=filial, area=area, setor=setor, ambiente=ambiente,
                                     nome='Analista')
        self.user = User.objects.create_user('maria')
        colab = Colaborador.objects.create(nome='Maria', empresa=empresa, filial=filial, setor=setor, area=area,
                                           cargo=cargo, ambiente=ambiente, user=self.user)
        self.com_login = Aluno.objects.create(matricula='1', nome='Maria', colaborador=colab)
        self.externo = Aluno.objects.create(matricula='20000', nome='Externo', origem='EXTERNO')
        self.curso = Curso.objects.create(nome='NR-12')
        self.hoje = timezone.localdate()

    def turma(self, dias, **kw):
        return Turma.objects.create(curso=self.curso, data_inicial=self.hoje + dt.timedelta(days=dias), **kw)

    def enviados(self):
        return [c.kwargs for c in self.envio.call_args_list]

    def test_matricula_avisa_so_aluno_com_login(self):
        t = self.turma(5)
        with self.captureOnCommitCallbacks(execute=True):
            Matricula.objects.create(turma=t, aluno=self.com_login)
            Matricula.objects.create(turma=t, aluno=self.externo)
        envios = [e for e in self.enviados() if e['ids']]
        self.assertEqual(len(envios), 1)
        self.assertEqual(envios[0]['ids'], [self.user.pk])
        self.assertIn('NR-12', envios[0]['corpo'])

    def test_turma_passada_nao_avisa(self):
        """Importação da planilha / lançamento retroativo."""
        t = self.turma(-30)
        with self.captureOnCommitCallbacks(execute=True):
            Matricula.objects.create(turma=t, aluno=self.com_login)
        self.assertEqual(self.envio.call_count, 0)

    def test_em_lote_bulk_create_avisa(self):
        t = self.turma(3)
        admin = User.objects.create_superuser('rh', password='x')
        api = APIClient()
        api.force_authenticate(admin)
        with self.captureOnCommitCallbacks(execute=True):
            r = api.post('/unidb/matricula/em-lote/',
                         {'turma': t.id, 'alunos': [self.com_login.id, self.externo.id]}, format='json')
        self.assertIn(r.status_code, (200, 201), r.content)
        self.assertEqual(self.envio.call_count, 1)
        self.assertEqual(self.enviados()[0]['ids'], [self.user.pk])

    def test_convite_manda_link_publico(self):
        t = self.turma(-1)
        Matricula.objects.create(turma=t, aluno=self.com_login)
        self.envio.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            c = ConviteAvaliacaoTreinamento.objects.create(turma=t)
        self.assertEqual(self.envio.call_count, 1)
        self.assertEqual(self.enviados()[0]['url'], f'/p/avaliacao-treinamento/{c.token}')
        self.assertEqual(self.enviados()[0]['ids'], [self.user.pk])

    def test_turmas_de_amanha(self):
        amanha = self.turma(1)
        inativa = self.turma(1, status='INATIVO')
        depois = self.turma(2)
        for t in (amanha, inativa, depois):
            Matricula.objects.create(turma=t, aluno=self.com_login)
        desistente = self.turma(1)
        Matricula.objects.create(turma=desistente, aluno=self.com_login, situacao='DESISTENTE')
        self.envio.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(avisos_unidb.turmas_de_amanha(), 1)
        self.assertEqual(self.envio.call_count, 1)
        self.assertEqual(self.enviados()[0]['tag'], f'unidb-amanha-{amanha.id}')

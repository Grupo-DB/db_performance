import shutil
import tempfile
from unittest import mock

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .models import ItemCartao, NotificacaoFinancas, PrestacaoCartao, Publicacao, privado

HTML = b'<!DOCTYPE html><html><head><title>Planejamento</title></head><body><script>1</script>Semana</body></html>'


class Base(TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._loc = privado.location
        privado._location = self.tmp
        privado.__dict__.pop('base_location', None); privado.__dict__.pop('location', None)
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        p = mock.patch('push.servico.enviar'); self.push = p.start(); self.addCleanup(p.stop)
        g = {n: Group.objects.get_or_create(name=n)[0] for n in ['CartaoCorporativo', 'FinanceiroCredito', 'PlanejamentoFinanceiro', 'FinanceiroPublicador', 'Admin']}
        self.vend = User.objects.create_user('vend'); self.vend.groups.add(g['CartaoCorporativo'])
        self.cred = User.objects.create_user('cred'); self.cred.groups.add(g['FinanceiroCredito'])
        self.dir = User.objects.create_user('diretor'); self.dir.groups.add(g['PlanejamentoFinanceiro'])
        self.pub = User.objects.create_user('bruno'); self.pub.groups.add(g['FinanceiroPublicador'])
        self.ti = User.objects.create_user('ti'); self.ti.groups.add(g['Admin'])
        self.outro = User.objects.create_user('outro')

    def cli(self, u):
        c = APIClient(); c.force_authenticate(u); return c


class CartaoTests(Base):
    def test_fluxo_completo(self):
        c = self.cli(self.vend)
        r = c.post('/financas/prestacoes/', {'semana_inicio': '2026-12-23'}, format='json')
        self.assertEqual((r.status_code, r.data['semana_inicio'], r.data['semana_fim']), (201, '2026-12-21', '2026-12-27'))
        pid = r.data['id']
        self.assertEqual(c.post(f'/financas/prestacoes/{pid}/enviar/').status_code, 400)  # vazia
        foto = SimpleUploadedFile('cupom.jpg', b'\xff\xd8\xff' + b'0' * 50, content_type='image/jpeg')
        r = c.post(f'/financas/prestacoes/{pid}/itens/', {'data': '2026-12-22', 'tipo': 'ALIMENTACAO', 'valor': '45,90', 'comprovante': foto}, format='multipart')
        self.assertEqual(r.status_code, 201, r.data); i1 = r.data['id']
        self.assertEqual(c.post(f'/financas/prestacoes/{pid}/itens/', {'data': '2026-12-22', 'tipo': 'OUTROS', 'valor': '10'}, format='multipart').status_code, 400)
        r = c.post(f'/financas/prestacoes/{pid}/itens/', {'data': '2026-12-23', 'tipo': 'PEDAGIO', 'valor': '12.40'}, format='multipart'); i2 = r.data['id']
        # outra pessoa não vê; comprovante só dono/crédito
        self.assertEqual(self.cli(self.outro).get(f'/financas/prestacoes/{pid}/').status_code, 404)
        self.assertEqual(self.cli(self.outro).get(f'/financas/itens/{i1}/comprovante/').status_code, 404)
        self.assertEqual(self.cli(self.cred).get(f'/financas/itens/{i1}/comprovante/').status_code, 200)
        r = c.post(f'/financas/prestacoes/{pid}/enviar/')
        self.assertEqual((r.status_code, r.data['status'], r.data['total']), (200, 'ENVIADA', '58.30'))
        self.assertEqual(list(NotificacaoFinancas.objects.filter(tipo='ENVIADA').values_list('usuario__username', flat=True)), ['cred'])
        self.assertEqual(c.patch(f'/financas/prestacoes/{pid}/', {'observacao': 'x'}, format='json').status_code, 403)
        # crédito: lista, confere e não conclui com pendente
        cc = self.cli(self.cred)
        r = cc.get('/financas/prestacoes/?todas=1')
        self.assertEqual((len(r.data), r.data[0]['n_sem_comprovante']), (1, 1))
        self.assertEqual(c.post(f'/financas/prestacoes/{pid}/concluir/').status_code, 403)
        cc.post(f'/financas/prestacoes/{pid}/conferir-item/', {'item': i1, 'conferencia': 'OK'}, format='json')
        self.assertEqual(cc.post(f'/financas/prestacoes/{pid}/concluir/').status_code, 400)
        self.assertEqual(cc.post(f'/financas/prestacoes/{pid}/conferir-item/', {'item': i2, 'conferencia': 'GLOSADO'}, format='json').status_code, 400)
        cc.post(f'/financas/prestacoes/{pid}/conferir-item/', {'item': i2, 'conferencia': 'GLOSADO', 'motivo': 'Sem cupom'}, format='json')
        r = cc.post(f'/financas/prestacoes/{pid}/concluir/', {'parecer': 'ok'}, format='json')
        self.assertEqual((r.data['status'], r.data['glosado'], r.data['aprovado']), ('CONFERIDA', '12.40', '45.90'))
        self.assertTrue(NotificacaoFinancas.objects.filter(usuario=self.vend, tipo='CONFERIDA').exists())

    def test_devolver_e_corrigir(self):
        c, cc = self.cli(self.vend), self.cli(self.cred)
        pid = c.post('/financas/prestacoes/', {}, format='json').data['id']
        hoje = PrestacaoCartao.objects.get(pk=pid).semana_inicio.isoformat()
        iid = c.post(f'/financas/prestacoes/{pid}/itens/', {'data': hoje, 'tipo': 'HOSPEDAGEM', 'valor': '300'}, format='multipart').data['id']
        c.post(f'/financas/prestacoes/{pid}/enviar/')
        self.assertEqual(cc.post(f'/financas/prestacoes/{pid}/devolver/', {}, format='json').status_code, 400)
        r = cc.post(f'/financas/prestacoes/{pid}/devolver/', {'motivo': 'Falta o cupom do hotel'}, format='json')
        self.assertEqual(r.data['status'], 'DEVOLVIDA')
        foto = SimpleUploadedFile('hotel.pdf', b'%PDF-1.4 x', content_type='application/pdf')
        self.assertEqual(c.patch(f'/financas/itens/{iid}/', {'comprovante': foto}, format='multipart').status_code, 200)
        self.assertEqual(c.post(f'/financas/prestacoes/{pid}/enviar/').data['status'], 'ENVIADA')
        self.assertEqual(NotificacaoFinancas.objects.filter(tipo='ENVIADA').count(), 2)

    def test_quem_nao_tem_cartao_nao_cria(self):
        self.assertEqual(self.cli(self.outro).post('/financas/prestacoes/', {}, format='json').status_code, 403)
        self.assertEqual(self.cli(self.vend).get('/financas/prestacoes/?todas=1').data, [])


class PublicacaoTests(Base):
    def publicar(self, canal='PLANEJAMENTO', conteudo=HTML, u=None):
        arq = SimpleUploadedFile('27.12.2026 PLANEJAMENTO SEMANAL.html', conteudo, content_type='text/html')
        return self.cli(u or self.pub).post('/financas/publicacoes/', {'canal': canal, 'titulo': 'Planejamento semanal 27/12',
                                                                          'referencia': '2026-12-27', 'arquivo': arq}, format='multipart')

    def test_planejamento_restrito_e_aviso(self):
        self.assertEqual(self.publicar(u=self.dir).status_code, 403)
        r = self.publicar()
        self.assertEqual((r.status_code, r.data['avisados']), (201, 1), r.data)  # só o diretor (o publicador não se avisa)
        self.assertEqual(list(NotificacaoFinancas.objects.values_list('usuario__username', flat=True)), ['diretor'])
        self.push.assert_called_once()
        pid = r.data['id']
        for u, st in ((self.dir, 200), (self.ti, 403), (self.outro, 403), (self.cred, 403)):
            self.assertEqual(self.cli(u).get(f'/financas/publicacoes/{pid}/html/').status_code, st, u.username)
        self.assertEqual(self.cli(self.ti).get('/financas/publicacoes/?canal=PLANEJAMENTO').status_code, 403)
        # ler marca o sino como lido e conta a leitura
        self.assertFalse(NotificacaoFinancas.objects.get(usuario=self.dir).lido is False)
        r = self.cli(self.pub).get('/financas/publicacoes/?canal=PLANEJAMENTO')
        self.assertEqual(r.data[0]['n_leituras'], 1)
        self.assertEqual(self.publicar().status_code, 409)  # mesmo arquivo

    def test_inadimplencia_para_todos(self):
        r = self.publicar('INADIMPLENCIA')
        self.assertEqual(r.data['avisados'], User.objects.filter(is_active=True).count() - 1)
        self.assertEqual(self.cli(self.outro).get('/financas/publicacoes/?canal=INADIMPLENCIA').status_code, 200)
        r = self.cli(self.outro).get(f'/financas/publicacoes/{r.data["id"]}/html/')
        self.assertIn(b'Semana', r.content)

    def test_valida_arquivo_e_remove(self):
        arq = SimpleUploadedFile('x.pdf', b'%PDF', content_type='application/pdf')
        r = self.cli(self.pub).post('/financas/publicacoes/', {'canal': 'PLANEJAMENTO', 'titulo': 't', 'referencia': '2026-12-27', 'arquivo': arq}, format='multipart')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.publicar(conteudo=b'texto qualquer').status_code, 400)
        pid = self.publicar().data['id']
        self.assertEqual(self.cli(self.dir).delete(f'/financas/publicacoes/{pid}/').status_code, 403)
        self.assertEqual(self.cli(self.pub).delete(f'/financas/publicacoes/{pid}/').status_code, 204)
        self.assertEqual(self.cli(self.dir).get('/financas/publicacoes/?canal=PLANEJAMENTO').data, [])

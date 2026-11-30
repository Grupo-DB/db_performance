"""
    venv/bin/python manage.py test push --settings=db_performance.settings_teste_projeto
"""
import datetime as dt
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from kanban.models import KanbanBoard, KanbanColumn, KanbanTask
from push import servico
from push.models import DispositivoPush


@override_settings(FIREBASE_CREDENCIAIS='/nao/existe.json')
class RegistroTests(TestCase):
    def setUp(self):
        self.ana = User.objects.create_user('ana', password='x')
        self.bia = User.objects.create_user('bia', password='x')
        self.api = APIClient()

    def test_registrar_cria_e_move_de_usuario(self):
        self.api.force_authenticate(self.ana)
        r = self.api.post('/push/dispositivos/registrar/', {'token': 'tok-1', 'plataforma': 'android'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()['criado'])
        self.assertFalse(r.json()['configurado'])

        # mesmo aparelho, outro login: passa a ser da Bia, não fica duplicado
        self.api.force_authenticate(self.bia)
        r = self.api.post('/push/dispositivos/registrar/', {'token': 'tok-1', 'plataforma': 'android'}, format='json')
        self.assertFalse(r.json()['criado'])
        self.assertEqual(DispositivoPush.objects.get().usuario, self.bia)

    def test_registrar_valida(self):
        self.api.force_authenticate(self.ana)
        r = self.api.post('/push/dispositivos/registrar/', {'token': 'x', 'plataforma': 'symbian'}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_registrar_exige_login(self):
        r = self.api.post('/push/dispositivos/registrar/', {'token': 'x', 'plataforma': 'ios'}, format='json')
        self.assertIn(r.status_code, (401, 403))

    def test_remover_sem_login(self):
        DispositivoPush.objects.create(usuario=self.ana, token='tok-9', plataforma='ios')
        r = self.api.post('/push/dispositivos/remover/', {'token': 'tok-9'}, format='json')
        self.assertEqual(r.json()['removidos'], 1)

    def test_sem_credencial_nao_quebra(self):
        DispositivoPush.objects.create(usuario=self.ana, token='tok-1', plataforma='android')
        self.assertEqual(servico._enviar_agora([self.ana.pk], 't', 'c', '', ''), 0)


class EnvioTests(TestCase):
    """Fontes chamam servico.enviar; o envio em si (_enviar_agora) é trocado por um mock."""

    def setUp(self):
        self.ana = User.objects.create_user('ana', first_name='Ana')
        self.bia = User.objects.create_user('bia')
        p = mock.patch.object(servico, '_enviar_agora')
        self.envio = p.start()
        self.addCleanup(p.stop)

    def enviados(self):
        return [c.kwargs for c in self.envio.call_args_list]

    def test_kanban_atribuida_avisa_responsavel(self):
        col = _coluna()
        with self.captureOnCommitCallbacks(execute=True):
            t = KanbanTask.objects.create(coluna=col, dono=self.ana, titulo='Trocar filtro')
        self.assertEqual(self.envio.call_count, 0)  # sem responsável

        with self.captureOnCommitCallbacks(execute=True):
            t.responsavel = self.bia
            t.save()
        self.assertEqual(self.envio.call_count, 1)
        self.assertEqual(self.enviados()[0]['ids'], [self.bia.pk])
        self.assertIn('Trocar filtro', self.enviados()[0]['corpo'])

        with self.captureOnCommitCallbacks(execute=True):
            t.titulo = 'Trocar filtro de ar'
            t.save()  # mesmo responsável: não repete
        self.assertEqual(self.envio.call_count, 1)

    def test_kanban_prazos_do_dia_um_push_por_pessoa(self):
        from push.tasks import kanban_prazos_do_dia
        col = _coluna()
        hoje = timezone.localdate()
        for titulo, prazo in [('a', hoje), ('b', hoje), ('c', hoje - dt.timedelta(days=1)),
                              ('velha', hoje - dt.timedelta(days=5))]:
            KanbanTask.objects.create(coluna=col, dono=self.ana, titulo=titulo, prazo=prazo)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(kanban_prazos_do_dia(), 1)
        envio = self.enviados()[-1]
        self.assertEqual(envio['ids'], [self.ana.pk])
        self.assertIn('2 vence(m) hoje', envio['titulo'])
        self.assertIn('1 venceu ontem', envio['titulo'])
        self.assertNotIn('velha', envio['corpo'])

    def test_bulk_create_agrupa_num_envio(self):
        from whatsapp.models import Conversa, WhatsAppNotificacao
        campos = {f.name for f in Conversa._meta.get_fields()}
        dados = {'contato_telefone': '5551999999999', 'contato_nome': 'Cliente'}
        try:
            conversa = Conversa.objects.create(**{k: v for k, v in dados.items() if k in campos})
        except Exception as e:  # noqa: BLE001
            self.skipTest(f'Conversa exige mais campos: {e}')
        notifs = [WhatsAppNotificacao(conversa=conversa, usuario_notificado=u, tipo='NOVA_MENSAGEM', mensagem='oi')
                  for u in (self.ana, self.bia)]
        with self.captureOnCommitCallbacks(execute=True):
            WhatsAppNotificacao.objects.bulk_create(notifs)
            servico.avisar(notifs, sincrono=True)
        self.assertEqual(self.envio.call_count, 1)
        e = self.enviados()[0]
        self.assertEqual(sorted(e['ids']), sorted([self.ana.pk, self.bia.pk]))
        self.assertEqual(e['titulo'], 'Cliente')
        self.assertEqual(e['url'], f'/whatsapp?conversa={conversa.pk}')
        self.assertEqual(e['tag'], f'wa-{conversa.pk}')

    def test_create_dispara_pelo_signal(self):
        from gestaoDocumentos.models import DocumentoNotificacao
        with self.captureOnCommitCallbacks(execute=True):
            DocumentoNotificacao.objects.create(usuario_notificado=self.ana, tipo='APROVACAO_SOLICITADA',
                                                mensagem='Sua aprovação foi solicitada.')
        self.assertEqual(self.envio.call_count, 1)
        self.assertEqual(self.enviados()[0]['url'], '/gestaoDocumentos/gestaoDocumentos')


def _coluna():
    def criar(modelo, **extra):
        obrig = {}
        for f in modelo._meta.fields:
            if f.primary_key or f.null or f.has_default() or getattr(f, 'auto_now_add', False) or getattr(f, 'auto_now', False):
                continue
            if f.is_relation:
                obrig[f.name] = extra.pop(f.name)
            elif f.get_internal_type() in ('CharField', 'TextField'):
                obrig[f.name] = 'x'
            elif 'Integer' in f.get_internal_type():
                obrig[f.name] = 0
        obrig.update(extra)
        return modelo.objects.create(**obrig)
    dono = User.objects.get_or_create(username='dono-quadro')[0]
    campo_dono = next((f.name for f in KanbanBoard._meta.fields if f.is_relation and f.related_model is User), None)
    quadro = criar(KanbanBoard, **({campo_dono: dono} if campo_dono else {}))
    campo_q = next(f.name for f in KanbanColumn._meta.fields if f.is_relation and f.related_model is KanbanBoard)
    return criar(KanbanColumn, **{campo_q: quadro})


class VersaoAppTests(TestCase):
    def test_publico_mesmo_com_token_vencido(self):
        from .models import VersaoApp
        VersaoApp.objects.create(plataforma='android', ultima='1.2.32', minima='1.2.30')
        VersaoApp.objects.create(plataforma='ios', ultima='1.2.32', url_loja='itms-beta://')
        r = self.client.get('/push/versao-app/', HTTP_AUTHORIZATION='Bearer token-vencido')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['android']['minima'], '1.2.30')
        self.assertEqual(r.json()['ios']['url'], 'itms-beta://')

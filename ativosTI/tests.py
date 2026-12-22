from datetime import date, timedelta

from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient

from .inventario_inicial import INVENTARIO, carregar
from .models import Ativo, AtribuicaoLicenca, ContaLicenca, HistoricoResponsavel, Manutencao, TratamentoDados
from .regras import situacao_preventiva


class Base(TestCase):
    def setUp(self):
        self.ti = User.objects.create_user('ti', password='x')
        self.ti.groups.add(Group.objects.create(name='GestaoTI'))
        self.dados = User.objects.create_user('dpo', password='x')
        self.dados.groups.add(Group.objects.create(name='ProtecaoDados'))
        self.outro = User.objects.create_user('outro', password='x')
        self.c = APIClient()
        self.c.force_authenticate(self.ti)


class PermissoesTests(Base):
    def test_sem_login_e_sem_grupo(self):
        self.assertIn(APIClient().get('/ti/ativos/').status_code, (401, 403))
        c = APIClient(); c.force_authenticate(self.outro)
        self.assertEqual(c.get('/ti/ativos/').status_code, 403)
        self.assertEqual(c.get('/ti/tratamentos/').status_code, 403)

    def test_protecao_dados_ve_so_inventario(self):
        c = APIClient(); c.force_authenticate(self.dados)
        self.assertEqual(c.get('/ti/tratamentos/').status_code, 200)
        self.assertEqual(c.get('/ti/ativos/').status_code, 403)


class ImportacaoTests(Base):
    PAYLOAD = {
        'dispositivos': [
            {'codigo': '762', 'tipo': 'NOTEBOOK', 'marca': 'Acer', 'modelo': 'Aspire 3', 'ram_gb': '8.0', 'armazenamento_gb': 240,
             'disco': 'NVME', 'responsavel_nome': 'Eliane Lopes', 'setor': 'Dp', 'mac': '08:8F:C3:98:61:E2', 'anydesk': '341144354',
             'antigo_responsavel': 'Joao Victor', 'preventiva': False, 'senha': 'NUNCA'},
        ],
        'preventivas': [{'codigo': '762', 'data': '2026-03-09', 'proxima': None}],
        'impressoras': [{'numero_serie': '5178Z810165', 'local': 'Reserva', 'modelo': 'SP 3710SF', 'ip': '172.50.10.165'}],
        'cameras': [{'tipo': 'DVR', 'local': 'Almox', 'modelo': 'MHDX 1016-C', 'ip': '172.16.177.5', 'mac': '98:2A:0A:7C:67:45'}],
        'licencas': [
            {'tipo': 'OFFICE', 'conta': 'grupodb2@outlook.com.br', 'vaga': 'Usuário 1', 'ocupante': 'Bruno Rosa (Financeiro)', 'conferido': True},
            {'tipo': 'WINDOWS', 'conta': 'Windows por máquina', 'ocupante': 'MINI PC BALANCA 1', 'situacao': 'IRREGULAR'},
        ],
    }

    def test_importa_e_reimporta_sem_duplicar(self):
        r = self.c.post('/ti/ativos/importar/', self.PAYLOAD, format='json').json()
        self.assertEqual(r['dispositivos'], [1, 0])
        self.assertEqual(r['preventivas'], 1)
        r2 = self.c.post('/ti/ativos/importar/', self.PAYLOAD, format='json').json()
        self.assertEqual(r2['dispositivos'], [0, 1])
        self.assertEqual(r2['preventivas'], 0)
        self.assertEqual(Ativo.objects.count(), 3)
        self.assertEqual(AtribuicaoLicenca.objects.count(), 2)
        self.assertEqual(HistoricoResponsavel.objects.count(), 1)

    def test_campos_e_preventiva(self):
        self.c.post('/ti/ativos/importar/', self.PAYLOAD, format='json')
        a = Ativo.objects.get(codigo='762')
        self.assertEqual((a.ram_gb, a.armazenamento_gb, a.disco), (8, 240, 'NVME'))
        self.assertTrue(a.preventiva)  # tem preventiva registrada → entra no plano
        self.assertEqual(a.proxima_preventiva, date(2026, 11, 4))  # 09/03 + 240 dias, como na planilha
        self.assertEqual(Ativo.objects.get(tipo='IMPRESSORA').status, 'RESERVA')
        self.assertEqual(Ativo.objects.get(tipo='DVR').mac, '98:2a:0a:7c:67:45')
        self.assertFalse(any('NUNCA' in str(v) for v in Ativo.objects.values().first().values()))


class AtivoTests(Base):
    def test_troca_de_responsavel_vai_para_historico(self):
        a = Ativo.objects.create(codigo='1', responsavel_nome='Ana', setor='RH')
        self.c.patch(f'/ti/ativos/{a.id}/', {'responsavel_nome': 'Beto'}, format='json')
        h = HistoricoResponsavel.objects.get(ativo=a)
        self.assertEqual((h.responsavel_nome, h.setor), ('Ana', 'RH'))

    def test_manutencao_recalcula(self):
        a = Ativo.objects.create(codigo='2', preventiva=True)
        self.assertEqual(situacao_preventiva(a), 'SEM_REGISTRO')
        hoje = date.today()
        r = self.c.post('/ti/manutencoes/', {'ativo': a.id, 'tipo': 'PREVENTIVA', 'data': str(hoje - timedelta(days=230))}, format='json')
        self.assertEqual(r.status_code, 201)
        a.refresh_from_db()
        self.assertEqual(situacao_preventiva(a), 'A_VENCER')
        self.c.delete(f'/ti/manutencoes/{r.json()["id"]}/')
        a.refresh_from_db()
        self.assertIsNone(a.proxima_preventiva)

    def test_resumo(self):
        Ativo.objects.create(codigo='3', licenca_windows='IRREGULAR', ram_gb=4)
        r = self.c.get('/ti/ativos/resumo/').json()
        self.assertEqual((r['ativos'], r['windows_irregular'], r['ram_ate_4gb'], r['sem_responsavel']), (1, 1, 1, 1))


class InventarioTests(Base):
    def test_carga_inicial_idempotente(self):
        carregar(TratamentoDados)
        carregar(TratamentoDados)
        self.assertEqual(TratamentoDados.objects.count(), len(INVENTARIO))
        w = TratamentoDados.objects.get(nome='Atendimento por WhatsApp')
        self.assertEqual((w.prazo_meses, w.situacao), (24, 'RASCUNHO'))
        self.assertFalse(w.rotina_automatica)

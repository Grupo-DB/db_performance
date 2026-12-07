"""venv/bin/python manage.py test aprendizes --settings=db_performance.test_settings"""
from datetime import timedelta

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APITestCase

from .models import Acompanhamento, Etapa
from .sincronia import MARCA_DESLIGADO
from .tests import criar_colaborador


class SincroniaColaboradorTests(APITestCase):
    """Cadastro de colaboradores × acompanhamento da experiência (07/12/2026)."""

    def setUp(self):
        self.hoje = timezone.localdate()

    def test_admitido_agora_entra_sozinho_com_as_duas_etapas(self):
        c = criar_colaborador('Bruna Costa', admissao=self.hoje - timedelta(days=5))
        a = Acompanhamento.objects.get(colaborador=c)
        self.assertEqual((a.nome, a.setor, a.cargo), ('Bruna Costa', 'Expedição', 'Operador'))
        venc = {e.tipo: e.vencimento for e in a.etapas.all()}
        adm = self.hoje - timedelta(days=5)
        self.assertEqual(venc, {Etapa.PRIMEIRO_VENCIMENTO: adm + timedelta(days=29),
                                Etapa.PRORROGACAO: adm + timedelta(days=89)})
        c.email = 'b@x.com'
        c.save()                                    # editar não duplica
        self.assertEqual(Acompanhamento.objects.filter(colaborador=c).count(), 1)

    def test_fora_da_janela_sem_admissao_ou_aprendiz_nao_entra(self):
        criar_colaborador('Antigo', admissao=self.hoje - timedelta(days=120))
        criar_colaborador('Sem data')
        c = criar_colaborador('Jovem', admissao=self.hoje)
        Acompanhamento.objects.filter(colaborador=c).delete()
        c.tipocontrato = 'Jovem Aprendiz'
        c.data_admissao = c.data_admissao - timedelta(days=1)
        c.save()
        self.assertEqual(Acompanhamento.objects.count(), 0)

    def test_liga_acompanhamento_solto_de_mesmo_nome(self):
        solto = Acompanhamento.objects.create(nome='JOÃO PEREIRA')
        c = criar_colaborador('João Pereira', admissao=self.hoje - timedelta(days=2))
        solto.refresh_from_db()
        self.assertEqual(solto.colaborador_id, c.id)
        self.assertEqual(Acompanhamento.objects.count(), 1)

    def test_excluido_pelo_rh_nao_volta_numa_edicao_comum(self):
        c = criar_colaborador('Carla', admissao=self.hoje)
        Acompanhamento.objects.filter(colaborador=c).delete()
        c.email = 'c@x.com'
        c.save()
        self.assertFalse(Acompanhamento.objects.filter(colaborador=c).exists())

    def test_inativar_desliga_e_reativar_desfaz(self):
        c = criar_colaborador('Diego', admissao=self.hoje - timedelta(days=40))
        a = Acompanhamento.objects.get(colaborador=c)
        primeiro = a.etapas.get(tipo=Etapa.PRIMEIRO_VENCIMENTO)
        primeiro.situacao = Etapa.CONCLUIDO
        primeiro.save()
        c.situacao = False
        c.save()
        a.refresh_from_db()
        self.assertEqual(a.situacao, Acompanhamento.DESLIGADO)
        pro = a.etapas.get(tipo=Etapa.PRORROGACAO)
        self.assertEqual(pro.situacao, Etapa.DESLIGADO)
        self.assertIn(MARCA_DESLIGADO, pro.observacao)
        self.assertEqual(a.etapas.get(tipo=Etapa.PRIMEIRO_VENCIMENTO).situacao, Etapa.CONCLUIDO)

        c.situacao = True
        c.save()
        a.refresh_from_db(); pro.refresh_from_db()
        self.assertEqual((a.situacao, pro.situacao, pro.observacao), (Acompanhamento.EM_ANDAMENTO, Etapa.PENDENTE, ''))
        self.assertEqual(Acompanhamento.objects.filter(colaborador=c).count(), 1)

    def test_efetivado_nao_e_mexido_ao_inativar(self):
        c = criar_colaborador('Elisa', admissao=self.hoje - timedelta(days=10))
        a = Acompanhamento.objects.get(colaborador=c)
        a.etapas.update(situacao=Etapa.CONCLUIDO)
        a.atualizar_situacao()
        c.situacao = False
        c.save()
        a.refresh_from_db()
        self.assertEqual(a.situacao, Acompanhamento.EFETIVADO)

    def test_resumo_por_colaborador_e_comando(self):
        u = User.objects.create_user('rh', password='x')
        u.groups.add(Group.objects.create(name='RHGestor'))
        self.client.force_authenticate(u)
        c = criar_colaborador('Fábio', admissao=self.hoje - timedelta(days=3))
        r = self.client.get('/aprendizes/acompanhamentos/por_colaborador/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data[str(c.id)]['proxima']['tipo'], Etapa.PRIMEIRO_VENCIMENTO)

        # Estoque anterior à ligação: o comando cria; sem --aplicar não grava.
        Acompanhamento.objects.all().delete()
        call_command('sincronizar_experiencia', stdout=open('/dev/null', 'w'))
        self.assertFalse(Acompanhamento.objects.exists())
        call_command('sincronizar_experiencia', '--aplicar', stdout=open('/dev/null', 'w'))
        self.assertTrue(Acompanhamento.objects.filter(colaborador=c).exists())

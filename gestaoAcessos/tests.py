from datetime import timedelta

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from avaliacoes.management.models import Ambiente, Area, Cargo, Colaborador, Empresa, Filial, Setor

from . import regras as R
from .models import Acesso, Conta, GestorSetor, Incidente, Notificacao, Recurso, Revisao, Solicitacao
from .rotina import rodar


def grupo(nome):
    return Group.objects.get_or_create(name=nome)[0]


class Base(TestCase):
    def setUp(self):
        e = Empresa.objects.create(nome='DB', cnpj='1', endereco='x', cidade='x', estado='RS', codigo='1')
        f = Filial.objects.create(empresa=e, nome='Matriz', cnpj='2', endereco='x', cidade='x', estado='RS', codigo='1')
        a = Area.objects.create(empresa=e, filial=f, nome='Adm')
        self.setor = Setor.objects.create(empresa=e, filial=f, area=a, nome='Financeiro')
        self.setor2 = Setor.objects.create(empresa=e, filial=f, area=a, nome='Comercial')
        amb = Ambiente.objects.create(empresa=e, filial=f, area=a, setor=self.setor, nome='Fin')
        cargo = Cargo.objects.create(empresa=e, filial=f, area=a, setor=self.setor, ambiente=amb, nome='Analista')
        self.ti = User.objects.create_user('ti', email='ti@x.com')
        self.ti.groups.add(grupo('GestaoTI'))
        self.ti2 = User.objects.create_user('ti2')
        self.ti2.groups.add(grupo('GestaoTI'))
        self.gestor = User.objects.create_user('gestor', first_name='Gestora')
        self.dono = User.objects.create_user('dono', email='dono@x.com')
        self.sub = User.objects.create_user('sub')
        self.ger = User.objects.create_user('ger')
        self.ger.groups.add(grupo('GerenciaExecutiva'))
        self.rh = User.objects.create_user('rh')
        self.rh.groups.add(grupo('RH'))
        self.dpo = User.objects.create_user('dpo')
        self.dpo.groups.add(grupo('ProtecaoDados'))
        self.ana_user = User.objects.create_user('ana')
        self.ana = Colaborador.objects.create(empresa=e, filial=f, setor=self.setor, area=a, cargo=cargo, ambiente=amb, nome='Ana',
                                              situacao=True, user=self.ana_user)
        GestorSetor.objects.create(setor=self.setor, gestor=self.gestor)
        self.app = Group.objects.create(name='financeiro')
        self.rec = Recurso.objects.create(nome='Financeiro', ambiente='MANAGER', tipo='APP_MANAGER', grupo=self.app, dono=self.dono,
                                          substituto=self.sub, classificacao='CONFIDENCIAL')
        self.pasta = Recurso.objects.create(nome='FINANCEIRO', ambiente='REDE', tipo='PASTA_SETOR', dono=self.dono, classificacao='CONFIDENCIAL')
        self.conta = Conta.objects.create(ambiente='MANAGER', login='ana', colaborador=self.ana, usuario=self.ana_user, responsavel=self.gestor)
        self.conta_rede = Conta.objects.create(ambiente='REDE', login='ana.rede', colaborador=self.ana, responsavel=self.gestor)

    def cli(self, u):
        c = APIClient()
        c.force_authenticate(u)
        return c


class FluxoConcessao(Base):
    def test_solicitar_autorizar_executar_aplica_grupo(self):
        r = self.cli(self.gestor).post('/acessos/solicitacoes/', {'tipo': 'CONCEDER', 'conta': self.conta.pk, 'recurso': self.rec.pk,
                                                                   'nivel': 'LEITURA', 'justificativa': 'Conciliação'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        sid = r.data['id']
        self.assertEqual(r.data['situacao'], 'AGUARDANDO_DONO')
        self.assertTrue(Notificacao.objects.filter(usuario=self.dono, tipo='AUTORIZAR').exists())
        # TI não autoriza
        self.assertEqual(self.cli(self.ti).post(f'/acessos/solicitacoes/{sid}/autorizar/', {'aprovar': True}, format='json').status_code, 400)
        r = self.cli(self.sub).post(f'/acessos/solicitacoes/{sid}/autorizar/', {'aprovar': True, 'nivel': 'ESCRITA'}, format='json')
        self.assertEqual(r.data['situacao'], 'AUTORIZADA')
        self.assertEqual(r.data['nivel'], 'ESCRITA')
        # o gestor não executa
        self.assertEqual(self.cli(self.gestor).post(f'/acessos/solicitacoes/{sid}/executar/', {}, format='json').status_code, 400)
        r = self.cli(self.ti).post(f'/acessos/solicitacoes/{sid}/executar/', {}, format='json')
        self.assertEqual(r.data['situacao'], 'EXECUTADA', r.data)
        self.assertIn(self.app, self.ana_user.groups.all())
        a = Acesso.objects.get(conta=self.conta, recurso=self.rec, ativo=True)
        self.assertEqual(a.nivel, 'ESCRITA')
        # revogar tira o grupo
        r = self.cli(self.gestor).post('/acessos/solicitacoes/', {'tipo': 'REVOGAR', 'conta': self.conta.pk, 'acesso': a.pk,
                                                                   'justificativa': 'Mudou de função'}, format='json')
        self.assertEqual(r.data['situacao'], 'AUTORIZADA')
        self.cli(self.ti).post(f'/acessos/solicitacoes/{r.data["id"]}/executar/', {}, format='json')
        self.assertNotIn(self.app, self.ana_user.groups.all())

    def test_negar_exige_motivo(self):
        s = R.criar_solicitacao(self.gestor, {'tipo': 'CONCEDER', 'conta': self.conta_rede.pk, 'recurso': self.pasta.pk, 'justificativa': 'x'})
        r = self.cli(self.dono).post(f'/acessos/solicitacoes/{s.pk}/autorizar/', {'aprovar': False}, format='json')
        self.assertEqual(r.status_code, 400)
        r = self.cli(self.dono).post(f'/acessos/solicitacoes/{s.pk}/autorizar/', {'aprovar': False, 'obs': 'Não é da função'}, format='json')
        self.assertEqual(r.data['situacao'], 'NEGADA')

    def test_dono_que_pede_autoriza_junto(self):
        GestorSetor.objects.create(setor=self.setor, gestor=self.dono)
        s = R.criar_solicitacao(self.dono, {'tipo': 'CONCEDER', 'conta': self.conta_rede.pk, 'recurso': self.pasta.pk, 'justificativa': 'x'})
        self.assertEqual(s.situacao, 'AUTORIZADA')
        self.assertEqual(s.autorizador, self.dono)

    def test_regras(self):
        # recurso sem dono
        sem = Recurso.objects.create(nome='SGQ', ambiente='REDE', tipo='PASTA_COMPARTILHADA')
        with self.assertRaisesMessage(R.RegraViolada, 'sem dono'):
            R.criar_solicitacao(self.gestor, {'tipo': 'CONCEDER', 'conta': self.conta_rede.pk, 'recurso': sem.pk, 'justificativa': 'x'})
        # ambiente diferente
        with self.assertRaises(R.RegraViolada):
            R.criar_solicitacao(self.gestor, {'tipo': 'CONCEDER', 'conta': self.conta.pk, 'recurso': self.pasta.pk, 'justificativa': 'x'})
        # Administração só TI
        with self.assertRaisesMessage(R.RegraViolada, 'exclusiva da TI'):
            R.criar_solicitacao(self.gestor, {'tipo': 'CONCEDER', 'conta': self.conta_rede.pk, 'recurso': self.pasta.pk, 'nivel': 'ADMIN', 'justificativa': 'x'})
        # justificativa obrigatória
        with self.assertRaises(R.RegraViolada):
            R.criar_solicitacao(self.gestor, {'tipo': 'CONCEDER', 'conta': self.conta_rede.pk, 'recurso': self.pasta.pk})
        # gestor de outro setor não pede
        outro = User.objects.create_user('outro')
        GestorSetor.objects.create(setor=self.setor2, gestor=outro)
        with self.assertRaises(R.RegraViolada):
            R.criar_solicitacao(outro, {'tipo': 'CONCEDER', 'conta': self.conta_rede.pk, 'recurso': self.pasta.pk, 'justificativa': 'x'})
        # genérica não acessa confidencial
        gen = Conta.objects.create(ambiente='REDE', login='balanca', tipo='GENERICA', responsavel=self.gestor)
        with self.assertRaisesMessage(R.RegraViolada, 'não acessam'):
            R.criar_solicitacao(self.gestor, {'tipo': 'CONCEDER', 'conta': gen.pk, 'recurso': self.pasta.pk, 'justificativa': 'x'})

    def test_ti_nao_se_concede(self):
        conta_ti = Conta.objects.create(ambiente='REDE', login='ti', usuario=self.ti)
        s = R.criar_solicitacao(self.dono, {'tipo': 'CONCEDER', 'conta': conta_ti.pk, 'recurso': self.pasta.pk, 'justificativa': 'x'})
        self.assertEqual(s.situacao, 'AUTORIZADA')
        # autorizado pelo dono (terceiro): a própria TI pode executar
        R.executar(s, self.ti)
        self.assertTrue(Acesso.objects.filter(conta=conta_ti, ativo=True).exists())

    def test_quem_autorizou_nao_executa(self):
        self.pasta.dono = self.ti
        self.pasta.save()
        s = R.criar_solicitacao(self.gestor, {'tipo': 'CONCEDER', 'conta': self.conta_rede.pk, 'recurso': self.pasta.pk, 'justificativa': 'x'})
        R.autorizar(s, self.ti, True)
        with self.assertRaisesMessage(R.RegraViolada, 'segregação'):
            R.executar(s, self.ti)
        R.executar(s, self.ti2)

    def test_emergencial_e_comite(self):
        with self.assertRaises(R.RegraViolada):
            R.criar_solicitacao(self.gestor, {'tipo': 'CONCEDER', 'conta': self.conta_rede.pk, 'recurso': self.pasta.pk,
                                              'justificativa': 'x', 'emergencial': True})
        s = R.criar_solicitacao(self.ger, {'tipo': 'CONCEDER', 'conta': self.conta_rede.pk, 'recurso': self.pasta.pk,
                                           'justificativa': 'Fechamento', 'emergencial': True})
        self.assertEqual(s.situacao, 'AUTORIZADA')
        R.executar(s, self.ti)
        a = Acesso.objects.get(pk=s.acesso_id)
        self.assertTrue(a.validacao_pendente)
        rev = R.validar_emergencial(a, self.dono, manter=False, obs='Não precisa')
        self.assertEqual(rev.tipo, 'REVOGAR')
        comite = Recurso.objects.create(nome='Comitê de Denúncias', ambiente='REDE', tipo='PASTA_COMITE', dono=self.dono)
        with self.assertRaises(R.RegraViolada):
            R.criar_solicitacao(self.ger, {'tipo': 'CONCEDER', 'conta': self.conta_rede.pk, 'recurso': comite.pk, 'justificativa': 'x', 'emergencial': True})
        with self.assertRaises(R.RegraViolada):
            R.criar_solicitacao(self.ti, {'tipo': 'CONCEDER', 'conta': self.conta_rede.pk, 'recurso': comite.pk, 'justificativa': 'x'})


class Visibilidade(Base):
    def test_usuario_nao_ve_quem_acessa_e_nem_sensivel(self):
        Recurso.objects.create(nome='Ações Trabalhistas', ambiente='REDE', tipo='PASTA_COMPARTILHADA', dono=self.dono, sensivel=True)
        r = self.cli(self.ana_user).get('/acessos/recursos/')
        nomes = [x['nome'] for x in r.data]
        self.assertIn('FINANCEIRO', nomes)
        self.assertNotIn('Ações Trabalhistas', nomes)
        self.assertNotIn('n_acessos', r.data[0])
        d = self.cli(self.ana_user).get(f'/acessos/recursos/{self.pasta.pk}/').data
        self.assertNotIn('acessos', d)
        d = self.cli(self.dono).get(f'/acessos/recursos/{self.pasta.pk}/').data
        self.assertIn('acessos', d)
        self.assertEqual(self.cli(self.ana_user).get('/acessos/matriz/').status_code, 403)

    def test_gerencia_consulta_registrada(self):
        self.cli(self.ger).get('/acessos/matriz/')
        from .models import Evento
        self.assertTrue(Evento.objects.filter(usuario=self.ger, acao='consulta-matriz').exists())

    def test_gestor_ve_equipe(self):
        d = self.cli(self.gestor).get('/acessos/equipe/').data
        self.assertEqual([p['nome'] for p in d['pessoas']], ['Ana'])
        self.assertEqual(len(d['pessoas'][0]['contas']), 2)
        outro = User.objects.create_user('outro')
        self.assertEqual(self.cli(outro).get('/acessos/equipe/').data['pessoas'], [])


class RH(Base):
    def test_desligamento_bloqueia_todas(self):
        r = self.cli(self.rh).post('/acessos/movimentacoes/', {'tipo': 'DESLIGAMENTO', 'colaborador': self.ana.pk,
                                                                'data': str(timezone.localdate())}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        pend = Solicitacao.objects.filter(tipo='BLOQUEAR_CONTA', situacao='AUTORIZADA')
        self.assertEqual(pend.count(), 2)
        self.assertIsNone(r.data['concluida_em'])
        for s in pend:
            R.executar(s, self.ti)
        self.ana_user.refresh_from_db()
        self.assertFalse(self.ana_user.is_active)
        from .models import Movimentacao
        self.assertIsNotNone(Movimentacao.objects.get(pk=r.data['id']).concluida_em)

    def test_transferencia_revoga_e_dono_mantem(self):
        a = Acesso.objects.create(recurso=self.pasta, conta=self.conta_rede, nivel='LEITURA')
        R.registrar_movimentacao(self.rh, {'tipo': 'TRANSFERENCIA', 'colaborador': self.ana.pk, 'setor_novo': self.setor2.pk})
        s = Solicitacao.objects.get(tipo='REVOGAR', acesso=a)
        R.manter_temporario(s, self.dono, str(timezone.localdate() + timedelta(days=30)))
        a.refresh_from_db()
        self.assertIsNotNone(a.termino)
        self.assertEqual(Solicitacao.objects.get(pk=s.pk).situacao, 'CANCELADA')

    def test_so_rh_registra(self):
        self.assertEqual(self.cli(self.gestor).post('/acessos/movimentacoes/', {'tipo': 'DESLIGAMENTO', 'colaborador': self.ana.pk},
                                                    format='json').status_code, 400)


class RevisaoERotina(Base):
    def test_revisao_semestral(self):
        a = Acesso.objects.create(recurso=self.pasta, conta=self.conta_rede, nivel='ESCRITA')
        n = R.gerar_revisoes('2027-1')
        self.assertEqual(n, 1)
        self.assertEqual(R.gerar_revisoes('2027-1'), 0)
        rev = Revisao.objects.get(recurso=self.pasta)
        item = rev.itens.get()
        r = self.cli(self.gestor).post(f'/acessos/revisoes/{rev.pk}/', {'decisoes': []}, format='json')
        self.assertEqual(r.status_code, 404)
        r = self.cli(self.dono).post(f'/acessos/revisoes/{rev.pk}/', {'decisoes': [{'item': item.pk, 'decisao': 'ALTERAR', 'nivel_novo': 'LEITURA'}]}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        s = Solicitacao.objects.get(origem='REVISAO')
        R.executar(s, self.ti)
        a.refresh_from_db()
        self.assertEqual(a.nivel, 'LEITURA')

    def test_rotina_vencimento_e_escalada(self):
        a = Acesso.objects.create(recurso=self.rec, conta=self.conta, nivel='LEITURA', termino=timezone.localdate() - timedelta(days=1))
        self.ana_user.groups.add(self.app)
        s = R.criar_solicitacao(self.gestor, {'tipo': 'CONCEDER', 'conta': self.conta_rede.pk, 'recurso': self.pasta.pk, 'justificativa': 'x'})
        Solicitacao.objects.filter(pk=s.pk).update(prazo_autorizacao=timezone.now() - timedelta(days=1))
        rel = rodar()
        a.refresh_from_db()
        self.assertFalse(a.ativo)
        self.assertNotIn(self.app, self.ana_user.groups.all())
        self.assertEqual(rel['substituto'], 1)
        # a pasta não tem substituto: o aviso volta ao dono
        self.assertTrue(Notificacao.objects.filter(usuario=self.dono, tipo='ATRASO').exists())
        self.assertEqual(rodar()['substituto'], 0)


class LGPD(Base):
    def test_incidente_qualquer_um_comunica_dpo_avalia(self):
        r = self.cli(self.ana_user).post('/acessos/incidentes/', {'descricao': 'Planilha de salários enviada por engano',
                                                                   'detectado_em': timezone.now().isoformat()}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertTrue(r.data['no_prazo'])
        self.assertTrue(Notificacao.objects.filter(usuario=self.dpo, tipo='INCIDENTE').exists())
        self.assertEqual(self.cli(self.ana_user).patch(f'/acessos/incidentes/{r.data["id"]}/', {'risco': 'ALTO'}, format='json').status_code, 403)
        r2 = self.cli(self.dpo).patch(f'/acessos/incidentes/{r.data["id"]}/', {'risco': 'ALTO', 'situacao': 'EM_ANALISE'}, format='json')
        self.assertEqual(r2.data['risco'], 'ALTO')
        outro = User.objects.create_user('outro')
        self.assertEqual(self.cli(outro).get('/acessos/incidentes/').data['incidentes'], [])

    def test_requisicao_prazo_15_dias(self):
        self.assertEqual(self.cli(self.ana_user).get('/acessos/requisicoes/').status_code, 403)
        r = self.cli(self.dpo).post('/acessos/requisicoes/', {'titular': 'João', 'tipo': 'ACESSO', 'recebida_em': '2027-01-04'}, format='json')
        self.assertEqual(r.data['prazo'], '2027-01-19')
        r = self.cli(self.dpo).patch(f'/acessos/requisicoes/{r.data["id"]}/', {'situacao': 'RESPONDIDA', 'resposta': 'Enviado'}, format='json')
        self.assertEqual(r.status_code, 400)  # identidade não validada


class Importacao(Base):
    def test_importar_manager(self):
        self.ana_user.groups.add(self.app)
        r = self.cli(self.ti).post('/acessos/importar-manager/', {}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(Acesso.objects.filter(conta=self.conta, recurso=self.rec, origem='INICIAL').exists())
        self.assertEqual(self.cli(self.ti).post('/acessos/importar-manager/', {}, format='json').data['acessos'], 0)

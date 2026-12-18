from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APITestCase

from . import regras
from .models import HistoricoSituacao, SituacaoEquipamento, VinculoOS

EQPS = [
    {'cod': 10, 'tag': 'VEC-EH-01', 'nome': 'ESCAVADEIRA', 'tipo': 'ESCAVADEIRA', 'placa': '', 'terceiro': False, 'centro_custo': 'MINA'},
    {'cod': 11, 'tag': 'VEC-PC-02', 'nome': 'PA CARREGADEIRA', 'tipo': 'CARREGADEIRA', 'placa': '', 'terceiro': False, 'centro_custo': 'MINA'},
    {'cod': 12, 'tag': 'VEC-CB-03', 'nome': 'CAMINHAO', 'tipo': 'CAMINHAO', 'placa': 'ABC1D23', 'terceiro': True, 'centro_custo': 'MINA'},
]


def _os(n, eqp=10, sit=2, desc='', tipo='C'):
    return {'os': n, 'situacao': sit, 'situacao_nome': 'Aberta', 'descricao': desc, 'titulo': '', 'tipo': tipo,
            'tipo_nome': 'Corretiva', 'classe_nome': 'AUTOMOTIVA', 'equipamento': eqp, 'tag': 'VEC', 'dias': 2,
            'prioridade': 0, 'solicitada_em': None, 'aberta_em': None, 'programada_para': None, 'fim_em': None,
            'responsavel': ''}


class RegrasTests(TestCase):
    def test_sugestao_parado_vence_restricao(self):
        s = regras.sugestao([_os(1, desc='OPERANDO COM RESTRIÇÕES'), _os(2, desc='Equipamento parado - motor')])
        self.assertEqual((s['situacao'], s['os']), ('PARADO', 2))
        s = regras.sugestao([_os(1, desc='OPERANDO COM RESTRICOES')])
        self.assertEqual(s['situacao'], 'RESTRICAO')
        self.assertIsNone(regras.sugestao([_os(1, desc='OPERANDO NORMAL'), _os(2, desc='troca de óleo')]))

    def test_sugestao_relevante_so_quando_piora(self):
        s = {'situacao': 'RESTRICAO', 'os': 1, 'texto': ''}
        self.assertIsNotNone(regras.sugestao_relevante(s, 'OPERANDO'))
        self.assertIsNone(regras.sugestao_relevante(s, 'RESTRICAO'))
        self.assertIsNone(regras.sugestao_relevante(s, 'PARADO'))

    def test_vinculadas_resolvidas(self):
        self.assertFalse(regras.vinculadas_resolvidas([]))
        self.assertFalse(regras.vinculadas_resolvidas([{'situacao': 4}, {'situacao': 2}]))
        self.assertTrue(regras.vinculadas_resolvidas([{'situacao': 4}, {'situacao': 5}]))
        self.assertFalse(regras.vinculadas_resolvidas([{'situacao': None}]))


@patch('manutencaoPesada.erp.equipamentos', return_value=EQPS)
@patch('manutencaoPesada.erp.ativas_por_equipamento', return_value={10: [_os(500, desc='EQUIPAMENTO PARADO')]})
@patch('manutencaoPesada.erp.por_numeros', side_effect=lambda nums: {n: _os(n, sit=4 if n == 900 else 2) for n in nums})
@patch('manutencaoPesada.erp.recentes', return_value=[_os(400, sit=4)])
@patch('manutencaoPesada.erp.compras', return_value=[])
@patch('manutencaoPesada.erp.leituras_diesel', return_value=[])
@patch('manutencaoPesada.erp.ultima_oficina', return_value={})
@patch('manutencaoPesada.views._preventivas_por_equipamento', return_value={})
@patch('manutencaoPesada.erp.com_foto_sga', return_value=set())
class ApiTests(APITestCase):
    def setUp(self):
        self.editor = User.objects.create_user('editor', password='x')
        self.editor.groups.add(Group.objects.get_or_create(name='ManutencaoPesada')[0])
        self.leitor = User.objects.create_user('leitor', password='x')
        self.leitor.groups.add(Group.objects.get_or_create(name='ManutencaoPesadaMural')[0])
        self.fora = User.objects.create_user('fora', password='x')

    def test_permissoes(self, *_):
        self.client.force_authenticate(self.fora)
        self.assertEqual(self.client.get('/manutencaoPesada/mural/').status_code, 403)
        self.client.force_authenticate(self.leitor)
        r = self.client.get('/manutencaoPesada/mural/')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.data['pode_editar'])
        r = self.client.put('/manutencaoPesada/equipamentos/10/situacao/', {'situacao': 'PARADO', 'problema': 'x'}, format='json')
        self.assertEqual(r.status_code, 403)

    def test_mural_sugere_e_conta(self, *_):
        self.client.force_authenticate(self.editor)
        r = self.client.get('/manutencaoPesada/mural/')
        self.assertEqual(r.data['total'], 3)
        self.assertEqual(r.data['resumo']['OPERANDO'], 3)
        e10 = next(e for e in r.data['equipamentos'] if e['cod'] == 10)
        self.assertEqual(e10['sugestao']['situacao'], 'PARADO')
        self.assertEqual(e10['os_ativas'], 1)
        self.assertEqual(len(e10['os_abertas']), 1)
        self.assertIn('situacao_nome', e10['os_abertas'][0])
        self.assertTrue(r.data['pode_editar'])

    def test_versao_muda_quando_marca(self, *_):
        self.client.force_authenticate(self.leitor)
        v1 = self.client.get('/manutencaoPesada/mural/versao/').data['versao']
        self.assertEqual(self.client.get('/manutencaoPesada/mural/versao/').data['versao'], v1)
        self.client.force_authenticate(self.editor)
        self.client.put('/manutencaoPesada/equipamentos/10/situacao/', {'situacao': 'PARADO', 'problema': 'x'}, format='json')
        v2 = self.client.get('/manutencaoPesada/mural/versao/').data['versao']
        self.assertNotEqual(v1, v2)
        self.client.put('/manutencaoPesada/equipamentos/10/situacao/', {'situacao': 'OPERANDO', 'problema': ''}, format='json')
        self.assertNotEqual(self.client.get('/manutencaoPesada/mural/versao/').data['versao'], v2)
        self.client.force_authenticate(self.fora)
        self.assertEqual(self.client.get('/manutencaoPesada/mural/versao/').status_code, 403)

    def test_situacao_vinculo_e_historico(self, *_):
        self.client.force_authenticate(self.editor)
        r = self.client.put('/manutencaoPesada/equipamentos/10/situacao/', {'situacao': 'PARADO', 'problema': ''}, format='json')
        self.assertEqual(r.status_code, 400)          # parado sem problema
        r = self.client.put('/manutencaoPesada/equipamentos/10/situacao/',
                            {'situacao': 'PARADO', 'problema': 'Bomba hidráulica', 'previsao_retorno': '2026-12-20'}, format='json')
        self.assertEqual(r.status_code, 200)
        r = self.client.post('/manutencaoPesada/equipamentos/10/vinculos/', {'os': 500, 'observacao': 'troca da bomba'}, format='json')
        self.assertEqual(r.status_code, 201)
        r = self.client.post('/manutencaoPesada/equipamentos/10/vinculos/', {'os': 500}, format='json')
        self.assertEqual(r.status_code, 400)          # repetida
        m = self.client.get('/manutencaoPesada/mural/').data
        e10 = next(e for e in m['equipamentos'] if e['cod'] == 10)
        self.assertEqual(e10['situacao'], 'PARADO')
        self.assertIsNone(e10['sugestao'])           # já está parado: sugestão some
        self.assertEqual([v['os'] for v in e10['vinculadas']], [500])
        self.assertEqual(m['resumo']['PARADO'], 1)
        d = self.client.get('/manutencaoPesada/equipamentos/10/').data
        self.assertTrue(d['ativas'][0]['vinculada'])
        self.assertEqual(len(d['historico']), 2)
        # liberar: volta a operar e a previsão some
        r = self.client.put('/manutencaoPesada/equipamentos/10/situacao/', {'situacao': 'OPERANDO', 'problema': ''}, format='json')
        s = SituacaoEquipamento.objects.get(equipamento=10)
        self.assertEqual((s.situacao, s.previsao_retorno), ('OPERANDO', None))
        vid = VinculoOS.objects.get(equipamento=10).id
        self.assertEqual(self.client.delete(f'/manutencaoPesada/equipamentos/10/vinculos/{vid}/').status_code, 204)
        self.assertEqual(HistoricoSituacao.objects.filter(equipamento=10).count(), 4)

    def test_vinculadas_resolvidas_no_mural(self, *_):
        self.client.force_authenticate(self.editor)
        self.client.put('/manutencaoPesada/equipamentos/11/situacao/', {'situacao': 'RESTRICAO', 'problema': 'freio'}, format='json')
        self.client.post('/manutencaoPesada/equipamentos/11/vinculos/', {'os': 900}, format='json')
        e11 = next(e for e in self.client.get('/manutencaoPesada/mural/').data['equipamentos'] if e['cod'] == 11)
        self.assertTrue(e11['vinculadas_resolvidas'])

    def test_equipamento_inexistente(self, *_):
        self.client.force_authenticate(self.editor)
        self.assertEqual(self.client.get('/manutencaoPesada/equipamentos/999/').status_code, 404)


# ── 17/12/2026: problemas com gravidade, compras, diesel, disponibilidade ──
from datetime import date, datetime, timedelta  # noqa: E402

from django.utils import timezone  # noqa: E402

from .models import ProblemaEquipamento  # noqa: E402


class RegrasNovasTests(TestCase):
    def test_compras_etapas(self):
        hoje = date(2026, 12, 17)
        base = {'req': 1, 'item': 5, 'ps': 'P', 'nome': 'KIT PINÇA', 'quant': 1, 'os': 33, 'prioridade': 0,
                'data_req': datetime(2026, 12, 10), 'aprov': 1, 'quant_ordem': 1, 'quant_cancelada': 0, 'quant_recebida': 0}
        linhas = [
            {**base, 'sit': 0, 'ordem': None},
            {**base, 'req': 2, 'sit': 1, 'ordem': None},
            {**base, 'req': 3, 'sit': 2, 'ordem': 900, 'aprov': 0},
            {**base, 'req': 4, 'sit': 2, 'ordem': 901, 'previsao': datetime(2026, 12, 12)},
            {**base, 'req': 5, 'sit': 2, 'ordem': 902, 'previsao': datetime(2026, 12, 20)},
            {**base, 'req': 6, 'sit': 3, 'ordem': 903, 'quant_recebida': 1},
            {**base, 'req': 7, 'sit': 3, 'ordem': 904, 'quant_recebida': 1, 'data_req': datetime(2026, 10, 1)},  # velho
            {**base, 'req': 8, 'sit': 2, 'ordem': None},                              # sem ordem ativa
            {**base, 'req': 9, 'sit': 2, 'ordem': 905, 'quant_cancelada': 1},         # cancelado na ordem
        ]
        c = {x['requisicao']: x['etapa'] for x in regras.compras(linhas, hoje)}
        self.assertEqual(c, {1: 'requisicao', 2: 'coleta', 3: 'aprovacao', 4: 'atrasada', 5: 'ordem', 6: 'recebido'})
        self.assertEqual(regras.compras(linhas, hoje)[0]['etapa'], 'atrasada')

    def test_diesel_litros_hora(self):
        hoje = date(2026, 12, 17)
        ls = [{'equipamento': 1, 'data': f'2026-12-{d:02d}T08:00:00', 'horimetro': 1000 + (d - 10) * 10, 'litros': 150}
              for d in range(10, 17)]
        ls.append({'equipamento': 1, 'data': '2026-12-16T15:00:00', 'horimetro': None, 'litros': 50})  # comboio sem horímetro
        ls.append({'equipamento': 2, 'data': '2026-12-16T15:00:00', 'horimetro': 5, 'litros': 999})
        d = regras.diesel(ls, 1, hoje)
        self.assertEqual(d['horas'], 60.0)
        self.assertEqual(d['litros_hora'], 15.0)          # 6 × 150 ÷ 60 h
        self.assertEqual(d['barras'][-2], {'dia': '2026-12-16', 'litros': 200.0})
        self.assertEqual(len(d['barras']), 14)

    def test_disponibilidade(self):
        agora = timezone.now()
        h = [(agora - timedelta(days=40), 'OPERANDO'), (agora - timedelta(days=3), 'PARADO')]
        d = regras.disponibilidade(h, agora)
        self.assertEqual(d['horas_parado'], 72.0)
        self.assertEqual(d['percentual'], 90.0)
        self.assertEqual(regras.disponibilidade([], agora)['percentual'], 100.0)


@patch('manutencaoPesada.erp.equipamentos', return_value=EQPS)
@patch('manutencaoPesada.erp.ativas_por_equipamento', return_value={})
@patch('manutencaoPesada.erp.por_numeros', return_value={})
@patch('manutencaoPesada.erp.recentes', return_value=[])
@patch('manutencaoPesada.erp.compras', return_value=[])
@patch('manutencaoPesada.erp.leituras_diesel', return_value=[])
@patch('manutencaoPesada.erp.ultima_oficina', return_value={10: '2026-12-01'})
@patch('manutencaoPesada.views._preventivas_por_equipamento', return_value={})
@patch('manutencaoPesada.erp.com_foto_sga', return_value=set())
class ProblemasApiTests(APITestCase):
    def setUp(self):
        self.editor = User.objects.create_user('editor2', password='x')
        self.editor.groups.add(Group.objects.get_or_create(name='ManutencaoPesada')[0])
        self.client.force_authenticate(self.editor)

    def test_fluxo_problemas(self, *_):
        url = '/manutencaoPesada/equipamentos/10/'
        r = self.client.put(url + 'situacao/', {'situacao': 'PARADO', 'problema': ''}, format='json')
        self.assertEqual(r.status_code, 400)                       # sem problema nenhum
        self.assertEqual(self.client.post(url + 'problemas/', {'titulo': ''}, format='json').status_code, 400)
        r = self.client.post(url + 'problemas/', {'titulo': 'Sem freio de serviço', 'sistema': 'Freios',
                                                  'gravidade': 'CRITICO'}, format='json')
        self.assertEqual(r.status_code, 201)
        pid = r.data['id']
        self.client.post(url + 'problemas/', {'titulo': 'Retarder esquentando', 'gravidade': 'ALTO'}, format='json')
        r = self.client.put(url + 'situacao/', {'situacao': 'PARADO', 'problema': ''}, format='json')
        self.assertEqual(r.status_code, 200)                       # agora pode: há problema aberto
        m = self.client.get('/manutencaoPesada/mural/').data
        e10 = next(e for e in m['equipamentos'] if e['cod'] == 10)
        self.assertEqual([p['gravidade'] for p in e10['problemas_abertos']], ['CRITICO', 'ALTO'])
        self.assertEqual(e10['ultima_oficina'], '2026-12-01')
        r = self.client.patch(url + f'problemas/{pid}/', {'acao': 'resolver'}, format='json')
        self.assertIsNotNone(r.data['resolvido_em'])
        d = self.client.get(url).data
        self.assertEqual(len(d['problemas']), 2)
        self.assertEqual(d['disponibilidade']['dias'], 30)
        # liberar resolve o que sobrou
        self.client.put(url + 'situacao/', {'situacao': 'OPERANDO'}, format='json')
        self.assertFalse(ProblemaEquipamento.objects.filter(equipamento=10, resolvido_em__isnull=True).exists())
        self.assertEqual(self.client.delete(url + f'problemas/{pid}/').status_code, 204)


# ── 17/12/2026: foto do equipamento (SGA e Manager) ──
import io  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from PIL import Image  # noqa: E402

from .models import PRIVADO, FotoEquipamento  # noqa: E402


def _img(fmt='PNG', cor=(200, 30, 30), tam=(1200, 800)):
    b = io.BytesIO()
    Image.new('RGB', tam, cor).save(b, fmt)
    return b.getvalue()


@patch('manutencaoPesada.erp.equipamentos', return_value=EQPS)
@patch('manutencaoPesada.erp.com_foto_sga', return_value={11})
@patch('manutencaoPesada.erp.foto_sga', side_effect=lambda c: _img('BMP', tam=(800, 500)) if c == 11 else None)
class FotoTests(APITestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        PRIVADO._location = self.tmp
        for k in ('base_location', 'location'):
            PRIVADO.__dict__.pop(k, None)
        self.editor = User.objects.create_user('editor3', password='x')
        self.editor.groups.add(Group.objects.get_or_create(name='ManutencaoPesada')[0])
        self.leitor = User.objects.create_user('leitor3', password='x')
        self.leitor.groups.add(Group.objects.get_or_create(name='ManutencaoPesadaMural')[0])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _jpeg(self, r):
        return Image.open(io.BytesIO(b''.join(r.streaming_content)))

    def test_sga_manager_e_remover(self, *_):
        self.client.force_authenticate(self.leitor)
        r = self.client.get('/manutencaoPesada/equipamentos/11/foto/?tam=p')
        self.assertEqual(r.status_code, 200)
        img = self._jpeg(r)
        self.assertEqual((img.format, max(img.size)), ('JPEG', 200))
        self.assertEqual(self.client.get('/manutencaoPesada/equipamentos/10/foto/').status_code, 404)
        # leitor não envia
        up = SimpleUploadedFile('a.png', _img(), content_type='image/png')
        self.assertEqual(self.client.post('/manutencaoPesada/equipamentos/10/foto/', {'foto': up}).status_code, 403)
        self.client.force_authenticate(self.editor)
        falsa = SimpleUploadedFile('a.jpg', b'<?php echo 1; ?>', content_type='image/jpeg')
        self.assertEqual(self.client.post('/manutencaoPesada/equipamentos/11/foto/', {'foto': falsa}).status_code, 400)
        up = SimpleUploadedFile('a.png', _img(cor=(0, 200, 0)), content_type='image/png')
        r = self.client.post('/manutencaoPesada/equipamentos/11/foto/', {'foto': up})
        self.assertEqual((r.status_code, r.data['origem']), (201, 'manager'))
        img = self._jpeg(self.client.get('/manutencaoPesada/equipamentos/11/foto/'))
        self.assertGreater(img.getpixel((10, 10))[1], 150)        # verde: a do Manager vence a do SGA
        with patch('manutencaoPesada.erp.ativas_por_equipamento', return_value={}), \
             patch('manutencaoPesada.erp.por_numeros', return_value={}), \
             patch('manutencaoPesada.erp.leituras_diesel', return_value=[]), \
             patch('manutencaoPesada.erp.ultima_oficina', return_value={}), \
             patch('manutencaoPesada.views._preventivas_por_equipamento', return_value={}):
            m = {e['cod']: e['foto'] for e in self.client.get('/manutencaoPesada/mural/').data['equipamentos']}
        self.assertEqual((m[10], m[11]['origem']), (None, 'manager'))
        r = self.client.delete('/manutencaoPesada/equipamentos/11/foto/')
        self.assertEqual(r.data['origem'], 'sga')
        self.assertFalse(FotoEquipamento.objects.exists())


class ParadoPorOsTests(TestCase):
    """17/12/2026: OS Aberta nos últimos 30 dias deixa o equipamento parado (calculado)."""

    def test_so_aberta_recente(self):
        from datetime import datetime
        from . import regras
        agora = datetime(2026, 12, 17, 15, 0)
        ativas = [
            {'os': 1, 'situacao': 2, 'aberta_em': datetime(2022, 1, 3), 'titulo': 'velha'},
            {'os': 2, 'situacao': 3, 'aberta_em': datetime(2026, 12, 10), 'titulo': 'suspensa'},
            {'os': 3, 'situacao': 0, 'aberta_em': None, 'titulo': 'pendente'},
        ]
        self.assertIsNone(regras.os_que_para(ativas, agora))
        ativas.append({'os': 4, 'situacao': 2, 'aberta_em': '2026-12-01T08:00:00', 'titulo': 'FREIO'})
        ativas.append({'os': 5, 'situacao': 2, 'aberta_em': datetime(2026, 12, 16, 9, 0), 'titulo': 'TURBO'})
        o = regras.os_que_para(ativas, agora)
        # vale a que parou primeiro (a 4, de 01/12), e as duas contam
        self.assertEqual((o['os'], o['titulo'], o['n_os'], o['desde']), (4, 'FREIO', 2, datetime(2026, 12, 1, 8, 0)))

    def test_desde_vem_da_observacao(self):
        from datetime import datetime
        from . import regras
        agora = datetime(2026, 12, 17, 15, 0)
        ativas = [{'os': 144063, 'situacao': 2, 'aberta_em': datetime(2026, 12, 1, 14, 0), 'titulo': 'CONSERTO TROCADOR DE CALOR',
                   'descricao': 'CONTINUACAO DA OS 142760 DE 10/11/2026'},
                  {'os': 143180, 'situacao': 2, 'aberta_em': datetime(2026, 11, 17), 'titulo': 'X', 'descricao': ''}]
        o = regras.os_que_para(ativas, datetime(2026, 12, 5))
        self.assertEqual((o['os'], o['desde'], o['desde_observacao'], o['continuacao_de']),
                         (144063, datetime(2026, 11, 10), True, 142760))
        # os 30 dias contam da data da observação: em 17/12 a 144063 (10/11) já passou; vale a 143180 (17/11 → 30 dias)
        o = regras.os_que_para(ativas, agora)
        self.assertEqual((o['os'], o['desde_observacao']), (143180, False))
        self.assertIsNone(regras.os_que_para(ativas[:1], agora))
        # data depois da abertura ou absurda não vale
        self.assertIsNone(regras.data_na_observacao('peça chega 20/12/2026', datetime(2026, 12, 1)))
        self.assertIsNone(regras.data_na_observacao('31/02/2026', datetime(2026, 12, 1)))
        self.assertEqual(regras.data_na_observacao('desde 5/11/26', datetime(2026, 12, 1)), datetime(2026, 11, 5))

    def test_aplica_sobre_operando_e_restricao_mas_nao_sobre_parado(self):
        from datetime import datetime
        from . import regras
        from .models import OPERANDO, PARADO, RESTRICAO
        os_ = {'os': 5, 'aberta_em': datetime(2026, 12, 16), 'desde': datetime(2026, 12, 10), 'titulo': 'TURBO', 'tipo_nome': 'Corretiva'}
        for manual in (OPERANDO, RESTRICAO):
            s = regras.aplicar_os({'situacao': manual, 'problema': '', 'desde': None}, os_, 'Fora de operação')
            self.assertEqual((s['situacao'], s['situacao_manual'], s['problema']), (PARADO, manual, 'OS 5 aberta no SGA: TURBO'))
            self.assertEqual((s['parado_por_os']['os'], s['desde']), (5, datetime(2026, 12, 10)))
        s = regras.aplicar_os({'situacao': PARADO, 'problema': 'motor', 'desde': None}, os_, 'Fora de operação')
        self.assertEqual((s['problema'], s['parado_por_os']), ('motor', None))
        s = regras.aplicar_os({'situacao': OPERANDO, 'problema': ''}, None, 'Fora de operação')
        self.assertEqual((s['situacao'], s['parado_por_os']), (OPERANDO, None))


class ParadaDoSgaTests(TestCase):
    """18/12/2026: campos Parada / Prev. Retorno / Retorno do equipamento na OS do SGA."""

    def test_parada_manda_e_nao_tem_limite(self):
        from datetime import datetime
        from . import regras
        agora = datetime(2026, 12, 18, 10, 0)
        ativas = [{'os': 1, 'situacao': 3, 'aberta_em': datetime(2026, 9, 1), 'titulo': 'SUSPENSA',
                   'parada_em': datetime(2026, 9, 1, 8, 0), 'prev_retorno_em': datetime(2026, 12, 20)},
                  {'os': 2, 'situacao': 2, 'aberta_em': datetime(2026, 12, 15), 'titulo': 'NOVA', 'descricao': ''}]
        o = regras.os_que_para(ativas, agora)
        self.assertEqual((o['os'], o['desde_origem'], o['desde'], str(o['previsao_retorno']), o['n_os']),
                         (1, 'parada', datetime(2026, 9, 1, 8, 0), '2026-12-20', 2))

    def test_retorno_libera_mesmo_com_os_aberta(self):
        from datetime import datetime
        from . import regras
        agora = datetime(2026, 12, 18, 10, 0)
        ativas = [{'os': 145154, 'situacao': 2, 'aberta_em': datetime(2026, 12, 18, 8, 0), 'titulo': 'X',
                   'parada_em': datetime(2026, 12, 18, 8, 55), 'retorno_em': datetime(2026, 12, 18, 9, 30)}]
        self.assertIsNone(regras.os_que_para(ativas, agora))
        ativas[0]['retorno_em'] = datetime(2026, 12, 19)  # retorno no futuro ainda não liberou
        self.assertEqual(regras.os_que_para(ativas, agora)['desde_origem'], 'parada')

    def test_sem_parada_segue_regra_da_observacao(self):
        from datetime import datetime
        from . import regras
        agora = datetime(2026, 12, 5)
        ativas = [{'os': 144063, 'situacao': 2, 'aberta_em': datetime(2026, 12, 1, 14, 0), 'titulo': 'T',
                   'descricao': 'CONTINUACAO DA OS 142760 DE 10/11/2026'}]
        o = regras.os_que_para(ativas, agora)
        self.assertEqual((o['desde_origem'], o['desde']), ('observacao', datetime(2026, 11, 10)))

    def test_previsao_do_sga_nao_passa_por_cima_da_do_manager(self):
        from datetime import date, datetime
        from . import regras
        from .models import OPERANDO
        os_ = {'os': 1, 'titulo': '', 'desde': datetime(2026, 12, 1), 'previsao_retorno': date(2026, 12, 20)}
        s = regras.aplicar_os({'situacao': OPERANDO, 'problema': '', 'previsao_retorno': None}, os_, 'Fora de operação')
        self.assertEqual(s['previsao_retorno'], date(2026, 12, 20))
        s = regras.aplicar_os({'situacao': OPERANDO, 'problema': '', 'previsao_retorno': date(2026, 12, 22)}, os_, 'F')
        self.assertEqual(s['previsao_retorno'], date(2026, 12, 22))

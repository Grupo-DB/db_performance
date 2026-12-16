"""
Mural da Manutenção Pesada (16/12/2026).

Acesso: ver = Admin, Master, ManutencaoPesada, ManutencaoPesadaMural, ManutencaoPainel;
editar (situação e vínculos) = Admin, Master, ManutencaoPesada. Grupos criados na migration 0002.
"""
from datetime import date

from django.db import transaction
from django.utils import timezone
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from . import erp, regras
from .models import OPERANDO, SITUACOES, HistoricoSituacao, SituacaoEquipamento, VinculoOS

GRUPOS_VER = ('Admin', 'Master', 'ManutencaoPesada', 'ManutencaoPesadaMural', 'ManutencaoPainel')
GRUPOS_EDITAR = ('Admin', 'Master', 'ManutencaoPesada')
NOMES = dict(SITUACOES)


def _no_grupo(user, grupos) -> bool:
    return bool(user and user.is_authenticated and (user.is_superuser or user.groups.filter(name__in=grupos).exists()))


class PodeVer(BasePermission):
    message = 'Manutenção Pesada: peça acesso ao grupo ManutencaoPesada.'

    def has_permission(self, request, view):
        if not _no_grupo(request.user, GRUPOS_VER):
            return False
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            self.message = 'Só o grupo ManutencaoPesada altera o mural.'
            return _no_grupo(request.user, GRUPOS_EDITAR)
        return True


def _usuario(u):
    if not u:
        return None
    return {'id': u.id, 'nome': (u.get_full_name() or u.username)}


def _situacao_dict(s: SituacaoEquipamento | None) -> dict:
    if not s:
        return {'situacao': OPERANDO, 'situacao_nome': NOMES[OPERANDO], 'problema': '', 'previsao_retorno': None,
                'desde': None, 'atualizado_em': None, 'atualizado_por': None}
    return {'situacao': s.situacao, 'situacao_nome': NOMES[s.situacao], 'problema': s.problema,
            'previsao_retorno': s.previsao_retorno, 'desde': s.desde, 'atualizado_em': s.atualizado_em,
            'atualizado_por': _usuario(s.atualizado_por)}


def _resumo_os(o: dict | None, numero: int) -> dict:
    if not o:
        return {'os': numero, 'situacao': None, 'situacao_nome': 'Não encontrada no SGA'}
    return {k: o.get(k) for k in ('os', 'situacao', 'situacao_nome', 'descricao', 'titulo', 'tipo', 'tipo_nome',
                                  'classe_nome', 'solicitada_em', 'aberta_em', 'programada_para', 'fim_em',
                                  'responsavel', 'dias', 'prioridade')}


class Base(APIView):
    permission_classes = [PodeVer]

    def handle_exception(self, exc):
        if isinstance(exc, erp.ErpIndisponivel):
            return Response({'detail': f'O SGA não respondeu agora. Tente de novo em instantes. ({exc})'}, status=503)
        return super().handle_exception(exc)

    def _equipamento(self, cod: int) -> dict | None:
        return next((e for e in erp.equipamentos() if e['cod'] == cod), None)


class MuralView(Base):
    def get(self, request):
        equipamentos = erp.equipamentos()
        codigos = {e['cod'] for e in equipamentos}
        situacoes = {s.equipamento: s for s in SituacaoEquipamento.objects.filter(equipamento__in=codigos)
                     .select_related('atualizado_por')}
        vinculos: dict[int, list[int]] = {}
        for v in VinculoOS.objects.filter(equipamento__in=codigos):
            vinculos.setdefault(v.equipamento, []).append(v.os)
        ativas = erp.ativas_por_equipamento(codigos)
        resumo_os = erp.por_numeros([n for lst in vinculos.values() for n in lst])

        out, contagem = [], {k: 0 for k, _ in SITUACOES}
        for e in equipamentos:
            s = situacoes.get(e['cod'])
            sit = _situacao_dict(s)
            contagem[sit['situacao']] += 1
            ats = ativas.get(e['cod'], [])
            vinc = [_resumo_os(resumo_os.get(n), n) for n in vinculos.get(e['cod'], [])]
            out.append({
                **e, **sit,
                'os_ativas': len(ats),
                'corretivas_ativas': sum(1 for o in ats if o['tipo'] in ('C', 'R')),
                'vinculadas': vinc,
                'vinculadas_resolvidas': sit['situacao'] != OPERANDO and regras.vinculadas_resolvidas(vinc),
                'sugestao': regras.sugestao_relevante(regras.sugestao(ats), sit['situacao']),
            })
        return Response({'equipamentos': out, 'resumo': contagem, 'total': len(out),
                         'pode_editar': _no_grupo(request.user, GRUPOS_EDITAR), 'gerado_em': timezone.now()})


class EquipamentoView(Base):
    def get(self, request, cod: int):
        e = self._equipamento(cod)
        if not e:
            return Response({'detail': 'Equipamento não encontrado (ou não é VEC / está inativo no SGA).'}, status=404)
        s = SituacaoEquipamento.objects.select_related('atualizado_por').filter(equipamento=cod).first()
        vinculos = list(VinculoOS.objects.filter(equipamento=cod).select_related('criado_por'))
        ativas = erp.ativas_por_equipamento({cod}).get(cod, [])
        resumo = erp.por_numeros([v.os for v in vinculos])
        vinculadas = [{**_resumo_os(resumo.get(v.os), v.os), 'vinculo_id': v.id, 'observacao': v.observacao,
                       'vinculada_em': v.criado_em, 'vinculada_por': _usuario(v.criado_por)} for v in vinculos]
        ligadas = {v.os for v in vinculos}
        recentes = [_resumo_os(o, o['os']) for o in erp.recentes(cod) if o['situacao'] in (4, 5)][:15]
        historico = [{'situacao': h.situacao, 'situacao_nome': NOMES[h.situacao], 'problema': h.problema,
                      'previsao_retorno': h.previsao_retorno, 'evento': h.evento, 'em': h.em,
                      'usuario': _usuario(h.usuario)}
                     for h in HistoricoSituacao.objects.filter(equipamento=cod).select_related('usuario')[:40]]
        sit = _situacao_dict(s)
        return Response({
            **e, **sit,
            'vinculadas': vinculadas,
            'vinculadas_resolvidas': sit['situacao'] != OPERANDO and regras.vinculadas_resolvidas(vinculadas),
            'ativas': [{**_resumo_os(o, o['os']), 'vinculada': o['os'] in ligadas} for o in ativas],
            'recentes': recentes,
            'historico': historico,
            'sugestao': regras.sugestao_relevante(regras.sugestao(ativas), sit['situacao']),
            'pode_editar': _no_grupo(request.user, GRUPOS_EDITAR),
        })


class SituacaoView(Base):
    def put(self, request, cod: int):
        e = self._equipamento(cod)
        if not e:
            return Response({'detail': 'Equipamento não encontrado.'}, status=404)
        situacao = str(request.data.get('situacao') or '').upper()
        if situacao not in NOMES:
            return Response({'detail': 'Situação inválida.'}, status=400)
        problema = str(request.data.get('problema') or '').strip()
        if situacao != OPERANDO and not problema:
            return Response({'detail': 'Descreva o problema do equipamento.'}, status=400)
        prev = request.data.get('previsao_retorno') or None
        try:
            prev = date.fromisoformat(str(prev)[:10]) if prev else None
        except ValueError:
            return Response({'detail': 'Previsão de retorno inválida.'}, status=400)
        if situacao == OPERANDO:
            prev = None
        with transaction.atomic():
            s, _ = SituacaoEquipamento.objects.select_for_update().get_or_create(
                equipamento=cod, defaults={'tag': e['tag']})
            mudou = s.situacao != situacao
            if mudou:
                s.desde = timezone.now()
            s.situacao, s.problema, s.previsao_retorno, s.tag = situacao, problema, prev, e['tag']
            s.atualizado_por = request.user
            s.save()
            evento = (f'Passou para {NOMES[situacao]}' if mudou else 'Atualizou o problema/previsão')
            HistoricoSituacao.objects.create(equipamento=cod, situacao=situacao, problema=problema,
                                             previsao_retorno=prev, evento=evento, usuario=request.user)
        return Response(_situacao_dict(s))


class VinculosView(Base):
    def post(self, request, cod: int):
        e = self._equipamento(cod)
        if not e:
            return Response({'detail': 'Equipamento não encontrado.'}, status=404)
        try:
            numero = int(request.data.get('os'))
        except (TypeError, ValueError):
            return Response({'detail': 'Informe o número da OS.'}, status=400)
        if numero <= 0:
            return Response({'detail': 'Informe o número da OS.'}, status=400)
        if VinculoOS.objects.filter(equipamento=cod, os=numero).exists():
            return Response({'detail': f'A OS {numero} já está vinculada.'}, status=400)
        o = erp.por_numeros([numero]).get(numero)
        if not o:
            return Response({'detail': f'OS {numero} não encontrada no SGA.'}, status=404)
        obs = str(request.data.get('observacao') or '').strip()[:300]
        v = VinculoOS.objects.create(equipamento=cod, os=numero, observacao=obs, criado_por=request.user)
        s = SituacaoEquipamento.objects.filter(equipamento=cod).first()
        HistoricoSituacao.objects.create(equipamento=cod, situacao=s.situacao if s else OPERANDO,
                                         problema=s.problema if s else '', evento=f'Vinculou a OS {numero}',
                                         usuario=request.user)
        outro = o.get('equipamento') and o['equipamento'] != cod
        return Response({'vinculo_id': v.id, **_resumo_os(o, numero),
                         'aviso': f"A OS {numero} é do equipamento {o.get('tag')} no SGA." if outro else ''}, status=201)


class VinculoView(Base):
    def delete(self, request, cod: int, vid: int):
        v = VinculoOS.objects.filter(equipamento=cod, id=vid).first()
        if not v:
            return Response(status=404)
        s = SituacaoEquipamento.objects.filter(equipamento=cod).first()
        HistoricoSituacao.objects.create(equipamento=cod, situacao=s.situacao if s else OPERANDO,
                                         problema=s.problema if s else '', evento=f'Desvinculou a OS {v.os}',
                                         usuario=request.user)
        v.delete()
        return Response(status=204)


class OrdemView(Base):
    def get(self, request, numero: int):
        d = erp.detalhe_os(numero)
        if d is None:
            return Response({'detail': f'OS {numero} não encontrada no SGA.'}, status=404)
        return Response(d)

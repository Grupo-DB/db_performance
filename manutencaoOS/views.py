"""
Painel de ordens de serviço de manutenção (02/12/2026). Tudo lido do SGA (ver erp.py); o Manager não grava OS.

Acesso: grupo ManutencaoPainel (migration 0001) + Admin/Master.
"""
from datetime import date

from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from . import erp, regras

GRUPOS = ('Admin', 'Master', 'ManutencaoPainel')


class PodeVer(BasePermission):
    message = 'Painel de manutenção: peça acesso ao grupo ManutencaoPainel.'

    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and (u.is_superuser or u.groups.filter(name__in=GRUPOS).exists()))


def _data(texto, padrao: date) -> date:
    try:
        return date.fromisoformat(str(texto)[:10]) if texto else padrao
    except ValueError:
        return padrao


def _periodo(request) -> tuple[date, date]:
    hoje = date.today()
    inicio = _data(request.query_params.get('inicio'), date(hoje.year, 1, 1))
    fim = _data(request.query_params.get('fim'), hoje)
    if fim < inicio:
        inicio, fim = fim, inicio
    if (fim - inicio).days > 731:       # dois anos no máximo: as consultas são por período
        inicio = date(fim.year - 2, fim.month, 1)
    return inicio, fim


def _int(v):
    try:
        return int(v) if v not in (None, '') else None
    except (TypeError, ValueError):
        return None


def _sga_fora(exc):
    return Response({'detail': f'O SGA não respondeu agora. Tente de novo em instantes. ({exc})'}, status=503)


class Base(APIView):
    permission_classes = [PodeVer]

    def handle_exception(self, exc):
        if isinstance(exc, erp.ErpIndisponivel):
            return _sga_fora(exc)
        return super().handle_exception(exc)


class CadastrosView(Base):
    def get(self, request):
        return Response({'classes': erp.classes(), 'equipamentos': erp.equipamentos(),
                         'situacoes': [{'cod': k, 'nome': v} for k, v in erp.SITUACOES.items()]})


class PainelView(Base):
    def get(self, request):
        inicio, fim = _periodo(request)
        ativas = erp.ativas()
        encerradas = erp.encerradas(inicio, fim)
        classes = {c['cod']: c['nome'] for c in erp.classes()}
        equipamentos = {e['cod']: e for e in erp.equipamentos()}
        return Response({
            'inicio': inicio, 'fim': fim,
            'fila': regras.fila(ativas),
            'encerradas': regras.resumo_encerradas(encerradas),
            'tempos': regras.tempos(encerradas, classes),
            'mensal': regras.mensal(erp.mensal(inicio, fim), erp.custo_pecas_mensal(inicio, fim)),
            'top_corretivas': regras.top_corretivas(encerradas, ativas, equipamentos),
            'top_custo': erp.custo_pecas_por_equipamento(inicio, fim),
            'horas_mecanicos': erp.horas_por_mecanico(inicio, fim),
            'por_area': regras.por_area(encerradas, ativas, equipamentos),
        })


class AtivasView(Base):
    """A fila inteira (pendentes, programadas, abertas, suspensas), da mais antiga para a mais nova."""
    def get(self, request):
        ativas = sorted(erp.ativas(), key=lambda o: -(o['dias'] or 0))
        return Response({'ordens': ativas, 'resumo': regras.fila(ativas)})


class OrdensView(Base):
    def get(self, request):
        inicio, fim = _periodo(request)
        p = request.query_params
        sit = _int(p.get('situacao'))
        ordens = erp.lista(inicio, fim, situacao=sit if sit in erp.SITUACOES else None, classe=_int(p.get('classe')),
                           equipamento=_int(p.get('equipamento')))
        return Response({'inicio': inicio, 'fim': fim, 'ordens': ordens, 'limite': len(ordens) >= 3000})


class OrdemView(Base):
    def get(self, request, numero: int):
        d = erp.detalhe(numero)
        if d is None:
            return Response({'detail': f'OS {numero} não encontrada no SGA.'}, status=404)
        return Response(d)


class PreventivasView(Base):
    def get(self, request):
        return Response(regras.preventivas(erp.pendentes_preventivas(), erp.ativas()))

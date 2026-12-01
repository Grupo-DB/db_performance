"""BI Produção (01/12/2026): o Power BI "Dashboard Produção" no Manager. Ver producao.py e estoque.py."""
import logging
from datetime import date

from rest_framework import status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

logger = logging.getLogger(__name__)

# Os mesmos do card de produção da página inicial (decisão do usuário, 01/12/2026).
GRUPOS_BI_PRODUCAO = ('Admin', 'Master', 'GestorOperacoes')


class TemAcessoBiProducao(BasePermission):
    message = 'Sem acesso ao BI Produção.'

    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and (u.is_superuser or u.groups.filter(name__in=GRUPOS_BI_PRODUCAO).exists()))


def _filtros(params, chaves) -> dict:
    return {k: [v for v in params.getlist(k) if v] for k in chaves if params.getlist(k)}


def _datas(p):
    desde = date.fromisoformat(p['desde']) if p.get('desde') else None
    ate = date.fromisoformat(p['ate']) if p.get('ate') else None
    return desde, ate


def _executar(rotulo, funcao):
    try:
        return Response(funcao())
    except ValueError as exc:
        return Response({'detail': str(exc) or 'Data inválida (AAAA-MM-DD).'}, status=status.HTTP_400_BAD_REQUEST)
    except Exception as exc:  # SGA fora, consulta quebrada
        logger.exception('BI produção: %s', rotulo)
        return Response({'detail': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)


class PainelView(APIView):
    """Produção, equipamentos, paradas, britagem e custos. ?desde=&ate=&especie=TN|UN e os filtros
    unidade, planta, fabrica, equipamento, produto (repetíveis)."""
    permission_classes = [TemAcessoBiProducao]

    def get(self, request):
        from . import producao
        p = request.query_params
        return _executar('painel', lambda: producao.painel(*_datas(p), _filtros(p, producao.FILTROS), p.get('especie', 'TN')))


class EstoqueView(APIView):
    """Estoque inicial → produção, entradas, carregamento, perdas → final, por fábrica e produto."""
    permission_classes = [TemAcessoBiProducao]

    def get(self, request):
        from . import estoque
        p = request.query_params
        return _executar('estoque', lambda: estoque.painel(*_datas(p), _filtros(p, estoque.FILTROS), p.get('especie', 'TN')))


class MateriaPrimaView(APIView):
    permission_classes = [TemAcessoBiProducao]

    def get(self, request):
        from . import estoque
        return _executar('matéria-prima', lambda: estoque.materia_prima(_filtros(request.query_params, ['unidade'])))


class SaldoView(APIView):
    """Saldo de pedidos: a tabela fSaldoPedido é a mesma do BI Comercial (mesmo SQL), então usa o mesmo cálculo."""
    permission_classes = [TemAcessoBiProducao]

    def get(self, request):
        from biComercial import comercial
        p = request.query_params
        return _executar('saldo', lambda: comercial.saldo(_filtros(p, comercial.FILTROS_SALDO), *_datas(p)))

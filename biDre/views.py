"""BI DRE (08/12/2026): o Power BI "DRE - Dagoberto Barcellos" no Manager. Ver dre.py."""
import logging

from rest_framework import status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

logger = logging.getLogger(__name__)

# Resultado e custo por produto: diretoria e quem for posto no grupo dreBI.
GRUPOS_BI_DRE = ('Admin', 'Master', 'dreBI')


class TemAcessoBiDre(BasePermission):
    message = 'Sem acesso ao BI DRE.'

    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and (u.is_superuser or u.groups.filter(name__in=GRUPOS_BI_DRE).exists()))


class DemonstrativoView(APIView):
    """Página "Simulado" do BI: ?de=AAAA-MM&ate=AAAA-MM (padrão: mês atual), ?agrupar=linha|grupo|grupo_comercial|local
    e os filtros filial, linha, grupo, grupo_comercial, local, produto (repetíveis)."""
    permission_classes = [TemAcessoBiDre]

    def get(self, request):
        from . import dre
        p = request.query_params
        filtros = {k: [v for v in p.getlist(k) if v] for k in dre.FILTROS if p.getlist(k)}
        try:
            return Response(dre.demonstrativo(p.get('de'), p.get('ate'), filtros, p.get('agrupar') or 'linha'))
        except ValueError as exc:
            return Response({'detail': str(exc) or 'Mês inválido (AAAA-MM).'}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:  # SGA fora, consulta quebrada
            logger.exception('BI DRE — demonstrativo')
            return Response({'detail': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)


class DemonstracaoView(APIView):
    """Página "Demonstração de Resultado" do BI (DRE contábil): ?de=AAAA-MM&ate=AAAA-MM (padrão: mês atual)
    e ?filial= (repetível)."""
    permission_classes = [TemAcessoBiDre]

    def get(self, request):
        from . import contabil
        p = request.query_params
        try:
            return Response(contabil.demonstracao(p.get('de'), p.get('ate'), [v for v in p.getlist('filial') if v]))
        except ValueError as exc:
            return Response({'detail': str(exc) or 'Mês inválido (AAAA-MM).'}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:  # SGA fora, consulta quebrada
            logger.exception('BI DRE — demonstração de resultado')
            return Response({'detail': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)

from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from comercialAgro.models import nome_usuario

from .blocos import montar, montar_indicadores


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def inicio(request):
    """Página inicial: as pendências de quem está logado, conforme os grupos dele."""
    dados = montar(request.user)
    dados['nome'] = nome_usuario(request.user)
    return Response(dados)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def indicadores(request):
    """Fase 2: os números do setor de quem está logado. ?forcar=1 ignora o cache de 10 min."""
    return Response(montar_indicadores(request.user, forcar=request.query_params.get('forcar') == '1'))

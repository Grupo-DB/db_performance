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
    """
    Fase 2: os números do setor de quem está logado. ?forcar=1 ignora o cache de 10 min.
    ?mes=AAAA-MM&dia=AAAA-MM-DD (só Admin/Master, como nos resumos): os números vão até aquele dia.
    """
    from rest_framework import status

    from . import resumos
    q = request.query_params
    ate = None
    if q.get('mes') or q.get('dia'):
        try:
            ate = resumos.periodo(request.user, q.get('mes'), q.get('dia'))['ate']
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(montar_indicadores(request.user, forcar=q.get('forcar') == '1', ate=ate))


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def resumo(request, secao):
    """
    Resumo do BI Comercial ou do BI Produção (inicio/resumos.py). ?mes=AAAA-MM&dia=AAAA-MM-DD
    só para Admin/Master (os demais veem o mês corrente); ?forcar=1 ignora o cache de 10 min.
    """
    import logging

    from rest_framework import status

    from . import resumos
    if not resumos.pode_ver(request.user, secao):
        return Response({'detail': 'Sem acesso a este resumo.'}, status=status.HTTP_403_FORBIDDEN)
    q = request.query_params
    try:
        p = resumos.periodo(request.user, q.get('mes'), q.get('dia'))
    except ValueError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    try:
        return Response(getattr(resumos, secao)(p, forcar=q.get('forcar') == '1'))
    except Exception:  # SGA fora: a seção mostra o aviso, o resto da página segue
        logging.getLogger(__name__).exception('inicio: resumo %s falhou', secao)
        return Response({'detail': 'Não deu para ler o SGA agora.'}, status=status.HTTP_502_BAD_GATEWAY)

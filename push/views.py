from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from . import servico
from .models import DispositivoPush, VersaoApp


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def registrar(request):
    """Chamado pelo app a cada abertura logada: cria, move de usuário ou só renova o visto_em."""
    token = (request.data.get('token') or '').strip()
    plataforma = (request.data.get('plataforma') or '').strip().lower()
    if not token or len(token) > 255:
        return Response({'detail': 'token inválido'}, status=status.HTTP_400_BAD_REQUEST)
    if plataforma not in dict(DispositivoPush.PLATAFORMAS):
        return Response({'detail': 'plataforma inválida'}, status=status.HTTP_400_BAD_REQUEST)
    disp, criado = DispositivoPush.objects.update_or_create(
        token=token,
        defaults={'usuario': request.user, 'plataforma': plataforma,
                  'app_versao': (request.data.get('app_versao') or '')[:20]},
    )
    return Response({'id': disp.pk, 'criado': criado, 'configurado': servico.configurado()})


@api_view(['POST'])
@permission_classes([AllowAny])
def remover(request):
    """
    Logout. Sem exigir login de propósito: o app sai também quando o token JWT já
    venceu, e aí o aparelho continuaria recebendo avisos do usuário anterior.
    Quem tem o token FCM é o próprio aparelho, então apagar por ele é seguro.
    """
    token = (request.data.get('token') or '').strip()
    apagados = DispositivoPush.objects.filter(token=token).delete()[0] if token else 0
    return Response({'removidos': apagados})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def teste(request):
    """Manda um push para os aparelhos de quem chamou (botão 'Testar' no app)."""
    aparelhos = DispositivoPush.objects.filter(usuario=request.user).count()
    aceitos = servico._enviar_agora(
        [request.user.pk], 'Teste de notificação', 'Se você está vendo isto, o push do DB Manager funciona.',
        '/m/avaliacoes', 'teste')
    return Response({'configurado': servico.configurado(), 'aparelhos': aparelhos, 'aceitos': aceitos})


@api_view(['GET'])
@authentication_classes([])  # JWT vencido no cabeçalho daria 401 mesmo com AllowAny
@permission_classes([AllowAny])
def versao_app(request):
    """Última e mínima versão por plataforma. Público: a tela de login também precisa barrar."""
    return Response({
        v.plataforma: {'ultima': v.ultima, 'minima': v.minima, 'url': v.url_loja, 'mensagem': v.mensagem}
        for v in VersaoApp.objects.all()
    })

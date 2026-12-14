from django.core.files.base import ContentFile
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle

from combustivel.serializers import FotoSegura

from . import ia_fotos
from .models import FotoMedicao, Galpao, Medicao
from .permissions import GerirGalpao, PodeMedir
from .serializers import FotoMedicaoSerializer, GalpaoSerializer, MedicaoSerializer


class LimiteIA(UserRateThrottle):
    """A leitura por foto custa uma chamada grande de IA: 20 por hora por pessoa."""
    scope = 'galpoes_ia'
    rate = '20/hour'


def _fotos(request) -> list[tuple[bytes, str]]:
    arquivos = request.FILES.getlist('fotos')
    pontos = request.data.getlist('pontos') if hasattr(request.data, 'getlist') else []
    if not arquivos:
        raise ValidationError({'fotos': 'Envie ao menos uma foto.'})
    if len(arquivos) > ia_fotos.MAX_FOTOS:
        raise ValidationError({'fotos': f'No máximo {ia_fotos.MAX_FOTOS} fotos.'})
    saida = []
    for n, a in enumerate(arquivos):
        p = pontos[n] if n < len(pontos) and pontos[n] in ('INICIO', 'FIM') else 'INICIO'
        saida.append((FotoSegura().to_internal_value(a).read(), p))
    return saida


class GalpaoViewSet(viewsets.ModelViewSet):
    permission_classes = [GerirGalpao]
    serializer_class = GalpaoSerializer
    queryset = Galpao.objects.all()
    http_method_names = ['get', 'post', 'patch', 'head', 'options']  # sem apagar: as medições dependem dele


class MedicaoViewSet(viewsets.ModelViewSet):
    permission_classes = [PodeMedir]
    serializer_class = MedicaoSerializer
    http_method_names = ['get', 'post', 'patch', 'head', 'options']  # piloto: sem apagar pela API

    def get_queryset(self):
        qs = Medicao.objects.select_related('criado_por').prefetch_related('fotos')
        g = self.request.query_params.get('galpao')
        return qs.filter(galpao_id=g) if g else qs

    def perform_create(self, serializer):
        serializer.save(criado_por=self.request.user)

    @action(detail=False, methods=['post'], url_path='ler-fotos', throttle_classes=[LimiteIA])
    def ler_fotos(self, request):
        """Fotos de dentro do galpão → desenho sugerido pela IA. NÃO grava nada: a pessoa confere e salva."""
        galpao = Galpao.objects.filter(pk=request.data.get('galpao'), ativo=True).first()
        if galpao is None:
            raise ValidationError({'galpao': 'Escolha o galpão.'})
        fotos = _fotos(request)
        try:
            leitura = ia_fotos.ler_fotos([f for f, _ in fotos], [p for _, p in fotos], galpao)
        except ia_fotos.FalhaLeitura as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response(leitura)

    @action(detail=True, methods=['post'], url_path='fotos')
    def anexar_fotos(self, request, pk=None):
        """Anexa as fotos à medição salva (as que a IA leu ou só para conferência)."""
        medicao = self.get_object()
        if medicao.fotos.count() >= 8:
            raise ValidationError({'fotos': 'Esta medição já tem 8 fotos.'})
        novas = [FotoMedicao.objects.create(medicao=medicao, imagem=ContentFile(jpeg, name='galpao.jpg'), ponto=p)
                 for jpeg, p in _fotos(request)[: 8 - medicao.fotos.count()]]
        return Response(FotoMedicaoSerializer(novas, many=True, context={'request': request}).data, status=status.HTTP_201_CREATED)

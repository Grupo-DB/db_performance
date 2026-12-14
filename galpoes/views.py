from rest_framework import viewsets

from .models import Galpao, Medicao
from .permissions import GerirGalpao, PodeMedir
from .serializers import GalpaoSerializer, MedicaoSerializer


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
        qs = Medicao.objects.select_related('criado_por')
        g = self.request.query_params.get('galpao')
        return qs.filter(galpao_id=g) if g else qs

    def perform_create(self, serializer):
        serializer.save(criado_por=self.request.user)

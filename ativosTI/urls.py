from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    AtivoViewSet, AtribuicaoLicencaViewSet, ContaLicencaViewSet, FotoAtivoViewSet, HistoricoResponsavelViewSet, ManutencaoViewSet,
    TratamentoDadosViewSet,
)

router = DefaultRouter()
router.register(r'ativos', AtivoViewSet, basename='AtivoTI')
router.register(r'fotos', FotoAtivoViewSet, basename='FotoAtivoTI')
router.register(r'manutencoes', ManutencaoViewSet, basename='ManutencaoTI')
router.register(r'historico', HistoricoResponsavelViewSet, basename='HistoricoResponsavelTI')
router.register(r'contas', ContaLicencaViewSet, basename='ContaLicencaTI')
router.register(r'atribuicoes', AtribuicaoLicencaViewSet, basename='AtribuicaoLicencaTI')
router.register(r'tratamentos', TratamentoDadosViewSet, basename='TratamentoDados')

urlpatterns = [path('', include(router.urls))]

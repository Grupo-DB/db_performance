from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import (AgendaView, AvisoReajusteViewSet, CargaAvulsaViewSet, MatrizCapacidadeView, PrecoTabelaViewSet,
                    ReajusteViewSet, ConfigView, DemandaView, ErpView, EstoqueView, EuView, FormaEntregaViewSet,
                    FreteCidadeViewSet, InfoEntregaViewSet, MatrizAnotacaoView, MatrizCargaDetalheView, MatrizCargasView, MatrizFotoProdutoView, MatrizPedidosView,
                    MotoristaViewSet, MovimentoEstoqueViewSet, ProdutoFilialViewSet, ProgramacaoViewSet,
                    RetiraView, TransferenciaAcaoView, TransferenciasView)

router = DefaultRouter()
router.register(r'programacoes', ProgramacaoViewSet, basename='expfil-programacao')
router.register(r'produtos', ProdutoFilialViewSet, basename='expfil-produto')
router.register(r'motoristas', MotoristaViewSet, basename='expfil-motorista')
router.register(r'formas', FormaEntregaViewSet, basename='expfil-forma')
router.register(r'fretes', FreteCidadeViewSet, basename='expfil-frete')
router.register(r'info-entregas', InfoEntregaViewSet, basename='expfil-info-entrega')
router.register(r'movimentos', MovimentoEstoqueViewSet, basename='expfil-movimento')
router.register(r'erp', ErpView, basename='expfil-erp')
router.register(r'precos', PrecoTabelaViewSet, basename='expfil-preco')
router.register(r'reajustes', ReajusteViewSet, basename='expfil-reajuste')
router.register(r'avisos-reajuste', AvisoReajusteViewSet, basename='expfil-aviso-reajuste')
router.register(r'cargas-avulsas', CargaAvulsaViewSet, basename='expfil-carga-avulsa')

urlpatterns = [
    path('eu/', EuView.as_view(), name='expfil-eu'),
    path('config/', ConfigView.as_view(), name='expfil-config'),
    path('agenda/', AgendaView.as_view(), name='expfil-agenda'),
    path('retira/', RetiraView.as_view(), name='expfil-retira'),
    path('estoque/', EstoqueView.as_view(), name='expfil-estoque'),
    path('demanda/', DemandaView.as_view(), name='expfil-demanda'),
    path('transferencias/', TransferenciasView.as_view(), name='expfil-transferencias'),
    path('transferencias/<str:acao>/', TransferenciaAcaoView.as_view(), name='expfil-transferencia-acao'),
    path('matriz/pedidos/', MatrizPedidosView.as_view(), name='expfil-matriz-pedidos'),
    path('matriz/pedidos/<int:pedido>/', MatrizAnotacaoView.as_view(), name='expfil-matriz-anotacao'),
    path('matriz/cargas/', MatrizCargasView.as_view(), name='expfil-matriz-cargas'),
    path('matriz/foto-produto/', MatrizFotoProdutoView.as_view(), name='expfil-matriz-foto'),
    path('matriz/cargas/<int:carga>/', MatrizCargaDetalheView.as_view(), name='expfil-matriz-carga'),
    path('matriz/capacidade/', MatrizCapacidadeView.as_view(), name='expfil-matriz-capacidade'),
] + router.urls

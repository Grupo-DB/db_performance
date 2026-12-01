from django.urls import path

from . import views

urlpatterns = [
    path('', views.PainelView.as_view(), name='bi-producao'),
    path('estoque/', views.EstoqueView.as_view(), name='bi-producao-estoque'),
    path('materia-prima/', views.MateriaPrimaView.as_view(), name='bi-producao-mp'),
    path('saldo-pedidos/', views.SaldoView.as_view(), name='bi-producao-saldo'),
]

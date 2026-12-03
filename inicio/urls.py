from django.urls import path

from . import views

urlpatterns = [
    path('', views.inicio, name='inicio'),
    path('indicadores/', views.indicadores, name='inicio-indicadores'),
    path('resumo/<str:secao>/', views.resumo, name='inicio-resumo'),
    path('pagina/', views.pagina, name='inicio-pagina'),
]

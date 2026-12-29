from django.urls import path

from . import views as v

urlpatterns = [
    path('eu/', v.eu),
    path('prestacoes/', v.prestacoes),
    path('prestacoes/<int:pk>/', v.prestacao),
    path('prestacoes/<int:pk>/itens/', v.itens),
    path('prestacoes/<int:pk>/<str:acao>/', v.prestacao_acao),
    path('itens/<int:pk>/', v.item),
    path('itens/<int:pk>/comprovante/', v.comprovante),
    path('publicacoes/', v.publicacoes),
    path('publicacoes/<int:pk>/', v.publicacao),
    path('publicacoes/<int:pk>/html/', v.publicacao_html),
    path('notificacoes/', v.notificacoes),
    path('notificacoes/marcar_como_lido/', v.notificacoes_lidas),
]

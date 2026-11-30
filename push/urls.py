from django.urls import path

from . import views

urlpatterns = [
    path('dispositivos/registrar/', views.registrar, name='push-registrar'),
    path('dispositivos/remover/', views.remover, name='push-remover'),
    path('versao-app/', views.versao_app, name='push-versao-app'),
    path('teste/', views.teste, name='push-teste'),
]

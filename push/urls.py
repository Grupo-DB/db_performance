from django.urls import path

from . import views

urlpatterns = [
    path('dispositivos/registrar/', views.registrar, name='push-registrar'),
    path('dispositivos/remover/', views.remover, name='push-remover'),
    path('teste/', views.teste, name='push-teste'),
]

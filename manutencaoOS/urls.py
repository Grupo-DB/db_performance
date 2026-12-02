from django.urls import path

from . import views

urlpatterns = [
    path('cadastros/', views.CadastrosView.as_view()),
    path('painel/', views.PainelView.as_view()),
    path('ativas/', views.AtivasView.as_view()),
    path('ordens/', views.OrdensView.as_view()),
    path('ordens/<int:numero>/', views.OrdemView.as_view()),
    path('preventivas/', views.PreventivasView.as_view()),
]

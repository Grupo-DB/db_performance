from django.urls import path

from . import views

urlpatterns = [
    path('ordens/', views.OrdensView.as_view()),
    path('ordens/<int:oc>/', views.OrdemView.as_view()),
    path('ordens/<int:oc>/acompanhamento/', views.AcompanhamentoView.as_view()),
    path('consertos/', views.ConsertosView.as_view()),
    path('consertos/<int:pk>/', views.ConsertoView.as_view()),
    path('conferir-oc/', views.ConferirOcView.as_view()),
    path('item/<int:codigo>/', views.ItemSgaView.as_view()),
]

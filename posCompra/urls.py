from django.urls import path

from . import views

urlpatterns = [
    path('ordens/', views.OrdensView.as_view()),
    path('ordens/<int:oc>/', views.OrdemView.as_view()),
    path('ordens/<int:oc>/acompanhamento/', views.AcompanhamentoView.as_view()),
]

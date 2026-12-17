from django.urls import path

from . import views

urlpatterns = [
    path('mural/', views.MuralView.as_view()),
    path('mural/versao/', views.VersaoMuralView.as_view()),
    path('equipamentos/<int:cod>/', views.EquipamentoView.as_view()),
    path('equipamentos/<int:cod>/situacao/', views.SituacaoView.as_view()),
    path('equipamentos/<int:cod>/vinculos/', views.VinculosView.as_view()),
    path('equipamentos/<int:cod>/vinculos/<int:vid>/', views.VinculoView.as_view()),
    path('equipamentos/<int:cod>/problemas/', views.ProblemasView.as_view()),
    path('equipamentos/<int:cod>/problemas/<int:pid>/', views.ProblemaView.as_view()),
    path('equipamentos/<int:cod>/foto/', views.FotoView.as_view()),
    path('ordens/<int:numero>/', views.OrdemView.as_view()),
]

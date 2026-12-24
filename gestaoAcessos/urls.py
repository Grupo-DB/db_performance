from django.urls import path

from . import views as v

urlpatterns = [
    path('eu/', v.eu),
    path('painel/', v.painel),
    path('recursos/', v.recursos),
    path('recursos/<int:pk>/', v.recurso),
    path('recursos/<int:pk>/aprovar-dono/', v.recurso_aprovar_dono),
    path('contas/', v.contas),
    path('contas/<int:pk>/', v.conta),
    path('equipe/', v.equipe),
    path('solicitacoes/', v.solicitacoes),
    path('solicitacoes/<int:pk>/', v.solicitacao),
    path('solicitacoes/<int:pk>/<str:acao>/', v.solicitacao_acao),
    path('acessos/<int:pk>/validar/', v.acesso_validar),
    path('matriz/', v.matriz),
    path('revisoes/', v.revisoes),
    path('revisoes/<int:pk>/', v.revisao),
    path('movimentacoes/', v.movimentacoes),
    path('movimentacoes/<int:pk>/arquivos/', v.movimentacao_arquivos),
    path('eventos/', v.eventos),
    path('gestores-setor/', v.gestores_setor),
    path('gestores-setor/<int:pk>/', v.gestor_setor),
    path('opcoes/', v.opcoes),
    path('importar-manager/', v.importar_manager),
    path('notificacoes/', v.notificacoes),
    path('notificacoes/marcar_como_lido/', v.notificacoes_lidas),
    path('incidentes/', v.incidentes),
    path('incidentes/<int:pk>/', v.incidente),
    path('requisicoes/', v.requisicoes),
    path('requisicoes/<int:pk>/', v.requisicao),
]

from . import views_pecas
from django.urls import path, include
from . import tv
from rest_framework.routers import DefaultRouter

from .views import (
    FabricanteViewSet, EquipamentoViewSet, VeiculoViewSet, SecaoViewSet, ItemViewSet,
    PedidoViewSet, PedidoNotificacaoViewSet, AnexoPedidoViewSet, ItemPedidoNaoCatalogadoViewSet,
    CatalogoPDFViewSet, ItemErpCatalogoViewSet, EquipamentoCatalogoViewSet,
    consultar_produtos, consultar_imagem_produto, almoxarifado_resumo, almoxarifado_movimentos_busca,
    almoxarifado_itens, almoxarifado_foto, almoxarifado_catalogo,
    almoxarifado_catalogo_opcoes, almoxarifado_catalogo_item, almoxarifado_minimos, almoxarifado_prazo,
    almoxarifado_insumos, almoxarifado_insumos_serie, almoxarifado_indicadores, almoxarifado_insumos_monitorados, almoxarifado_insumos_monitorado,
    almoxarifado_insumos_setores, almoxarifado_insumos_setor, almoxarifado_insumos_usuarios,
    almoxarifado_criticos, almoxarifado_criticos_itens, almoxarifado_criticos_item, almoxarifado_criticos_listas, almoxarifado_criticos_lista,
    almoxarifado_criticos_visualizacoes, almoxarifado_criticos_visualizacao,
    almoxarifado_criticos_embalagens, almoxarifado_criticos_grupos, almoxarifado_posicao,
    almoxarifado_minhas_listas, almoxarifado_observacoes_compra, almoxarifado_observacoes_item, almoxarifado_serie_item,
    serve_catalogo_pdf_inline,
)

router = DefaultRouter()
router.register(r'fabricantes',          FabricanteViewSet,          basename='fabricante')
router.register(r'equipamentos',         EquipamentoViewSet,         basename='equipamento')
router.register(r'veiculos',             VeiculoViewSet,             basename='veiculo')
router.register(r'secoes',               SecaoViewSet,               basename='secao')
router.register(r'itens',               ItemViewSet,                basename='item')
router.register(r'pedidos',              PedidoViewSet,              basename='pedido')
router.register(r'notificacoes',         PedidoNotificacaoViewSet,   basename='notificacao')
router.register(r'catalogos-pdf',        CatalogoPDFViewSet,         basename='catalogo-pdf')
router.register(r'erp-catalogo',         ItemErpCatalogoViewSet,     basename='erp-catalogo')
router.register(r'equipamento-catalogo', EquipamentoCatalogoViewSet, basename='equipamento-catalogo')

anexo_router = DefaultRouter()
anexo_router.register(r'anexos', AnexoPedidoViewSet, basename='pedido-anexo')
anexo_router.register(r'itens-nao-catalogados', ItemPedidoNaoCatalogadoViewSet, basename='pedido-item-nao-catalogado')

urlpatterns = [
    path('', include(router.urls)),
    path('pedidos/<int:pedido_pk>/', include(anexo_router.urls)),
    path('erp/produtos/',       consultar_produtos,       name='erp-produtos'),
    path('erp/produto-imagem/', consultar_imagem_produto, name='erp-produto-imagem'),
    path('erp/almoxarifado/',   almoxarifado_resumo,      name='erp-almoxarifado'),
    path('erp/almoxarifado/movimentos/', almoxarifado_movimentos_busca, name='erp-almoxarifado-movimentos'),
    path('erp/almoxarifado/itens/',   almoxarifado_itens,   name='erp-almoxarifado-itens'),
    path('erp/almoxarifado/foto/<int:cod>/', almoxarifado_foto, name='erp-almoxarifado-foto'),
    path('erp/almoxarifado/catalogo/', almoxarifado_catalogo, name='erp-almoxarifado-catalogo'),
    path('erp/almoxarifado/catalogo/opcoes/', almoxarifado_catalogo_opcoes, name='erp-almoxarifado-catalogo-opcoes'),
    path('erp/almoxarifado/catalogo/<int:cod>/', almoxarifado_catalogo_item, name='erp-almoxarifado-catalogo-item'),
    path('erp/almoxarifado/minimos/', almoxarifado_minimos, name='erp-almoxarifado-minimos'),
    path('erp/almoxarifado/prazos/',  almoxarifado_prazo,   name='erp-almoxarifado-prazos'),
    path('erp/almoxarifado/indicadores/', almoxarifado_indicadores, name='erp-almoxarifado-indicadores'),
    path('erp/almoxarifado/posicao/', almoxarifado_posicao, name='erp-almoxarifado-posicao'),
    # 24/12/2026: Modo TV do Suprimentos
    path('tv/paineis/', tv.paineis_tv, name='tv-paineis'),
    path('tv/paineis/<int:pk>/', tv.painel_tv, name='tv-painel'),
    path('erp/almoxarifado/criticos/', almoxarifado_criticos, name='erp-almoxarifado-criticos'),
    path('erp/almoxarifado/criticos/grupos/', almoxarifado_criticos_grupos, name='erp-almoxarifado-criticos-grupos'),
    path('erp/almoxarifado/criticos/embalagens/', almoxarifado_criticos_embalagens, name='erp-almoxarifado-criticos-embalagens'),
    path('erp/almoxarifado/criticos/itens/', almoxarifado_criticos_itens, name='erp-almoxarifado-criticos-itens'),
    path('erp/almoxarifado/criticos/itens/<int:pk>/', almoxarifado_criticos_item, name='erp-almoxarifado-criticos-item'),
    path('erp/almoxarifado/criticos/visualizacoes/', almoxarifado_criticos_visualizacoes, name='erp-almoxarifado-criticos-visualizacoes'),
    path('erp/almoxarifado/criticos/visualizacoes/<int:pk>/', almoxarifado_criticos_visualizacao, name='erp-almoxarifado-criticos-visualizacao'),
    path('erp/almoxarifado/criticos/listas/', almoxarifado_criticos_listas, name='erp-almoxarifado-criticos-listas'),
    path('erp/almoxarifado/criticos/listas/<int:pk>/', almoxarifado_criticos_lista, name='erp-almoxarifado-criticos-lista'),
    path('erp/almoxarifado/minhas-listas/', almoxarifado_minhas_listas, name='erp-almoxarifado-minhas-listas'),
    path('erp/almoxarifado/compras/observacoes/', almoxarifado_observacoes_compra, name='erp-almoxarifado-observacoes-compra'),
    path('erp/almoxarifado/itens/observacoes/', almoxarifado_observacoes_item, name='erp-almoxarifado-observacoes-item'),
    path('erp/almoxarifado/itens/<int:codigo>/serie/', almoxarifado_serie_item, name='erp-almoxarifado-serie-item'),
    path('erp/almoxarifado/insumos/', almoxarifado_insumos, name='erp-almoxarifado-insumos'),
    path('erp/almoxarifado/insumos/serie/<int:codigo>/', almoxarifado_insumos_serie, name='erp-almoxarifado-insumos-serie'),
    path('erp/almoxarifado/insumos/monitorados/', almoxarifado_insumos_monitorados, name='erp-almoxarifado-insumos-monitorados'),
    path('erp/almoxarifado/insumos/monitorados/<int:pk>/', almoxarifado_insumos_monitorado, name='erp-almoxarifado-insumos-monitorado'),
    path('erp/almoxarifado/insumos/setores/', almoxarifado_insumos_setores, name='erp-almoxarifado-insumos-setores'),
    path('erp/almoxarifado/insumos/setores/<int:pk>/', almoxarifado_insumos_setor, name='erp-almoxarifado-insumos-setor'),
    path('erp/almoxarifado/insumos/usuarios/', almoxarifado_insumos_usuarios, name='erp-almoxarifado-insumos-usuarios'),
    path('catalogos-pdf/<int:pk>/inline/', serve_catalogo_pdf_inline, name='catalogo-pdf-inline'),
    # 26/11/2026 — Peças da Oficina
    path('pecas-oficina/', views_pecas.pecas_inicio, name='pecas-inicio'),
    path('pecas-oficina/equipamentos/', views_pecas.pecas_equipamentos, name='pecas-equipamentos'),
    path('pecas-oficina/equipamentos/<int:codigo>/', views_pecas.pecas_equipamento, name='pecas-equipamento'),
    path('pecas-oficina/catalogos/', views_pecas.pecas_catalogos, name='pecas-catalogos'),
    path('pecas-oficina/catalogos/<int:pk>/', views_pecas.pecas_catalogo, name='pecas-catalogo'),
    path('pecas-oficina/catalogos/<int:pk>/pdf/', views_pecas.pecas_catalogo_pdf, name='pecas-catalogo-pdf'),
    path('pecas-oficina/catalogos/<int:catalogo>/conjuntos/', views_pecas.pecas_conjuntos, name='pecas-conjuntos'),
    path('pecas-oficina/catalogos/<int:catalogo>/busca/', views_pecas.pecas_busca, name='pecas-busca'),
    path('pecas-oficina/conjuntos/<int:pk>/', views_pecas.pecas_conjunto, name='pecas-conjunto'),
    path('pecas-oficina/conjuntos/<int:pk>/desenho/', views_pecas.pecas_desenho, name='pecas-desenho'),
    path('pecas-oficina/solicitacoes/', views_pecas.pecas_solicitacoes, name='pecas-solicitacoes'),
    path('pecas-oficina/solicitacoes/<int:pk>/', views_pecas.pecas_solicitacao, name='pecas-solicitacao'),
    path('pecas-oficina/solicitacoes/<int:pk>/itens/<int:item_id>/', views_pecas.pecas_solicitacao_item, name='pecas-solicitacao-item'),
    path('pecas-oficina/itens-sga/', views_pecas.pecas_itens_sga, name='pecas-itens-sga'),
    path('pecas-oficina/sugerir-sga/', views_pecas.pecas_sugerir_sga, name='pecas-sugerir-sga'),
    path('pecas-oficina/depara/', views_pecas.pecas_depara, name='pecas-depara'),
    path('pecas-oficina/kits/', views_pecas.pecas_kits, name='pecas-kits'),
    path('pecas-oficina/kits/<int:pk>/', views_pecas.pecas_kit, name='pecas-kit'),
    path('pecas-oficina/equipamentos/<int:codigo>/historico/', views_pecas.pecas_historico, name='pecas-historico'),
    path('pecas-oficina/equipamentos/<int:codigo>/ficha/', views_pecas.pecas_ficha, name='pecas-ficha'),
    path('pecas-oficina/equipamentos/<int:codigo>/foto/', views_pecas.pecas_foto_equipamento, name='pecas-foto-equipamento'),
    path('pecas-oficina/notificacoes/', views_pecas.pecas_notificacoes, name='pecas-notificacoes'),
    path('pecas-oficina/notificacoes/marcar_como_lido/', views_pecas.pecas_notificacoes_lidas, name='pecas-notificacoes-lidas'),
    path('pecas-oficina/preferencias/', views_pecas.pecas_preferencias, name='pecas-preferencias'),
    path('pecas-oficina/catalogos/<int:pk>/revisao/', views_pecas.pecas_catalogo_revisao, name='pecas-catalogo-revisao'),
    path('pecas-oficina/catalogos/<int:pk>/publicar/', views_pecas.pecas_catalogo_publicar, name='pecas-catalogo-publicar'),
    path('pecas-oficina/catalogos/<int:pk>/paginas/<int:pagina>/', views_pecas.pecas_catalogo_pagina, name='pecas-catalogo-pagina'),
    path('pecas-oficina/catalogos/<int:catalogo>/identificar/', views_pecas.pecas_identificar, name='pecas-identificar'),
    path('pecas-oficina/conjuntos/<int:pk>/pecas/', views_pecas.pecas_conjunto_pecas, name='pecas-conjunto-pecas'),
]

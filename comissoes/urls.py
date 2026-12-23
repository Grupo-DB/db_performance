from rest_framework.routers import DefaultRouter
from .views import (RegiaoViewSet, RepresentanteViewSet, MetaViewSet, ComissaoViewSet,
                    ParametroComissaoViewSet, VinculoRepresentanteViewSet, MapeamentoMunicipioViewSet,
                    RegraComissaoViewSet, RegraComissaoGrupoViewSet, RegraComissaoFaixaViewSet,
                    calculos_comissoes, popular_mapeamento_agro, consulta_canceladas)
from .conferencia import conferencia_vendedor
from .relatorio_parcelas import nota_sga_parcelas, relatorio_vendas_parcelas
from .ajustes_parcelas import ajuste as ajuste_parcela, ajustes as ajustes_parcelas, decisao_baixa_sem_data
from .clientes_inativos import clientes_inativos, marcar_alerta_cliente
from .metas_lote import metas_lote
from .exportacao import faturamento_exportacao
from .simples_remessa import simples_remessa
from .teste_valor_total import teste_total_vendedor_valor_total, descobrir_colunas_pedido, teste_pedidos_pendentes_erp
from django.urls import path

router = DefaultRouter()
router.register(r'regiao', RegiaoViewSet, basename='regiao')
router.register(r'representante', RepresentanteViewSet, basename='representante')
router.register(r'meta', MetaViewSet, basename='meta')
router.register(r'comissao', ComissaoViewSet, basename='comissao')
router.register(r'parametros', ParametroComissaoViewSet, basename='parametros')
router.register(r'vinculo', VinculoRepresentanteViewSet, basename='vinculo')
router.register(r'municipio', MapeamentoMunicipioViewSet, basename='municipio')
router.register(r'regra', RegraComissaoViewSet, basename='regra')
router.register(r'regra-grupo', RegraComissaoGrupoViewSet, basename='regra-grupo')
router.register(r'regra-faixa', RegraComissaoFaixaViewSet, basename='regra-faixa')

urlpatterns = [
    path('calculos_comissoes/', calculos_comissoes, name='calculos_comissoes'),
    path('consulta_canceladas/', consulta_canceladas, name='consulta_canceladas'),
    path('relatorio_vendas_parcelas/', relatorio_vendas_parcelas, name='relatorio_vendas_parcelas'),
    # 22/12/2026: ajustes manuais no Vendas e Parcelas.
    path('ajustes_parcelas/', ajustes_parcelas, name='ajustes_parcelas'),
    path('ajustes_parcelas/baixa_sem_data/', decisao_baixa_sem_data, name='decisao_baixa_sem_data'),
    path('ajustes_parcelas/nota_sga/', nota_sga_parcelas, name='nota_sga_parcelas'),
    path('ajustes_parcelas/<int:pk>/', ajuste_parcela, name='ajuste_parcela'),
    path('municipio/popular_agro/', popular_mapeamento_agro, name='popular_mapeamento_agro'),
    path('conferencia_vendedor/', conferencia_vendedor, name='conferencia_vendedor'),
    path('clientes_inativos/', clientes_inativos, name='clientes_inativos'),
    path('marcar_alerta_cliente/', marcar_alerta_cliente, name='marcar_alerta_cliente'),
    # Fora do router: 'meta/lote/' cairia no detalhe do MetaViewSet (pk='lote').
    path('metas_lote/', metas_lote, name='metas_lote'),
    path('faturamento_exportacao/', faturamento_exportacao, name='faturamento_exportacao'),
    path('simples_remessa/', simples_remessa, name='simples_remessa'),
    path('teste_total_vendedor_valor_total/', teste_total_vendedor_valor_total, name='teste_total_vendedor_valor_total'),
    path('descobrir_colunas_pedido/', descobrir_colunas_pedido, name='descobrir_colunas_pedido'),
    path('teste_pedidos_pendentes_erp/', teste_pedidos_pendentes_erp, name='teste_pedidos_pendentes_erp'),
] + router.urls

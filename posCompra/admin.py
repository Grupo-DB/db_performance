from django.contrib import admin

from .models import AcompanhamentoOC, MaterialConserto


@admin.register(AcompanhamentoOC)
class AcompanhamentoOCAdmin(admin.ModelAdmin):
    list_display = ('oc', 'pagamento', 'observacao', 'atualizado_por', 'atualizado_em')
    search_fields = ('=oc', 'pagamento', 'observacao')
    readonly_fields = ('atualizado_em',)


@admin.register(MaterialConserto)
class MaterialConsertoAdmin(admin.ModelAdmin):
    list_display = ('nome', 'codigo', 'fornecedor', 'situacao', 'data_envio', 'previsao', 'oc')
    list_filter = ('situacao',)
    search_fields = ('nome', 'codigo', 'fornecedor', '=oc')

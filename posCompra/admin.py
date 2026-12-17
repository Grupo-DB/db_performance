from django.contrib import admin

from .models import AcompanhamentoOC


@admin.register(AcompanhamentoOC)
class AcompanhamentoOCAdmin(admin.ModelAdmin):
    list_display = ('oc', 'pagamento', 'observacao', 'atualizado_por', 'atualizado_em')
    search_fields = ('=oc', 'pagamento', 'observacao')
    readonly_fields = ('atualizado_em',)

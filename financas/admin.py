from django.contrib import admin

from .models import ItemCartao, PrestacaoCartao, Publicacao


class ItemInline(admin.TabularInline):
    model = ItemCartao
    extra = 0


@admin.register(PrestacaoCartao)
class PrestacaoAdmin(admin.ModelAdmin):
    list_display = ('usuario', 'semana_inicio', 'status', 'enviada_em', 'conferida_em')
    list_filter = ('status',)
    inlines = [ItemInline]


@admin.register(Publicacao)
class PublicacaoAdmin(admin.ModelAdmin):
    list_display = ('canal', 'titulo', 'referencia', 'publicado_por', 'publicado_em', 'ativa')
    list_filter = ('canal', 'ativa')

from django.contrib import admin

from .models import Evento, Homenageado


class HomenageadoInline(admin.TabularInline):
    model = Homenageado
    extra = 0
    raw_id_fields = ['colaborador']


@admin.register(Evento)
class EventoAdmin(admin.ModelAdmin):
    list_display = ['nome', 'data', 'periodo_inicio', 'periodo_fim']
    inlines = [HomenageadoInline]

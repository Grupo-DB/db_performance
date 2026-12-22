from django.contrib import admin

from .models import Ativo, AtribuicaoLicenca, ContaLicenca, Manutencao, TratamentoDados


@admin.register(Ativo)
class AtivoAdmin(admin.ModelAdmin):
    list_display = ('codigo', 'tipo', 'marca', 'modelo', 'responsavel_nome', 'setor', 'status')
    list_filter = ('tipo', 'status')
    search_fields = ('codigo', 'modelo', 'responsavel_nome', 'nome_rede', 'mac', 'ip')


admin.site.register(Manutencao)
admin.site.register(ContaLicenca)
admin.site.register(AtribuicaoLicenca)


@admin.register(TratamentoDados)
class TratamentoDadosAdmin(admin.ModelAdmin):
    list_display = ('nome', 'area', 'prazo_meses', 'acao_fim', 'situacao')

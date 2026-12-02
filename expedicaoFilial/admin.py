from django.contrib import admin

from .models import (AnotacaoMatriz, ConfigFilial, FormaEntrega, FreteCidade, InfoEntregaCliente, ItemProgramacao,
                     MovimentoEstoque, Motorista, NotaIgnorada, ProdutoFilial, Programacao)


class ItemInline(admin.TabularInline):
    model = ItemProgramacao
    extra = 0


@admin.register(Programacao)
class ProgramacaoAdmin(admin.ModelAdmin):
    list_display = ('pedido_sga', 'cliente', 'forma', 'data_prevista', 'motorista', 'viagem', 'espaco_retira', 'data_saida', 'cancelado')
    list_filter = ('filial', 'forma', 'cancelado', 'manual')
    search_fields = ('pedido_sga', 'cliente')
    inlines = [ItemInline]


@admin.register(ProdutoFilial)
class ProdutoFilialAdmin(admin.ModelAdmin):
    list_display = ('nome', 'filial', 'peso_kg', 'un_palete', 'saldo_inicial', 'minimo', 'maximo', 'ativo')
    list_filter = ('filial', 'ativo')


@admin.register(MovimentoEstoque)
class MovimentoEstoqueAdmin(admin.ModelAdmin):
    list_display = ('data', 'produto', 'tipo', 'quantidade', 'nota_numero', 'origem')
    list_filter = ('filial', 'tipo')


admin.site.register([ConfigFilial, Motorista, FormaEntrega, FreteCidade, InfoEntregaCliente, AnotacaoMatriz, NotaIgnorada])

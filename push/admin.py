from django.contrib import admin, messages

from . import servico
from .models import DispositivoPush, VersaoApp


@admin.register(DispositivoPush)
class DispositivoPushAdmin(admin.ModelAdmin):
    list_display = ('usuario', 'plataforma', 'app_versao', 'visto_em', 'ultimo_envio')
    list_filter = ('plataforma',)
    search_fields = ('usuario__username', 'usuario__first_name', 'usuario__last_name')
    raw_id_fields = ('usuario',)
    actions = ['enviar_teste']

    @admin.action(description='Enviar push de teste aos usuários selecionados')
    def enviar_teste(self, request, queryset):
        if not servico.configurado():
            self.message_user(request, 'FIREBASE_CREDENCIAIS não encontrado no servidor: nada foi enviado.',
                              messages.ERROR)
            return
        ids = list(queryset.values_list('usuario_id', flat=True).distinct())
        aceitos = servico._enviar_agora(ids, 'Teste de notificação',
                                        'Se você está vendo isto, o push do DB Manager funciona.', '', 'teste')
        self.message_user(request, f'{aceitos} aparelho(s) aceitaram o push.',
                          messages.SUCCESS if aceitos else messages.WARNING)


@admin.register(VersaoApp)
class VersaoAppAdmin(admin.ModelAdmin):
    list_display = ('plataforma', 'ultima', 'minima', 'url_loja', 'atualizado_em')
    list_editable = ('ultima', 'minima')

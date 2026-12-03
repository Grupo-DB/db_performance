from django.conf import settings
from django.db import models


class PaginaInicial(models.Model):
    """
    Página inicial montada pelo próprio usuário (03/12/2026): a lista de blocos em ordem.
    `blocos` = [{"tipo": "comercial", "recorte": "agro"}, {"tipo": "pendencias"}, ...]; as regras
    (o que existe, o que cada um pode ver, a montagem padrão) ficam em inicio/pagina.py.
    Sem registro (ou `blocos` nulo, depois de "Restaurar padrão"), vale a montagem padrão dos grupos.
    `fixadas` = páginas que ele fixou pelo botão do topo, de qualquer tela (03/12/2026):
    [{"url": "/bi/comercial", "titulo": "Comercial", "secao": "BI", "icone": "pi pi-chart-line"}].
    """
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='pagina_inicial')
    blocos = models.JSONField(null=True, blank=True, default=None)
    fixadas = models.JSONField(default=list, blank=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'página inicial do usuário'
        verbose_name_plural = 'páginas iniciais dos usuários'

    def __str__(self):
        return f'Página inicial de {self.usuario}'

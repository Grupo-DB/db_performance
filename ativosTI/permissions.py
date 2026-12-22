from rest_framework.permissions import BasePermission

# Equipamentos, preventivas e licenças: TI.
GRUPOS_TI = ('Admin', 'Master', 'GestaoTI')
# Inventário de dados pessoais / cronograma de retenção (LGPD): TI + quem cuida da proteção de dados.
GRUPOS_DADOS = GRUPOS_TI + ('ProtecaoDados',)


def _no_grupo(user, grupos):
    if not user or not user.is_authenticated:
        return False
    return user.is_superuser or user.groups.filter(name__in=grupos).exists()


class IsGestaoTI(BasePermission):
    """``DEFAULT_PERMISSION_CLASSES`` está vazio no projeto: sem isto a API ficaria aberta."""

    message = 'Acesso restrito à TI.'

    def has_permission(self, request, view):
        return _no_grupo(request.user, GRUPOS_TI)


class IsProtecaoDados(BasePermission):
    message = 'Acesso restrito à TI e à proteção de dados.'

    def has_permission(self, request, view):
        return _no_grupo(request.user, GRUPOS_DADOS)

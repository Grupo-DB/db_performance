from rest_framework.permissions import BasePermission

# Almoço dos aniversariantes de tempo de empresa: RH.
GRUPOS_ANIVERSARIANTES = ('Admin', 'Master', 'RHGestor')


class IsRHAniversariantes(BasePermission):
    """``DEFAULT_PERMISSION_CLASSES`` está vazio no projeto: sem isto a API ficaria aberta."""

    message = 'Acesso restrito ao RH.'

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        return user.groups.filter(name__in=GRUPOS_ANIVERSARIANTES).exists()

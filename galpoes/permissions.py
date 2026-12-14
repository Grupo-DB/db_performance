from rest_framework.permissions import SAFE_METHODS, BasePermission

# Quem mede (grupo novo Galpoes) e a gestão de operações. Medidas do galpão: só gestão.
GRUPOS_MEDIR = ('Admin', 'Master', 'GestorOperacoes', 'Galpoes')
GRUPOS_GERIR = ('Admin', 'Master', 'GestorOperacoes')


def _no_grupo(user, grupos):
    return bool(user and user.is_authenticated and (user.is_superuser or user.groups.filter(name__in=grupos).exists()))


class PodeMedir(BasePermission):
    """``DEFAULT_PERMISSION_CLASSES`` está vazio no projeto: sem isto a API ficaria aberta."""
    message = 'Acesso restrito à medição dos galpões.'

    def has_permission(self, request, view):
        return _no_grupo(request.user, GRUPOS_MEDIR)


class GerirGalpao(BasePermission):
    message = 'Só a gestão de operações altera as medidas do galpão.'

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return _no_grupo(request.user, GRUPOS_MEDIR)
        return _no_grupo(request.user, GRUPOS_GERIR)

"""Quem faz o quê no Financeiro, e os avisos (sino + push)."""
import logging

from django.contrib.auth.models import User
from django.db.models import Q

logger = logging.getLogger(__name__)

GRUPO_PORTADOR = 'CartaoCorporativo'        # comercial e ATM com cartão: preenche a prestação
GRUPO_CREDITO = 'FinanceiroCredito'         # recebe e confere as prestações
GRUPO_PLANEJAMENTO = 'PlanejamentoFinanceiro'  # Gerentes Executivos e Direção: veem o Planejamento
GRUPO_PUBLICADOR = 'FinanceiroPublicador'   # publica as apresentações (Planejamento e Inadimplência)
GRUPOS_TI = {'Admin', 'Master'}
GRUPOS = [GRUPO_PORTADOR, GRUPO_CREDITO, GRUPO_PLANEJAMENTO, GRUPO_PUBLICADOR]

TAMANHO_MAX_HTML = 20 * 1024 * 1024
TAMANHO_MAX_COMPROVANTE = 12 * 1024 * 1024
EXT_COMPROVANTE = ('.jpg', '.jpeg', '.png', '.webp', '.heic', '.pdf')


def grupos(user) -> set:
    if not user or not user.is_authenticated:
        return set()
    if not hasattr(user, '_grupos_financas'):
        user._grupos_financas = set(user.groups.values_list('name', flat=True))
    return user._grupos_financas


def eh_ti(user) -> bool:
    return bool(user.is_superuser or grupos(user) & GRUPOS_TI)


def eh_credito(user) -> bool:
    return GRUPO_CREDITO in grupos(user) or eh_ti(user)


def eh_portador(user) -> bool:
    return GRUPO_PORTADOR in grupos(user) or eh_credito(user)


def eh_publicador(user) -> bool:
    return GRUPO_PUBLICADOR in grupos(user) or user.is_superuser


def ve_canal(user, canal: str) -> bool:
    """Inadimplência é de todos. Planejamento é restrito: o grupo, quem publica e superusuário —
    Admin/Master (TI) de propósito NÃO entram, porque o conteúdo é da Direção."""
    if canal == 'INADIMPLENCIA':
        return bool(user and user.is_authenticated)
    return GRUPO_PLANEJAMENTO in grupos(user) or eh_publicador(user)


def leitores_do_canal(canal: str):
    qs = User.objects.filter(is_active=True)
    if canal == 'INADIMPLENCIA':
        return qs
    return qs.filter(Q(groups__name__in=[GRUPO_PLANEJAMENTO, GRUPO_PUBLICADOR]) | Q(is_superuser=True)).distinct()


def conferentes():
    return User.objects.filter(is_active=True, groups__name=GRUPO_CREDITO).distinct()


def nome(user) -> str:
    if not user:
        return ''
    try:
        from comercialAgro.models import nome_usuario
        return nome_usuario(user)
    except Exception:  # noqa: BLE001
        return user.get_full_name() or user.username


def avisar(usuarios, tipo: str, mensagem: str, url: str, titulo_push: str, publicacao=None, prestacao=None) -> int:
    """Sino (NotificacaoFinancas) + push no celular. Nunca derruba quem chamou."""
    from .models import NotificacaoFinancas
    ids = sorted({u.pk if hasattr(u, 'pk') else int(u) for u in usuarios})
    if not ids:
        return 0
    NotificacaoFinancas.objects.bulk_create([
        NotificacaoFinancas(usuario_id=i, tipo=tipo, mensagem=mensagem[:300], url=url, publicacao=publicacao, prestacao=prestacao)
        for i in ids], batch_size=500)
    try:
        from push import servico
        servico.enviar(ids, titulo_push, mensagem, url=url, tag=f'financas:{tipo.lower()}')
    except Exception:  # noqa: BLE001
        logger.exception('financas: push não agendado')
    return len(ids)

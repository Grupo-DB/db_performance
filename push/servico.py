"""
Envio de push para o celular pelo Firebase Cloud Messaging (FCM).

Ponto único: as fontes de aviso (WhatsApp, pedidos, contratos, peças, Kanban…)
continuam gravando a notificação delas como sempre e, além disso, chamam
`enviar()` ou `avisar()`. Quem não tem aparelho registrado não paga nada além de
uma consulta.

Sem credencial configurada (`FIREBASE_CREDENCIAIS` aponta para um arquivo que não
existe) o envio vira no-op com log: o sistema segue igual, só não sai push. É o
estado do ambiente local e era o da produção até o projeto Firebase existir.

Por que thread e não Celery: o aviso de WhatsApp precisa sair em segundos, e uma
fila parada (Redis fora, worker com código antigo — já aconteceu) seguraria o push
sem ninguém perceber. O envio é uma chamada HTTP curta; em comando de cron ou task
do Celery, onde o processo pode terminar logo depois, use `sincrono=True`.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Iterable

from django.conf import settings
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

# Canal do Android. Criado pelo app (push.service.ts) com importância alta; o
# nome aparece nas configurações de notificação do aparelho.
CANAL_ANDROID = 'avisos'
LOTE_FCM = 500  # limite do send_each_for_multicast

_app = None
_trava = threading.Lock()


def _credencial() -> Path | None:
    caminho = getattr(settings, 'FIREBASE_CREDENCIAIS', '')
    if not caminho:
        return None
    p = Path(caminho)
    return p if p.is_file() else None


def configurado() -> bool:
    return _credencial() is not None


def _firebase():
    """Inicializa o app do firebase-admin uma vez por processo (gunicorn e worker)."""
    global _app
    if _app is not None:
        return _app
    with _trava:
        if _app is None:
            import firebase_admin
            from firebase_admin import credentials
            _app = firebase_admin.initialize_app(credentials.Certificate(str(_credencial())), name='managerdb-push')
    return _app


def _ids(usuarios: Iterable) -> list[int]:
    ids = set()
    for u in usuarios or []:
        if u is None:
            continue
        uid = u if isinstance(u, int) else getattr(u, 'pk', None)
        if uid:
            ids.add(int(uid))
    return sorted(ids)


def enviar(usuarios: Iterable, titulo: str, corpo: str, url: str = '', tag: str = '',
           sincrono: bool = False) -> None:
    """
    Manda o push para todos os aparelhos dos usuários. Nunca lança: aviso por push
    é complemento do sino, e falhar aqui não pode desfazer a operação de quem chamou.

    - `url`: caminho da tela no front (o de desktop, ex. '/vendas/pedido/12'); o app
      troca pela rota equivalente em /m quando existir.
    - `tag`: avisos com a mesma tag se substituem na bandeja (uma conversa de
      WhatsApp vira uma notificação só, não dez).
    """
    try:
        ids = _ids(usuarios)
        if not ids:
            return
        dados = {'ids': ids, 'titulo': (titulo or '')[:120], 'corpo': (corpo or '')[:400],
                 'url': url or '', 'tag': (tag or '')[:60]}
        if sincrono:
            transaction.on_commit(lambda: _enviar_agora(**dados))
        else:
            transaction.on_commit(
                lambda: threading.Thread(target=_enviar_agora, kwargs=dados, daemon=True).start())
    except Exception:  # noqa: BLE001
        logger.exception('push: falha ao agendar envio')


def _enviar_agora(ids, titulo, corpo, url, tag) -> int:
    """Envia de fato. Devolve quantos aparelhos aceitaram."""
    from .models import DispositivoPush
    try:
        tokens = list(DispositivoPush.objects.filter(usuario_id__in=ids, usuario__is_active=True)
                      .values_list('token', flat=True))
        if not tokens:
            return 0
        if not configurado():
            logger.info('push: sem FIREBASE_CREDENCIAIS, %d aparelho(s) ficaram sem aviso: %s', len(tokens), titulo)
            return 0

        from firebase_admin import messaging
        app = _firebase()
        dados = {'url': url, 'tag': tag, 'titulo': titulo}
        android = messaging.AndroidConfig(
            priority='high',
            notification=messaging.AndroidNotification(
                channel_id=CANAL_ANDROID, tag=tag or None, sound='default',
                icon='ic_stat_aviso', color='#7C3AED',
            ),
        )
        apns = messaging.APNSConfig(
            headers={'apns-collapse-id': tag} if tag else None,
            payload=messaging.APNSPayload(aps=messaging.Aps(sound='default', thread_id=tag or None)),
        )

        aceitos, invalidos = 0, []
        for i in range(0, len(tokens), LOTE_FCM):
            lote = tokens[i:i + LOTE_FCM]
            msg = messaging.MulticastMessage(
                tokens=lote, data=dados, android=android, apns=apns,
                notification=messaging.Notification(title=titulo, body=corpo),
            )
            resp = messaging.send_each_for_multicast(msg, app=app)
            for token, r in zip(lote, resp.responses):
                if r.success:
                    aceitos += 1
                elif isinstance(r.exception, (messaging.UnregisteredError, messaging.SenderIdMismatchError)):
                    invalidos.append(token)  # app desinstalado, dados apagados ou token de outro projeto
                else:
                    logger.warning('push: falha em …%s: %s', token[-8:], r.exception)

        if invalidos:
            DispositivoPush.objects.filter(token__in=invalidos).delete()
        if aceitos:
            DispositivoPush.objects.filter(token__in=tokens).exclude(token__in=invalidos) \
                .update(ultimo_envio=timezone.now())
        return aceitos
    except Exception:  # noqa: BLE001
        logger.exception('push: falha no envio (%s)', titulo)
        return 0


# ── Fontes que gravam notificação em tabela própria ──────────────────────────
#
# `avisar(registros)` recebe as notificações recém-criadas (com .create ou
# bulk_create) e monta o push de cada uma. Fica tudo aqui, e não espalhado pelas
# fontes, para o texto e a tela de destino de todos os avisos serem lidos num lugar.

def _whatsapp(n):
    c = n.conversa
    contato = c.contato_nome or c.contato_telefone
    titulos = {'NOVA_MENSAGEM': contato, 'CONVERSA_TRANSFERIDA': 'Conversa transferida para você'}
    return (titulos.get(n.tipo, f'WhatsApp · {contato}'), n.mensagem,
            f'/whatsapp?conversa={c.pk}', f'wa-{c.pk}')


def _pedido_catalogo(n):
    return ('Pedido de compra', n.mensagem, f'/catalogos/pedido/{n.pedido_id}', f'cat-{n.pedido_id}')


def _pedido_venda(n):
    numero = getattr(n.pedido, 'numero', '') or n.pedido_id
    titulo = dict(type(n).TIPO_CHOICES).get(n.tipo, 'Pedido de venda')
    return (f'{titulo} · {numero}', n.mensagem, f'/vendas/pedido/{n.pedido_id}', f'pv-{n.pedido_id}')


def _documento(n):
    titulo = dict(type(n).TIPO_CHOICES).get(n.tipo, 'Documento')
    return (titulo, n.mensagem, '/gestaoDocumentos/gestaoDocumentos', f'doc-{n.pk or n.object_id or n.contrato_id}')


def _pecas(n):
    urgente = n.tipo == 'URGENTE'
    return ('Peças da Oficina' + (' · URGENTE' if urgente else ''), n.mensagem,
            '/catalogos/pecas', f'pecas-{n.solicitacao_id}')


def _fontes():
    from catalogos.models import NotificacaoPecas, PedidoNotificacao
    from gestaoDocumentos.models import DocumentoNotificacao
    from pedidosVenda.models import PedidoVendaNotificacao
    from whatsapp.models import WhatsAppNotificacao
    return {
        WhatsAppNotificacao: ('usuario_notificado_id', _whatsapp),
        PedidoNotificacao: ('usuario_notificado_id', _pedido_catalogo),
        PedidoVendaNotificacao: ('usuario_notificado_id', _pedido_venda),
        DocumentoNotificacao: ('usuario_notificado_id', _documento),
        NotificacaoPecas: ('usuario_id', _pecas),
    }


def avisar(registros: Iterable, sincrono: bool = False) -> None:
    """Agrupa notificações de mesmo conteúdo (um bulk_create para N pessoas) num envio só."""
    try:
        fontes = _fontes()
        grupos: dict[tuple, list[int]] = {}
        for n in registros or []:
            campo, montar = fontes[type(n)]
            chave = montar(n)
            grupos.setdefault(chave, []).append(getattr(n, campo))
        for (titulo, corpo, url, tag), ids in grupos.items():
            enviar(ids, titulo, corpo, url=url, tag=tag, sincrono=sincrono)
    except Exception:  # noqa: BLE001
        logger.exception('push: falha ao montar avisos')

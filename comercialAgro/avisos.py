"""Avisos do fluxo da cotação (10/12/2026): sino do Manager + push no celular.

vendedor faz a cotação → gestor aprova (ou contrapropõe/recusa) → vendedor confirma o
pedido com o cliente → interno lança no SGA → o app acha o pedido e vincula.
Cada passo avisa quem age no próximo. Falhar aqui nunca desfaz o passo.
"""
from __future__ import annotations

import logging

from django.contrib.auth.models import User

from .models import Cotacao, NotificacaoAgro

logger = logging.getLogger(__name__)

GRUPO_GESTOR = 'agroGestor'
GRUPO_INTERNO = 'agroInterno'


def _do_grupo(nome: str) -> list[User]:
    return list(User.objects.filter(groups__name=nome, is_active=True).distinct())


def gestores() -> list[User]:
    return _do_grupo(GRUPO_GESTOR)


def internos() -> list[User]:
    return _do_grupo(GRUPO_INTERNO)


def vendedor(c: Cotacao) -> list[User]:
    u = c.vendedor.user if c.vendedor_id and c.vendedor.user_id else c.autor
    return [u] if u else []


def _t(v) -> str:
    return f'{float(v):,.1f}'.replace(',', 'X').replace('.', ',').replace('X', '.').removesuffix(',0')


def _url(tipo: str, c: Cotacao, para_interno: bool = False) -> str:
    if tipo == 'NOVA':
        return f'/agro/aprovacoes?id={c.id}'
    if tipo == 'CONFIRMADA' or (tipo == 'DIVERGENTE' and para_interno):
        return f'/agro/lancamentos?id={c.id}'
    return f'/agro/cotacoes?id={c.id}'


def notificar(c: Cotacao, tipo: str, usuarios, mensagem: str, exceto=None, para_interno: bool = False) -> int:
    """Grava o aviso para cada usuário (menos quem fez a ação) e manda o push."""
    ids = {u.pk for u in usuarios if u is not None}
    if exceto is not None:
        ids.discard(getattr(exceto, 'pk', exceto))
    if not ids:
        return 0
    try:
        NotificacaoAgro.objects.bulk_create(
            NotificacaoAgro(usuario_id=uid, cotacao=c, tipo=tipo, mensagem=mensagem[:300]) for uid in ids)
    except Exception as exc:
        logger.warning('Comercial Agro: aviso %s da cotação %s não gravado: %s', tipo, c.pk, exc)
        return 0
    try:
        from push import servico
        titulo = dict(NotificacaoAgro.TIPOS).get(tipo, 'Comercial Agro')
        servico.enviar(sorted(ids), titulo, mensagem, url=_url(tipo, c, para_interno), tag=f'agro-cotacao-{c.pk}')
    except Exception as exc:  # push é complemento do sino
        logger.warning('Comercial Agro: push %s da cotação %s falhou: %s', tipo, c.pk, exc)
    return len(ids)


def resumo(c: Cotacao) -> str:
    return f'{c.produtor.nome} · {_t(c.volume_t)} t'


def nova(c: Cotacao, autor) -> None:
    notificar(c, 'NOVA', gestores(), f'{resumo(c)} · R$ {_t(c.preco)}/t — {c.vendedor.nome if c.vendedor else "vendedor"} pede aprovação.', exceto=autor)


def decidida(c: Cotacao, quem) -> None:
    if c.status == 'APROVADA':
        notificar(c, 'APROVADA', vendedor(c), f'{resumo(c)} aprovada. Confirme o pedido com o cliente.', exceto=quem)
    elif c.status == 'CONTRAPROPOSTA':
        notificar(c, 'CONTRAPROPOSTA', vendedor(c), f'{resumo(c)}: o gestor propôs R$ {_t(c.contra_preco)}/t. Leve ao cliente.', exceto=quem)
    elif c.status == 'RECUSADA':
        notificar(c, 'RECUSADA', vendedor(c), f'{resumo(c)} recusada: {c.recado}', exceto=quem)


def confirmada(c: Cotacao, quem) -> None:
    notificar(c, 'CONFIRMADA', internos(), f'{resumo(c)} — pedido confirmado pelo vendedor. Lançar no SGA.', exceto=quem, para_interno=True)


def desistiu(c: Cotacao, quem) -> None:
    alvo = [c.decidido_por] if c.decidido_por_id else gestores()
    notificar(c, 'DESISTIU', alvo, f'{resumo(c)}: o cliente não fechou.', exceto=quem)


def lancada(c: Cotacao, quem=None) -> None:
    como = 'vinculado sozinho' if c.vinculo_automatico else 'lançado'
    notificar(c, 'LANCADA', vendedor(c), f'{resumo(c)} — pedido {c.pedido_sga} {como} no SGA.', exceto=quem)
    if c.divergente:
        campos = ', '.join(d.get('campo', '') for d in (c.conferencia or {}).get('diferencas', []))
        msg = f'Pedido {c.pedido_sga} ({c.produtor.nome}) diferente da cotação: {campos}.'
        notificar(c, 'DIVERGENTE', vendedor(c), msg, exceto=quem)
        notificar(c, 'DIVERGENTE', internos(), msg, exceto=quem, para_interno=True)

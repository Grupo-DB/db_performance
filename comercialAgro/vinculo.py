"""Cotação ↔ pedido do SGA (10/12/2026).

O interno lança o pedido no SGA; o app acha sozinho o pedido do mesmo cliente e
produto feito depois da confirmação do vendedor e vincula (status LANCADA, com a
conferência). Mais de um pedido possível: guarda os candidatos e o interno escolhe.
Roda na fila do interno (ao abrir) e a cada 10 min pelo Celery (tasks.py).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from django.utils import timezone

from . import avisos, erp_agro, regras
from .models import Cotacao

logger = logging.getLogger(__name__)


def _data(v) -> date | None:
    if not v:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def conferir_pedido(c: Cotacao) -> str | None:
    """Lê o pedido `c.pedido_sga` no SGA e grava a conferência em `c` (sem salvar). Devolve erro ou None."""
    ped = erp_agro.pedido(c.pedido_sga)
    if not ped:
        return f'Pedido {c.pedido_sga} não existe no SGA. Confira o número.'
    itens = [i for i in ped['itens'] if i['produto'] == c.produto_cod]
    lancado = {
        'cliente': ped['cliente'],
        'produto': c.produto_cod if itens else (ped['itens'][0]['produto'] if ped['itens'] else None),
        'volume_t': round(sum(i['toneladas'] for i in itens), 2) if itens else 0,
        'preco': itens[0]['preco'] if itens else None,
        'prazo': ped['prazo'],
    }
    prazo, tol = c.prazo_final, 0
    data_ped = ped.get('data')
    ultimo = _data(c.parcelas[-1]) if c.parcelas else c.data_pagamento   # parcelas: o SGA guarda o último vencimento
    if ultimo and not (c.contra_prazo is not None and c.respondida_em and c.contra_prazo != c.prazo_dias):
        # Data combinada: no SGA o prazo conta da data do pedido.
        d = _data(data_ped)
        if d:
            prazo = max(0, (ultimo - d).days)
        tol = regras.TOLERANCIA_DATA_DIAS
    aprovado = {'cliente': c.produtor.cliente_sga, 'produto': c.produto_cod, 'volume_t': float(c.volume_nota),   # com bonificação, a nota leva o volume a mais
                'preco': float(c.preco_final), 'prazo': prazo, 'prazo_tol': tol}
    dif = regras.conferir(aprovado, lancado)
    aprovado.pop('prazo_tol')
    c.conferencia = {'em': timezone.now().isoformat(timespec='seconds'), 'aprovado': aprovado, 'lancado': lancado,
                     'prazo_texto': ped['prazo_texto'], 'situacao_sga': ped['situacao'], 'diferencas': dif,
                     'data_pedido': str(data_ped)[:10] if data_ped else None}
    c.divergente = bool(dif)
    return None


def _ja_vinculados() -> set[int]:
    return set(Cotacao.objects.filter(pedido_sga__isnull=False).values_list('pedido_sga', flat=True))


def vincular(c: Cotacao, pedido: int, por=None, automatico: bool = False) -> str | None:
    """Liga a cotação ao pedido, confere, salva e avisa. Devolve erro ou None."""
    anterior = c.status
    c.pedido_sga = int(pedido)
    erro = conferir_pedido(c)
    if erro:
        return erro
    c.status, c.lancado_por, c.lancado_em = 'LANCADA', por, timezone.now()
    c.vinculo_automatico, c.candidatos = automatico, []
    c.save()
    if anterior != 'LANCADA':
        avisos.lancada(c, por)
    return None


def vincular_pendentes() -> dict:
    """Procura no SGA o pedido de cada cotação confirmada. Nunca lança: SGA fora só adia."""
    feitos, varios, erros = 0, 0, 0
    usados = _ja_vinculados()
    pend = (Cotacao.objects.filter(status='CONFIRMADA', produtor__cliente_sga__isnull=False)
            .select_related('produtor', 'vendedor__user', 'autor'))
    for c in pend:
        desde = (c.confirmada_em or c.aprovada_em or c.criado_em).date() - timedelta(days=regras.VINCULO_FOLGA_DIAS)
        try:
            cand = [p for p in erp_agro.pedidos_do_cliente(c.produtor.cliente_sga, c.produto_cod, desde)
                    if p['numero'] not in usados]
        except Exception as exc:
            logger.warning('Comercial Agro: vínculo automático sem SGA: %s', exc)
            erros += 1
            break
        escolhido = regras.escolher_pedido(cand, float(c.volume_t))
        if escolhido:
            try:
                if vincular(c, escolhido['numero'], automatico=True) is None:
                    usados.add(escolhido['numero'])
                    feitos += 1
            except Exception as exc:
                logger.warning('Comercial Agro: vínculo da cotação %s falhou: %s', c.pk, exc)
                erros += 1
        elif cand != c.candidatos:
            c.candidatos = cand
            c.save(update_fields=['candidatos', 'atualizado_em'])
            varios += bool(cand)
    return {'vinculadas': feitos, 'com_varios': varios, 'erros': erros}

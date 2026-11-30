"""
Push de Suprimentos (30/11/2026). Três rotinas diárias, todas "ao entrar no estado":
o item só gera aviso no dia em que passa a estar abaixo/crítico/atrasado; enquanto
continuar assim, não repete; se sair e voltar, avisa de novo (push.models.EstadoAviso).

Os números vêm das MESMAS contas das telas — nada de SQL novo no SGA:
- estoque abaixo do mínimo  → almoxarifado._preparado (coluna ABAIXO), mínimo do Manager
  onde cadastrado e do SGA no resto (fonte 'manager'), filiais somadas (visão "Todas");
- insumo crítico do setor   → almox_insumos.painel de cada PainelInsumosSetor, situação
  'abaixo' (abaixo do mínimo, ou sem saldo com consumo no período) — o vermelho da tela;
- compra com entrega atrasada → as compras em andamento do almoxarifado (previsão de
  entrega vencida, o "entrega atrasada" da tela).

SGA fora: log e sai sem mexer no estado (no dia seguinte compara de novo).
"""
from __future__ import annotations

import logging

from celery import shared_task
from django.contrib.auth.models import User
from django.db import transaction

from . import servico
from .models import EstadoAviso

logger = logging.getLogger(__name__)

# Quem recebe estoque abaixo do mínimo e compra atrasada (espelho de suprimentos-grupos.ts).
GRUPOS_ESTOQUE = ('comprasComprador', 'comprasAlmoxarife', 'comprasGestor')
GRUPOS_COMPRAS = ('comprasComprador', 'comprasGestor')
EXEMPLOS = 3


def _usuarios(grupos) -> list[int]:
    return list(User.objects.filter(groups__name__in=grupos, is_active=True)
                .values_list('id', flat=True).distinct())


def _novos(prefixo: str, atuais: dict[str, object]) -> list:
    """Sincroniza o estado do `prefixo` com `atuais` (chave → dado) e devolve os dados das novas."""
    with transaction.atomic():
        antes = set(EstadoAviso.objects.filter(chave__startswith=prefixo).values_list('chave', flat=True))
        saiu = antes - atuais.keys()
        if saiu:
            EstadoAviso.objects.filter(chave__in=saiu).delete()
        novas = [k for k in atuais if k not in antes]
        EstadoAviso.objects.bulk_create([EstadoAviso(chave=k[:120]) for k in novas], ignore_conflicts=True)
    return [atuais[k] for k in novas]


def _corpo(nomes: list[str]) -> str:
    texto = '; '.join(nomes[:EXEMPLOS])
    return texto + (f' e mais {len(nomes) - EXEMPLOS}' if len(nomes) > EXEMPLOS else '')


def _itens_almoxarifado():
    from catalogos import almoxarifado
    df, _erp, _prazos = almoxarifado._preparado(None, 'manager')
    return df


@shared_task
def estoque_abaixo_minimo() -> int:
    """Itens que caíram abaixo do mínimo desde ontem → comprador/almoxarife. Devolve quantos novos."""
    try:
        df = _itens_almoxarifado()
    except Exception:  # noqa: BLE001 — SGA fora ou consulta quebrada
        logger.exception('push suprimentos: falha ao ler o almoxarifado')
        return 0
    abaixo = df[df.ABAIXO]
    atuais = {f'sup:min:{int(r.ESTQCOD)}': str(r.ESTQNOME or '').strip() or f'Item {int(r.ESTQCOD)}'
              for r in abaixo.itertuples()}
    novos = _novos('sup:min:', atuais)
    if novos:
        n = len(novos)
        servico.enviar(_usuarios(GRUPOS_ESTOQUE),
                       f'{n} ite{"m" if n == 1 else "ns"} abaixo do mínimo', _corpo(novos),
                       url='/catalogos/inicio', tag='sup-minimo', sincrono=True)
    return len(novos)


@shared_task
def compras_atrasadas() -> int:
    """Ordens de compra cuja previsão de entrega venceu (uma vez por ordem) → compradores."""
    try:
        df = _itens_almoxarifado()
    except Exception:  # noqa: BLE001
        logger.exception('push suprimentos: falha ao ler as compras em andamento')
        return 0
    atuais: dict[str, str] = {}
    for r in df.itertuples():
        for c in (getattr(r, 'COMPRAS', None) or []):
            if not c.get('atrasada'):
                continue
            ref = f"OC {c['ordem']}" if c.get('ordem') else f"req. {c['requisicao']}"
            chave = f"sup:atraso:{c.get('ordem') or 'r' + str(c['requisicao'])}"
            fornecedor = f" ({c['fornecedor']})" if c.get('fornecedor') else ''
            atuais.setdefault(chave, f'{ref}{fornecedor}: {str(r.ESTQNOME or "").strip()}')
    novos = _novos('sup:atraso:', atuais)
    if novos:
        n = len(novos)
        servico.enviar(_usuarios(GRUPOS_COMPRAS),
                       f'{n} compra{"" if n == 1 else "s"} com entrega atrasada', _corpo(novos),
                       url='/catalogos/inicio', tag='sup-atraso', sincrono=True)
    return len(novos)


@shared_task
def insumos_criticos() -> int:
    """Insumo que ficou crítico num painel de setor → os chefes daquele painel. Um push por pessoa."""
    from catalogos import almox_insumos
    from catalogos.models import PainelInsumosSetor

    por_usuario: dict[int, list[str]] = {}
    total = 0
    for painel in PainelInsumosSetor.objects.prefetch_related('responsaveis'):
        chefes = [u.pk for u in painel.responsaveis.all() if u.is_active]
        if not chefes:
            continue
        try:
            dados = almox_insumos.painel(painel.filial, qual=painel)
        except Exception:  # noqa: BLE001
            logger.exception('push suprimentos: falha no painel de insumos %s', painel.pk)
            continue  # sem mexer no estado deste painel
        atuais = {f'sup:ins:{painel.pk}:{i["codigo"]}': f'{i["nome"]} ({painel.nome})'
                  for i in dados.get('itens', []) if i.get('situacao') == 'abaixo'}
        novos = _novos(f'sup:ins:{painel.pk}:', atuais)
        total += len(novos)
        for uid in chefes:
            por_usuario.setdefault(uid, []).extend(novos)

    for uid, nomes in por_usuario.items():
        if nomes:
            n = len(nomes)
            servico.enviar([uid], f'{n} insumo{"" if n == 1 else "s"} crítico{"" if n == 1 else "s"} no setor',
                           _corpo(nomes), url='/catalogos/insumos', tag='sup-insumos', sincrono=True)
    return total

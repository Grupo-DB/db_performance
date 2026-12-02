"""
Traz os pedidos da filial do SGA para a programação.

- Pedido com saldo e sem programação ⇒ nasce ABERTO, com os itens do saldo.
- Pedido já programado e que ainda não saiu ⇒ cliente e itens acompanham o SGA
  (o vendedor alterou o pedido); forma, data, motorista e espaço ficam.
- Pedido que saiu da lista de abertos ⇒ consulta a situação: cancelado no SGA
  ou faturado (sem saldo). Não marca saída sozinho: a saída é da filial, o SGA
  só avisa ("FATURADO NO SGA — CONFIRMAR SAÍDA").
"""
import logging
from decimal import Decimal

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from . import erp_filial, regras
from .models import ItemProgramacao, ProdutoFilial, Programacao

logger = logging.getLogger(__name__)

INTERVALO_SEG = 90


def _itens_do_sga(itens_sga: list[dict], mapa: dict) -> list[ItemProgramacao]:
    itens = []
    for i in itens_sga:
        produto, fator = mapa.get(i['cod'], (None, 1.0))
        qtd = round(i['quantidade'] * fator, 2)
        itens.append(ItemProgramacao(
            produto=produto,
            estq_cod=i['cod'],
            descricao=i['descricao'][:150],
            quantidade=Decimal(str(qtd)),
            peso_kg=Decimal(str(regras.peso_item(qtd, produto, i['peso_kg']))),
        ))
    return itens


def _mesmos_itens(atuais, novos) -> bool:
    def chave(lista):
        return sorted((i.estq_cod or 0, round(float(i.quantidade), 2), i.produto_id or 0) for i in lista)
    return chave(atuais) == chave(novos)


def sincronizar(filial: int, forcar: bool = False) -> dict:
    """Devolve um resumo; ``forcar`` ignora o intervalo mínimo entre consultas."""
    chave = f'expedicaoFilial:sinc:{filial}'
    if not forcar and cache.get(chave):
        return {'pulou': True}
    cache.set(chave, True, INTERVALO_SEG)

    abertos = erp_filial.pedidos_abertos(filial)
    produtos = list(ProdutoFilial.objects.filter(filial=filial))
    mapa = regras.mapa_codigos(produtos)
    agora = timezone.now()
    existentes = {p.pedido_sga: p for p in Programacao.objects.filter(filial=filial, pedido_sga__isnull=False)
                  .prefetch_related('itens')}
    criados = atualizados = 0
    vistos = set()
    with transaction.atomic():
        for ped in abertos:
            vistos.add(ped['pedido'])
            p = existentes.get(ped['pedido'])
            novos = _itens_do_sga(ped['itens'], mapa)
            if p is None:
                p = Programacao.objects.create(
                    filial=filial, pedido_sga=ped['pedido'], cliente_cod=ped['cliente_cod'],
                    cliente=ped['cliente'][:120], cidade=ped['cidade'][:80], vendedor=ped['vendedor'][:80],
                    repcod=ped['repcod'], data_pedido=ped['data'], sga_situacao=0, sga_saldo=True,
                    sga_sincronizado_em=agora,
                )
                for i in novos:
                    i.programacao = p
                ItemProgramacao.objects.bulk_create(novos)
                criados += 1
                continue
            campos = {
                'cliente_cod': ped['cliente_cod'], 'cliente': ped['cliente'][:120], 'cidade': ped['cidade'][:80],
                'vendedor': ped['vendedor'][:80], 'repcod': ped['repcod'], 'data_pedido': ped['data'],
                'sga_situacao': 0, 'sga_saldo': True, 'sga_sincronizado_em': agora,
            }
            mudou = any(str(getattr(p, k) or '') != str(v or '') for k, v in campos.items() if k != 'sga_sincronizado_em')
            Programacao.objects.filter(pk=p.pk).update(**campos)
            # Itens só acompanham o SGA enquanto a filial não marcou a saída.
            if not p.data_saida and not p.cancelado and not _mesmos_itens(p.itens.all(), novos):
                p.itens.all().delete()
                for i in novos:
                    i.programacao = p
                ItemProgramacao.objects.bulk_create(novos)
                mudou = True
            atualizados += int(mudou)

        # Os que sumiram da lista de abertos: faturados ou cancelados no SGA.
        sumidos = [num for num, p in existentes.items() if num not in vistos and p.sga_saldo]
        situacao = erp_filial.situacao_pedidos(sumidos) if sumidos else {}
        for num in sumidos:
            s = situacao.get(num)
            if s is None:
                continue
            Programacao.objects.filter(filial=filial, pedido_sga=num).update(
                sga_situacao=s['sit'], sga_saldo=s['saldo'] and s['sit'] == 0,
                sga_nota=', '.join(str(n) for n in s['notas'])[:60], sga_sincronizado_em=agora,
            )
    return {'pulou': False, 'abertos_sga': len(abertos), 'criados': criados, 'atualizados': atualizados,
            'fechados_no_sga': len([n for n in sumidos if n in situacao])}


def remapear_itens(filial: int) -> int:
    """Depois de mexer nos códigos dos produtos: religa os itens sem produto (ou com o produto errado)."""
    mapa = regras.mapa_codigos(ProdutoFilial.objects.filter(filial=filial))
    n = 0
    for i in ItemProgramacao.objects.filter(programacao__filial=filial).select_related('produto'):
        par = mapa.get(i.estq_cod) if i.estq_cod else None
        produto = par[0] if par else None
        if i.estq_cod and (produto.pk if produto else None) != i.produto_id:
            i.produto = produto
            i.save(update_fields=['produto'])
            n += 1
    return n

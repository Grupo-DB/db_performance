"""
Pós Compra × Estoque Mínimo / Itens Críticos (18/12/2026, pedido do Gustavo: "ciclo completo").

As telas do almoxarifado montam, por item, a lista `compras` (requisição → ordem de compra) a partir do
SGA e guardam o resultado em cache. Aqui, DEPOIS do cache, cada compra que já virou ordem recebe o que
o Pós Compra guarda para aquela OC: previsão de entrega personalizada (vence a do SGA), observação e
pagamento. Assim a edição numa tela aparece na outra na hora.
"""
from datetime import date

from .models import AcompanhamentoOC
from .views import GRUPOS_EDITAR as GRUPOS_EDITAR_OC   # mesmos grupos que editam no Pós Compra


def pode_editar_oc(user) -> bool:
    if not getattr(user, 'is_authenticated', False):
        return False
    if user.is_superuser:
        return True
    return user.groups.filter(name__in=GRUPOS_EDITAR_OC).exists()


def _compras(no, achadas: list[dict]) -> None:
    """Acha, em qualquer profundidade, os dicts de compra com ordem (têm 'ordem' e 'requisicao')."""
    if isinstance(no, dict):
        if 'ordem' in no and 'requisicao' in no and 'etapa' in no:
            if no.get('ordem'):
                achadas.append(no)
            return
        for v in no.values():
            _compras(v, achadas)
    elif isinstance(no, (list, tuple)):
        for v in no:
            _compras(v, achadas)


def aplicar(dados, hoje: date | None = None):
    """Mexe em `dados` (já copiado do cache) e devolve o mesmo objeto."""
    achadas: list[dict] = []
    _compras(dados, achadas)
    if not achadas:
        return dados
    hoje = hoje or date.today()
    acomps = {a.oc: a for a in AcompanhamentoOC.objects.filter(oc__in={int(c['ordem']) for c in achadas})}
    for c in achadas:
        a = acomps.get(int(c['ordem']))
        c['previsao_sga'] = c.get('previsao_sga', c.get('previsao'))
        c['previsao_manager'] = bool(a and a.previsao_manual)
        c['obs_oc'] = a.observacao if a else ''
        c['pagamento_oc'] = a.pagamento if a else ''
        if a and a.previsao_manual:
            c['previsao'] = a.previsao_manual.isoformat()
            atrasada = c['previsao'] < hoje.isoformat()
            if atrasada != bool(c.get('atrasada')):
                partes = [p for p in str(c.get('detalhe') or '').split(', ') if p and p != 'entrega atrasada']
                if atrasada:
                    partes.append('entrega atrasada')
                c['detalhe'] = ', '.join(partes)
            c['atrasada'] = atrasada
    return dados

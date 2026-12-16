"""Regras de negócio do Comercial Agro (funções puras, testadas em tests.py)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

# 19/11/2026: "começamos com todas" — toda cotação passa pelo gestor. Com False, só a
# cotação abaixo do preço padrão vai para ele; no padrão (ou acima) é aprovada na hora.
APROVAR_TODAS = True

# Custo do dinheiro para comparar prazos: preço equivalente à vista = preço ÷ (1 + taxa)^(dias/30).
TAXA_MENSAL = 0.012

PRAZOS = (0, 30, 60, 90)
# 10/12/2026: além dos prazos fixos, uma data de pagamento escolhida no calendário.
PRAZO_MAX_DIAS = 365
# Conferência com data marcada: os dias do pedido no SGA contam da data DO PEDIDO, e o
# interno arredonda; até 3 dias de diferença não é divergência.
TOLERANCIA_DATA_DIAS = 3
# Vínculo automático: pedido do SGA do mesmo cliente e produto lançado a partir deste
# número de dias antes da confirmação (o interno às vezes lança antes do vendedor confirmar no app).
VINCULO_FOLGA_DIAS = 2
CULTURAS = ('Soja', 'Milho', 'Arroz', 'Trigo', 'Pastagem')

# Grupos de almoxarifado dos produtos agro no SGA (mesma lista das comissões / simples remessa).
GRUPOS_AGRO = (1974, 1587, 1828)

SEM_CONTATO_DIAS = 60
# Cliente ativo = comprou produto agro nos últimos 12 meses; antes disso é ex-cliente.
CLIENTE_ATIVO_DIAS = 365


def _f(v) -> float | None:
    return None if v is None or v == '' else float(v)


def potencial(area_ha, dose_t_ha, ciclo_anos) -> float | None:
    """t/ano = área × dose ÷ ciclo. Ciclo 0 = não aplica (potencial zero)."""
    a, d = _f(area_ha), _f(dose_t_ha)
    if a is None or d is None or ciclo_anos is None:
        return None
    if int(ciclo_anos) == 0:
        return 0.0
    return round(a * d / int(ciclo_anos), 1)


def a_vista(preco, prazo_dias: int, taxa: float = TAXA_MENSAL) -> float:
    return round(float(preco) / (1 + taxa) ** (int(prazo_dias or 0) / 30), 2)


def desconto_pct(preco, padrao) -> float | None:
    """% abaixo do padrão (positivo = desconto; negativo = acima do padrão)."""
    p, ref = _f(preco), _f(padrao)
    if p is None or not ref:
        return None
    return round(100 * (ref - p) / ref, 1)


def desconto_efetivo(preco, prazo_dias: int, padrao) -> float | None:
    """Desconto do equivalente à vista sobre o padrão à vista."""
    if not _f(padrao):
        return None
    return desconto_pct(a_vista(preco, prazo_dias), padrao)


def margem(preco, prazo_dias: int, custo_t, deducoes_pct=0.0) -> dict | None:
    """Margem por tonelada sobre o custo médio (regra do DRE: lucro bruto = receita líquida − custo).

    Preço comparado no equivalente à vista (o prazo custa dinheiro), menos ICMS/PIS/COFINS na
    proporção do mês do custo. `pct` = margem ÷ preço à vista (a M.C do DRE é lucro ÷ receita bruta)."""
    p, c = _f(preco), _f(custo_t)
    if p is None or c is None or p <= 0:
        return None
    bruto = a_vista(p, prazo_dias)
    liquido = bruto * (1 - (_f(deducoes_pct) or 0.0) / 100)
    m = liquido - c
    return {'margem_t': round(m, 2), 'pct': round(100 * m / bruto, 1)}


def precisa_aprovacao(preco, prazo_dias: int, padrao) -> bool:
    if APROVAR_TODAS or not _f(padrao):
        return True
    return a_vista(preco, prazo_dias) < float(padrao) - 0.005


MAX_PARCELAS = 12


# 16/12/2026: bonificação como na planilha "Cálculo (Bonificação)" do Lucas. b = R$/t, B = preço de venda de
# referência da bonificação (padrão R$ 90; vazio = o preço da cotação, como nas cotações antigas), P = preço
# da cotação, Q = volume pago. A nota sai no preço P com mais volume:
#   MAIS (+ bonificação):  bonificado = Q·b ÷ (B − b)
#   COMPLEMENTO:           bonificado = Q·b ÷ B
# e o preço efetivo por tonelada entregue é Q·P ÷ (Q + bonificado) — com B = P dá P − b no MAIS.
BONIF_TIPOS = ('MAIS', 'COMPLEMENTO')
BONIF_BASE_PADRAO = Decimal('90')
# 16/12/2026: preço padrão da cotação (R$/t) para os produtos com tabela no SGA, salvo preço próprio do cliente.
PRECO_PADRAO_T = Decimal('90')


def _fator_bonif(bonif, tipo, base) -> Decimal:
    """Toneladas bonificadas por tonelada paga (0 = sem bonificação)."""
    b, base = Decimal(str(bonif or 0)), Decimal(str(base or 0))
    div = base if tipo == 'COMPLEMENTO' else base - b
    if not b or div <= 0:
        return Decimal('0')
    return b / div


def preco_liquido(preco, bonif, tipo: str = 'MAIS', base=None) -> Decimal:
    preco = Decimal(str(preco or 0))
    f = _fator_bonif(bonif, tipo, base if base else preco)
    if not f or preco <= 0:
        return preco
    return (preco / (1 + f)).quantize(Decimal('0.01'))


def volume_bonificado(volume, preco, bonif, tipo: str = 'MAIS', base=None) -> Decimal:
    f = _fator_bonif(bonif, tipo, base if base else preco)
    return (Decimal(str(volume or 0)) * f).quantize(Decimal('0.01'))


def prazo_medio(parcelas: list[date], hoje: date) -> int:
    """Parcelas iguais: prazo médio em dias (arredondado), para o equivalente à vista."""
    return round(sum(max(0, (d - hoje).days) for d in parcelas) / len(parcelas)) if parcelas else 0


def prazo_ate(data_pagamento: date, hoje: date) -> int:
    """Dias de hoje até a data combinada (0 = hoje, à vista)."""
    return max(0, (data_pagamento - hoje).days)


def escolher_pedido(candidatos: list[dict], volume_t: float) -> dict | None:
    """Entre os pedidos do SGA do mesmo cliente e produto, o que é desta cotação.

    Um só: é ele. Vários: só se exatamente um tiver o volume da cotação (±0,05 t);
    senão fica para o interno escolher (devolve None).
    """
    if len(candidatos) == 1:
        return candidatos[0]
    iguais = [c for c in candidatos if abs(float(c.get('volume_t') or 0) - float(volume_t)) <= 0.05]
    return iguais[0] if len(iguais) == 1 else None


def primeiro_do_mes(d: date) -> date:
    return d.replace(day=1)


def conferir(cotacao: dict, pedido: dict) -> list[dict]:
    """Compara o pedido lido do SGA com a cotação aprovada.

    `cotacao`: cliente, produto, volume_t, preco, prazo. `pedido`: o mesmo, lido do SGA
    (prazo em dias do último vencimento; volume em t dos itens do produto).
    Devolve a lista de diferenças [{campo, aprovado, lancado}] — vazia = confere.
    """
    dif = []

    def comparar(campo, a, b, tol=0.0):
        if a is None or b is None:
            if a != b:
                dif.append({'campo': campo, 'aprovado': a, 'lancado': b})
            return
        if isinstance(a, (int, float, Decimal)) and isinstance(b, (int, float, Decimal)):
            if abs(float(a) - float(b)) > tol:
                dif.append({'campo': campo, 'aprovado': float(a), 'lancado': float(b)})
        elif a != b:
            dif.append({'campo': campo, 'aprovado': a, 'lancado': b})

    comparar('cliente', cotacao.get('cliente'), pedido.get('cliente'))
    comparar('produto', cotacao.get('produto'), pedido.get('produto'))
    comparar('volume_t', cotacao.get('volume_t'), pedido.get('volume_t'), tol=0.05)
    comparar('preco', cotacao.get('preco'), pedido.get('preco'), tol=0.005)
    comparar('prazo', cotacao.get('prazo'), pedido.get('prazo'), tol=cotacao.get('prazo_tol', 0))
    return dif


def prazo_em_dias(texto: str | None) -> int | None:
    """PEDPGTOPRAZOST do SGA: "30", "15/30/45", "1" ou vazio (à vista) → dias do último vencimento."""
    if texto is None:
        return None
    partes = [p for p in str(texto).replace(' ', '').split('/') if p.strip().isdigit()]
    if not partes:
        return 0 if not str(texto).strip() else None  # vazio = à vista (482 pedidos agro em 2026, 1 parcela)
    dias = max(int(p) for p in partes)
    return 0 if dias <= 1 else dias

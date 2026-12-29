"""
29/12/2026 — Orçamento ao cliente a partir da cotação (modelo "ORÇAMENTO (EXCEL).xlsx" do comercial).

O PDF é desenhado no front (jsPDF, com o logo); aqui se monta e congela o conteúdo:
cliente (cadastro do SGA ou o prospect do app), produto, quantidade, R$/t, frete e espalhação,
condição de pagamento, validade e o texto fixo do fornecedor.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from . import erp_agro
from .models import Cotacao, OrcamentoAgro, nome_usuario

logger = logging.getLogger(__name__)

# Status em que o preço já está combinado com o gestor (na contraproposta vale o preço proposto por ele).
STATUS_ORCAMENTO = ('APROVADA', 'CONTRAPROPOSTA', 'CONFIRMADA', 'LANCADA')
VALIDADE_PADRAO = 30

FORNECEDOR = {'nome': 'DAGOBERTO BARCELLOS S/A.', 'cnpj': '87.678.934/0001-65', 'cidade': 'Caçapava do Sul'}
OBSERVACOES_FIXAS = [
    'Qualquer alteração a respeito de conta bancária para depósito deve ser solicitada.',
    'Os valores podem sofrer alterações conforme o preço do combustível.',
]


class OrcamentoInvalido(Exception):
    pass


def _f(v) -> float | None:
    return None if v is None else round(float(v), 2)


def _cliente(c: Cotacao) -> dict:
    p = c.produtor
    base = {'nome': p.nome, 'documento': p.documento or '', 'inscricao_estadual': '', 'endereco': '', 'numero': '',
            'complemento': '', 'bairro': '', 'cep': '', 'cidade': p.municipio or '', 'uf': '', 'codigo_sga': p.cliente_sga}
    if not p.cliente_sga:
        return base
    try:
        cli = erp_agro.base.detalhar_cliente(int(p.cliente_sga), []) or {}
    except Exception as exc:  # SGA fora: sai com o que o app tem
        logger.warning('Orçamento agro: cliente %s sem SGA: %s', p.cliente_sga, exc)
        return base
    cidade = str(cli.get('cidade') or '')
    nome_cid, _, uf = cidade.rpartition('-') if '-' in cidade else (cidade, '', '')
    txt = lambda k: str(cli.get(k) or '').strip()
    return {**base, 'nome': txt('nome') or p.nome, 'documento': txt('documento') or base['documento'],
            'inscricao_estadual': txt('inscricao_estadual'), 'endereco': txt('endereco'), 'numero': txt('numero'),
            'complemento': txt('complemento'), 'bairro': txt('bairro'), 'cep': txt('cep'),
            'cidade': nome_cid.strip() or base['cidade'], 'uf': uf.strip()}


def _condicao(c: Cotacao, prazo: int) -> str:
    if c.status == 'CONTRAPROPOSTA' and c.contra_prazo is not None:
        return 'À vista' if not prazo else f'{prazo} dias'
    if c.parcelas:
        datas = ', '.join(f'{d[8:10]}/{d[5:7]}/{d[0:4]}' for d in c.parcelas)
        return f'{len(c.parcelas)} parcelas ({datas})'
    if c.data_pagamento:
        return f'Pagamento em {c.data_pagamento:%d/%m/%Y}'
    return 'À vista' if not prazo else f'{prazo} dias'


def montar(c: Cotacao) -> dict:
    """Conteúdo do orçamento com os valores de agora (o que vai congelado em OrcamentoAgro.dados)."""
    contra = c.status == 'CONTRAPROPOSTA' and c.contra_preco is not None
    preco = Decimal(c.contra_preco if contra else c.preco_final)
    prazo = int(c.contra_prazo if contra and c.contra_prazo is not None else c.prazo_final)
    vol = Decimal(c.volume_t)
    frete, espalhacao = Decimal(c.frete_t or 0), Decimal(c.espalhacao_t or 0)
    total_produto = vol * preco
    total_servicos = vol * (frete + espalhacao)
    bonif = Decimal(c.volume_bonificado or 0) if c.bonificacao else Decimal(0)
    return {
        'cliente': _cliente(c),
        'produto': {'cod': c.produto_cod, 'nome': c.produto_nome, 'unidade': c.unidade or 'TN'},
        'quantidade_t': _f(vol), 'preco_t': _f(preco), 'total_produto': _f(total_produto),
        'bonificacao_t': _f(bonif) if bonif else None, 'volume_nota_t': _f(vol + bonif) if bonif else None,
        'frete_t': _f(c.frete_t), 'espalhacao_t': _f(c.espalhacao_t), 'total_servicos': _f(total_servicos),
        'total_geral': _f(total_produto + total_servicos),
        'prazo_dias': prazo, 'condicao': _condicao(c, prazo),
        'retirada': c.retirada.isoformat() if c.retirada else None,
        'vendedor': c.vendedor.nome if c.vendedor else nome_usuario(c.autor),
        'fornecedor': FORNECEDOR, 'observacoes_fixas': OBSERVACOES_FIXAS,
        'cotacao': c.pk, 'status_cotacao': c.status,
    }


def emitir(c: Cotacao, user, validade_dias=None, forma_pagamento='', observacao='') -> OrcamentoAgro:
    if c.status not in STATUS_ORCAMENTO:
        raise OrcamentoInvalido('O orçamento sai depois que o gestor aprova (ou faz a contraproposta).')
    try:
        validade = int(validade_dias if validade_dias not in (None, '') else VALIDADE_PADRAO)
    except (TypeError, ValueError):
        raise OrcamentoInvalido('Validade inválida.')
    if not 1 <= validade <= 180:
        raise OrcamentoInvalido('Validade entre 1 e 180 dias.')
    dados = montar(c)
    agora = timezone.localtime()
    dados['validade_dias'] = validade
    dados['valido_ate'] = (agora.date() + timedelta(days=validade)).isoformat()
    dados['emitido_em'] = agora.isoformat()
    dados['emitido_por'] = nome_usuario(user)
    for tentativa in range(3):
        try:
            with transaction.atomic():
                ultimo = OrcamentoAgro.objects.select_for_update().filter(ano=agora.year).aggregate(m=Max('numero'))['m'] or 0
                o = OrcamentoAgro.objects.create(
                    cotacao=c, ano=agora.year, numero=ultimo + 1, validade_dias=validade,
                    forma_pagamento=(forma_pagamento or '').strip()[:120], observacao=(observacao or '').strip(),
                    dados=dados, emitido_por=user)
            return o
        except IntegrityError:
            if tentativa == 2:
                raise
    raise RuntimeError('inalcançável')


def serializar(o: OrcamentoAgro) -> dict:
    return {'id': o.pk, 'numero': o.numero, 'ano': o.ano, 'codigo': f'{o.numero:04d}/{o.ano}', 'validade_dias': o.validade_dias,
            'forma_pagamento': o.forma_pagamento, 'observacao': o.observacao, 'dados': o.dados,
            'emitido_por': nome_usuario(o.emitido_por), 'emitido_em': o.emitido_em.isoformat(), 'cotacao': o.cotacao_id}

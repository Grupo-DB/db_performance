"""
Push da Qualidade (17/12/2026): um push por rompimento de corpo de prova, no celular.

O sino de Qualidade calcula os rompimentos NA TELA (rompimento-alerts.service.ts) a partir
das análises abertas. Aqui ficam as MESMAS regras, para o servidor saber o que avisar com o
app fechado:

- variação dimensional L1/L7/L28 e de massa M1/M7/M28: base L0/M0 + 1/7/28 dias; concluído
  quando a data gravada do período está a mais de 300 dias no futuro (marca do "concluir");
- flexão 28d (argamassa e cimento), compressão 28d (argamassa) e 7d + 28d (cimento): base é a
  moldagem da compressão ou, sem ela, a da flexão; concluído pela flag `concluido_<período>`;
- substrato, superfície, trações (normal, submersa, estufa, tempo em aberto) e capilaridade:
  `data_moldagem` + 28 dias, flag `concluido_28`;
- fim da cura (argamassa, finaliza, areia): `Analise.data_cura` — só informativo, no dia.

Quando: rotina das 07:20 e das 13:20 de Brasília. Cada rompimento de HOJE vira um push; um
vencido que nunca foi avisado (rompimento marcado depois da data, ou o dia em que a rotina
não rodou) também, uma vez só. Vencido antigo que já estava na lista no primeiro dia não
dispara (não acordar o laboratório com dezenas de avisos de meses atrás).
Não repete: push.models.EstadoAviso guarda o que já foi avisado; ao concluir, a linha sai.

Quem recebe: os mesmos que veem o sino — usuário ativo cujo colaborador tem laboratório.
"""
from __future__ import annotations

import datetime as dt
import logging

from celery import shared_task
from django.contrib.auth.models import User
from django.utils import timezone

from . import servico
from .avisos_suprimentos import _novos

logger = logging.getLogger(__name__)

PREFIXO = 'cq:romp:'
MATERIAIS_CURA = ('argamassa', 'finaliza', 'areia')


def _data(valor) -> dt.date | None:
    """'AAAA-MM-DD' ou ISO com hora ('...T03:00:00.000Z' é a meia-noite de Brasília): só a data."""
    if not valor:
        return None
    if isinstance(valor, dt.datetime):
        return valor.date()
    if isinstance(valor, dt.date):
        return valor
    try:
        a, m, d = (int(x) for x in str(valor).strip().split('T')[0].split('-')[:3])
        return dt.date(a, m, d)
    except (TypeError, ValueError):
        return None


def _normalizar(s) -> str:
    import unicodedata
    s = unicodedata.normalize('NFD', str(s or ''))
    return ''.join(c for c in s if unicodedata.category(c) != 'Mn').strip().lower()


def rompimentos_da_analise(analise, hoje: dt.date) -> list[dict]:
    """Os alertas do sino para uma análise (espelho de processAnalise do front)."""
    saida: list[dict] = []
    material = str(getattr(analise.amostra, 'material', '') or '').lower() if analise.amostra_id else ''

    def emitir(base, dias, ensaio, tipo, periodo, informativo=False):
        b = _data(base)
        if not b:
            return
        data = b + dt.timedelta(days=dias)
        saida.append({'analise_id': analise.id, 'ensaio': ensaio, 'tipo': tipo, 'periodo': periodo,
                      'data': data, 'dias': (data - hoje).days, 'informativo': informativo})

    def por_data(base, dias, gravada, ensaio, tipo, periodo):
        g = _data(gravada)
        if g and (g - hoje).days > 300:
            return
        emitir(base, dias, ensaio, tipo, periodo)

    def por_flag(base, dias, concluido, ensaio, tipo, periodo):
        if not base or concluido is True:
            return
        emitir(base, dias, ensaio, tipo, periodo)

    vd = analise.variacao_dimensional or {}
    if (vd.get('l0') or {}).get('data'):
        for d, p in ((1, 'l1'), (7, 'l7'), (28, 'l28')):
            por_data(vd['l0']['data'], d, (vd.get(p) or {}).get('data'), f'Var. Dimensional {p.upper()}',
                     'variacao_dimensional', p)

    vm = analise.variacao_massa or {}
    if (vm.get('m0') or {}).get('data'):
        for d, p in ((1, 'm1'), (7, 'm7'), (28, 'm28')):
            por_data(vm['m0']['data'], d, (vm.get(p) or {}).get('data'), f'Var. de Massa {p.upper()}',
                     'variacao_massa', p)

    flexao = analise.flexao or {}
    mold_flexao = (flexao.get('moldagem') or {}).get('data')
    if mold_flexao:
        if material == 'argamassa':
            por_flag(mold_flexao, 28, flexao.get('concluido_argamassa_28'), 'Flexão 28d', 'flexao', 'argamassa_28')
        elif material == 'cimento':
            por_flag(mold_flexao, 28, flexao.get('concluido_cimento_28'), 'Flexão 28d', 'flexao', 'cimento_28')

    compressao = analise.compressao or {}
    base_comp = (compressao.get('moldagem') or {}).get('data') or mold_flexao
    if base_comp:
        if material == 'argamassa':
            por_flag(base_comp, 28, compressao.get('concluido_argamassa_28'), 'Compressão 28d', 'compressao', 'argamassa_28')
        elif material == 'cimento':
            por_flag(base_comp, 7, compressao.get('concluido_cimento_7'), 'Compressão 7d', 'compressao', 'cimento_7')
            por_flag(base_comp, 28, compressao.get('concluido_cimento_28'), 'Compressão 28d', 'compressao', 'cimento_28')

    for campo, nome in (('substrato', 'Substrato 28d'), ('superficial', 'Aderência Superficial 28d'),
                        ('tracao_normal', 'Tração Normal 28d'), ('tracao_submersa', 'Tração Submersa 28d'),
                        ('tracao_estufa', 'Tração Estufa 28d'), ('tracao_tempo_aberto', 'Tração T. Aberto 28d'),
                        ('capilaridade', 'Capilaridade (Aw)')):
        d = getattr(analise, campo, None) or {}
        if isinstance(d, dict) and d.get('data_moldagem'):
            por_flag(d['data_moldagem'], 28, d.get('concluido_28'), nome, campo, '28')

    if _normalizar(getattr(analise.amostra, 'material', '') if analise.amostra_id else '') in MATERIAIS_CURA:
        cura = analise.data_cura
        if cura is None:
            from controleQualidade.analise.models import calcular_data_cura
            cura = calcular_data_cura(analise)
        cura = _data(cura)
        if cura and cura >= hoje:
            emitir(cura, 0, 'Fim da cura', 'cura', '28', informativo=True)
    return saida


def usuarios_laboratorio() -> list[int]:
    return list(User.objects.filter(is_active=True, colaborador__laboratorio__isnull=False)
                .exclude(colaborador__laboratorio='').values_list('id', flat=True).distinct())


def _texto(alerta: dict, analise) -> tuple[str, str]:
    amostra = analise.amostra
    numero = getattr(amostra, 'numero', '') or f'#{analise.id}'
    ordem = getattr(getattr(amostra, 'ordem', None), 'numero', None) or getattr(getattr(amostra, 'expressa', None), 'numero', None)
    produto = getattr(getattr(amostra, 'produto_amostra', None), 'nome', '') or ''
    dias = alerta['dias']
    if alerta['informativo']:
        titulo = f"Fim da cura hoje · {numero}"
    elif dias == 0:
        titulo = f"Rompimento hoje · {alerta['ensaio']}"
    else:
        titulo = f"Rompimento vencido · {alerta['ensaio']}"
    partes = [f'Amostra {numero}']
    if ordem:
        partes.append(f'OS {ordem}')
    if produto:
        partes.append(produto)
    if dias < 0:
        partes.append(f"era {alerta['data'].strftime('%d/%m')} ({-dias} dia{'s' if dias < -1 else ''})")
    return titulo, ' · '.join(partes)


@shared_task
def rompimentos_do_dia(hoje: dt.date | None = None) -> int:
    """Um push por rompimento de hoje (e por vencido recente ainda não avisado). Devolve quantos."""
    from controleQualidade.analise.models import Analise
    hoje = hoje or timezone.localdate()
    analises = {a.id: a for a in Analise.objects.filter(finalizada=False).select_related(
        'amostra', 'amostra__produto_amostra', 'amostra__ordem', 'amostra__expressa')}

    atuais: dict[str, dict] = {}
    for a in analises.values():
        try:
            alertas = rompimentos_da_analise(a, hoje)
        except Exception:  # noqa: BLE001 — JSON torto numa análise não derruba as outras
            logger.exception('push qualidade: análise %s', a.id)
            continue
        for al in alertas:
            # Só o que vence hoje ou já venceu entra no estado (o futuro ainda não é aviso).
            if al['dias'] > 0 or (al['informativo'] and al['dias'] != 0):
                continue
            chave = f"{PREFIXO}{al['analise_id']}:{al['tipo']}:{al['periodo']}:{al['data'].isoformat()}"
            atuais[chave] = al

    primeira_vez = not _ja_rodou()
    novos = _novos(PREFIXO, atuais)
    ids = usuarios_laboratorio()
    n = 0
    for al in novos:
        # Vencido antigo não dispara: só hoje e ontem (rotina que não rodou num dia).
        # Na primeira execução, nem ontem — a lista inteira de pendências já existia.
        if al['dias'] < (0 if primeira_vez else -1):
            continue
        if not ids:
            continue
        analise = analises[al['analise_id']]
        titulo, corpo = _texto(al, analise)
        servico.enviar(ids, titulo, corpo, url=f"/controleQualidade/analise/{analise.id}",
                       tag=f"cq-{analise.id}-{al['tipo']}-{al['periodo']}", sincrono=True)
        n += 1
    _marcar_rodou()
    return n


_MARCA = 'cq:rodou'   # fora do PREFIXO: _novos apaga o que não está na lista


def _ja_rodou() -> bool:
    from .models import EstadoAviso
    return EstadoAviso.objects.filter(chave=_MARCA).exists()


def _marcar_rodou() -> None:
    from .models import EstadoAviso
    EstadoAviso.objects.get_or_create(chave=_MARCA)

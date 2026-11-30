"""
Push do Comercial (30/11/2026): Comissões (CC e Agro) e BI Comercial.

Nada aqui recalcula regra de negócio: o resumo do vendedor sai do MESMO cálculo que a
tela Acompanhamento usa (`comissoes.views.calculos_comissoes`, chamado por dentro com
um request fabricado), os inativos da mesma consulta da lista de Clientes Inativos e o
fechamento do BI do `biComercial.comercial.mes_diario`. Se o número do push divergir do
da tela, o problema está na tela também.

Vendedor → usuário: não existe vínculo no banco. A tela casa o NOME do colaborador
logado (`Colaborador.nome`, o que o /meInfo devolve) com a chave da carteira no
resultado do cálculo ("RODRIGO CHAVES CRUZ (FRONTEIRA)"), com as regras de
`filtrarMeusDados` do acompanhamento.ts. `_casa()` é a cópia fiel dessas regras: quem
recebe o push é exatamente quem veria aquela carteira como "Meus dados" no app. Usuário
sem Colaborador não vê a própria carteira na tela e também não recebe push.

SGA fora: cada rotina loga e sai sem mandar nada — push parcial com número errado é pior
que nenhum.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import unicodedata
from collections import defaultdict

from celery import shared_task
from django.contrib.auth.models import User
from django.utils import timezone

from . import servico

logger = logging.getLogger(__name__)

URL_CC = '/comissoes/acompanhamento/cc'
URL_AGRO = '/comissoes-agro/acompanhamento'
URL_TOTAL = '/comissoes/acompanhamento'
URL_BI = '/bi/comercial'

GRUPOS_BI = ('Admin', 'Master', 'comercialBI')
# Gestores avisados da meta batida: o do segmento + a gestão comercial (os mesmos que
# enxergam a carteira de todo mundo na tela).
GRUPOS_GESTOR = {'CC': ('vendasConstCivil', 'vendasGestao'), 'AGRO': ('vendasAgro', 'vendasGestao')}
# Lançamentos/linhas que não são vendedor (rateio, pool) não recebem resumo.
TIPOS_SEM_RESUMO = ('Comissão PRIMEX CC',)  # (já cai no filtro de externo; fica explícito)

DIAS_INATIVIDADE = 90  # padrão da tela Clientes Inativos
JANELA_DIAS = 365


# ── Formatação pt-BR ──────────────────────────────────────────────────────────

def brl(v: float) -> str:
    s = f'{float(v or 0):,.2f}'
    return 'R$ ' + s.replace(',', '_').replace('.', ',').replace('_', '.')


def pct(v: float) -> str:
    return f'{v:.1f}'.replace('.', ',') + '%'


# ── Casamento nome do colaborador ⇄ chave da carteira (acompanhamento.ts) ────

def normalizar(s: str) -> str:
    s = unicodedata.normalize('NFD', s or '')
    return ''.join(c for c in s if unicodedata.category(c) != 'Mn').upper().strip()


def _sem_regiao(s: str) -> str:
    return re.sub(r'\s*\(.*\)\s*$', '', s).strip()


# Preposições não identificam ninguém: "… DOS SANTOS" casava o Thailler com a carteira
# "DARCILEI DOS SANTOS" (30/11/2026) pela regra das duas últimas palavras.
PARTICULAS = {'DA', 'DE', 'DO', 'DAS', 'DOS', 'E'}


def _casa(chave: str, nome_colaborador: str) -> bool:
    """Regras de `filtrarMeusDados` (acompanhamento.ts), na mesma ordem."""
    nome = normalizar(nome_colaborador)
    if not nome:
        return False
    palavras = nome.split(' ')
    primeiras = ' '.join(palavras[:2])
    if len(palavras) >= 3 and palavras[1] in PARTICULAS:
        primeiras = ' '.join(palavras[:3])  # "JOSE DA SILVA" não casa com "JOSE DA ROSA"
    ultimas2 = ' '.join(palavras[-2:]) if len(palavras) >= 2 else ''
    if any(p in PARTICULAS for p in palavras[-2:]):
        ultimas2 = ''  # "DOS SANTOS" sozinho não é sobrenome suficiente
    primeiro, ultimo = palavras[0], palavras[-1]
    cn = normalizar(chave)
    if cn == nome:
        return True
    if primeiras and primeiras in cn:
        return True
    if len(cn) > 3 and nome.startswith(cn + ' '):
        return True
    if len(ultimas2) > 6 and ultimas2 in cn:
        return True
    if len(primeiro) > 2 and len(ultimo) > 2:
        partes = _sem_regiao(cn).split(' ')
        if partes[0] == primeiro and partes[-1] == ultimo:
            return True
    return False


def _colaboradores() -> list[tuple[int, str]]:
    from avaliacoes.management.models import Colaborador
    return list(Colaborador.objects.filter(user__isnull=False, user__is_active=True)
                .values_list('user_id', 'nome'))


def usuarios_da_chave(chave: str, colaboradores=None) -> list[int]:
    colaboradores = _colaboradores() if colaboradores is None else colaboradores
    return sorted({uid for uid, nome in colaboradores if _casa(chave, nome)})


def _usuarios_dos_grupos(grupos) -> list[int]:
    return list(User.objects.filter(groups__name__in=grupos, is_active=True)
                .values_list('id', flat=True).distinct())


# ── Leitura do cálculo de comissões ───────────────────────────────────────────

def _limites_mes(d: dt.date) -> tuple[dt.date, dt.date]:
    ini = d.replace(day=1)
    fim = (ini.replace(year=ini.year + (ini.month == 12), month=ini.month % 12 + 1)) - dt.timedelta(days=1)
    return ini, fim


def ler_comissoes(ini: dt.date, fim: dt.date) -> dict:
    """POST interno no calculos_comissoes, igual ao que a tela faz. Lança se o SGA falhar."""
    from rest_framework.test import APIRequestFactory
    from comissoes.views import calculos_comissoes
    req = APIRequestFactory().post('/comissoes/calculos_comissoes/',
                                   {'dataInicio': ini.isoformat(), 'dataFim': fim.isoformat()}, format='json')
    resp = calculos_comissoes(req)
    if resp.status_code != 200:
        raise RuntimeError(f'calculos_comissoes devolveu {resp.status_code}')
    return json.loads(resp.content)


def segmento_do_tipo(tipo: str) -> str:
    return 'AGRO' if 'agro' in (tipo or '').lower() else 'CC'


def vendas_total(dados: dict) -> float:
    """`vendasTotalDe` do acompanhamento.ts."""
    vpg = dados.get('vendas_por_grupo') or {}
    soma = sum(float(v or 0) for v in vpg.values())
    if soma > 0:
        return soma
    return float(dados.get('total_vendedor') or dados.get('venda_total') or dados.get('base_vendas') or 0)


def _venda_do_grupo(vendas: dict, grupo: str) -> float:
    g = normalizar(grupo)
    for k, v in (vendas or {}).items():
        kn = normalizar(k)
        if kn == g or kn.split('/')[0].strip() == g:
            return float(v or 0)
    return 0.0


def _metas_do_mes(ini: dt.date) -> list:
    from comissoes.models import Meta
    ym = ini.strftime('%Y-%m')
    return [m for m in Meta.objects.select_related('representante', 'regiao').filter(representante__isnull=False)
            if (str(m.data_meta or '')).startswith(ym) or (m.periodo or '').startswith(ym)]


def meta_da_carteira(chave: str, dados: dict, metas_mes: list) -> tuple[float, float] | None:
    """(objetivo, realizado) como `metasDaCarteira`/`metaResumoDe`; None sem meta."""
    vendas = dados.get('vendas_por_grupo') or {}
    mpg = {g: float(v or 0) for g, v in (dados.get('metas_por_grupo') or {}).items()}
    if any(v > 0 for v in mpg.values()):
        linhas = [(v, _venda_do_grupo(vendas, g)) for g, v in mpg.items() if v > 0]
    else:
        regiao = normalizar((re.search(r'\(([^)]+)\)\s*$', chave) or [None, ''])[1])
        nome_chave = normalizar(_sem_regiao(chave))
        achadas = [m for m in metas_mes if len(normalizar(m.representante.nome)) > 3 and (
            normalizar(m.representante.nome) == nome_chave or nome_chave.startswith(normalizar(m.representante.nome))
            or normalizar(m.representante.nome).startswith(nome_chave + ' '))]
        if regiao:
            com_regiao = [m for m in achadas if m.regiao and normalizar(m.regiao.nome) == regiao]
            achadas = com_regiao or achadas
        por_grupo = defaultdict(float)
        for m in achadas:
            g = (m.grupo or '').upper().split('/')[0].strip()
            if g:
                por_grupo[g] += float(m.valor or 0)
        linhas = [(obj, _venda_do_grupo(vendas, g)) for g, obj in por_grupo.items()]
    objetivo = sum(o for o, _ in linhas)
    if objetivo <= 0:
        return None
    return objetivo, sum(r for _, r in linhas)


def _data_lanc(v) -> dt.date | None:
    s = str(v or '')[:10]
    for fmt in ('%d/%m/%Y', '%Y-%m-%d'):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def vendido_no_dia(dados: dict, dia: dt.date) -> float | None:
    """Soma do valor_produto das notas do dia; None quando a carteira não traz lançamentos."""
    lanc = dados.get('lancamentos')
    if lanc is None:
        return None
    return sum(float(l.get('valor_produto') or 0) for l in lanc if _data_lanc(l.get('data')) == dia)


def carteiras(resultado: dict, metas_mes: list, hoje: dt.date) -> list[dict]:
    """Uma linha por carteira de vendedor do cálculo, com vendas, meta e venda do dia."""
    linhas = []
    for chave, dados in (resultado.get('comissoes') or {}).items():
        if chave.startswith('_') or not isinstance(dados, dict) or dados.get('tipo') in TIPOS_SEM_RESUMO:
            continue
        # Só carteira de EXTERNO: nas internas/auxiliares as "vendas" do cálculo são a base dos
        # externos vinculados (a Jocelaine apareceria com a venda da Matriz inteira como dela).
        if 'externo' not in (dados.get('tipo') or '').lower():
            continue
        meta = meta_da_carteira(chave, dados, metas_mes)
        vendas = vendas_total(dados)
        if not vendas and not meta:
            continue  # interna/pool sem venda própria nem meta: nada a dizer
        linhas.append({
            'chave': chave, 'segmento': segmento_do_tipo(dados.get('tipo')),
            'vendas': vendas, 'hoje': vendido_no_dia(dados, hoje),
            'objetivo': meta[0] if meta else None, 'realizado': meta[1] if meta else None,
            'pct': (meta[1] / meta[0] * 100) if meta else None,
        })
    return linhas


def _url_dos_segmentos(segs: set[str]) -> str:
    return URL_TOTAL if len(segs) > 1 else (URL_AGRO if 'AGRO' in segs else URL_CC)


# ── 1 + 2. Resumo diário do vendedor e meta batida ───────────────────────────

@shared_task
def resumo_diario_vendedores(hoje: dt.date | None = None, simular: bool = False) -> dict:
    """
    Dias úteis, 18h de Brasília. Um push por vendedor com o % da meta do mês e o vendido
    hoje (somando as carteiras dele, ex.: Rodrigo FRONTEIRA + PLANALTO). Na mesma passada,
    a carteira que chega a 100% pela 1ª vez no mês avisa o vendedor e os gestores.
    `simular=True` só monta e devolve as mensagens (conferência contra o SGA).
    """
    hoje = hoje or timezone.localdate()
    ini, fim = _limites_mes(hoje)
    try:
        resultado = ler_comissoes(ini, fim)
        linhas = carteiras(resultado, _metas_do_mes(ini), hoje)
    except Exception:  # noqa: BLE001
        logger.exception('push comercial: cálculo de comissões indisponível; resumo não enviado')
        return {'erro': 'sga'}

    colab = _colaboradores()
    por_usuario: dict[int, list[dict]] = defaultdict(list)
    for l in linhas:
        l['usuarios'] = usuarios_da_chave(l['chave'], colab)
        for uid in l['usuarios']:
            por_usuario[uid].append(l)

    mensagens = []
    for uid, minhas in por_usuario.items():
        vendas = sum(l['vendas'] for l in minhas)
        com_meta = [l for l in minhas if l['objetivo']]
        hojes = [l['hoje'] for l in minhas if l['hoje'] is not None]
        if com_meta:
            obj = sum(l['objetivo'] for l in com_meta)
            real = sum(l['realizado'] for l in com_meta)
            titulo = f'Você está com {pct(real / obj * 100)} da meta do mês'
            corpo = f'{brl(real)} de {brl(obj)}'
        else:
            titulo = 'Suas vendas no mês'
            corpo = f'{brl(vendas)} até hoje'
        if hojes:
            corpo += f' · hoje {brl(sum(hojes))}'
        url = _url_dos_segmentos({l['segmento'] for l in minhas})
        mensagens.append({'ids': [uid], 'titulo': titulo, 'corpo': corpo, 'url': url, 'tag': f'com-dia-{hoje:%Y%m%d}'})

    from .models import EstadoAviso
    ref = ini.strftime('%Y-%m')
    for l in linhas:
        if l['pct'] is None or l['pct'] < 100:
            continue
        chave_estado = f'com:meta:{ref}:{l["chave"]}'[:120]
        if not simular:
            _, nova = EstadoAviso.objects.get_or_create(chave=chave_estado)
            if not nova:
                continue
        elif EstadoAviso.objects.filter(chave=chave_estado).exists():
            continue
        nome = _sem_regiao(l['chave']).title()
        url = URL_AGRO if l['segmento'] == 'AGRO' else URL_CC
        if l['usuarios']:
            mensagens.append({'ids': l['usuarios'], 'titulo': 'Meta do mês batida! 🎯',
                              'corpo': f'{l["chave"].title()}: {pct(l["pct"])} da meta ({brl(l["realizado"])}).',
                              'url': url, 'tag': f'com-meta-{ref}'})
        gestores = [g for g in _usuarios_dos_grupos(GRUPOS_GESTOR[l['segmento']]) if g not in l['usuarios']]
        if gestores:
            mensagens.append({'ids': gestores, 'titulo': f'{nome} bateu a meta',
                              'corpo': f'{l["chave"].title()}: {pct(l["pct"])} da meta de {brl(l["objetivo"])}.',
                              'url': url, 'tag': f'com-meta-{ref}-{nome}'[:60]})

    if not simular:
        for m in mensagens:
            servico.enviar(m['ids'], m['titulo'], m['corpo'], url=m['url'], tag=m['tag'], sincrono=True)
    return {'carteiras': len(linhas), 'mensagens': mensagens,
            'sem_usuario': [l['chave'] for l in linhas if not l['usuarios']]}


# ── 3. Clientes inativos novos (semanal) ──────────────────────────────────────

def novos_inativos(df, hoje: dt.date, dias: int = 7) -> list[dict]:
    """
    Quem passou a ser inativo nos últimos `dias`: última compra entre (hoje − 90 − dias,
    hoje − 90]. Sem estado guardado — a janela de uma semana é a "lista nova" desde a
    última segunda. Ignorados e resolvidos (ainda válidos) ficam de fora, como na tela.
    """
    import pandas as pd
    from comissoes.models import AlertaClienteInativo

    if df is None or df.empty:
        return []
    limite = hoje - dt.timedelta(days=DIAS_INATIVIDADE)
    desde = limite - dt.timedelta(days=dias)
    df = df.copy()
    df['ULTIMA_COMPRA'] = pd.to_datetime(df['ULTIMA_COMPRA']).dt.date
    df = df[(df['ULTIMA_COMPRA'] > desde) & (df['ULTIMA_COMPRA'] <= limite)]
    estados = {a.cliente_codigo: a for a in AlertaClienteInativo.objects.filter(
        cliente_codigo__in=[str(c) for c in df['CLIENTE_CODIGO']])}
    saida = []
    for _, r in df.iterrows():
        e = estados.get(str(r['CLIENTE_CODIGO']))
        if e and (e.ignorar or (e.resolvido and not (
                e.ultima_compra_ao_resolver and r['ULTIMA_COMPRA'] > e.ultima_compra_ao_resolver))):
            continue
        saida.append({'representante': str(r.get('REPRESENTANTE') or '').strip(),
                      'cliente': str(r.get('CLIENTE_NOME') or '').strip()})
    return saida


@shared_task
def inativos_semanal(hoje: dt.date | None = None, simular: bool = False) -> dict:
    """Segunda, 8h de Brasília: cada vendedor recebe quantos clientes DELE ficaram inativos na semana."""
    hoje = hoje or timezone.localdate()
    try:
        from comissoes.clientes_inativos import _consulta_ultima_compra
        df = _consulta_ultima_compra((hoje - dt.timedelta(days=JANELA_DIAS)).isoformat())
    except Exception:  # noqa: BLE001
        logger.exception('push comercial: consulta de inativos indisponível; aviso não enviado')
        return {'erro': 'sga'}

    por_rep: dict[str, list[str]] = defaultdict(list)
    for c in novos_inativos(df, hoje):
        if c['representante']:
            por_rep[c['representante']].append(c['cliente'])

    colab = _colaboradores()
    por_usuario: dict[int, list[str]] = defaultdict(list)
    sem_usuario = []
    for rep, clientes in por_rep.items():
        uids = usuarios_da_chave(rep, colab)
        if not uids:
            sem_usuario.append(rep)
        for uid in uids:
            por_usuario[uid].extend(clientes)

    mensagens = []
    for uid, clientes in por_usuario.items():
        n = len(clientes)
        nomes = ', '.join(c.title() for c in clientes[:3]) + ('…' if n > 3 else '')
        titulo = '1 cliente seu ficou inativo' if n == 1 else f'{n} clientes seus ficaram inativos'
        mensagens.append({'ids': [uid], 'titulo': titulo,
                          'corpo': f'{DIAS_INATIVIDADE} dias sem comprar: {nomes}', 'url': URL_TOTAL})
    if not simular:
        for m in mensagens:
            servico.enviar(m['ids'], m['titulo'], m['corpo'], url=m['url'],
                           tag=f'com-inativos-{hoje:%Y%m%d}', sincrono=True)
    return {'mensagens': mensagens, 'sem_usuario': sem_usuario}


# ── 4. BI: fechamento do dia ─────────────────────────────────────────────────

def _meta_comercial_do_mes(ini: dt.date) -> float:
    """Soma das metas individuais cadastradas no mês (tela Metas). 0 = sem meta."""
    return sum(float(m.valor or 0) for m in _metas_do_mes(ini))


@shared_task
def bi_fechamento_dia(hoje: dt.date | None = None, simular: bool = False) -> dict:
    """
    Dias úteis, 18h30 de Brasília, para Admin/Master/comercialBI: faturamento do dia e do
    mês (medida Faturamento do BI) contra o mês anterior até o mesmo dia e, se houver
    metas cadastradas no mês, o % sobre a soma delas.
    """
    hoje = hoje or timezone.localdate()
    try:
        from biComercial.comercial import mes_diario
        mes = mes_diario(hoje.strftime('%Y-%m'), hoje=hoje)
    except Exception:  # noqa: BLE001
        logger.exception('push comercial: BI indisponível; fechamento não enviado')
        return {'erro': 'sga'}

    dia = next((d for d in mes['dias'] if d['data'] == hoje.isoformat()), None)
    fat_dia = float(dia['faturamento']) if dia else 0.0
    fat_mes = float(mes['totais']['faturamento'])
    ant = float(mes['anterior']['mesmo_periodo']['faturamento'])
    partes = [f'Mês {brl(fat_mes)}']
    if ant > 0:
        var = (fat_mes - ant) / ant * 100
        partes.append(f'{"+" if var >= 0 else ""}{pct(var)} vs mês anterior')
    meta = _meta_comercial_do_mes(hoje.replace(day=1))
    if meta > 0:
        partes.append(f'{pct(fat_mes / meta * 100)} da meta')
    msg = {'titulo': f'Faturamento hoje: {brl(fat_dia)}', 'corpo': ' · '.join(partes), 'url': URL_BI,
           'ids': _usuarios_dos_grupos(GRUPOS_BI)}
    if not simular and msg['ids']:
        servico.enviar(msg['ids'], msg['titulo'], msg['corpo'], url=URL_BI, tag=f'bi-{hoje:%Y%m%d}', sincrono=True)
    return {'mensagem': msg}

"""
Página inicial (01/12/2026): "O que precisa de você".

Cada módulo registra aqui uma função que conta o que o usuário tem para resolver nele.
A página não conhece os módulos: só chama as funções cujos grupos o usuário tem.

Regras de um bloco:
- `grupos`: quem pode ver (os mesmos da tela onde se resolve a pendência). Vazio = qualquer
  usuário logado, e aí a própria função filtra pelo usuário (ex.: "minhas aprovações").
- A função recebe (user, grupos_do_user) e devolve um int (quantidade), um dict com
  `quantidade` e, se quiser, `detalhe`/`urgente`/`rota`, ou None quando não se aplica.
- Quantidade 0 não aparece: a página mostra só o que pede ação.
- Nada de SGA aqui: só o banco do Manager, para a página abrir rápido.
- Uma função que quebra some sozinha; as outras continuam (o erro vai para o log).
"""
import logging
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Callable

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Bloco:
    chave: str
    modulo: str
    titulo: str
    icone: str
    rota: str
    rota_m: str = ''
    grupos: frozenset = field(default_factory=frozenset)
    funcao: Callable | None = None


_BLOCOS: list[Bloco] = []


def bloco(chave: str, *, modulo: str, titulo: str, icone: str, rota: str, rota_m: str = '', grupos=()):
    """Decorador que registra uma pendência. `rota` é a URL do front no computador; `rota_m`,
    a do app (/m/...), quando a tela existe lá — sem ela, o app mostra a pendência sem link."""
    def registrar(funcao):
        _BLOCOS.append(Bloco(chave, modulo, titulo, icone, rota, rota_m, frozenset(grupos), funcao))
        return funcao
    return registrar


def blocos() -> list[Bloco]:
    _carregar()
    return list(_BLOCOS)


_carregado = False


def _carregar():
    """Importa os provedores uma vez (cada import registra os seus blocos)."""
    global _carregado
    if _carregado:
        return
    from . import indicadores, provedores  # noqa: F401
    _carregado = True


def montar(user) -> dict:
    _carregar()
    grupos = set(user.groups.values_list('name', flat=True))
    pendencias, falhas = [], []
    for b in _BLOCOS:
        if b.grupos and not (grupos & b.grupos):
            continue
        try:
            r = b.funcao(user, grupos)
        except Exception:  # um módulo quebrado não derruba a página
            logger.exception('inicio: bloco %s falhou', b.chave)
            falhas.append(b.modulo)
            continue
        if r is None:
            continue
        if not isinstance(r, dict):
            r = {'quantidade': r}
        qtd = int(r.get('quantidade') or 0)
        if qtd <= 0:
            continue
        pendencias.append({
            'chave': b.chave,
            'modulo': b.modulo,
            'titulo': r.get('titulo') or b.titulo,
            'icone': b.icone,
            'rota': r.get('rota') or b.rota,
            'rota_m': r.get('rota_m') or b.rota_m,
            'quantidade': qtd,
            'detalhe': r.get('detalhe') or '',
            'urgente': bool(r.get('urgente')),
        })
    # Urgentes primeiro; dentro de cada faixa, a ordem do registro (que segue a do menu).
    pendencias.sort(key=lambda p: not p['urgente'])
    return {'pendencias': pendencias, 'falhas': sorted(set(falhas))}


# ── Fase 2: indicadores ("Seus números") ────────────────────────────────────
# Mesmo esquema das pendências, mas o número é um resultado (não uma tarefa) e pode vir do SGA.
# Por isso ficam num endpoint à parte (a página não espera por eles) e o resultado de cada
# usuário fica em cache por CACHE_INDICADORES; "atualizar" na tela força o recálculo.
#
# A função devolve None (não se aplica) ou um dict:
#   valor      número principal (obrigatório)
#   formato    'brl' | 'num' | 't' (toneladas) | 'pct'
#   meta       alvo no mesmo formato (opcional) → a tela desenha a barra de progresso
#   variacao   % contra o período de comparação (opcional), com `comparacao` dizendo qual
#   detalhe    linha de baixo
#   titulo/rota/rota_m sobrescrevem os do registro
CACHE_INDICADORES = 10 * 60

# Período dos indicadores (01/12/2026): Admin/Master escolhem mês e dia na página; os demais, sempre hoje.
# Cada indicador conta "até `referencia()`" (o mês dela, comparado com o mês anterior até o mesmo dia).
# Vai por ContextVar para não mudar a assinatura (user, grupos) de todos os indicadores.
_REFERENCIA: ContextVar = ContextVar('inicio_referencia', default=None)


def referencia():
    """Último dia que conta: hoje, o dia escolhido ou o fim do mês escolhido."""
    from django.utils import timezone
    return _REFERENCIA.get() or timezone.localdate()


def periodo_escolhido() -> bool:
    """True quando a referência não é hoje (Admin/Master escolheram outro mês ou dia)."""
    from django.utils import timezone
    ref = _REFERENCIA.get()
    return ref is not None and ref != timezone.localdate()


def cache_inicio():
    """Cache visto por todos os processos (site e Celery); sem ele configurado, o padrão."""
    from django.core.cache import InvalidCacheBackendError, cache, caches
    try:
        return caches['compartilhado']
    except InvalidCacheBackendError:
        return cache


@dataclass(frozen=True)
class Indicador:
    chave: str
    modulo: str
    titulo: str
    icone: str
    rota: str
    rota_m: str = ''
    grupos: frozenset = field(default_factory=frozenset)
    funcao: Callable | None = None
    papel: str = 'gestor'


_INDICADORES: list[Indicador] = []


def indicador(chave: str, *, modulo: str, titulo: str, icone: str, rota: str, rota_m: str = '', grupos=(),
              papel: str = 'gestor'):
    """`papel` separa na tela os números da área (gestor: equipe, setor, empresa) dos números da
    própria pessoa (operador: o que ela lançou, vendeu, vistoriou). A função pode trocar o papel
    conforme o usuário devolvendo 'papel' (ex.: o Agro mostra a equipe ao gestor e só as do vendedor a ele)."""
    def registrar(funcao):
        _INDICADORES.append(Indicador(chave, modulo, titulo, icone, rota, rota_m, frozenset(grupos), funcao, papel))
        return funcao
    return registrar


def indicadores() -> list[Indicador]:
    _carregar()
    return list(_INDICADORES)


def montar_indicadores(user, forcar: bool = False, ate=None) -> dict:
    """`ate`: último dia do período (None = hoje). Quem pode escolher é a view que decide."""
    token = _REFERENCIA.set(ate)
    try:
        return _montar_indicadores(user, forcar)
    finally:
        _REFERENCIA.reset(token)


def _montar_indicadores(user, forcar: bool) -> dict:
    from django.utils import timezone

    _carregar()
    cache = cache_inicio()
    chave_cache = f'inicio:indicadores:v3:{user.pk}:{referencia().isoformat()}'
    if not forcar:
        try:
            guardado = cache.get(chave_cache)
        except Exception:  # Redis fora: calcula sem cache
            logger.warning('inicio: cache compartilhado indisponível', exc_info=True)
            guardado = None
        if guardado is not None:
            return guardado
    grupos = set(user.groups.values_list('name', flat=True))
    itens, falhas, calculando = [], [], []
    for ind in _INDICADORES:
        if ind.grupos and not (grupos & ind.grupos):
            continue
        try:
            r = ind.funcao(user, grupos)
        except Exception:  # SGA fora ou módulo quebrado: só este indicador some
            logger.exception('inicio: indicador %s falhou', ind.chave)
            falhas.append(ind.modulo)
            continue
        if r and r.get('calculando'):  # cálculo pesado rodando em segundo plano: a tela pede de novo
            calculando.append(ind.modulo)
            continue
        if not r or r.get('valor') is None:
            continue
        itens.append({
            'chave': ind.chave,
            'modulo': ind.modulo,
            'titulo': r.get('titulo') or ind.titulo,
            'icone': ind.icone,
            'rota': r.get('rota') or ind.rota,
            'rota_m': r.get('rota_m') or ind.rota_m,
            'valor': float(r['valor']),
            'formato': r.get('formato') or 'num',
            'meta': float(r['meta']) if r.get('meta') else None,
            'variacao': round(float(r['variacao']), 1) if r.get('variacao') is not None else None,
            'comparacao': r.get('comparacao') or '',
            'detalhe': r.get('detalhe') or '',
            'papel': r.get('papel') or ind.papel,
            # Situação de agora, não do período (ex.: vagas abertas): a tela avisa quando há período escolhido.
            'agora': bool(r.get('agora')),
        })
    dados = {'indicadores': itens, 'falhas': sorted(set(falhas)), 'calculando': sorted(set(calculando)),
             'calculado_em': timezone.now().isoformat(), 'ate': referencia().isoformat()}
    # Com falha, guarda por pouco tempo (o SGA costuma voltar logo); calculando, não guarda.
    if not calculando:
        try:
            cache.set(chave_cache, dados, CACHE_INDICADORES if not falhas else 60)
        except Exception:
            logger.warning('inicio: cache compartilhado indisponível', exc_info=True)
    return dados

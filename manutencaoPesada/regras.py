"""Regras do mural (sem banco nem SGA: testáveis à parte)."""
import unicodedata

from .models import OPERANDO, PARADO, RESTRICAO

ATIVAS = (0, 1, 2, 3)


def _norm(t: str) -> str:
    return unicodedata.normalize('NFD', t or '').encode('ascii', 'ignore').decode().upper()


def sugestao(ativas: list[dict]) -> dict | None:
    """O SGA não tem campo de parada: a condição vem escrita na descrição da OS
    ("EQUIPAMENTO PARADO", "OPERANDO COM RESTRIÇÕES"). Parado vence restrição."""
    achada = None
    for o in sorted(ativas, key=lambda o: -o['os']):
        d = _norm(o.get('descricao', '') + ' ' + (o.get('titulo') or ''))
        if 'PARAD' in d and 'OPERANDO NORMAL' not in d:
            return {'situacao': PARADO, 'os': o['os'], 'texto': o.get('descricao') or o.get('titulo') or ''}
        if 'RESTRI' in d and achada is None:
            achada = {'situacao': RESTRICAO, 'os': o['os'], 'texto': o.get('descricao') or o.get('titulo') or ''}
    return achada


def sugestao_relevante(sug: dict | None, situacao: str) -> dict | None:
    """Só mostra a sugestão quando ela pede algo pior do que o que está marcado."""
    if not sug:
        return None
    peso = {OPERANDO: 0, RESTRICAO: 1, PARADO: 2}
    return sug if peso[sug['situacao']] > peso.get(situacao, 0) else None


def vinculadas_resolvidas(vinculadas: list[dict]) -> bool:
    """Todas as OS ligadas já encerradas/canceladas: hora de liberar o equipamento."""
    return bool(vinculadas) and all(v.get('situacao') not in ATIVAS for v in vinculadas if v.get('situacao') is not None) \
        and any(v.get('situacao') is not None for v in vinculadas)

"""Leitura do SGA para o mural (só leitura; reaproveita manutencaoOS.erp)."""
from datetime import date, timedelta

from manutencaoOS import erp as os_erp
from manutencaoOS.erp import ErpIndisponivel, _cacheado, _rows, _txt, tag  # noqa: F401

PREFIXO = 'VEC'


def equipamentos() -> list[dict]:
    """Equipamentos pesados ativos: TAG começa por VEC (móveis: escavadeira, carregadeira, caminhão…)."""
    def buscar():
        linhas = _rows("""
            SELECT q.EQPCOD cod, q.EQPNOME nome, t.TEQPNOME tipo, q.EQPPLACA placa,
                   q.EQPPROPTERC prop, cc.CCNOME cc
            FROM EQUIPAMENTO q
            LEFT JOIN TIPOEQUIPAMENTO t ON t.TEQPCOD = q.EQPTEQP
            LEFT JOIN CENTROCUSTO cc ON cc.CCCOD = q.EQPCC
            WHERE q.EQPNOME LIKE :pref AND ISNULL(q.EQPINATIVO, 'N') <> 'S'
            ORDER BY q.EQPNOME""", pref=PREFIXO + '%')
        out = []
        for r in linhas:
            nome = _txt(r['nome'])
            out.append({'cod': r['cod'], 'tag': tag(nome),
                        'nome': nome.split(' - ', 1)[1].strip() if ' - ' in nome else nome,
                        'tipo': _txt(r['tipo']), 'placa': _txt(r['placa']),
                        'terceiro': _txt(r['prop']) == 'T', 'centro_custo': _txt(r['cc'])})
        return out
    return _cacheado('pesada:equipamentos', 30 * 60, buscar)


def ativas_por_equipamento(codigos: set[int]) -> dict[int, list[dict]]:
    """OS pendentes/programadas/abertas/suspensas dos equipamentos (do cache de 2 min do painel de OS)."""
    por: dict[int, list[dict]] = {}
    for o in os_erp.ativas():
        if o['equipamento'] in codigos:
            por.setdefault(o['equipamento'], []).append(o)
    return por


def por_numeros(numeros: list[int]) -> dict[int, dict]:
    """Resumo das OS pelo número (situação, descrição, datas). Números são inteiros: sem injeção."""
    nums = sorted({int(n) for n in numeros if n})
    if not nums:
        return {}
    from datetime import datetime
    agora = datetime.now()
    sql = os_erp._SELECT_LISTA.format(top='', onde=f"m.MANCOD IN ({','.join(str(n) for n in nums)})", ordem='m.MANCOD')
    return {r['os']: os_erp._linha_os(r, agora) for r in _rows(sql)}


def recentes(equipamento: int, dias: int = 180) -> list[dict]:
    hoje = date.today()
    return os_erp.lista(hoje - timedelta(days=dias), hoje, equipamento=equipamento, limite=40)


def detalhe_os(numero: int):
    return os_erp.detalhe(numero)

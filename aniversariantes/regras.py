"""Sugestão de quem faz aniversário de empresa num período (só sugere: o RH decide)."""
from datetime import date

from django.utils import timezone

from avaliacoes.management.models import Colaborador


def data_local(valor):
    """``Colaborador.data_admissao`` é DateTimeField gravado à meia-noite de Brasília (03:00 UTC):
    a data certa é a local. Sem converter, o dia volta um."""
    if not valor:
        return None
    if hasattr(valor, 'hour'):
        return (timezone.localtime(valor) if timezone.is_aware(valor) else valor).date()
    return valor


def aniversario_no_ano(admissao, ano):
    """Aniversário de admissão em ``ano``; 29/02 vira 28/02 nos anos que não são bissextos."""
    try:
        return admissao.replace(year=ano)
    except ValueError:
        return date(ano, 2, 28)


def aniversarios_no_periodo(admissao, inicio, fim):
    """[(data do aniversário, anos completos)] dentro de [inicio, fim] — só a partir de 1 ano."""
    saida = []
    for ano in range(inicio.year, fim.year + 1):
        d = aniversario_no_ano(admissao, ano)
        anos = ano - admissao.year
        if inicio <= d <= fim and anos >= 1:
            saida.append((d, anos))
    return saida


def nome_ou_vazio(obj):
    return getattr(obj, 'nome', '') if obj else ''


def dados_colaborador(c):
    # Convenção do cadastro: o campo `ambiente` é o que a tela chama de "Setor".
    return {
        'colaborador': c.id,
        'nome': c.nome,
        'setor': nome_ou_vazio(c.ambiente),
        'cargo': nome_ou_vazio(c.cargo),
        'data_admissao': data_local(c.data_admissao),
    }


def colaboradores_ativos():
    # Filtro de data no Python: os lookups __month/__day dependem de CONVERT_TZ no MySQL,
    # que sem as tabelas de fuso devolve NULL e some com tudo.
    return (Colaborador.objects.filter(situacao=True)
            .select_related('ambiente', 'cargo').order_by('nome'))


def sugestoes(inicio, fim, excluir_ids=()):
    excluir = set(excluir_ids)
    saida = []
    for c in colaboradores_ativos().exclude(data_admissao__isnull=True):
        if c.id in excluir:
            continue
        admissao = data_local(c.data_admissao)
        for d, anos in aniversarios_no_periodo(admissao, inicio, fim):
            saida.append({**dados_colaborador(c), 'aniversario': d, 'anos': anos})
    saida.sort(key=lambda s: (s['aniversario'], s['nome']))
    return saida


def semestre_de(d):
    """Período padrão de um evento: o semestre do almoço (são dois por ano)."""
    if d.month <= 6:
        return date(d.year, 1, 1), date(d.year, 6, 30)
    return date(d.year, 7, 1), date(d.year, 12, 31)

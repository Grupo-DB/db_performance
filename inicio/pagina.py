"""
Página inicial personalizável (03/12/2026, pedido do usuário: "o próprio usuário criar sua página
inicial", arrastando os blocos).

Cada pessoa guarda a ordem dos blocos (PaginaInicial.blocos). Um bloco é {"tipo", "recorte"?}:
o recorte só existe nos resumos de BI (inicio/resumos.RECORTES) e pode repetir o tipo com recortes
diferentes (ex.: Comercial da empresa toda e Comercial Agro, um embaixo do outro).

O que cada um PODE adicionar sai dos grupos (os mesmos das seções): bloco sem permissão some da
página mesmo se estiver salvo — perder o grupo não deixa nada à mostra.
"""
from . import resumos

MAX_BLOCOS = 12
MAX_FIXADAS = 24

# tipo → título, descrição e ícone (PrimeIcons) para a gaveta "Personalizar".
CATALOGO = {
    'pendencias': ('O que precisa de você', 'Aprovações, lançamentos e conferências pendentes', 'pi pi-inbox'),
    'comercial': ('Resumo do BI Comercial', 'Vendas, faturamento e carregamento do mês', 'pi pi-chart-line'),
    'producao': ('Resumo do BI Produção', 'Volume, disponibilidade e paradas do mês', 'pi pi-cog'),
    'numeros': ('Seus números', 'Indicadores da sua área e os seus', 'pi pi-chart-bar'),
    'atalhos': ('Páginas mais usadas', 'Atalhos para as telas que você mais abre neste aparelho', 'pi pi-bookmark'),
    'fixadas': ('Páginas fixadas', 'As telas que você fixou pelo botão de tachinha no topo', 'pi pi-thumbtack'),
}
COM_RECORTE = ('comercial', 'producao')


def _so_recorte(user) -> bool:
    """Quem vê os BIs só pelo grupo inicialAgro (sem comercialBI/GestorOperacoes/Admin/Master)."""
    return any(resumos.recortes_permitidos(user, s) == ['agro'] for s in COM_RECORTE)


def disponiveis(user) -> list[dict]:
    """Blocos que o usuário pode pôr na página, com os recortes de cada resumo."""
    saida = []
    for tipo, (titulo, descricao, icone) in CATALOGO.items():
        item = {'tipo': tipo, 'titulo': titulo, 'descricao': descricao, 'icone': icone}
        if tipo in COM_RECORTE:
            permitidos = resumos.recortes_permitidos(user, tipo)
            if not permitidos:
                continue
            item['recortes'] = [{'valor': r, 'rotulo': resumos.RECORTES[tipo][r][0]} for r in permitidos]
        saida.append(item)
    return saida


def padrao(user, fixadas=None) -> list[dict]:
    """
    Montagem de quem nunca personalizou. O inicialAgro abre nos resumos do Agro; os demais como a
    página era antes (pendências, resumos da empresa toda, números, atalhos).
    """
    blocos = []
    agro_primeiro = _so_recorte(user)
    if not agro_primeiro:
        blocos.append({'tipo': 'pendencias'})
    for tipo in COM_RECORTE:
        permitidos = resumos.recortes_permitidos(user, tipo)
        if permitidos:
            blocos.append({'tipo': tipo, 'recorte': 'total' if 'total' in permitidos else permitidos[0]})
    if agro_primeiro:
        blocos.append({'tipo': 'pendencias'})
    blocos += [{'tipo': 'numeros'}, {'tipo': 'atalhos'}]
    if fixadas:
        blocos.insert(0, {'tipo': 'fixadas'})
    return blocos


def limpar(user, blocos) -> list[dict]:
    """Só o que existe e o usuário pode ver; sem repetir (tipo, recorte); no máximo MAX_BLOCOS."""
    if not isinstance(blocos, list):
        raise ValueError('blocos deve ser uma lista.')
    vistos, saida = set(), []
    for b in blocos:
        if not isinstance(b, dict) or b.get('tipo') not in CATALOGO:
            continue
        tipo = b['tipo']
        if tipo in COM_RECORTE:
            recorte = b.get('recorte') or 'total'
            if recorte not in resumos.recortes_permitidos(user, tipo):
                continue
            item = {'tipo': tipo, 'recorte': recorte}
        else:
            item = {'tipo': tipo}
        chave = (tipo, item.get('recorte'))
        if chave in vistos:
            continue
        vistos.add(chave)
        saida.append(item)
    return saida[:MAX_BLOCOS]


def limpar_fixadas(fixadas) -> list[dict]:
    """Páginas fixadas: só caminhos internos ("/..."), textos curtos, sem repetir a url."""
    if not isinstance(fixadas, list):
        raise ValueError('fixadas deve ser uma lista.')
    vistas, saida = set(), []
    for f in fixadas:
        if not isinstance(f, dict):
            continue
        url = str(f.get('url') or '').strip()
        # Só rota do próprio sistema: nada de "//site" nem "javascript:".
        if not url.startswith('/') or url.startswith('//') or len(url) > 300 or url in vistas:
            continue
        vistas.add(url)
        saida.append({
            'url': url,
            'titulo': str(f.get('titulo') or url)[:120],
            'secao': str(f.get('secao') or '')[:80],
            'icone': str(f.get('icone') or 'pi pi-file')[:60],
        })
    return saida[:MAX_FIXADAS]


def montar(user) -> dict:
    from .models import PaginaInicial
    salva = PaginaInicial.objects.filter(usuario=user).first()
    fixadas = list(salva.fixadas or []) if salva else []
    personalizada = bool(salva and salva.blocos is not None)
    blocos = limpar(user, salva.blocos) if personalizada else padrao(user, fixadas)
    return {'blocos': blocos, 'personalizada': personalizada, 'fixadas': fixadas,
            'disponiveis': disponiveis(user)}


_NAO_MUDA = object()


def salvar(user, blocos=_NAO_MUDA, fixadas=_NAO_MUDA) -> dict:
    """Grava só o que veio: a gaveta manda os blocos, o botão do topo manda as fixadas."""
    from .models import PaginaInicial
    campos = {}
    if blocos is not _NAO_MUDA:
        campos['blocos'] = limpar(user, blocos)
    if fixadas is not _NAO_MUDA:
        campos['fixadas'] = limpar_fixadas(fixadas)
    if campos:
        PaginaInicial.objects.update_or_create(usuario=user, defaults=campos)
    return montar(user)


def restaurar(user) -> dict:
    """Volta à montagem padrão dos grupos; as páginas fixadas continuam."""
    from .models import PaginaInicial
    PaginaInicial.objects.filter(usuario=user).update(blocos=None)
    return montar(user)

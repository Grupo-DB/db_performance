"""
Medição por foto (14/12/2026): a IA olha as fotos de dentro do galpão e SUGERE o desenho (pilhas, cristas,
camadas) nas coordenadas da planta. Não grava nada: a tela põe a sugestão no desenho e a pessoa confere e ajusta.

Mesmo Claude da Conformidade Legal / régua dos tanques (conformidadeLegal.ia: Microsoft Foundry).
Coordenadas da planta: x = largura (0 = muro da linha A→B do contorno), y = comprimento (0 = ponta A).
"""
import base64
import json
import logging
import math

logger = logging.getLogger(__name__)

MAX_FOTOS = 4


class FalhaLeitura(Exception):
    pass


_SISTEMA = """Você estima o estoque de material a granel (calcário moído) dentro de um galpão de uma mineradora,
olhando fotos tiradas lá dentro. Sua resposta vira um desenho de pilhas numa planta, que uma pessoa vai conferir
e ajustar; o volume é calculado depois pelo sistema. Não calcule volume nem toneladas.

Como o desenho funciona (é isso que você devolve):
- "pilha": cone com pico em (x, y) e altura h. Os flancos descem no ângulo de repouso informado.
- "crista": pilha comprida; o topo vai de (x, y) a (x2, y2) na altura h, com os flancos no ângulo de repouso.
  Use para leiras e para material encostado ao longo de um muro (o topo fica a ~1–2 m do muro).
- "camada": área de material com topo plano na altura h, com centro (x, y) e raio r (talude em volta no
  ângulo de repouso). Use para o chão coberto de material baixo.
O sistema corta tudo na cobertura e soma: onde dois objetos se sobrepõem vale o mais alto.

Coordenadas da planta, em metros:
- x atravessa o galpão de muro a muro (0 a LARGURA). x = 0 é o muro à ESQUERDA de quem está na ponta 0 m
  olhando para o fundo; para quem está no fundo olhando para a ponta 0 m, x = 0 fica à DIREITA.
- y corre ao longo do comprimento: 0 na ponta 0 m, COMPRIMENTO no fundo.
Cada foto diz de que ponta foi tirada. Combine as fotos: o mesmo material visto de pontas opostas é UM objeto.

Como estimar alturas e distâncias (use as referências do próprio galpão):
- Cumeeira, beiral (topo dos muros laterais), largura e comprimento informados; pórticos/treliças da cobertura
  repetem-se ao longo do comprimento — conte-os para saber a que distância está cada pilha.
- Compare o topo das pilhas com a altura dos muros e da cobertura logo atrás delas; perspectiva engana:
  o que está longe parece mais baixo.
- Pessoas (~1,7 m), máquinas, portas e varas de referência ajudam na escala.

Regras:
- Descreva só o material que aparece. Partes do galpão que nenhuma foto mostra: não invente material;
  diga em "observacao" que trecho ficou sem foto.
- Prefira poucos objetos grandes e fiéis (tipicamente 2 a 12) a muitos pequenos.
- legivel = false se as fotos não permitem estimar (escuras, tremidas, não são do galpão); pilhas = [] então.
- confianca: "alta" só se as fotos cobrem o galpão todo com referências claras; "media" no caso comum; "baixa"
  quando há trechos sem foto ou a perspectiva é difícil.
- Responda em português, em frases curtas."""

_ESQUEMA = {
    'type': 'object',
    'properties': {
        'legivel': {'type': 'boolean'},
        'pilhas': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'tipo': {'type': 'string', 'enum': ['pilha', 'crista', 'camada']},
                    'x': {'type': 'number'}, 'y': {'type': 'number'},
                    'x2': {'type': 'number', 'description': 'Só na crista: fim do topo (senão repita x).'},
                    'y2': {'type': 'number', 'description': 'Só na crista: fim do topo (senão repita y).'},
                    'altura': {'type': 'number', 'description': 'Altura do topo em metros, a partir do piso.'},
                    'raio': {'type': 'number', 'description': 'Só na camada: raio do topo plano em metros (senão 0).'},
                    'descricao': {'type': 'string', 'description': 'O que é, em poucas palavras (ex.: "pilha grande à direita, perto da porta").'},
                },
                'required': ['tipo', 'x', 'y', 'x2', 'y2', 'altura', 'raio', 'descricao'],
                'additionalProperties': False,
            },
        },
        'confianca': {'type': 'string', 'enum': ['alta', 'media', 'baixa']},
        'observacao': {'type': 'string', 'description': 'Como estimou, trechos sem foto e dúvidas. Até 3 frases.'},
    },
    'required': ['legivel', 'pilhas', 'confianca', 'observacao'],
    'additionalProperties': False,
}


def configurada() -> bool:
    try:
        from conformidadeLegal import ia
    except Exception:  # noqa: BLE001
        return False
    return ia.configurada()


def _contexto(galpao, pontos: list[str]) -> str:
    L, W = float(galpao.comprimento_m), float(galpao.largura_m)
    cob = 'em duas águas (telhado reto subindo dos muros até a cumeeira)' if galpao.cobertura == 'DUAS_AGUAS' else 'em arco'
    linhas = [
        f'Galpão: {galpao.nome} — material: {galpao.material or "calcário"}.',
        f'Medidas internas: LARGURA {W:g} m, COMPRIMENTO {L:g} m; muros laterais (beiral) {float(galpao.altura_beiral_m):g} m; '
        f'cumeeira {float(galpao.altura_cumeeira_m):g} m no meio da largura; cobertura {cob}.',
        f'Ângulo de repouso do material: {float(galpao.angulo_repouso):g}°. Altura máxima possível no meio: '
        f'{float(galpao.altura_cumeeira_m) - float(galpao.folga_teto_m):g} m.',
    ]
    for n, p in enumerate(pontos, 1):
        linhas.append(f'Foto {n}: tirada na ponta 0 m olhando para o fundo (y = {L:g}).' if p == 'INICIO'
                      else f'Foto {n}: tirada no fundo (y = {L:g}) olhando para a ponta 0 m.')
    return '\n'.join(linhas)


def ler_fotos(jpegs: list[bytes], pontos: list[str], galpao) -> dict:
    from conformidadeLegal import ia
    if not ia.configurada():
        raise FalhaLeitura('A medição por foto não está configurada no servidor. Desenhe na planta.')
    conteudo = []
    for n, jpeg in enumerate(jpegs, 1):
        conteudo.append({'type': 'text', 'text': f'Foto {n}:'})
        conteudo.append({'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg',
                                                     'data': base64.standard_b64encode(jpeg).decode()}})
    conteudo.append({'type': 'text', 'text': _contexto(galpao, pontos)})
    try:
        resposta = ia._cliente().messages.create(
            model=ia.modelo(), max_tokens=8000, system=_SISTEMA,
            output_config={'effort': 'high', 'format': {'type': 'json_schema', 'schema': _ESQUEMA}},
            messages=[{'role': 'user', 'content': conteudo}],
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning('galpões IA: falha na chamada: %s', exc)
        raise FalhaLeitura('Não foi possível ler as fotos agora. Tente de novo ou desenhe na planta.') from exc
    if resposta.stop_reason == 'refusal':
        raise FalhaLeitura('As fotos não puderam ser lidas. Desenhe na planta.')
    texto = next((b.text for b in resposta.content if b.type == 'text'), '')
    try:
        dados = json.loads(texto)
    except json.JSONDecodeError as exc:
        raise FalhaLeitura('A leitura voltou fora do formato. Tente de novo.') from exc
    return normalizar(dados, galpao)


def _teto(galpao, x: float) -> float:
    """Altura possível em x (mesma conta da tela, em galpao-calculo.ts)."""
    W, b, c = float(galpao.largura_m), float(galpao.altura_beiral_m), float(galpao.altura_cumeeira_m)
    meia, flecha = W / 2, max(0.0, c - b)
    dx = min(meia, abs(x - meia))
    if flecha <= 0:
        h = b
    elif galpao.cobertura == 'DUAS_AGUAS':
        h = b + flecha * (1 - dx / meia)
    else:
        r = (flecha ** 2 + meia ** 2) / (2 * flecha)
        h = b + math.sqrt(max(0.0, r * r - dx * dx)) - (r - flecha)
    return max(0.0, h - float(galpao.folga_teto_m))


def normalizar(dados: dict, galpao) -> dict:
    """Corta o que a IA devolveu para dentro do galpão e vira operações do desenho (mesmo formato salvo)."""
    W, L = float(galpao.largura_m), float(galpao.comprimento_m)
    cx = lambda v: round(min(W, max(0.0, float(v or 0))), 1)  # noqa: E731
    cy = lambda v: round(min(L, max(0.0, float(v or 0))), 1)  # noqa: E731
    ops, itens = [], []
    legivel = bool(dados.get('legivel'))
    for p in (dados.get('pilhas') or [])[:40] if legivel else []:
        tipo = p.get('tipo')
        if tipo not in ('pilha', 'crista', 'camada'):
            continue
        x, y = cx(p.get('x')), cy(p.get('y'))
        h = round(min(max(0.0, float(p.get('altura') or 0)), _teto(galpao, x)), 1)
        if h < 0.2:
            continue
        op = {'tipo': tipo, 'pontos': [[x, y]], 'altura': h}
        if tipo == 'crista':
            op['pontos'].append([cx(p.get('x2')), cy(p.get('y2'))])
        if tipo == 'camada':
            op['raio'] = round(min(30.0, max(1.0, float(p.get('raio') or 3))), 1)
        ops.append(op)
        itens.append({**op, 'descricao': str(p.get('descricao') or '')[:160]})
    conf = dados.get('confianca')
    return {
        'legivel': legivel and bool(ops),
        'desenho': ops,
        'itens': itens,
        'confianca': conf if conf in ('alta', 'media', 'baixa') else 'baixa',
        'observacao': str(dados.get('observacao') or '').strip()[:600],
    }

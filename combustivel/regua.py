"""
Régua dos tanques (02/12/2026): altura medida na régua → litros, e leitura da altura pela foto.

Arqueação
---------
As tabelas da SoderTecno que a equipe usa (s500.pdf e s10.pdf, uma linha por cm) são o volume de um
cilindro DEITADO de fundo reto, arredondado ao litro:

    V(h) = L · [ R²·acos((R−h)/R) − (R−h)·√(2Rh − h²) ]

* S-500, 10.000 L: Ø 191 cm × 360 cm — bate em todas as linhas conferidas (191 cm = 10.315 L).
* S-10, 30.000 L: Ø 255 cm × 598,7 cm. A tabela diz comprimento 5.967 mm, mas todas as linhas ficam
  0,33% acima disso (os tampos somam volume); com 598,7 cm a conta bate litro a litro (31 linhas
  conferidas, de 1 a 250 cm).

Por isso o tanque guarda diâmetro e comprimento EFETIVO, e não a tabela: a conta reproduz a tabela
e ainda aceita milímetro (a régua tem marcação de mm; a tabela, só cm).

Foto
----
O Claude (mesmo recurso do Foundry da Conformidade Legal / Peças da Oficina) lê a altura da marca
molhada. É só sugestão: quem mede confere o número na tela antes de gravar, e a foto fica guardada
com a medição.
"""
import logging
import math
from decimal import Decimal

logger = logging.getLogger(__name__)


class FalhaLeitura(Exception):
    pass


def litros(diametro_cm, comprimento_cm, altura_cm) -> float:
    """Volume (L) de um cilindro deitado de fundo reto com o líquido a ``altura_cm`` do fundo."""
    d, c, h = float(diametro_cm), float(comprimento_cm), float(altura_cm)
    if d <= 0 or c <= 0:
        raise ValueError('Diâmetro e comprimento precisam ser maiores que zero.')
    h = min(max(h, 0.0), d)
    r = d / 2
    area = r * r * math.acos((r - h) / r) - (r - h) * math.sqrt(max(0.0, 2 * r * h - h * h))
    return area * c / 1000.0


def tem_arqueacao(tanque) -> bool:
    return bool(tanque.diametro_cm and tanque.comprimento_cm)


def litros_do_tanque(tanque, altura_cm) -> float | None:
    if not tem_arqueacao(tanque):
        return None
    return litros(tanque.diametro_cm, tanque.comprimento_cm, altura_cm)


def tabela(tanque) -> list[dict]:
    """Uma linha por cm, como a tabela do fabricante (para conferir na tela)."""
    if not tem_arqueacao(tanque):
        return []
    total = int(math.floor(float(tanque.diametro_cm)))
    return [{'cm': cm, 'litros': round(litros(tanque.diametro_cm, tanque.comprimento_cm, cm))}
            for cm in range(1, total + 1)]


def altura_por_litros(tanque, volume_l) -> float | None:
    """Inversa (bisseção): em que altura a régua deveria marcar para ``volume_l``. Usado para comparar com o SGA."""
    if not tem_arqueacao(tanque) or volume_l is None:
        return None
    d = float(tanque.diametro_cm)
    alvo = float(volume_l)
    lo, hi = 0.0, d
    if alvo <= 0:
        return 0.0
    if alvo >= litros(d, tanque.comprimento_cm, d):
        return d
    for _ in range(50):
        meio = (lo + hi) / 2
        if litros(d, tanque.comprimento_cm, meio) < alvo:
            lo = meio
        else:
            hi = meio
    return round((lo + hi) / 2, 1)


# ── Leitura pela foto ─────────────────────────────────────────────────────────

_SISTEMA = """Você lê réguas de medição (vareta graduada) de tanques de diesel numa mineradora.
A régua é mergulhada até o fundo do tanque e retirada; o diesel deixa a parte de baixo molhada (mais escura,
brilhante ou com cor diferente). A leitura é a marca da régua na LINHA DE MOLHADO (o topo da parte molhada).

Como responder:
- altura_cm: a altura na linha de molhado, em centímetros, com uma casa decimal quando houver marcação de mm.
  Use a numeração impressa na régua; confira lendo os números logo acima e logo abaixo da linha.
- Se a foto mostrar a régua de cabeça para baixo ou de lado, leia mesmo assim, pela sequência dos números.
- legivel = false quando não dá para ver a linha de molhado ou os números perto dela (foto tremida, longe, escura,
  régua cortada). Nesse caso altura_cm = 0 e explique em "motivo" o que fazer (ex.: "aproxime a câmera da marca").
- confianca: "alta" quando os números perto da linha estão nítidos; "media" quando precisou deduzir pela
  sequência; "baixa" quando a linha de molhado é difícil de ver.
- numeros_vistos: os números impressos que você enxergou perto da linha (ex.: [120, 130]).
- Nunca invente: se tiver dúvida entre duas leituras, escolha a mais provável e diga a outra em "motivo".
- Responda em português."""

_ESQUEMA = {
    'type': 'object',
    'properties': {
        'legivel': {'type': 'boolean'},
        'altura_cm': {'type': 'number', 'description': 'Altura na linha de molhado, em cm (0 se ilegível).'},
        'confianca': {'type': 'string', 'enum': ['alta', 'media', 'baixa']},
        'numeros_vistos': {'type': 'array', 'items': {'type': 'number'}},
        'motivo': {'type': 'string', 'description': 'Como leu, dúvida ou o que fazer para refotografar. Uma frase.'},
    },
    'required': ['legivel', 'altura_cm', 'confianca', 'numeros_vistos', 'motivo'],
    'additionalProperties': False,
}


def ia_configurada() -> bool:
    try:
        from conformidadeLegal import ia
    except Exception:  # noqa: BLE001 — app ausente: sem IA, a digitação continua valendo
        return False
    return ia.configurada()


def ler_foto(jpeg: bytes, tanque) -> dict:
    """Foto (JPEG já recodificado pelo FotoSegura) → {legivel, altura_cm, confianca, numeros_vistos, motivo, litros}."""
    import base64
    import json

    from conformidadeLegal import ia
    if not ia.configurada():
        raise FalhaLeitura('A leitura por foto não está configurada no servidor. Digite a altura.')
    altura_max = float(tanque.diametro_cm) if tanque.diametro_cm else None
    contexto = f'Tanque: {tanque.nome} ({tanque.produto_nome}).'
    if altura_max:
        contexto += f' Altura interna do tanque: {altura_max:g} cm — a leitura fica entre 0 e {altura_max:g}.'
    try:
        resposta = ia._cliente().messages.create(
            model=ia.modelo(), max_tokens=1500, system=_SISTEMA,
            output_config={'effort': 'medium', 'format': {'type': 'json_schema', 'schema': _ESQUEMA}},
            messages=[{'role': 'user', 'content': [
                {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg',
                                             'data': base64.standard_b64encode(jpeg).decode()}},
                {'type': 'text', 'text': contexto},
            ]}],
        )
    except Exception as exc:  # noqa: BLE001 — rede/serviço: a tela pede para digitar
        logger.warning('régua IA: falha na chamada: %s', exc)
        raise FalhaLeitura('Não foi possível ler a foto agora. Digite a altura.') from exc
    if resposta.stop_reason == 'refusal':
        raise FalhaLeitura('A foto não pôde ser lida. Digite a altura.')
    texto = next((b.text for b in resposta.content if b.type == 'text'), '')
    try:
        dados = json.loads(texto)
    except json.JSONDecodeError as exc:
        raise FalhaLeitura('A leitura voltou fora do formato. Digite a altura.') from exc
    return normalizar_leitura(dados, tanque)


def normalizar_leitura(dados: dict, tanque) -> dict:
    legivel = bool(dados.get('legivel'))
    altura = float(dados.get('altura_cm') or 0)
    motivo = str(dados.get('motivo') or '').strip()[:300]
    if legivel and tanque.diametro_cm and not (0 < altura <= float(tanque.diametro_cm)):
        # Fora do tanque: leitura impossível (ex.: leu a escala de polegadas).
        motivo = f'A leitura ({altura:g} cm) fica fora da altura do tanque. {motivo}'.strip()
        legivel = False
    if not legivel:
        altura = 0.0
    altura = round(altura, 1)
    litros_l = litros_do_tanque(tanque, altura) if legivel else None
    return {
        'legivel': legivel,
        'altura_cm': altura if legivel else None,
        'confianca': dados.get('confianca') if dados.get('confianca') in ('alta', 'media', 'baixa') else 'baixa',
        'numeros_vistos': [n for n in (dados.get('numeros_vistos') or []) if isinstance(n, (int, float))][:8],
        'motivo': motivo,
        'litros': round(litros_l, 0) if litros_l is not None else None,
    }


def decimal(v) -> Decimal | None:
    return None if v is None else Decimal(str(round(float(v), 2)))

from django.shortcuts import render
import requests
from django.http import JsonResponse
from rest_framework.response import Response
from rest_framework import permissions, viewsets, status as http_status
from .models import Analise, AnaliseEnsaio, AnaliseCalculo
from rest_framework.decorators import action
from .serializer import AnaliseSerializer, AnaliseEnsaioSerializer, AnaliseCalculoSerializer
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from datetime import datetime
from django.utils import timezone
from django.conf import settings
from openai import AzureOpenAI
from openai import APIError
import pandas as pd
from django.db.models import Exists, OuterRef, Q

from controleQualidade.periodo_listagem import filtro_periodo, limite_periodo
from controleQualidade.amostra.derivadas import eh_derivada, sem_derivadas

# Gestão do laboratório. Mesma lista de shared/grupos.ts no frontend; o nome tem de
# bater com o do grupo no admin do Django.
GRUPOS_LAB_GESTAO = ('Admin', 'Master', 'LabGestor')


def e_gestao_laboratorio(user):
    """Usuário é gestão do laboratório? Superusuário entra sempre."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return user.groups.filter(name__in=GRUPOS_LAB_GESTAO).exists()

# URLs e configurações da sua API do Azure OpenAI
AZURE_OPENAI_ENDPOINT = "https://troop-mg863zkh-eastus2.cognitiveservices.azure.com/"
AZURE_OPENAI_DEPLOYMENT = "o4-mini-labDb"
AZURE_OPENAI_API_VERSION = "2024-04-01-preview"

@method_decorator(csrf_exempt, name='dispatch')
class PublicAnaliseViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Analise.objects.all()
    serializer_class = AnaliseSerializer
    authentication_classes = []
    permission_classes = [permissions.AllowAny]


# Campos livres do cadastro da amostra que os Relatórios Dinâmicos filtram por trecho
# (icontains). Chave = nome que vem no payload; valor = campo do model Amostra.
CAMPOS_TEXTO_AMOSTRA = {
    'numero': 'numero',
    'numero_sac': 'numero_sac',
    'numero_lote': 'numero_lote',
    'estado_fisico': 'estado_fisico',
    'cod_db': 'cod_db',
    'periodo_hora': 'periodo_hora',
    'representatividade_lote': 'representatividade_lote',
    'registro_ep': 'registro_ep',
    'registro_produto': 'registro_produto',
    'destino_envio': 'destino_envio',
    'identificacao_complementar': 'identificacao_complementar',
    'complemento': 'complemento',
    'observacoes': 'observacoes',
}

# Datas da amostra: sempre intervalo, com as chaves <nome>_inicio e <nome>_fim.
CAMPOS_DATA_AMOSTRA = {
    'data_entrada': 'data_entrada',
    'data_coleta': 'data_coleta',
    'data_descarte': 'data_descarte',
    'data_envio': 'data_envio',
    'data_recebida': 'data_recebida',
}

# Tudo que filtrar-e-calcular entende. Vai na resposta como `filtros_aceitos` para a
# tela conseguir avisar quando manda um filtro que este servidor ainda não conhece —
# sem isso, um backend desatualizado devolveria a lista inteira como se tivesse
# filtrado.
def _mesmo_ensaio(descricao, nome_procurado):
    """
    Descrição do ensaio bate com o nome procurado? Comparação EXATA (sem caixa/espaços).

    Era `nome.lower() in descricao.lower()`, e o "in" fazia `(Análise) - CaO` capturar
    `(Análise) - CaO Disponível`: o cartão de CaO do dash de qualidade saía com o título
    e os valores do CaO Disponível, e o cálculo composto de CaO (que só é procurado
    depois, no fallback em AnaliseCalculo) nunca chegava a ser consultado. Conferido nas
    946 análises: das oito descrições que o dash procura, `(Análise) - CaO` é a ÚNICA com
    colisão de trecho — as outras sete casam só com elas mesmas, então a troca por
    igualdade não mexe nelas. Mesma armadilha do casamento por nome dos laudos.
    """
    return (descricao or '').strip().lower() == (nome_procurado or '').strip().lower()


FILTROS_SUPORTADOS = sorted(
    ['data_inicio', 'data_fim', 'finalizada_inicio', 'finalizada_fim',
     'aprovada_inicio', 'aprovada_fim', 'finalizada', 'aprovada', 'laudo',
     'usada_laudo', 'estado', 'laboratorio_atual', 'classificacao', 'laboratorio',
     'local_coleta', 'tipo_amostra', 'produto_ids', 'material', 'fornecedor',
     'finalidade', 'tipo_amostragem', 'tipo', 'subtipo', 'periodo_turno', 'reter',
     'com_imagem']
    + list(CAMPOS_TEXTO_AMOSTRA)
    + [f'{c}_preenchimento' for c in CAMPOS_TEXTO_AMOSTRA]
    + [f'{c}_inicio' for c in CAMPOS_DATA_AMOSTRA]
    + [f'{c}_fim' for c in CAMPOS_DATA_AMOSTRA]
)

# Rótulos de tempo da capilaridade (core/utils/capilaridade.ts → TEMPOS_CAPILARIDADE).
_HORAS_TEMPO_CAPILARIDADE = {
    '5min': 0.083, '20min': 0.33, '1h': 1, '2h': 2, '4h': 4,
    '6h': 6, '8h': 8, '22:30h': 22.5, '24h': 24,
}


def _rotulo_encerramento_capilaridade(d):
    """Rótulo do tempo em que o ensaio de capilaridade encerrou ("6h", "22:30h").

    `duracao_ensaio` é o rótulo do tempo do Δmt máximo. Registro antigo sem ele cai na
    última linha de `dados` com Δmt > 0 (linha em branco grava Δmt '').
    """
    d = d or {}
    rotulo = d.get('duracao_ensaio')
    if not rotulo:
        for ponto in reversed(d.get('dados') or []):
            if not isinstance(ponto, dict):
                continue
            try:
                delta = float(str(ponto.get('deltaMt')).replace(',', '.'))
            except (TypeError, ValueError):
                continue
            if delta > 0:
                rotulo = ponto.get('tLabel')
                break
    return str(rotulo).strip() if rotulo else None


def _horas_encerramento_capilaridade(d):
    """O mesmo ponto em horas, para média/mín/máx funcionarem no relatório."""
    return _HORAS_TEMPO_CAPILARIDADE.get(_rotulo_encerramento_capilaridade(d))


# Cálculos especiais de argamassa: cada um é um campo JSON dedicado no modelo Analise
# (preenchido pelos drawers do menu "Ações Argamassa"/"Peneiras" em analise.ts), fora do
# pipeline genérico de Ensaio/CalculoEnsaio. Mapeia campo_especial -> (nome do campo no
# model, extrator do valor a partir do JSON, descrição, unidade).
def _kg_m3(v):
    """Densidade em g/cm³ (≈1,9) → kg/m³ (≈1.900). Valor já em kg/m³ (> 100) passa direto."""
    try:
        x = float(str(v).replace(',', '.')) if v not in (None, '') else None
    except (TypeError, ValueError):
        return None
    if x is None:
        return None
    return round(x * 1000, 1) if x < 100 else x


CAMPOS_ESPECIAIS = {
    'substrato_media': ('substrato', lambda d: (d or {}).get('media'), 'Resist. Pot. Ader. Tração (Substrato)', 'MPa'),
    'superficial_media': ('superficial', lambda d: (d or {}).get('media'), 'Resist. Pot. Ader. Tração (Superfície)', 'MPa'),
    'flexao_media_geral': ('flexao', lambda d: (d or {}).get('media_geral'), 'Resist. Tração na Flexão', 'MPa'),
    'compressao_media_geral': ('compressao', lambda d: (d or {}).get('media_geral'), 'Resist. Compressão', 'MPa'),
    'deslizamento_resultado': ('deslizamento', lambda d: (d or {}).get('resultado'), 'Deslizamento (Colantes)', 'mm'),
    'peneiras_finos': ('peneiras', lambda d: (d or {}).get('finos'), 'Peneiras Secas — % Finos (total)', '%'),
    'tracao_normal_media': ('tracao_normal', lambda d: (d or {}).get('media'), 'Resist. Ader. Tração (Normal)', 'MPa'),
    'tracao_submersa_media': ('tracao_submersa', lambda d: (d or {}).get('media'), 'Resist. Ader. Tração (Submersa)', 'MPa'),
    'tracao_estufa_media': ('tracao_estufa', lambda d: (d or {}).get('media'), 'Resist. Ader. Tração (Estufa)', 'MPa'),
    'tracao_aberto_media': ('tracao_tempo_aberto', lambda d: (d or {}).get('media'), 'Resist. Ader. Tração (Tempo em Aberto)', 'MPa'),
    # 18/12/2026: o Ed sai em MPa (era rotulado GPa; valores na casa de 5.000–9.000). A densidade é a do
    # estado endurecido usada no Ed: gravada em g/cm³ (pMax ~1,9), devolvida em kg/m³ como no laudo.
    'modulo_elasticidade_ed': ('modulo_elasticidade', lambda d: ((d or {}).get('media') or {}).get('ed'), 'Módulo de Elasticidade Dinâmico (Ed)', 'MPa'),
    'modulo_elasticidade_densidade': ('modulo_elasticidade', lambda d: _kg_m3(((d or {}).get('media') or {}).get('pMax')), 'Densidade de Massa (Endurecido)', 'kg/m³'),
    'variacao_dimensional_l1': ('variacao_dimensional', lambda d: ((d or {}).get('l1') or {}).get('media'), 'Variação Dimensional Linear (L1)', '%'),
    'variacao_dimensional_l7': ('variacao_dimensional', lambda d: ((d or {}).get('l7') or {}).get('media'), 'Variação Dimensional Linear (L7)', '%'),
    'variacao_dimensional_l28': ('variacao_dimensional', lambda d: ((d or {}).get('l28') or {}).get('media'), 'Variação Dimensional Linear (L28)', '%'),
    'variacao_massa_m1': ('variacao_massa', lambda d: ((d or {}).get('m1') or {}).get('media'), 'Variação de Massa (M1)', '%'),
    'variacao_massa_m7': ('variacao_massa', lambda d: ((d or {}).get('m7') or {}).get('media'), 'Variação de Massa (M7)', '%'),
    'variacao_massa_m28': ('variacao_massa', lambda d: ((d or {}).get('m28') or {}).get('media'), 'Variação de Massa (M28)', '%'),
    'massa_especifica_media': ('massa_especifica', lambda d: (d or {}).get('media'), 'Massa Específica (Areia/Calcário/Cal)', 'kg/m³'),
    'retencao_agua_resultado': ('retencao_agua', lambda d: (d or {}).get('resultado'), 'Retenção de Água', '%'),
    # Mesma precedência do laudo: o Aw ajustado pelo laboratório vence o calculado.
    'capilaridade_aw': (
        'capilaridade',
        lambda d: (d or {}).get('aw_laboratorio') if (d or {}).get('aw_laboratorio') is not None else (d or {}).get('aw_calculado'),
        'Coef. de Capilaridade (Aw)', 'kg/m²·h^0,5',
    ),
    # Tempo do Δmt máximo ("Duração do ensaio" do laudo), em horas para média/mín/máx
    # funcionarem; o front devolve o rótulo ("6h", "22:30h").
    'capilaridade_encerramento': (
        'capilaridade', lambda d: _horas_encerramento_capilaridade(d),
        'Capilaridade — Encerrado em', 'h',
    ),
}

# Cal Completo: os 15 resultados da planilha DB CAL Plan ficam num único JSON
# (Analise.cal_completo), calculado na tela da análise. Aqui cada chave vira uma
# coluna possível do relatório, na mesma ordem em que aparecem na tela.
CAMPOS_CAL_COMPLETO = [
    ('cao_comb_so4', 'CaO Comb c/ SO4'),
    ('cao_comb_co2', 'CaO Comb c/ CO2'),
    ('h2o_comb', 'H2O Combinado'),
    ('cao_hidratado', 'CaO Hidratado'),
    ('cao_nao_hidratado', 'CaO N/ Hidratado'),
    ('mgo_hidratado', 'MgO Hidratado'),
    ('cao_nao_hidratado_final', 'CaO N/ Hidr Final'),
    ('oxidos_total_nao_hidratados', 'Óx T N/ Hidratados'),
    ('ca', 'Ca Calc Esteq.'),
    ('mg', 'Mg Calc Esteq.'),
    ('oxidos_totais_nao_volumetricos', 'Óx T N/ Vol'),
    ('soma_oxidos', 'Soma Óxidos'),
    ('hidrox_totais', 'Hidr Totais'),
    ('h2o_combinado', 'H2O Comb'),
    ('eq_caco2', 'Eq CaCO2 Resid'),
]

for _chave, _rotulo in CAMPOS_CAL_COMPLETO:
    # default no lambda: sem ele, todas as entradas fechariam sobre a última chave do laço.
    CAMPOS_ESPECIAIS[f'cal_{_chave}'] = (
        'cal_completo',
        lambda d, k=_chave: (d or {}).get(k),
        f'Cal Completo — {_rotulo}',
        '%',
    )

# Capilaridade no encerramento: Raiz t, Média e Δmt da tabela "Resultado por Tempo"
# no tempo em que o ensaio parou (cada análise para num tempo diferente).
# Espelha os itens -23..-25 de shared/campos-especiais.ts.
_PI_PLANILHA = 3.1416  # constante escrita à mão na planilha; é o que faz bater dígito a dígito


def _num(v):
    try:
        return float(str(v).replace(',', '.')) if v not in (None, '') else None
    except (TypeError, ValueError):
        return None


def _delta_mt_capilaridade(d, rotulo):
    for ponto in (d or {}).get('dados') or []:
        if isinstance(ponto, dict) and ponto.get('tLabel') == rotulo:
            delta = _num(ponto.get('deltaMt'))
            # Δmt <= 0 é linha vazia (mesmo critério do cálculo do Aw).
            return delta if delta is not None and delta > 0 else None
    return None


def _media_capilaridade(d, rotulo):
    """Média simples dos CPs ("Média 1") no tempo — core/utils/capilaridade.ts.

    Δmt do CP = (m_t − m_t0)/1000/área, área = 3,1416·r² com r = média dos dois raios.
    Sem dados brutos (`cps`) não há média: o Δmt foi digitado.
    """
    i_tempo = list(_HORAS_TEMPO_CAPILARIDADE).index(rotulo)
    valores = []
    for cp in (d or {}).get('cps') or []:
        if not isinstance(cp, dict):
            continue
        raios = [x / 100 / 2 for x in (_num(cp.get('diametroA')), _num(cp.get('diametroB'))) if x and x > 0]
        massas = cp.get('massas') or []
        massa = _num(massas[i_tempo]) if i_tempo < len(massas) else None
        massa_t0 = _num(cp.get('massaT0'))
        if not raios or not massa or massa <= 0 or not massa_t0 or massa_t0 <= 0:
            continue
        raio = sum(raios) / len(raios)
        valores.append((massa - massa_t0) / 1000 / (_PI_PLANILHA * raio * raio))
    return sum(valores) / len(valores) if valores else None


def _no_encerramento(extrator):
    """Aplica o extrator no tempo do encerramento; sem encerramento, sem valor."""
    def extrair(d):
        rotulo = _rotulo_encerramento_capilaridade(d)
        return extrator(d, rotulo) if rotulo in _HORAS_TEMPO_CAPILARIDADE else None
    return extrair


CAMPOS_ESPECIAIS['capilaridade_raiz_t'] = (
    'capilaridade', _no_encerramento(lambda d, r: _HORAS_TEMPO_CAPILARIDADE[r] ** 0.5),
    'Capilaridade — Raiz t no encerramento', 'h¹/²',
)
CAMPOS_ESPECIAIS['capilaridade_media'] = (
    'capilaridade', _no_encerramento(_media_capilaridade),
    'Capilaridade — Média no encerramento', 'kg/m²',
)
CAMPOS_ESPECIAIS['capilaridade_delta_mt'] = (
    'capilaridade', _no_encerramento(_delta_mt_capilaridade),
    'Capilaridade — Δmt no encerramento', 'kg/m²',
)

_LABEL_METRICA_PENEIRA = {
    'retido': 'Retido',
    'passante': 'Passante',
    'acumulado': 'Acumulado',
    'passante_acumulado': 'Passante Acumulado',
}


def _extrair_valor_peneira(analise, campo_especial, malha, metrica):
    """
    Extrai retido/passante/acumulado/passante_acumulado de uma malha específica das
    peneiras (secas ou úmidas) de uma Analise.

    Peneiras Secas já salvam porcentual_retido/passante/acumulado/passante_acumulado
    prontos por linha (calculados em analise.ts:calcularPercentuaisEAcumulado). Peneiras
    Úmidas só salvam o resultado (% retido) por linha — os demais valores são calculados
    aqui com a mesma fórmula de soma corrida usada pelo frontend para as secas.
    """
    field_name = 'peneiras' if campo_especial == 'peneiras_secas' else 'peneiras_umidas'
    dados = getattr(analise, field_name, None) or {}
    linhas = dados.get('peneiras') or []

    if campo_especial == 'peneiras_secas':
        linha = next((l for l in linhas if l.get('peneira') == malha), None)
        if not linha:
            return None
        chave = {
            'retido': 'porcentual_retido',
            'passante': 'passante',
            'acumulado': 'acumulado',
            'passante_acumulado': 'passante_acumulado',
        }.get(metrica)
        return linha.get(chave) if chave else None

    # peneiras_umidas: soma corrida do 'resultado' (% retido) na ordem salva das linhas
    acumulado = 0.0
    retido_da_malha = None
    for l in linhas:
        r = l.get('resultado')
        if r is None:
            continue
        acumulado += r
        if l.get('peneira') == malha:
            retido_da_malha = r
            break

    if retido_da_malha is None:
        return None
    if metrica == 'retido':
        return retido_da_malha
    if metrica == 'passante':
        return 100 - retido_da_malha
    if metrica == 'acumulado':
        return acumulado
    if metrica == 'passante_acumulado':
        return 100 - acumulado
    return None


@method_decorator(csrf_exempt, name='dispatch')
class AnaliseViewSet(viewsets.ModelViewSet):
    queryset = Analise.objects.all()
    serializer_class = AnaliseSerializer

    @action(detail=False, methods=['post'], url_path='estatisticas-lote')
    def estatisticas_lote(self, request):
        """
        As estatísticas de VÁRIOS ensaios num pedido só.

        O painel de médias do dashboard pede oito (PN, PF, RE, PRNT, Umidade, CO₂,
        CaO, MgO). Com `filtrar-e-calcular` isso eram oito requisições, e cada uma
        refazia o mesmo trabalho: montar a lista de análises do período, carregar
        os `AnaliseEnsaio` e fazer parse do JSON de cada um — oito vezes sobre os
        MESMOS registros, para extrair um ensaio diferente de cada vez.

        Aqui o queryset, a lista e o parse acontecem UMA vez; os alvos são casados
        em memória sobre o resultado já parseado.

        Parâmetros (POST): os mesmos filtros de `filtrar-e-calcular`, mais
          - alvos: lista de {chave, tipo, id?, descricao?, campo?, peneira_malha?,
            peneira_metrica?}, com tipo em 'ensaio' | 'calculo' | 'especial'.

        Resposta: {'resultados': {<chave>: {<mesmo bloco de `estatisticas`>}}}.
        A lista de análises NÃO volta — quem precisa dela usa `filtrar-e-calcular`.
        """
        import json

        data = request.data
        alvos = data.get('alvos') or []
        if not isinstance(alvos, list) or not alvos:
            return Response({'error': "Informe 'alvos' com pelo menos um ensaio."}, status=400)

        qs = self._queryset_analises_filtrado(data)
        analises_excluidas = set(data.get('analises_excluidas', []))

        # Uma passada só pela lista: ids elegíveis e o número da amostra de cada.
        ids_para_calcular = []
        amostra_por_analise = {}
        total = 0
        for analise in qs:
            total += 1
            amostra = analise.amostra
            amostra_por_analise[analise.id] = amostra.numero if amostra else None
            # Duplicata e reanálise são a mesma amostra medida de novo: fora da conta.
            if analise.id in analises_excluidas or eh_derivada(amostra):
                continue
            ids_para_calcular.append(analise.id)

        # ── O parse caro, feito UMA vez ─────────────────────────────────────
        # {analise_id: [lista de ensaios do JSON]}, na ordem em que o
        # filtrar-e-calcular lê (o registro mais novo primeiro, e dentro dele os
        # ensaios de trás para frente).
        ensaios_por_analise = {}
        for ae in (AnaliseEnsaio.objects
                   .filter(analise_id__in=ids_para_calcular)
                   .order_by('analise_id', '-id')):
            if ae.analise_id in ensaios_por_analise:
                continue  # já pegou o registro mais novo desta análise
            try:
                if isinstance(ae.ensaios_utilizados, list):
                    ensaios_json = ae.ensaios_utilizados
                elif isinstance(ae.ensaios_utilizados, str):
                    ensaios_json = json.loads(ae.ensaios_utilizados)
                else:
                    continue
            except (json.JSONDecodeError, TypeError):
                continue
            ensaios_por_analise[ae.analise_id] = list(reversed(ensaios_json))

        # Os campos JSON da própria Analise, carregados só se algum alvo precisar.
        analises_por_id = {}
        if any((a.get('tipo') == 'especial') for a in alvos):
            analises_por_id = {a.id: a for a in Analise.objects.filter(id__in=ids_para_calcular)}

        # Cálculos compostos: um só filtro para todos os alvos do tipo, em vez de
        # um `icontains` por alvo.
        calculos_por_analise = {}
        if any((a.get('tipo') == 'calculo') for a in alvos):
            for ac in (AnaliseCalculo.objects
                       .filter(analise_id__in=ids_para_calcular)
                       .order_by('analise_id', '-id')):
                calculos_por_analise.setdefault(ac.analise_id, []).append(ac)

        resultados = {}
        for alvo in alvos:
            chave = str(alvo.get('chave') or alvo.get('id') or alvo.get('descricao') or '')
            resultados[chave] = self._estatistica_de_alvo(
                alvo, ids_para_calcular, amostra_por_analise,
                ensaios_por_analise, calculos_por_analise, analises_por_id,
            )

        return Response({'total_analises': total, 'resultados': resultados})

    def _estatistica_de_alvo(self, alvo, ids, amostra_por_analise,
                             ensaios_por_analise, calculos_por_analise, analises_por_id):
        """Casa UM alvo contra os dados já carregados. Mesmo formato de `estatisticas`."""
        tipo = alvo.get('tipo')
        valores_por_analise = {}

        if tipo == 'ensaio' or tipo == 'calculo':
            ensaio_id = alvo.get('id')
            descricao = alvo.get('descricao')
            for analise_id in ids:
                for ensaio in ensaios_por_analise.get(analise_id, []):
                    # Cada tipo casa por um critério só. Aceitar os dois deixaria
                    # um ensaio com `descricao` junto casar pelo nome de outro — é
                    # o mesmo engano do `includes` cru que fez CaO herdar a Soma de
                    # Óxidos no laudo.
                    if tipo == 'ensaio':
                        casou = ensaio_id is not None and ensaio.get('id') == int(ensaio_id)
                    else:
                        casou = bool(descricao) and _mesmo_ensaio(ensaio.get('descricao'), descricao)
                    if not casou:
                        continue
                    try:
                        valor_float = float(ensaio.get('valor'))
                    except (ValueError, TypeError):
                        continue
                    valores_por_analise[analise_id] = {
                        'analise_id': analise_id,
                        'amostra_numero': amostra_por_analise.get(analise_id),
                        'valor': valor_float,
                        'ensaio_id': ensaio.get('id'),
                        'ensaio_descricao': ensaio.get('descricao'),
                        'unidade': ensaio.get('unidade', ''),
                        'fonte': 'ensaio',
                    }
                    break

            # Composto que não está em `ensaios_utilizados` cai no AnaliseCalculo,
            # como o fallback do filtrar-e-calcular.
            if tipo == 'calculo' and descricao:
                for analise_id in ids:
                    if analise_id in valores_por_analise:
                        continue
                    for ac in calculos_por_analise.get(analise_id, []):
                        if not ac.calculos or descricao.lower() not in ac.calculos.lower():
                            continue
                        if ac.resultados is None:
                            continue
                        valores_por_analise[analise_id] = {
                            'analise_id': analise_id,
                            'amostra_numero': amostra_por_analise.get(analise_id),
                            'valor': ac.resultados,
                            'ensaio_id': None,
                            'ensaio_descricao': ac.calculos,
                            'unidade': '',
                            'fonte': 'calculo',
                        }
                        break

        elif tipo == 'especial':
            campo = alvo.get('campo')
            malha = alvo.get('peneira_malha')
            metrica = alvo.get('peneira_metrica')
            if campo in ('peneiras_secas', 'peneiras_umidas'):
                descricao_campo = 'Peneiras {} — {} — {}'.format(
                    'Secas' if campo == 'peneiras_secas' else 'Úmidas',
                    malha or '', _LABEL_METRICA_PENEIRA.get(metrica, metrica or ''),
                )
                unidade_campo = '%'
                extrair = lambda a: _extrair_valor_peneira(a, campo, malha, metrica)
            elif campo in CAMPOS_ESPECIAIS:
                nome_campo, extrator, descricao_campo, unidade_campo = CAMPOS_ESPECIAIS[campo]
                extrair = lambda a: extrator(getattr(a, nome_campo, None))
            else:
                extrair = None
                descricao_campo, unidade_campo = alvo.get('descricao', ''), ''

            if extrair:
                for analise_id in ids:
                    analise = analises_por_id.get(analise_id)
                    if not analise:
                        continue
                    valor = extrair(analise)
                    if valor is None:
                        continue
                    try:
                        valor_float = float(valor)
                    except (ValueError, TypeError):
                        continue
                    valores_por_analise[analise_id] = {
                        'analise_id': analise_id,
                        'amostra_numero': amostra_por_analise.get(analise_id),
                        'valor': valor_float,
                        'ensaio_id': None,
                        'ensaio_descricao': descricao_campo,
                        'unidade': unidade_campo,
                        'fonte': 'especial',
                    }

        detalhes = sorted(valores_por_analise.values(), key=lambda x: x['analise_id'])
        valores = [v['valor'] for v in detalhes]
        if not valores:
            return {
                'ensaio_descricao': alvo.get('descricao', ''),
                'unidade': '', 'media': None, 'valor_minimo': None,
                'valor_maximo': None, 'quantidade_medicoes': 0, 'detalhes': [],
            }
        return {
            'ensaio_descricao': detalhes[0]['ensaio_descricao'] or alvo.get('descricao', ''),
            'unidade': detalhes[0]['unidade'],
            'media': sum(valores) / len(valores),
            'valor_minimo': min(valores),
            'valor_maximo': max(valores),
            'quantidade_medicoes': len(valores),
            'detalhes': detalhes,
        }

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)

    def perform_destroy(self, instance):
        # AnaliseEnsaio/AnaliseCalculo apontam para Analise com on_delete=RESTRICT,
        # o que faz o delete padrão falhar (500) quando existem ensaios/cálculos.
        # Apagamos os filhos antes da própria Análise, numa transação.
        # A Amostra é mantida propositalmente (Amostra.ordem é SET_NULL, então
        # a exclusão da OS depois apenas zera o vínculo, sem remover a amostra).
        from django.db import transaction
        with transaction.atomic():
            instance.ensaios.all().delete()
            instance.calculos.all().delete()
            instance.delete()

    @action(detail=False, methods=['post'], url_path='porData')
    def porData(self, request):
        data_inicial = request.data.get('data_inicial')
        data_final = request.data.get('data_final')
        if not data_inicial or not data_final:
            return Response({"error": "Parâmetros 'data_inicial' e 'data_final' são obrigatórios"}, status=http_status.HTTP_400_BAD_REQUEST)
        # Converte para date (YYYY-MM-DD)
        data_inicial = datetime.fromisoformat(data_inicial.replace('Z', '+00:00')).date()
        data_final = datetime.fromisoformat(data_final.replace('Z', '+00:00')).date()
        # Mesmo prefetch da listagem: o boletim diário usa o serializer completo.
        diario = self._queryset_lista(
            data__range=[data_inicial, data_final], finalizada=False,
        )
        serializer = self.get_serializer(diario, many=True)
        return Response(serializer.data, status=http_status.HTTP_200_OK
    )

    # Relações que o AnaliseSerializer percorre para CADA análise. Sem isto a listagem
    # fazia ~19 queries por análise (~6.200 para as 320 fechadas) e o TTFB ficava em ~5 s.
    # A lista cobre a árvore inteira: amostra -> ordem -> planos -> ensaios/cálculos ->
    # variáveis, mais o ramo da ordem expressa e as tabelas intermediárias.
    _RELACOES_LISTA = (
        'amostra',
        'amostra__ordem',
        'amostra__produto_amostra',
        'amostra__expressa',
        # A original da duplicata/reanálise: o AmostraSerializer resume as duas pontas
        # da família (amostra_origem_detalhes / derivadas_detalhes) em toda linha.
        'amostra__amostra_origem',
    )
    _RELACOES_LISTA_M2M = (
        'ensaios',
        'calculos',
        'amostra__imagens',
        # Sem isto `derivadas.all()` do serializer vira uma query POR LINHA — era
        # exatamente esse padrão que fazia a listagem custar ~6.200 queries.
        'amostra__derivadas',
        # plano da ordem: o serializer expande ensaios e cálculos de cada plano
        'amostra__ordem__plano_analise',
        'amostra__ordem__plano_analise__ensaios__tipo_ensaio',
        'amostra__ordem__plano_analise__ensaios__variavel',
        'amostra__ordem__plano_analise__calculos_ensaio__ensaios__tipo_ensaio',
        'amostra__ordem__plano_analise__calculos_ensaio__ensaios__variavel',
        # ordem expressa: M2M cru (vem como lista de ids em fields='__all__') e as
        # tabelas intermediárias, que o serializer expande com EnsaioSerializer
        'amostra__expressa__ensaios',
        'amostra__expressa__calculos_ensaio',
        'amostra__expressa__ensaios_intermediarios__ensaio__tipo_ensaio',
        'amostra__expressa__ensaios_intermediarios__ensaio__variavel',
        'amostra__expressa__calculos_intermediarios__calculo__ensaios__tipo_ensaio',
        'amostra__expressa__calculos_intermediarios__calculo__ensaios__variavel',
    )

    def _queryset_lista(self, request=None, **filtros):
        """
        Listagem com as relações pré-carregadas e, se pedido, recortada por período.

        O recorte (`?dias=90` / `?desde=AAAA-MM-DD`, ver
        controleQualidade/periodo_listagem) existe porque `fechadas/` são ~4,2 MB: a
        tela de OS Encerradas abre nos últimos 90 dias e não precisa da base inteira.
        Sem o parâmetro nada muda — é o "Todas as datas" da tela e o que os outros
        consumidores (boletim diário, poller de rompimento) continuam recebendo.

        `-id` fixa a ordem mais nova primeiro; sem `order_by` o MySQL devolvia em ordem
        de chave, e a tela dependia de ordenar no navegador.
        """
        periodo = filtro_periodo(limite_periodo(request), 'amostra__') if request else Q()
        return (Analise.objects
                .filter(**filtros)
                .filter(periodo)
                .select_related(*self._RELACOES_LISTA)
                .prefetch_related(*self._RELACOES_LISTA_M2M)
                .order_by('-id'))

    @action(detail=True, methods=['get'], url_path='familia')
    def familia(self, request, pk=None):
        """Análises das duplicatas/reanálises da mesma amostra desta análise.

        É o que o laudo usa para oferecer os dois valores lado a lado: a amostra
        original e as derivadas dela (`Amostra.amostra_origem`) formam uma
        família, e o laboratório escolhe, ensaio a ensaio, qual resultado vai ao
        documento. O número impresso continua sendo o da ORIGINAL — a derivada
        entra com o valor, não com a identidade.

        Devolve todas as análises da família MENOS a desta chamada, com o mesmo
        serializer da listagem (é dele que saem `ultimo_ensaio` e
        `ultimo_calculo`, que é onde o laudo lê os resultados).

        A família é montada a partir do TRONCO: partindo de uma derivada, entram
        a original e as irmãs; partindo da original, as derivadas.
        """
        analise = self.get_object()
        amostra = analise.amostra
        if amostra is None:
            return Response([])

        tronco = amostra.amostra_origem or amostra
        familia = [tronco.id] + list(
            tronco.derivadas.values_list('id', flat=True))

        analises = (self._queryset_lista()
                    .filter(amostra_id__in=familia)
                    .exclude(pk=analise.pk))
        return Response(self.get_serializer(analises, many=True).data)

    @action(detail=False, methods=['get'], url_path='abertas')
    def abertas(self, request):
        analises = self._queryset_lista(request, finalizada=0)
        serializer = self.get_serializer(analises, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='fechadas')
    def fechadas(self, request):
        analises = self._queryset_lista(request, finalizada=1)
        serializer = self.get_serializer(analises, many=True)
        return Response(serializer.data)
    
 
    # Ensaios específicos (argamassa e colantes) gravados em JSON na própria análise. Só estes
    # campos podem ser pedidos: o nome vira lookup do ORM.
    CAMPOS_HISTORICO_ESPECIFICO = (
        'substrato', 'superficial', 'flexao', 'compressao', 'variacao_dimensional', 'variacao_massa',
        'modulo_elasticidade', 'capilaridade', 'retencao_agua', 'tracao_normal', 'tracao_submersa',
        'tracao_estufa', 'tracao_tempo_aberto', 'deslizamento',
    )

    @action(detail=False, methods=['get'], url_path='historico-especifico', permission_classes=[permissions.IsAuthenticated])
    def historico_especifico(self, request):
        """
        Últimas análises com um ensaio específico preenchido (23/10/2026), para o histórico da tela de
        análise. Devolve o JSON cru de cada uma: quem resume (média, MPa, %) é o front, com as mesmas
        regras dos modais. Filtros opcionais: material, produto (id), excluir (id da análise aberta).
        `campos` aceita vários separados por vírgula (flexão e compressão vêm juntas).
        """
        campos = [c.strip() for c in (request.query_params.get('campos') or '').split(',') if c.strip()]
        if not campos or any(c not in self.CAMPOS_HISTORICO_ESPECIFICO for c in campos):
            return Response({'detail': 'Informe campos válidos: ' + ', '.join(self.CAMPOS_HISTORICO_ESPECIFICO)}, status=400)
        try:
            limite = max(1, min(int(request.query_params.get('limite', 20)), 60))
        except ValueError:
            limite = 20

        filtro_preenchido = Q()
        for c in campos:
            filtro_preenchido |= Q(**{f'{c}__isnull': False})
        qs = Analise.objects.filter(filtro_preenchido).select_related('amostra', 'amostra__produto_amostra')
        material = (request.query_params.get('material') or '').strip()
        if material:
            qs = qs.filter(amostra__material__iexact=material)
        produto = request.query_params.get('produto')
        if produto and str(produto).isdigit():
            qs = qs.filter(amostra__produto_amostra_id=int(produto))
        excluir = request.query_params.get('excluir')
        if excluir and str(excluir).isdigit():
            qs = qs.exclude(id=int(excluir))
        qs = qs.order_by('-amostra__data_entrada', '-id')

        vazio = (None, {}, [], '')
        saida = []
        # JSON "vazio" ({} ou lista vazia) passa no isnull=False: descarta aqui, lendo um pouco a mais.
        for a in qs.only('id', 'data', *campos, 'amostra__numero', 'amostra__material', 'amostra__data_entrada',
                         'amostra__produto_amostra__id', 'amostra__produto_amostra__nome')[:limite * 3]:
            valores = {c: getattr(a, c) for c in campos}
            if all(v in vazio for v in valores.values()):
                continue
            am = a.amostra
            prod = am.produto_amostra if am else None
            saida.append({
                'analise_id': a.id,
                'data': a.data,
                'data_entrada': am.data_entrada if am else None,
                'amostra_numero': am.numero if am else None,
                'material': am.material if am else None,
                'produto_id': prod.id if prod else None,
                'produto': prod.nome if prod else None,
                **valores,
            })
            if len(saida) >= limite:
                break
        return Response(saida)

    @csrf_exempt
    @action(detail=False, methods=['post'], url_path='resultados-anteriores')
    def resultados_anteriores(self, request):
        """
        Busca resultados anteriores de análises com o mesmo cálculo e ensaios,
        retornando apenas uma ocorrência por análise (últimas 20 análises).
        """
        if request.method == 'POST':
            data = request.data
            calculo_descricao = data.get('calculo')
            ensaio_ids = data.get('ensaioIds', [])
            ensaio_nome = data.get('ensaio_nome', None)
            limit = int(data.get('limit', 20))
            # Recorte "Por produto" do histórico (06/11/2026): só amostras do mesmo produto.
            # Filtrar aqui, e não na tela, porque o limite de N análises vale depois do recorte.
            produto_id = data.get('produto')
            excluir_id = data.get('excluir')

            if not calculo_descricao and not ensaio_ids and not ensaio_nome:
                return Response({
                    "error": "Parâmetros 'calculo', 'ensaioIds' ou 'ensaio_nome' são obrigatórios"
                }, status=400)

            try:
                from django.db.models import Q
                from .models import AnaliseCalculo, AnaliseEnsaio
                import json

                # Converter IDs para inteiros se existirem
                if ensaio_ids:
                    ensaio_ids = [int(id) for id in ensaio_ids]

                # Inicializar queryset
                analises_filtradas = Analise.objects.select_related('amostra__produto_amostra')
                if produto_id:
                    analises_filtradas = analises_filtradas.filter(amostra__produto_amostra_id=int(produto_id))
                if excluir_id:
                    analises_filtradas = analises_filtradas.exclude(id=int(excluir_id))

                # Filtrar por cálculo se fornecido
                if calculo_descricao:
                    analise_ids_com_calculo = AnaliseCalculo.objects.filter(
                        calculos=calculo_descricao
                    ).values_list('analise_id', flat=True)
                    analises_filtradas = analises_filtradas.filter(id__in=analise_ids_com_calculo)

                # Filtrar por ensaios se fornecido
                if ensaio_ids or ensaio_nome:
                    filtros_ensaio = Q()
                    
                    if ensaio_ids:
                        for ensaio_id in ensaio_ids:
                            filtros_ensaio |= Q(ensaios_utilizados__icontains=f'"id": {ensaio_id}')
                    
                    if ensaio_nome:
                        filtros_ensaio |= Q(ensaios_utilizados__icontains=f'"descricao": "{ensaio_nome}"')
                    
                    analises_com_ensaios = AnaliseEnsaio.objects.filter(filtros_ensaio).values_list('analise_id', flat=True)
                    analises_filtradas = analises_filtradas.filter(id__in=analises_com_ensaios)

                # Aplicar distinct, ordenação e limite
                analises_filtradas = analises_filtradas.distinct().order_by('-id')[:limit]
                resultados = []
                analises_processadas = set()  # Para evitar duplicatas

                for analise in analises_filtradas:
                    if analise.id in analises_processadas:
                        continue
                    
                    analises_processadas.add(analise.id)
                    
                    # Dados básicos da análise
                    analise_data = {
                        'analise_id': analise.id,
                        'amostra_numero': analise.amostra.numero if analise.amostra else None,
                        'produto': (analise.amostra.produto_amostra.nome
                                    if analise.amostra and analise.amostra.produto_amostra else None),
                        'material': analise.amostra.material if analise.amostra else None,
                        'data_analise': analise.data if hasattr(analise, 'data') else None,
                        'responsavel': None,
                        'digitador': None,
                    }

                    # Flag para saber se já encontrou um resultado para esta análise
                    resultado_encontrado = False

                    # Buscar resultado do cálculo se fornecido (MAIS RECENTE)
                    if calculo_descricao and not resultado_encontrado:
                        calculo_analise = AnaliseCalculo.objects.filter(
                            analise_id=analise.id,
                            calculos=calculo_descricao
                        ).order_by('-id').first()  # ← MAIS RECENTE
                        
                        if calculo_analise:
                            resultados.append({
                                **analise_data,
                                'tipo': 'CALCULO',
                                'resultado_calculo': calculo_analise.resultados,
                                'ensaio_id': None,
                                'ensaio_descricao': None,
                                'valor_ensaio': None,
                                'ensaio_responsavel': None,
                                'ensaio_digitador': None
                            })
                            resultado_encontrado = True

                    # Buscar ensaios se não encontrou cálculo ou se não tem cálculo (MAIS RECENTE)
                    if (ensaio_ids or ensaio_nome) and not resultado_encontrado:
                        filtros_ensaio = Q()
                        
                        if ensaio_ids:
                            for ensaio_id in ensaio_ids:
                                filtros_ensaio |= Q(ensaios_utilizados__icontains=f'"id": {ensaio_id}')
                        
                        if ensaio_nome:
                            filtros_ensaio |= Q(ensaios_utilizados__icontains=f'"descricao": "{ensaio_nome}"')
                        
                        # Buscar o MAIS RECENTE ensaio que corresponde
                        ensaio_encontrado = AnaliseEnsaio.objects.filter(
                            analise_id=analise.id
                        ).filter(filtros_ensaio).order_by('-id').first()  # ← MAIS RECENTE
                        
                        if ensaio_encontrado:
                            try:
                                # Processar JSON dos ensaios
                                if isinstance(ensaio_encontrado.ensaios_utilizados, list):
                                    ensaios_json = ensaio_encontrado.ensaios_utilizados
                                elif isinstance(ensaio_encontrado.ensaios_utilizados, str):
                                    ensaios_json = json.loads(ensaio_encontrado.ensaios_utilizados)
                                else:
                                    continue
                                
                                # Encontrar o ÚLTIMO ensaio que corresponde aos critérios (mais recente na lista)
                                ensaio_match = None
                                for ensaio in reversed(ensaios_json):  # ← REVERSO PARA PEGAR O MAIS RECENTE
                                    match_found = False
                                    
                                    # Verificar se corresponde aos critérios (usar OR, não AND)
                                    if ensaio_ids and ensaio.get('id') in ensaio_ids:
                                        match_found = True
                                    elif ensaio_nome and _mesmo_ensaio(ensaio.get('descricao'), ensaio_nome):
                                        match_found = True
                                    
                                    if match_found:
                                        ensaio_match = ensaio
                                        break  # Pega o primeiro (que é o mais recente devido ao reversed)
                                
                                if ensaio_match:
                                    resultados.append({
                                        **analise_data,
                                        'tipo': 'ENSAIO',
                                        'resultado_calculo': None,
                                        'ensaio_id': ensaio_match.get('id'),
                                        'ensaio_descricao': ensaio_match.get('descricao'),
                                        'valor_ensaio': ensaio_match.get('valor'),
                                        'ensaio_responsavel': ensaio_match.get('responsavel'),
                                        'ensaio_digitador': ensaio_match.get('digitador'),
                                        'ensaio_tecnica': ensaio_match.get('tecnica'),
                                        'ensaio_funcao': ensaio_match.get('funcao'),
                                    })
                                    resultado_encontrado = True
                                            
                            except (json.JSONDecodeError, TypeError) as e:
                                print(f"❌ Erro ao processar JSON: {e}")
                                continue

                    # Se não encontrou nenhum resultado, mas a análise passou pelos filtros, adicionar um registro básico
                    if not resultado_encontrado:
                        resultados.append({
                            **analise_data,
                            'tipo': 'ANALISE',
                            'resultado_calculo': None,
                            'ensaio_id': None,
                            'ensaio_descricao': None,
                            'valor_ensaio': None,
                            'ensaio_responsavel': None,
                            'ensaio_digitador': None
                        })

                return Response(resultados, status=200)

            except ValueError as e:
                print(f"❌ Erro de valor: {e}")
                return Response({
                    "error": "IDs dos ensaios devem ser números inteiros"
                }, status=400)
            except Exception as e:
                print(f"❌ Erro geral: {e}")
                import traceback
                traceback.print_exc()
                return Response({
                    "error": f"Erro interno do servidor: {str(e)}"
                }, status=500)

        return Response({
            "error": "Método não permitido. Use POST."
        }, status=405)

    @action(detail=True, methods=['post'])
    def update_finalizada(self, request, pk=None):
        try:
            analise = self.get_object()
            analise.finalizada = True
            analise.finalizada_at = timezone.now()
            analise.save()
            return Response({"status": "Análise finalizada com sucesso."}, status=200)
        except Analise.DoesNotExist:
            return Response({"error": "Análise não encontrada."}, status=404)
        
    @action(detail=True, methods=['post'])
    def update_aberta(self, request, pk=None):
        """
        Reabre a análise (volta para as OS em andamento).

        Enquanto a OS está apenas finalizada, reabrir é correção de bancada e qualquer
        usuário do laboratório faz. Depois de APROVADA o resultado já valeu como
        liberado, então voltar atrás é ato de gestão: só Admin / Master / LabGestor
        (regra do usuário, 19/08/2026 — a tela repete a regra em `podeReabrir`, mas
        quem barra é aqui).
        """
        try:
            analise = self.get_object()
            if analise.aprovada and not e_gestao_laboratorio(request.user):
                return Response(
                    {"error": "OS aprovada só pode ser reaberta por um usuário do grupo LabGestor."},
                    status=http_status.HTTP_403_FORBIDDEN,
                )
            analise.finalizada = False
            analise.finalizada_at = None
            # Reabrir MANTÉM a situação: aprovação (com a data) e laudo continuam
            # gravados, e ao finalizar de novo a OS volta aprovada / no laudo como
            # estava. Pedido do usuário em 16/10/2026 — até então reabrir cancelava a
            # aprovação e a OS corrigida tinha de ser aprovada outra vez.
            analise.save()
            return Response({
                "status": "Análise reaberta com sucesso.",
                # O toast do front diz que a situação foi preservada.
                "situacao_mantida": {"aprovada": bool(analise.aprovada), "laudo": bool(analise.laudo)},
                "aprovacao_cancelada": False,
            }, status=200)
        except Analise.DoesNotExist:
            return Response({"error": "Análise não encontrada."}, status=404)

    @action(detail=True, methods=['post'])
    def update_laudo(self, request, pk=None):
        try:
            analise = self.get_object()
            analise.laudo = True
            analise.save()
            return Response({"status": "Análise marcada para laudo com sucesso."}, status=200)
        except Analise.DoesNotExist:
            return Response({"error": "Análise não encontrada."}, status=404)

    @action(detail=True, methods=['post'])
    def update_aprovada(self, request, pk=None):
        try:
            analise = self.get_object()
            analise.aprovada = True
            analise.aprovada_at = timezone.now()
            analise.save()
            return Response({"status": "Análise aprovada com sucesso."}, status=200)
        except Analise.DoesNotExist:
            return Response({"error": "Análise não encontrada."}, status=404)
        
    @action(detail=True, methods=['post'], url_path='remover_ensaio')
    def remover_ensaio(self, request, pk=None):
        analise = self.get_object()
        instance_key = request.data.get('instance_key')
        if not instance_key:
            return Response({"error": "instance_key é obrigatório."}, status=400)
        excluded = list(analise.excluded_ensaios or [])
        if instance_key not in excluded:
            excluded.append(instance_key)
        analise.excluded_ensaios = excluded
        analise.save(update_fields=['excluded_ensaios'])
        return Response({"status": "Ensaio removido.", "excluded_ensaios": excluded})

    @action(detail=True, methods=['post'], url_path='remover_calculo')
    def remover_calculo(self, request, pk=None):
        analise = self.get_object()
        instance_key = request.data.get('instance_key')
        if not instance_key:
            return Response({"error": "instance_key é obrigatório."}, status=400)
        excluded = list(analise.excluded_calculos or [])
        if instance_key not in excluded:
            excluded.append(instance_key)
        analise.excluded_calculos = excluded
        analise.save(update_fields=['excluded_calculos'])
        return Response({"status": "Cálculo removido.", "excluded_calculos": excluded})

    @action(detail=False, methods=['get'], url_path='calcs')
    def calcs(self, request):
        # 04/12/2026: serializava TODAS as análises num DataFrame que ninguém usava (~44 s em
        # produção). As contagens abaixo sempre vieram do banco.
        total_aprovadas = Analise.objects.filter(aprovada=True).count()
        total_abertas = Analise.objects.filter(finalizada=False).count()
        total_laudos = Analise.objects.filter(laudo=True).count()

        total_status = {
            'Total Aprovadas': total_aprovadas,
            'Total Abertas': total_abertas,
            'Total Laudos': total_laudos
        }

        response_data = {
            'total_aprovadas': total_aprovadas,
            'total_abertas': total_abertas,
            'total_laudos': total_laudos,
            'total_status': total_status
        }
        return JsonResponse(response_data, safe=False)

    def _queryset_analises_filtrado(self, data):
        """
        Constrói o queryset de Analise a partir dos mesmos filtros aceitos por
        filtrar-e-calcular. Extraído para ser reaproveitado também por
        curva-granulometrica.
        """
        from django.db.models import Q
        from datetime import datetime as _dt, timedelta as _td

        qs = Analise.objects.select_related('amostra', 'amostra__produto_amostra')

        # Datas da análise
        data_inicio = data.get('data_inicio')
        data_fim = data.get('data_fim')
        if data_inicio:
            qs = qs.filter(data__gte=data_inicio)
        if data_fim:
            # soma 1 dia para incluir registros de qualquer hora do dia_fim
            fim_dt = _dt.strptime(data_fim, '%Y-%m-%d') + _td(days=1)
            qs = qs.filter(data__lt=fim_dt)

        # Datas de finalização
        finalizada_inicio = data.get('finalizada_inicio')
        finalizada_fim = data.get('finalizada_fim')
        if finalizada_inicio:
            qs = qs.filter(finalizada_at__gte=finalizada_inicio)
        if finalizada_fim:
            qs = qs.filter(finalizada_at__lte=finalizada_fim)

        # Datas de aprovação
        aprovada_inicio = data.get('aprovada_inicio')
        aprovada_fim = data.get('aprovada_fim')
        if aprovada_inicio:
            qs = qs.filter(aprovada_at__gte=aprovada_inicio)
        if aprovada_fim:
            qs = qs.filter(aprovada_at__lte=aprovada_fim)

        # Booleanos
        for campo_bool in ('finalizada', 'aprovada', 'laudo', 'usada_laudo'):
            valor = data.get(campo_bool)
            if valor is not None:
                qs = qs.filter(**{campo_bool: valor})

        # estado
        estado = data.get('estado')
        if estado:
            if isinstance(estado, list):
                qs = qs.filter(estado__in=estado)
            else:
                qs = qs.filter(estado__icontains=estado)

        # laboratorio_atual
        laboratorio_atual = data.get('laboratorio_atual')
        if laboratorio_atual:
            if isinstance(laboratorio_atual, list):
                q = Q()
                for lab in laboratorio_atual:
                    q |= Q(laboratorio_atual__icontains=lab)
                qs = qs.filter(q)
            else:
                qs = qs.filter(laboratorio_atual__icontains=laboratorio_atual)

        # classificacao
        classificacao = data.get('classificacao')
        if classificacao:
            qs = qs.filter(classificacao__icontains=classificacao)

        # Filtros via Amostra
        # Escolha em lista (multiselect) casa por IGUALDADE; texto digitado continua
        # casando por trecho. Era `icontains` nos dois casos, e aí escolher o material
        # 'Cal' trazia junto os 428 'Calcário' (215 viravam 643), 'Fábrica I' trazia
        # 'Fábrica II' e 'Fábrica III' (159 viravam 393) e o fornecedor 'DB' trazia
        # 'DB ATM'. As opções da tela saem dos valores que existem na base, então o que
        # ela manda é sempre o texto inteiro — `__in` é o casamento certo, e é o que
        # tipo_amostra/finalidade/tipo/subtipo já faziam.
        laboratorio = data.get('laboratorio')
        if laboratorio:
            if isinstance(laboratorio, list):
                qs = qs.filter(amostra__laboratorio__in=laboratorio)
            else:
                qs = qs.filter(amostra__laboratorio__icontains=laboratorio)

        local_coleta = data.get('local_coleta')
        if local_coleta:
            if isinstance(local_coleta, list):
                qs = qs.filter(amostra__local_coleta__in=local_coleta)
            else:
                qs = qs.filter(amostra__local_coleta__icontains=local_coleta)

        tipo_amostra = data.get('tipo_amostra')
        if tipo_amostra:
            if isinstance(tipo_amostra, list):
                qs = qs.filter(amostra__tipo_amostra__in=tipo_amostra)
            else:
                qs = qs.filter(amostra__tipo_amostra__icontains=tipo_amostra)

        produto_ids = data.get('produto_ids')
        if produto_ids:
            qs = qs.filter(amostra__produto_amostra_id__in=produto_ids)

        material = data.get('material')
        if material:
            if isinstance(material, list):
                qs = qs.filter(amostra__material__in=material)
            else:
                qs = qs.filter(amostra__material__icontains=material)

        fornecedor = data.get('fornecedor')
        if fornecedor:
            if isinstance(fornecedor, list):
                qs = qs.filter(amostra__fornecedor__in=fornecedor)
            else:
                qs = qs.filter(amostra__fornecedor__icontains=fornecedor)

        finalidade = data.get('finalidade')
        if finalidade:
            if isinstance(finalidade, list):
                qs = qs.filter(amostra__finalidade__in=finalidade)
            else:
                qs = qs.filter(amostra__finalidade__icontains=finalidade)

        # Tipo de amostragem (Media / Pontual): é como a amostra foi colhida, e separa
        # o acompanhamento de rotina do ponto isolado.
        tipo_amostragem = data.get('tipo_amostragem')
        if tipo_amostragem:
            if isinstance(tipo_amostragem, list):
                qs = qs.filter(amostra__tipo_amostragem__in=tipo_amostragem)
            else:
                qs = qs.filter(amostra__tipo_amostragem__icontains=tipo_amostragem)

        tipo = data.get('tipo')
        if tipo:
            if isinstance(tipo, list):
                qs = qs.filter(amostra__produto_amostra__tipo__in=tipo)
            else:
                qs = qs.filter(amostra__produto_amostra__tipo__icontains=tipo)

        subtipo = data.get('subtipo')
        if subtipo:
            if isinstance(subtipo, list):
                qs = qs.filter(amostra__produto_amostra__subtipo__in=subtipo)
            else:
                qs = qs.filter(amostra__produto_amostra__subtipo__icontains=subtipo)

        # ── Demais campos do cadastro da amostra ────────────────────────────
        # Os Relatórios Dinâmicos espelham a tela de cadastro: todo campo que o
        # laboratório preenche na amostra é filtrável aqui, na mesma ordem.
        # Texto casa por trecho (lista = qualquer um dos trechos).
        for chave, campo in CAMPOS_TEXTO_AMOSTRA.items():
            valor = data.get(chave)
            if not valor:
                continue
            if isinstance(valor, list):
                q = Q()
                for v in valor:
                    q |= Q(**{f'amostra__{campo}__icontains': v})
                qs = qs.filter(q)
            else:
                qs = qs.filter(**{f'amostra__{campo}__icontains': valor})

        # Preenchimento do campo, independente do que ele contém: `<chave>_preenchimento`
        # vale 'preenchido' (só quem tem algo escrito) ou 'vazio' (só quem não tem).
        # Existe porque procurar por trecho exige adivinhar o trecho — quem quer "as
        # análises que TÊM observação" não tem o que digitar. Casado com o seletor ao
        # lado de cada campo de texto nos Relatórios Dinâmicos.
        for chave, campo in CAMPOS_TEXTO_AMOSTRA.items():
            modo = data.get(f'{chave}_preenchimento')
            if modo not in ('preenchido', 'vazio'):
                continue
            # NULL e '' são a mesma coisa para quem preenche a ficha. Só-espaço não
            # aparece em nenhum dos três campos hoje (conferido nas 946 análises), por
            # isso não entra um regex aqui.
            sem_conteudo = (
                Q(**{f'amostra__{campo}__isnull': True})
                | Q(**{f'amostra__{campo}__exact': ''})
            )
            qs = qs.filter(sem_conteudo) if modo == 'vazio' else qs.exclude(sem_conteudo)

        # Datas da amostra, sempre como intervalo <chave>_inicio / <chave>_fim.
        for chave, campo in CAMPOS_DATA_AMOSTRA.items():
            inicio = data.get(f'{chave}_inicio')
            fim = data.get(f'{chave}_fim')
            if inicio:
                qs = qs.filter(**{f'amostra__{campo}__gte': inicio})
            if fim:
                qs = qs.filter(**{f'amostra__{campo}__lte': fim})

        # Periodicidade: o cadastro gravou ora o id da opção ('0'..'4'), ora o nome
        # ('Diário'…). Casamento exato contra a lista que a tela manda — ela envia os
        # dois formatos de cada opção escolhida — para '0' não pegar '10'.
        periodo_turno = data.get('periodo_turno')
        if periodo_turno:
            if isinstance(periodo_turno, list):
                qs = qs.filter(amostra__periodo_turno__in=[str(p) for p in periodo_turno])
            else:
                qs = qs.filter(amostra__periodo_turno=str(periodo_turno))

        # reter é booleano: só filtra quando veio explicitamente true/false.
        reter = data.get('reter')
        if reter is not None:
            qs = qs.filter(amostra__reter=reter)

        # com_imagem: true = a amostra tem foto anexada, false = não tem. Exists em
        # vez de join para a análise não repetir uma vez por imagem.
        com_imagem = data.get('com_imagem')
        if com_imagem is not None:
            from controleQualidade.amostra.models import AmostraImagem
            tem_imagem = Exists(AmostraImagem.objects.filter(amostra_id=OuterRef('amostra_id')))
            qs = qs.filter(tem_imagem) if com_imagem else qs.exclude(tem_imagem)

        return qs.order_by('-id')

    @action(detail=False, methods=['post'], url_path='curva-granulometrica')
    def curva_granulometrica(self, request):
        """
        Retorna, para cada análise filtrada, os pontos da curva granulométrica
        (malha -> % passante acumulado) de Peneiras Secas ou Úmidas — usado pelo
        gráfico de curva granulométrica dos Relatórios Dinâmicos.

        Parâmetros (POST): os mesmos filtros de filtrar-e-calcular, mais:
          - tipo_peneira: 'secas' | 'umidas' (obrigatório)
          - analises_ids: lista opcional de IDs de Analise para restringir o resultado
            (evita plotar uma curva por análise quando o filtro retorna muitas)
          - malhas: lista opcional de malhas (rótulo do catálogo) para restringir os
            pontos retornados a essas malhas específicas

        Resposta: { "curvas": [ { analise_id, amostra_numero, data, pontos: [
          { malha, retido, passante, acumulado, passante_acumulado } ] } ] }
        Peneiras Secas já salvam os 4 valores prontos por linha. Peneiras Úmidas só
        salvam o resultado (% retido) por linha — os demais são calculados aqui por
        soma corrida, mesma fórmula usada em campo_especial='peneiras_umidas'.
        """
        data = request.data
        tipo_peneira = data.get('tipo_peneira')
        if tipo_peneira not in ('secas', 'umidas'):
            return Response({'detail': "tipo_peneira deve ser 'secas' ou 'umidas'."}, status=http_status.HTTP_400_BAD_REQUEST)

        qs = self._queryset_analises_filtrado(data)
        analises_ids = data.get('analises_ids')
        if analises_ids:
            qs = qs.filter(id__in=analises_ids)

        malhas_filtro = data.get('malhas')
        malhas_filtro_set = set(malhas_filtro) if malhas_filtro else None

        field_name = 'peneiras' if tipo_peneira == 'secas' else 'peneiras_umidas'
        curvas = []
        for analise in qs:
            dados = getattr(analise, field_name, None) or {}
            linhas = dados.get('peneiras') or []
            pontos = []
            if tipo_peneira == 'secas':
                for linha in linhas:
                    malha = linha.get('peneira')
                    passante_acumulado = linha.get('passante_acumulado')
                    if not malha or passante_acumulado is None:
                        continue
                    if malhas_filtro_set and malha not in malhas_filtro_set:
                        continue
                    pontos.append({
                        'malha': malha,
                        'retido': linha.get('porcentual_retido'),
                        'passante': linha.get('passante'),
                        'acumulado': linha.get('acumulado'),
                        'passante_acumulado': passante_acumulado,
                    })
            else:
                # soma corrida sobre TODAS as linhas (na ordem salva), independente do
                # filtro de malhas — o filtro só decide o que entra em `pontos`
                acumulado = 0.0
                for linha in linhas:
                    malha = linha.get('peneira')
                    resultado = linha.get('resultado')
                    if not malha or resultado is None:
                        continue
                    acumulado += resultado
                    if malhas_filtro_set and malha not in malhas_filtro_set:
                        continue
                    pontos.append({
                        'malha': malha,
                        'retido': resultado,
                        'passante': 100 - resultado,
                        'acumulado': acumulado,
                        'passante_acumulado': 100 - acumulado,
                    })

            if not pontos:
                continue

            curvas.append({
                'analise_id': analise.id,
                'amostra_numero': analise.amostra.numero if analise.amostra else None,
                'data': analise.data,
                'pontos': pontos,
            })

        return Response({'curvas': curvas})

    @action(detail=False, methods=['post'], url_path='filtrar-e-calcular')
    def filtrar_e_calcular(self, request):
        """
        Filtra análises dinamicamente e, opcionalmente, calcula estatísticas
        (média, máximo, mínimo) de um ensaio específico dentro das análises filtradas.

        Parâmetros (POST):
        Filtros de Analise:
          - data_inicio / data_fim: range de datas (YYYY-MM-DD)
          - finalizada_inicio / finalizada_fim: range de finalizada_at
          - aprovada_inicio / aprovada_fim: range de aprovada_at
          - finalizada: true | false
          - aprovada: true | false
          - laudo: true | false
          - usada_laudo: true | false
          - estado: string ou lista de strings
          - laboratorio_atual: string ou lista
          - classificacao: string
        Filtros de Amostra (via amostra__):
          - laboratorio: string ou lista
          - local_coleta: string ou lista
          - tipo_amostra: string ou lista
          - produto_ids: lista de IDs de ProdutoAmostra
          - material: string ou lista
          - fornecedor: string ou lista
          - finalidade: string ou lista
          - tipo_amostragem: string ou lista (Media | Pontual)
          - tipo / subtipo: string ou lista (do produto da amostra)
          - demais campos livres do cadastro (casam por trecho, aceitam lista):
            numero, numero_sac, numero_lote, estado_fisico, cod_db, periodo_hora,
            representatividade_lote, registro_ep, registro_produto, destino_envio,
            identificacao_complementar, complemento, observacoes
          - periodo_turno: string ou lista (id da opção ou nome, casamento exato)
          - reter: true | false
          - com_imagem: true | false (amostra tem imagem anexada)
          - datas da amostra, como intervalo <campo>_inicio / <campo>_fim:
            data_entrada, data_coleta, data_descarte, data_envio, data_recebida
        Estatísticas (opcionais):
          - ensaio_id: int — filtra por ID do ensaio
          - ensaio_nome: string — filtra por nome/descrição do ensaio (icontains)
          - campo_especial: string — uma das chaves de CAMPOS_ESPECIAIS (cálculos de
            argamassa fora do pipeline genérico de ensaio/cálculo, ex.: 'substrato_media',
            'modulo_elasticidade_ed'). Se for 'peneiras_secas' ou 'peneiras_umidas',
            também exige peneira_malha e peneira_metrica.
          - peneira_malha: string — valor exato da malha (ex.: '# 10 - ABNT/ASTM 10 - 2,00 mm'),
            usado só com campo_especial='peneiras_secas'|'peneiras_umidas'
          - peneira_metrica: 'retido'|'passante'|'acumulado'|'passante_acumulado' — idem
          - analises_excluidas: lista de IDs de análises a ignorar no cálculo
        """
        import json

        data = request.data
        qs = self._queryset_analises_filtrado(data)

        # ── 2. SERIALIZAÇÃO COMPACTA DA LISTA ───────────────────────────────
        analises_list = []
        for analise in qs:
            amostra = analise.amostra
            analises_list.append({
                'id': analise.id,
                'data': analise.data,
                'estado': analise.estado,
                'finalizada': analise.finalizada,
                'finalizada_at': analise.finalizada_at,
                'aprovada': analise.aprovada,
                'aprovada_at': analise.aprovada_at,
                'laudo': analise.laudo,
                'usada_laudo': analise.usada_laudo,
                'laboratorio_atual': analise.laboratorio_atual,
                'classificacao': analise.classificacao,
                # Tabela "Resultado por Tempo" no PDF do relatório (relatoriosDinamicos);
                # poucas análises têm, e o JSON é pequeno.
                'capilaridade': analise.capilaridade or None,
                'amostra': {
                    'id': amostra.id if amostra else None,
                    'numero': amostra.numero if amostra else None,
                    'material': amostra.material if amostra else None,
                    'laboratorio': amostra.laboratorio if amostra else None,
                    # A tela mostra UMA data na lista e deixa escolher qual. Não dá
                    # para usar `analise.data`: é auto_now, ou seja, a última vez que
                    # a análise foi alterada — não é nem a entrada nem a coleta.
                    'data_entrada': amostra.data_entrada if amostra else None,
                    'data_coleta': amostra.data_coleta if amostra else None,
                    'local_coleta': amostra.local_coleta if amostra else None,
                    'tipo_amostra': amostra.tipo_amostra if amostra else None,
                    'fornecedor': amostra.fornecedor if amostra else None,
                    # Usada pelo relatório PDF por classificação do dashboard de qualidade
                    # (agrupa por origem/produto/finalidade/local de coleta).
                    'finalidade': amostra.finalidade if amostra else None,
                    # Texto livre da finalidade 'Desenvolvimento de Produto'. A lista
                    # mostra a coluna quando alguma amostra do resultado TEM essa
                    # finalidade, mesmo com o texto em branco — ver
                    # shared/desenvolvimento.ts.
                    'especificacao_desenvolvimento': amostra.especificacao_desenvolvimento if amostra else None,
                    # Duplicata/reanálise continua na lista (quem confere precisa
                    # vê-la), mas sai da média — a tela marca a linha por este campo.
                    'derivada': eh_derivada(amostra),
                    # Vai junto para a tela poder MOSTRAR o que filtrou (Media/Pontual) —
                    # o filtro é resolvido aqui, mas conferir sem ver o valor é adivinhação.
                    'tipo_amostragem': amostra.tipo_amostragem if amostra else None,
                    'produto_amostra': {
                        'id': amostra.produto_amostra.id,
                        'nome': amostra.produto_amostra.nome,
                        'tipo': amostra.produto_amostra.tipo,
                        'subtipo': amostra.produto_amostra.subtipo,
                    } if amostra and amostra.produto_amostra else None,
                } if amostra else None,
            })

        # `sem_lista`: quem só quer a estatística não precisa das análises de volta.
        # O dashboard pedia oito ensaios e descartava as oito listas — o custo era
        # todo de rede e de JSON. A lista continua sendo MONTADA porque o cálculo
        # abaixo depende dela (ids, derivada e número da amostra).
        sem_lista = str(data.get('sem_lista', '')).lower() in ('1', 'true', 'sim')

        resposta = {
            'total_analises': len(analises_list),
            'analises': [] if sem_lista else analises_list,
            'estatisticas': None,
            # Contrato com a tela: ela confere se todo filtro que mandou está aqui.
            'filtros_aceitos': FILTROS_SUPORTADOS,
        }

        # ── 3. CÁLCULO DE ESTATÍSTICAS (opcional) ───────────────────────────
        ensaio_id_filtro = data.get('ensaio_id')
        ensaio_nome_filtro = data.get('ensaio_nome')
        campo_especial = data.get('campo_especial')
        peneira_malha = data.get('peneira_malha')
        peneira_metrica = data.get('peneira_metrica')
        analises_excluidas = set(data.get('analises_excluidas', []))

        if ensaio_id_filtro or ensaio_nome_filtro or campo_especial:
            # Duplicata e reanálise são a mesma amostra medida de novo: entram na
            # lista, não na estatística (ver amostra/derivadas.py).
            #
            # "Não entrar na estatística" é ficar fora da MÉDIA/mínimo/máximo — não
            # é sumir. O valor delas continua vindo em `detalhes`, que é de onde a
            # tela tira o número da coluna do ensaio: tirá-las daqui deixava a linha
            # da reanálise com '-' em tudo (e, num resultado só de reanálises, a
            # tabela inteira vazia), justamente para quem foi conferir a remedição.
            ids_para_calcular = [
                a['id'] for a in analises_list if a['id'] not in analises_excluidas
            ]
            ids_derivadas = {
                a['id'] for a in analises_list if (a['amostra'] or {}).get('derivada')
            }
            amostra_por_analise = {a['id']: (a['amostra'] or {}).get('numero') for a in analises_list}

            valores_por_analise = {}

            # ── 3a. Busca em AnaliseEnsaio.ensaios_utilizados ────────────────
            # (só relevante quando ensaio_id/ensaio_nome vêm no payload; para
            # campo_especial puro, o loop abaixo simplesmente não casa nada)
            ensaios_qs = AnaliseEnsaio.objects.filter(
                analise_id__in=ids_para_calcular
            ).select_related('analise__amostra').order_by('analise_id', '-id') if (ensaio_id_filtro or ensaio_nome_filtro) else AnaliseEnsaio.objects.none()

            for ae in ensaios_qs:
                analise_id = ae.analise_id
                if analise_id in valores_por_analise:
                    continue  # já encontrou um valor para esta análise

                try:
                    if isinstance(ae.ensaios_utilizados, list):
                        ensaios_json = ae.ensaios_utilizados
                    elif isinstance(ae.ensaios_utilizados, str):
                        ensaios_json = json.loads(ae.ensaios_utilizados)
                    else:
                        continue

                    for ensaio in reversed(ensaios_json):
                        match = False
                        if ensaio_id_filtro and ensaio.get('id') == int(ensaio_id_filtro):
                            match = True
                        if ensaio_nome_filtro and _mesmo_ensaio(ensaio.get('descricao'), ensaio_nome_filtro):
                            match = True

                        if not match:
                            continue

                        valor = ensaio.get('valor')
                        if valor is None:
                            continue
                        try:
                            valor_float = float(valor)
                        except (ValueError, TypeError):
                            continue

                        valores_por_analise[analise_id] = {
                            'analise_id': analise_id,
                            'amostra_numero': amostra_por_analise.get(analise_id),
                            'valor': valor_float,
                            'ensaio_id': ensaio.get('id'),
                            'ensaio_descricao': ensaio.get('descricao'),
                            'unidade': ensaio.get('unidade', ''),
                            'fonte': 'ensaio',
                        }
                        break

                except (json.JSONDecodeError, TypeError):
                    continue

            # ── 3b. Fallback em AnaliseCalculo para IDs ainda sem valor ──────
            # Usado quando o frontend envia ensaio_nome para um cálculo composto
            if ensaio_nome_filtro:
                ids_sem_valor = [i for i in ids_para_calcular if i not in valores_por_analise]
                if ids_sem_valor:
                    calculos_qs = AnaliseCalculo.objects.filter(
                        analise_id__in=ids_sem_valor,
                        calculos__icontains=ensaio_nome_filtro,
                    ).order_by('analise_id', '-id')

                    for ac in calculos_qs:
                        analise_id = ac.analise_id
                        if analise_id in valores_por_analise:
                            continue
                        if ac.resultados is None:
                            continue
                        valores_por_analise[analise_id] = {
                            'analise_id': analise_id,
                            'amostra_numero': amostra_por_analise.get(analise_id),
                            'valor': ac.resultados,
                            'ensaio_id': None,
                            'ensaio_descricao': ac.calculos,
                            'unidade': '',
                            'fonte': 'calculo',
                        }

            # ── 3c. Cálculos especiais de argamassa (campos JSON de Analise) ─
            if campo_especial:
                if campo_especial in ('peneiras_secas', 'peneiras_umidas'):
                    descricao_campo = 'Peneiras {} — {} — {}'.format(
                        'Secas' if campo_especial == 'peneiras_secas' else 'Úmidas',
                        peneira_malha or '',
                        _LABEL_METRICA_PENEIRA.get(peneira_metrica, peneira_metrica or ''),
                    )
                    unidade_campo = '%'
                    analises_especiais_qs = Analise.objects.filter(id__in=ids_para_calcular)
                    for analise in analises_especiais_qs:
                        if analise.id in valores_por_analise:
                            continue
                        valor = _extrair_valor_peneira(analise, campo_especial, peneira_malha, peneira_metrica)
                        if valor is None:
                            continue
                        try:
                            valor_float = float(valor)
                        except (ValueError, TypeError):
                            continue
                        valores_por_analise[analise.id] = {
                            'analise_id': analise.id,
                            'amostra_numero': amostra_por_analise.get(analise.id),
                            'valor': valor_float,
                            'ensaio_id': None,
                            'ensaio_descricao': descricao_campo,
                            'unidade': unidade_campo,
                            'fonte': 'especial',
                        }
                elif campo_especial in CAMPOS_ESPECIAIS:
                    nome_campo, extrator, descricao_campo, unidade_campo = CAMPOS_ESPECIAIS[campo_especial]
                    analises_especiais_qs = Analise.objects.filter(id__in=ids_para_calcular)
                    for analise in analises_especiais_qs:
                        if analise.id in valores_por_analise:
                            continue
                        valor = extrator(getattr(analise, nome_campo, None))
                        if valor is None:
                            continue
                        try:
                            valor_float = float(valor)
                        except (ValueError, TypeError):
                            continue
                        valores_por_analise[analise.id] = {
                            'analise_id': analise.id,
                            'amostra_numero': amostra_por_analise.get(analise.id),
                            'valor': valor_float,
                            'ensaio_id': None,
                            'ensaio_descricao': descricao_campo,
                            'unidade': unidade_campo,
                            'fonte': 'especial',
                        }

            detalhes = sorted(valores_por_analise.values(), key=lambda x: x['analise_id'])
            for detalhe in detalhes:
                detalhe['derivada'] = detalhe['analise_id'] in ids_derivadas
            # A conta é só do que não é remedição da mesma amostra.
            valores = [d['valor'] for d in detalhes if not d['derivada']]

            # Descrição/unidade de fallback quando não há nenhum valor encontrado
            if campo_especial in ('peneiras_secas', 'peneiras_umidas'):
                descricao_fallback = 'Peneiras {} — {} — {}'.format(
                    'Secas' if campo_especial == 'peneiras_secas' else 'Úmidas',
                    peneira_malha or '',
                    _LABEL_METRICA_PENEIRA.get(peneira_metrica, peneira_metrica or ''),
                )
            elif campo_especial in CAMPOS_ESPECIAIS:
                descricao_fallback = CAMPOS_ESPECIAIS[campo_especial][2]
            else:
                descricao_fallback = ensaio_nome_filtro

            # Descrição representativa (primeiro detalhe encontrado)
            descricao_repr = detalhes[0]['ensaio_descricao'] if detalhes else descricao_fallback
            unidade_repr = detalhes[0]['unidade'] if detalhes else ''

            if valores:
                resposta['estatisticas'] = {
                    'ensaio_id': ensaio_id_filtro,
                    'ensaio_nome': ensaio_nome_filtro,
                    'ensaio_descricao': descricao_repr,
                    'unidade': unidade_repr,
                    'quantidade_medicoes': len(valores),
                    'analises_excluidas': list(analises_excluidas),
                    'media': round(sum(valores) / len(valores), 4),
                    'valor_minimo': round(min(valores), 4),
                    'valor_maximo': round(max(valores), 4),
                    'detalhes': detalhes,
                }
            else:
                resposta['estatisticas'] = {
                    'ensaio_id': ensaio_id_filtro,
                    'ensaio_nome': ensaio_nome_filtro,
                    'ensaio_descricao': descricao_repr,
                    'unidade': unidade_repr,
                    'quantidade_medicoes': 0,
                    'analises_excluidas': list(analises_excluidas),
                    'media': None,
                    'valor_minimo': None,
                    'valor_maximo': None,
                    # `detalhes` e não []: aqui se cai quando nenhum valor entra na
                    # média — inclusive no caso de TODAS as análises do resultado
                    # serem reanálises. A tabela da tela lê daqui.
                    'detalhes': detalhes,
                }

        return Response(resposta)

class AnaliseEnsaioViewSet(viewsets.ModelViewSet):
    queryset = AnaliseEnsaio.objects.all()
    serializer_class = AnaliseEnsaioSerializer
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)
    
    @action(detail=False, methods=['post'], url_path='medias-ensaios-por-periodo')
    def medias_ensaios_por_periodo(self, request):
        """
        Retorna as médias dos valores dos ensaios agrupados por tipo de ensaio
        dentro de um período específico.
        
        Parâmetros esperados (POST):
        - ensaio_ids: lista de IDs de ensaios (opcional - se não informado, busca todos)
        - ensaio_descricao: descrição do ensaio para filtrar (opcional)
        - produto_ids: lista de IDs de produtos da amostra (opcional)
        - data_inicial: data inicial no formato YYYY-MM-DD
        - data_final: data final no formato YYYY-MM-DD
        """
        from django.db.models import Q
        from datetime import datetime
        import json
        
        data = request.data
        ensaio_ids = data.get('ensaios_ids', [])
        ensaio_descricao = data.get('ensaio_descricao')
        produto_ids = data.get('produto_ids', [])
        data_inicial = data.get('data_inicio')
        data_final = data.get('data_fim')
        
        # Validações
        if not data_inicial or not data_final:
            return Response({
                "error": "Parâmetros 'data_inicial' e 'data_final' são obrigatórios (formato: YYYY-MM-DD)"
            }, status=400)
        
        try:
            # Validar formato de data sem criar objeto datetime
            datetime.strptime(data_inicial, '%Y-%m-%d')
            datetime.strptime(data_final, '%Y-%m-%d')
            
            # Comparar strings de data diretamente
            if data_inicial > data_final:
                return Response({
                    "error": "A data_inicial deve ser anterior à data_final"
                }, status=400)
        except ValueError:
            return Response({
                "error": "Formato de data inválido. Use YYYY-MM-DD"
            }, status=400)
        
        # Filtrar análises finalizadas no período
        queryset = AnaliseEnsaio.objects.filter(
            analise__data__gte=data_inicial,
            analise__data__lte=data_final,
            #analise__finalizada=True
        )
        # Duplicata/reanálise é a mesma amostra medida de novo: fora da média.
        queryset = sem_derivadas(queryset, 'analise__amostra__')
        
        # Filtrar por ensaios específicos se fornecidos
        if ensaio_ids:
            ensaio_ids = [int(id) for id in ensaio_ids]
            filtros_ensaio = Q()
            for ensaio_id in ensaio_ids:
                filtros_ensaio |= Q(ensaios_utilizados__icontains=f'"id": {ensaio_id}')
            queryset = queryset.filter(filtros_ensaio)
        
        if ensaio_descricao:
            queryset = queryset.filter(
                ensaios_utilizados__icontains=f'"descricao": "{ensaio_descricao}"'
            )
        
        # Filtrar por produto da amostra se fornecido
        if produto_ids:
            if isinstance(produto_ids, list):
                queryset = queryset.filter(analise__amostra__produto_amostra_id__in=produto_ids)
            else:
                queryset = queryset.filter(analise__amostra__produto_amostra_id=produto_ids)
        
        # Processar resultados e calcular médias manualmente
        ensaios_agrupados = {}
        
        # Dicionário para rastrear o último valor de cada ensaio por análise
        # Formato: {analise_id: {key_ensaio: {dados}}}
        ensaios_por_analise = {}
        
        for analise_ensaio in queryset:
            try:
                # Parsear JSON dos ensaios
                if isinstance(analise_ensaio.ensaios_utilizados, list):
                    ensaios_json = analise_ensaio.ensaios_utilizados
                elif isinstance(analise_ensaio.ensaios_utilizados, str):
                    ensaios_json = json.loads(analise_ensaio.ensaios_utilizados)
                else:
                    continue
                
                analise_id = analise_ensaio.analise_id
                
                # Inicializar dicionário para esta análise se não existir
                if analise_id not in ensaios_por_analise:
                    ensaios_por_analise[analise_id] = {}
                
                # Processar cada ensaio (o último sobrescreve os anteriores)
                for ensaio in ensaios_json:
                    ensaio_id = ensaio.get('id')
                    ensaio_desc = ensaio.get('descricao', 'Sem descrição')
                    valor = ensaio.get('valor')
                    
                    # Pular se não tiver valor ou ID
                    if valor is None or ensaio_id is None:
                        continue
                    
                    # Filtrar por ensaio_ids se fornecido
                    if ensaio_ids and ensaio_id not in ensaio_ids:
                        continue
                    
                    # Filtrar por descrição se fornecida
                    if ensaio_descricao and ensaio_descricao.lower() not in ensaio_desc.lower():
                        continue
                    
                    # Converter valor para float
                    try:
                        valor_float = float(valor)
                    except (ValueError, TypeError):
                        continue
                    
                    # Armazenar o último valor para este ensaio nesta análise
                    key = f"{ensaio_id}_{ensaio_desc}"
                    ensaios_por_analise[analise_id][key] = {
                        'ensaio_id': ensaio_id,
                        'ensaio_descricao': ensaio_desc,
                        'valor': valor_float,
                        'unidade': ensaio.get('unidade', ''),
                        'analise_id': analise_id,
                        'amostra_numero': analise_ensaio.analise.amostra.numero if analise_ensaio.analise.amostra else None
                    }
            
            except (json.JSONDecodeError, TypeError) as e:
                continue
        
        # Adicionar os valores únicos ao agrupamento global
        for analise_id, ensaios_dict in ensaios_por_analise.items():
            for key, dados in ensaios_dict.items():
                if key not in ensaios_agrupados:
                    ensaios_agrupados[key] = {
                        'ensaio_id': dados['ensaio_id'],
                        'ensaio_descricao': dados['ensaio_descricao'],
                        'valores': [],
                        'unidade': dados['unidade'],
                        'detalhes': []
                    }
                
                # Adiciona apenas uma vez por ensaio por análise
                ensaios_agrupados[key]['valores'].append(dados['valor'])
                ensaios_agrupados[key]['detalhes'].append({
                    'analise_id': dados['analise_id'],
                    'amostra_numero': dados['amostra_numero'],
                    'valor': dados['valor']
                })
        
        # Calcular estatísticas
        resultados = []
        for key, dados in ensaios_agrupados.items():
            valores = dados['valores']
            detalhes = dados['detalhes']
            if valores:
                media = sum(valores) / len(valores)
                minimo = min(valores)
                maximo = max(valores)
                
                resultados.append({
                    'ensaio_id': dados['ensaio_id'],
                    'ensaio_descricao': dados['ensaio_descricao'],
                    'unidade': dados['unidade'],
                    'media': round(media, 4),
                    'valor_minimo': minimo,
                    'valor_maximo': maximo,
                    'quantidade_medicoes': len(valores),
                    'detalhes': detalhes,
                    'periodo': {
                        'data_inicial': data_inicial,
                        'data_final': data_final
                    }
                })
        
        # Ordenar por descrição do ensaio
        resultados.sort(key=lambda x: x['ensaio_descricao'])
        
        return Response({
            'total_ensaios': len(resultados),
            'resultados': resultados
        })
    
    @action(detail=False, methods=['post'], url_path='medias-campos-json-por-periodo')
    def medias_campos_json_por_periodo(self, request):
        """
        Retorna as médias dos campos JSON (substrato, superficial, retracao, etc.)
        agrupados por campo dentro de um período específico.
        
        Cada campo JSON possui estrutura: {"media": valor, "linhas": [...]}
        Este endpoint calcula a média das "medias" de cada campo.
        
        Parâmetros esperados (POST):
        - campos: lista de nomes de campos para filtrar (opcional - se não informado, busca todos)
          Campos disponíveis: substrato, superficial, retracao, elasticidade, flexao, 
          compressao, peneiras, peneiras_umidas, variacao_dimensional, variacao_massa,
          tracao_normal, tracao_submersa, tracao_estufa, tracao_tempo_aberto, 
          modulo_elasticidade, deslizamento
        - local_coleta: filtrar por local de coleta (opcional)
        - laboratorio: filtrar por laboratório (opcional)
        - produto_ids: lista de IDs de produtos da amostra (opcional)
        - data_inicio: data inicial no formato YYYY-MM-DD
        - data_fim: data final no formato YYYY-MM-DD
        - apenas_finalizadas: boolean - se True, filtra apenas finalizadas (default: False)
        """
        from django.db.models import Q
        from datetime import datetime
        from controleQualidade.analise.models import Analise
        import json
        
        data = request.data
        campos = data.get('campos', [])
        local_coleta = data.get('local_coleta')
        laboratorio = data.get('laboratorio', [])
        produto_ids = data.get('produto_ids', [])
        data_inicial = data.get('data_inicio')
        data_final = data.get('data_fim')
        apenas_finalizadas = data.get('apenas_finalizadas', False)
        
        # Validações
        if not data_inicial or not data_final:
            return Response({
                "error": "Parâmetros 'data_inicio' e 'data_fim' são obrigatórios (formato: YYYY-MM-DD)"
            }, status=400)
        
        try:
            datetime.strptime(data_inicial, '%Y-%m-%d')
            datetime.strptime(data_final, '%Y-%m-%d')
            
            if data_inicial > data_final:
                return Response({
                    "error": "A data_inicio deve ser anterior à data_fim"
                }, status=400)
        except ValueError:
            return Response({
                "error": "Formato de data inválido. Use YYYY-MM-DD"
            }, status=400)
        
        # Lista de campos JSON disponíveis na Analise
        campos_disponiveis = [
            'substrato', 'superficial', 'retracao', 'elasticidade', 
            'flexao', 'compressao', 'peneiras', 'peneiras_umidas',
            'variacao_dimensional', 'variacao_massa', 'tracao_normal',
            'tracao_submersa', 'tracao_estufa', 'tracao_tempo_aberto',
            'modulo_elasticidade', 'deslizamento'
        ]
        
        # Se campos foram especificados, validar
        if campos:
            campos_invalidos = [c for c in campos if c not in campos_disponiveis]
            if campos_invalidos:
                return Response({
                    "error": f"Campos inválidos: {', '.join(campos_invalidos)}",
                    "campos_disponiveis": campos_disponiveis
                }, status=400)
            campos_para_processar = campos
        else:
            campos_para_processar = campos_disponiveis
        
        # Filtrar análises no período
        if apenas_finalizadas:
            queryset = Analise.objects.filter(
                finalizada_at__gte=data_inicial,
                finalizada_at__lte=data_final,
                finalizada=True
            ).select_related('amostra')
        else:
            queryset = Analise.objects.filter(
                data__gte=data_inicial,
                data__lte=data_final
            ).select_related('amostra')

        # Duplicata/reanálise é a mesma amostra medida de novo: fora da média.
        queryset = sem_derivadas(queryset)
        
        # Filtrar por local de coleta
        if local_coleta:
            if isinstance(local_coleta, list):
                filtros_local = Q()
                for local in local_coleta:
                    filtros_local |= Q(amostra__local_coleta__icontains=local)
                queryset = queryset.filter(filtros_local)
            else:
                queryset = queryset.filter(amostra__local_coleta__icontains=local_coleta)
        
        # Filtrar por laboratório
        if laboratorio:
            if isinstance(laboratorio, list):
                filtros_lab = Q()
                for lab in laboratorio:
                    filtros_lab |= Q(amostra__laboratorio__icontains=lab)
                queryset = queryset.filter(filtros_lab)
            else:
                queryset = queryset.filter(amostra__laboratorio__icontains=laboratorio)
        
        # Filtrar por produto
        if produto_ids:
            if isinstance(produto_ids, list):
                queryset = queryset.filter(amostra__produto_amostra_id__in=produto_ids)
            else:
                queryset = queryset.filter(amostra__produto_amostra_id=produto_ids)
        
        # Processar resultados e calcular médias
        campos_agrupados = {}
        
        # Dicionário para rastrear o valor mais recente de cada campo por análise
        campos_por_analise = {}
        
        for analise in queryset:
            analise_id = analise.id
            
            # Inicializar dicionário para esta análise se ainda não existe
            if analise_id not in campos_por_analise:
                campos_por_analise[analise_id] = {}
            
            # Para cada campo JSON solicitado
            for campo_nome in campos_para_processar:
                campo_valor = getattr(analise, campo_nome, None)
                
                if not campo_valor:
                    continue
                
                try:
                    # Se for string, parsear JSON
                    if isinstance(campo_valor, str):
                        campo_json = json.loads(campo_valor)
                    else:
                        campo_json = campo_valor
                    
                    # Verificar se tem a estrutura esperada com "media"
                    if isinstance(campo_json, dict) and 'media' in campo_json:
                        media_valor = campo_json.get('media')
                        
                        # Pular se media for None ou não for numérico
                        if media_valor is None:
                            continue
                        
                        try:
                            media_float = float(media_valor)
                        except (ValueError, TypeError):
                            continue
                        
                        # Armazenar o valor mais recente para este campo nesta análise
                        # (sobrescreve se já existir)
                        campos_por_analise[analise_id][campo_nome] = {
                            'valor': media_float,
                            'amostra_numero': analise.amostra.numero if analise.amostra else None
                        }
                
                except (json.JSONDecodeError, TypeError, AttributeError):
                    continue
        
        # Agrupar valores únicos por campo (apenas um valor por análise)
        for analise_id, campos in campos_por_analise.items():
            for campo_nome, dados in campos.items():
                if campo_nome not in campos_agrupados:
                    campos_agrupados[campo_nome] = {
                        'campo': campo_nome,
                        'valores': [],
                        'analises_ids': [],
                        'detalhes': []
                    }
                
                campos_agrupados[campo_nome]['valores'].append(dados['valor'])
                campos_agrupados[campo_nome]['analises_ids'].append(analise_id)
                campos_agrupados[campo_nome]['detalhes'].append({
                    'analise_id': analise_id,
                    'amostra_numero': dados['amostra_numero'],
                    'valor': round(dados['valor'], 4)
                })
        
        # Calcular estatísticas
        resultados = []
        for campo_nome, dados in campos_agrupados.items():
            valores = dados['valores']
            analises_ids = dados['analises_ids']
            detalhes = dados['detalhes']
            if valores:
                media = sum(valores) / len(valores)
                minimo = min(valores)
                maximo = max(valores)
                
                resultados.append({
                    'campo': campo_nome,
                    'campo_formatado': campo_nome.replace('_', ' ').title(),
                    'media': round(media, 4),
                    'valor_minimo': round(minimo, 4),
                    'valor_maximo': round(maximo, 4),
                    'quantidade_analises': len(valores),
                    'analises_ids': analises_ids,
                    'detalhes': detalhes,
                    'periodo': {
                        'data_inicial': data_inicial,
                        'data_final': data_final
                    }
                })
        
        # Ordenar por nome do campo
        resultados.sort(key=lambda x: x['campo'])
        
        return Response({
            'total_campos': len(resultados),
            'resultados': resultados
        })
    
    @action(detail=False, methods=['post'], url_path='totais-tempo-por-periodo')
    def totais_tempo_por_periodo(self, request):
        """
        Retorna os totais de tempo previsto e tempo trabalhado dos ensaios
        agrupados por período e com opção de filtrar por análise.
        
        Parâmetros esperados (POST):
        - data_inicial: data inicial no formato YYYY-MM-DD (obrigatório)
        - data_final: data final no formato YYYY-MM-DD (obrigatório)
        - analise_id: ID da análise específica (opcional)
        - ensaio_ids: lista de IDs de ensaios (opcional)
        - ensaio_descricao: descrição do ensaio para filtrar (opcional)
        - local_coleta: filtrar por local de coleta da amostra (opcional)
        - apenas_finalizadas: boolean - se True, filtra apenas finalizadas (default: False)
        - agrupar_por_ensaio: boolean - se True, agrupa por ensaio (default: False)
        """
        from django.db.models import Q
        from datetime import datetime
        import json
        
        data = request.data
        data_inicial = data.get('data_inicial')
        data_final = data.get('data_final')
        analise_id = data.get('analise_id')
        ensaio_ids = data.get('ensaio_ids', [])
        ensaio_descricao = data.get('ensaio_descricao')
        local_coleta = data.get('local_coleta',[])
        apenas_finalizadas = data.get('apenas_finalizadas', False)
        agrupar_por_ensaio = data.get('agrupar_por_ensaio', False)
        
        # Validações
        if not data_inicial or not data_final:
            return Response({
                "error": "Parâmetros 'data_inicial' e 'data_final' são obrigatórios (formato: YYYY-MM-DD)"
            }, status=400)
        
        try:
            data_inicial_obj = datetime.strptime(data_inicial, '%Y-%m-%d')
            data_final_obj = datetime.strptime(data_final, '%Y-%m-%d')
            
            if data_inicial_obj > data_final_obj:
                return Response({
                    "error": "A data_inicial deve ser anterior à data_final"
                }, status=400)
        except ValueError:
            return Response({
                "error": "Formato de data inválido. Use YYYY-MM-DD"
            }, status=400)
        
        # Filtrar análises no período
        queryset = AnaliseEnsaio.objects.filter(
            analise__data__gte=data_inicial,
            analise__data__lte=data_final
        )
        
        # Filtrar apenas finalizadas se solicitado
        if apenas_finalizadas:
            queryset = queryset.filter(analise__finalizada=True)
        
        # Filtrar por análise específica se fornecido
        if analise_id:
            queryset = queryset.filter(analise_id=analise_id)
        
        # Filtrar por local de coleta da amostra se fornecido
        if local_coleta:
            queryset = queryset.filter(analise__amostra__local_coleta__icontains=local_coleta)
        
        # Filtrar por ensaios específicos se fornecidos
        if ensaio_ids:
            ensaio_ids = [int(id) for id in ensaio_ids]
            filtros_ensaio = Q()
            for ensaio_id in ensaio_ids:
                filtros_ensaio |= Q(ensaios_utilizados__icontains=f'"id": {ensaio_id}')
            queryset = queryset.filter(filtros_ensaio)
        
        # Função auxiliar para converter tempo em minutos
        def tempo_para_minutos(tempo_str):
            """
            Converte string de tempo para minutos.
            Formatos suportados: 
            - '2h', '30min', '1h30min'
            - '2 Horas', '540 Minutos', '90 minutos'
            - '2 Turnos' (considerando 8h por turno)
            - Números: '120' (assume minutos)
            """
            if not tempo_str:
                return 0
            
            tempo_str = str(tempo_str).lower().strip()
            total_minutos = 0
            
            try:
                # Remover acentos e normalizar
                tempo_str = tempo_str.replace('ç', 'c').replace('õ', 'o').replace('ã', 'a')
                
                # Turnos (8 horas cada)
                if 'turno' in tempo_str:
                    numero = ''.join(filter(str.isdigit, tempo_str.split('turno')[0]))
                    if numero:
                        return float(numero) * 8 * 60
                    return 0
                
                # Horas
                if 'hora' in tempo_str or 'h' in tempo_str:
                    # Separar por 'hora' ou 'h'
                    if 'hora' in tempo_str:
                        partes = tempo_str.split('hora')
                    else:
                        partes = tempo_str.split('h')
                    
                    # Extrair número antes de 'hora' ou 'h'
                    numero_str = partes[0].strip()
                    numero = ''.join(filter(lambda x: x.isdigit() or x == '.', numero_str))
                    if numero:
                        horas = float(numero)
                        total_minutos += horas * 60
                    
                    # Verificar se há minutos depois
                    if len(partes) > 1:
                        resto = partes[1]
                        if 'min' in resto:
                            numero_min = ''.join(filter(lambda x: x.isdigit() or x == '.', resto.split('min')[0]))
                            if numero_min:
                                total_minutos += float(numero_min)
                
                # Minutos
                elif 'min' in tempo_str:
                    numero = ''.join(filter(lambda x: x.isdigit() or x == '.', tempo_str.split('min')[0]))
                    if numero:
                        total_minutos += float(numero)
                
                # Apenas número (assume minutos)
                elif tempo_str.replace('.', '').replace(',', '').isdigit():
                    total_minutos = float(tempo_str.replace(',', '.'))
                
            except Exception as e:
                print(f"Erro ao converter tempo '{tempo_str}': {e}")
                return 0
            
            return total_minutos
        
        def minutos_para_horas_str(minutos):
            """Converte minutos para formato legível (ex: '2h 30min')"""
            if minutos == 0:
                return '0min'
            
            horas = int(minutos // 60)
            mins = int(minutos % 60)
            
            if horas > 0 and mins > 0:
                return f'{horas}h {mins}min'
            elif horas > 0:
                return f'{horas}h'
            else:
                return f'{mins}min'
        
        # Processar resultados
        # Criar cache de ensaios do modelo para buscar tempo_trabalho
        from controleQualidade.ensaio.models import Ensaio
        ensaios_cache = {}
        
        if agrupar_por_ensaio:
            # Agrupar por ensaio
            ensaios_agrupados = {}
            
            for analise_ensaio in queryset:
                try:
                    # Parsear JSON dos ensaios
                    if isinstance(analise_ensaio.ensaios_utilizados, list):
                        ensaios_json = analise_ensaio.ensaios_utilizados
                    elif isinstance(analise_ensaio.ensaios_utilizados, str):
                        ensaios_json = json.loads(analise_ensaio.ensaios_utilizados)
                    else:
                        continue
                    
                    # Processar cada ensaio
                    for ensaio in ensaios_json:
                        ensaio_id = ensaio.get('id')
                        ensaio_desc = ensaio.get('descricao', 'Sem descrição')
                        tempo_previsto = ensaio.get('tempo_previsto')
                        tempo_trabalho = ensaio.get('tempo_trabalho')
                        
                        if ensaio_id is None:
                            continue
                        
                        # Filtrar por descrição se fornecida
                        if ensaio_descricao and ensaio_descricao.lower() not in ensaio_desc.lower():
                            continue
                        
                        # Se tempo_trabalho não está no JSON, buscar do modelo Ensaio
                        if not tempo_trabalho:
                            if ensaio_id not in ensaios_cache:
                                try:
                                    ensaio_modelo = Ensaio.objects.get(id=ensaio_id)
                                    ensaios_cache[ensaio_id] = {
                                        'tempo_previsto': ensaio_modelo.tempo_previsto,
                                        'tempo_trabalho': ensaio_modelo.tempo_trabalho
                                    }
                                except Ensaio.DoesNotExist:
                                    ensaios_cache[ensaio_id] = {
                                        'tempo_previsto': None,
                                        'tempo_trabalho': None
                                    }
                            
                            tempo_trabalho = ensaios_cache[ensaio_id]['tempo_trabalho']
                            # Se tempo_previsto também não está no JSON, usar do modelo
                            if not tempo_previsto:
                                tempo_previsto = ensaios_cache[ensaio_id]['tempo_previsto']
                        
                        # Agrupar por ID do ensaio
                        key = f"{ensaio_id}_{ensaio_desc}"
                        if key not in ensaios_agrupados:
                            ensaios_agrupados[key] = {
                                'ensaio_id': ensaio_id,
                                'ensaio_descricao': ensaio_desc,
                                'tempo_previsto_total_minutos': 0,
                                'tempo_trabalho_total_minutos': 0,
                                'quantidade_execucoes': 0
                            }
                        
                        ensaios_agrupados[key]['tempo_previsto_total_minutos'] += tempo_para_minutos(tempo_previsto)
                        ensaios_agrupados[key]['tempo_trabalho_total_minutos'] += tempo_para_minutos(tempo_trabalho)
                        ensaios_agrupados[key]['quantidade_execucoes'] += 1
                
                except (json.JSONDecodeError, TypeError):
                    continue
            
            # Processar campos JSON do modelo Analise que contêm ensaios
            campos_json_analise = [
                'substrato', 'superficial', 'retracao', 'elasticidade', 
                'flexao', 'compressao', 'peneiras', 'peneiras_umidas',
                'variacao_dimensional', 'variacao_massa', 'tracao_normal',
                'tracao_submersa', 'tracao_estufa', 'tracao_tempo_aberto',
                'modulo_elasticidade', 'deslizamento'
            ]
            
            # Buscar análises do período para processar campos JSON
            analises_periodo = Analise.objects.filter(
                data__gte=data_inicial,
                data__lte=data_final
            )
            
            if apenas_finalizadas:
                analises_periodo = analises_periodo.filter(finalizada=True)
            
            if analise_id:
                analises_periodo = analises_periodo.filter(id=analise_id)
            
            if local_coleta:
                analises_periodo = analises_periodo.filter(amostra__local_coleta__icontains=local_coleta)
            
            for analise in analises_periodo:
                for campo_nome in campos_json_analise:
                    campo_valor = getattr(analise, campo_nome, None)
                    
                    if not campo_valor:
                        continue
                    
                    try:
                        # Se for string, parsear JSON
                        if isinstance(campo_valor, str):
                            campo_json = json.loads(campo_valor)
                        else:
                            campo_json = campo_valor
                        
                        # Verificar se é uma lista de ensaios
                        if isinstance(campo_json, list):
                            for item in campo_json:
                                if isinstance(item, dict):
                                    ensaio_id = item.get('id')
                                    ensaio_desc = item.get('descricao', campo_nome.replace('_', ' ').title())
                                    tempo_previsto = item.get('tempo_previsto')
                                    tempo_trabalho = item.get('tempo_trabalho')
                                    
                                    # Filtrar por descrição se fornecida
                                    if ensaio_descricao and ensaio_descricao.lower() not in ensaio_desc.lower():
                                        continue
                                    
                                    # Buscar do modelo Ensaio se necessário
                                    if ensaio_id and not tempo_trabalho:
                                        if ensaio_id not in ensaios_cache:
                                            try:
                                                ensaio_modelo = Ensaio.objects.get(id=ensaio_id)
                                                ensaios_cache[ensaio_id] = {
                                                    'tempo_previsto': ensaio_modelo.tempo_previsto,
                                                    'tempo_trabalho': ensaio_modelo.tempo_trabalho
                                                }
                                            except Ensaio.DoesNotExist:
                                                ensaios_cache[ensaio_id] = {
                                                    'tempo_previsto': None,
                                                    'tempo_trabalho': None
                                                }
                                        
                                        tempo_trabalho = ensaios_cache[ensaio_id]['tempo_trabalho']
                                        if not tempo_previsto:
                                            tempo_previsto = ensaios_cache[ensaio_id]['tempo_previsto']
                                    
                                    # Agrupar por ID do ensaio
                                    key = f"{ensaio_id}_{ensaio_desc}"
                                    if key not in ensaios_agrupados:
                                        ensaios_agrupados[key] = {
                                            'ensaio_id': ensaio_id,
                                            'ensaio_descricao': ensaio_desc,
                                            'tempo_previsto_total_minutos': 0,
                                            'tempo_trabalho_total_minutos': 0,
                                            'quantidade_execucoes': 0
                                        }
                                    
                                    ensaios_agrupados[key]['tempo_previsto_total_minutos'] += tempo_para_minutos(tempo_previsto)
                                    ensaios_agrupados[key]['tempo_trabalho_total_minutos'] += tempo_para_minutos(tempo_trabalho)
                                    ensaios_agrupados[key]['quantidade_execucoes'] += 1
                        
                        # Verificar se é um dicionário com campos tempo diretos
                        elif isinstance(campo_json, dict):
                            ensaio_id = campo_json.get('id')
                            ensaio_desc = campo_json.get('descricao', campo_nome.replace('_', ' ').title())
                            tempo_previsto = campo_json.get('tempo_previsto')
                            tempo_trabalho = campo_json.get('tempo_trabalho')
                            
                            # Filtrar por descrição se fornecida
                            if ensaio_descricao and ensaio_descricao.lower() not in ensaio_desc.lower():
                                continue
                            
                            if tempo_previsto or tempo_trabalho:
                                # Buscar do modelo Ensaio se necessário
                                if ensaio_id and not tempo_trabalho:
                                    if ensaio_id not in ensaios_cache:
                                        try:
                                            ensaio_modelo = Ensaio.objects.get(id=ensaio_id)
                                            ensaios_cache[ensaio_id] = {
                                                'tempo_previsto': ensaio_modelo.tempo_previsto,
                                                'tempo_trabalho': ensaio_modelo.tempo_trabalho
                                            }
                                        except Ensaio.DoesNotExist:
                                            ensaios_cache[ensaio_id] = {
                                                'tempo_previsto': None,
                                                'tempo_trabalho': None
                                            }
                                    
                                    tempo_trabalho = ensaios_cache[ensaio_id]['tempo_trabalho']
                                    if not tempo_previsto:
                                        tempo_previsto = ensaios_cache[ensaio_id]['tempo_previsto']
                                
                                key = f"{ensaio_id}_{ensaio_desc}"
                                if key not in ensaios_agrupados:
                                    ensaios_agrupados[key] = {
                                        'ensaio_id': ensaio_id,
                                        'ensaio_descricao': ensaio_desc,
                                        'tempo_previsto_total_minutos': 0,
                                        'tempo_trabalho_total_minutos': 0,
                                        'quantidade_execucoes': 0
                                    }
                                
                                ensaios_agrupados[key]['tempo_previsto_total_minutos'] += tempo_para_minutos(tempo_previsto)
                                ensaios_agrupados[key]['tempo_trabalho_total_minutos'] += tempo_para_minutos(tempo_trabalho)
                                ensaios_agrupados[key]['quantidade_execucoes'] += 1
                    
                    except (json.JSONDecodeError, TypeError, AttributeError):
                        continue
            
            # Formatar resultados
            resultados = []
            for key, dados in ensaios_agrupados.items():
                tempo_prev_min = dados['tempo_previsto_total_minutos']
                tempo_trab_min = dados['tempo_trabalho_total_minutos']
                
                # Calcular diferença e eficiência
                diferenca_minutos = tempo_trab_min - tempo_prev_min
                eficiencia = (tempo_prev_min / tempo_trab_min * 100) if tempo_trab_min > 0 else 0
                
                resultados.append({
                    'ensaio_id': dados['ensaio_id'],
                    'ensaio_descricao': dados['ensaio_descricao'],
                    'tempo_previsto_total': minutos_para_horas_str(tempo_prev_min),
                    'tempo_previsto_minutos': round(tempo_prev_min, 2),
                    'tempo_trabalho_total': minutos_para_horas_str(tempo_trab_min),
                    'tempo_trabalho_minutos': round(tempo_trab_min, 2),
                    'diferenca': minutos_para_horas_str(abs(diferenca_minutos)),
                    'diferenca_minutos': round(diferenca_minutos, 2),
                    'status': 'No prazo' if diferenca_minutos <= 0 else 'Atrasado',
                    'eficiencia_percentual': round(eficiencia, 2),
                    'quantidade_execucoes': dados['quantidade_execucoes']
                })
            
            # Ordenar por descrição
            resultados.sort(key=lambda x: x['ensaio_descricao'])
            
            return Response({
                'tipo_agrupamento': 'por_ensaio',
                'total_ensaios': len(resultados),
                'periodo': {
                    'data_inicial': data_inicial,
                    'data_final': data_final
                },
                'resultados': resultados
            })
        
        else:
            # Totais gerais (sem agrupar por ensaio)
            tempo_previsto_total_min = 0
            tempo_trabalho_total_min = 0
            total_ensaios_executados = 0
            analises_processadas = set()
            
            # Criar cache de ensaios do modelo
            from controleQualidade.ensaio.models import Ensaio
            ensaios_cache = {}
            
            for analise_ensaio in queryset:
                analises_processadas.add(analise_ensaio.analise_id)
                
                try:
                    # Parsear JSON dos ensaios
                    if isinstance(analise_ensaio.ensaios_utilizados, list):
                        ensaios_json = analise_ensaio.ensaios_utilizados
                    elif isinstance(analise_ensaio.ensaios_utilizados, str):
                        ensaios_json = json.loads(analise_ensaio.ensaios_utilizados)
                    else:
                        continue
                    
                    # Processar cada ensaio
                    for ensaio in ensaios_json:
                        ensaio_id = ensaio.get('id')
                        ensaio_desc = ensaio.get('descricao', 'Sem descrição')
                        tempo_previsto = ensaio.get('tempo_previsto')
                        tempo_trabalho = ensaio.get('tempo_trabalho')
                        
                        # Filtrar por descrição se fornecida
                        if ensaio_descricao and ensaio_descricao.lower() not in ensaio_desc.lower():
                            continue
                        
                        # Se tempo_trabalho não está no JSON, buscar do modelo Ensaio
                        if ensaio_id and not tempo_trabalho:
                            if ensaio_id not in ensaios_cache:
                                try:
                                    ensaio_modelo = Ensaio.objects.get(id=ensaio_id)
                                    ensaios_cache[ensaio_id] = {
                                        'tempo_previsto': ensaio_modelo.tempo_previsto,
                                        'tempo_trabalho': ensaio_modelo.tempo_trabalho
                                    }
                                except Ensaio.DoesNotExist:
                                    ensaios_cache[ensaio_id] = {
                                        'tempo_previsto': None,
                                        'tempo_trabalho': None
                                    }
                            
                            tempo_trabalho = ensaios_cache[ensaio_id]['tempo_trabalho']
                            # Se tempo_previsto também não está no JSON, usar do modelo
                            if not tempo_previsto:
                                tempo_previsto = ensaios_cache[ensaio_id]['tempo_previsto']
                        
                        tempo_previsto_total_min += tempo_para_minutos(tempo_previsto)
                        tempo_trabalho_total_min += tempo_para_minutos(tempo_trabalho)
                        total_ensaios_executados += 1
                
                except (json.JSONDecodeError, TypeError):
                    continue
            
            # Processar campos JSON do modelo Analise que contêm ensaios
            campos_json_analise = [
                'substrato', 'superficial', 'retracao', 'elasticidade', 
                'flexao', 'compressao', 'peneiras', 'peneiras_umidas',
                'variacao_dimensional', 'variacao_massa', 'tracao_normal',
                'tracao_submersa', 'tracao_estufa', 'tracao_tempo_aberto',
                'modulo_elasticidade', 'deslizamento'
            ]
            
            # Buscar análises do período para processar campos JSON
            analises_periodo = Analise.objects.filter(
                data__gte=data_inicial,
                data__lte=data_final
            )
            
            if apenas_finalizadas:
                analises_periodo = analises_periodo.filter(finalizada=True)
            
            if analise_id:
                analises_periodo = analises_periodo.filter(id=analise_id)
            
            if local_coleta:
                analises_periodo = analises_periodo.filter(amostra__local_coleta__icontains=local_coleta)
            
            for analise in analises_periodo:
                analises_processadas.add(analise.id)
                
                for campo_nome in campos_json_analise:
                    campo_valor = getattr(analise, campo_nome, None)
                    
                    if not campo_valor:
                        continue
                    
                    try:
                        # Se for string, parsear JSON
                        if isinstance(campo_valor, str):
                            campo_json = json.loads(campo_valor)
                        else:
                            campo_json = campo_valor
                        
                        # Verificar se é uma lista de ensaios
                        if isinstance(campo_json, list):
                            for item in campo_json:
                                if isinstance(item, dict):
                                    ensaio_id = item.get('id')
                                    ensaio_desc = item.get('descricao', campo_nome.replace('_', ' ').title())
                                    tempo_previsto = item.get('tempo_previsto')
                                    tempo_trabalho = item.get('tempo_trabalho')
                                    
                                    # Filtrar por descrição se fornecida
                                    if ensaio_descricao and ensaio_descricao.lower() not in ensaio_desc.lower():
                                        continue
                                    
                                    # Buscar do modelo Ensaio se necessário
                                    if ensaio_id and not tempo_trabalho:
                                        if ensaio_id not in ensaios_cache:
                                            try:
                                                ensaio_modelo = Ensaio.objects.get(id=ensaio_id)
                                                ensaios_cache[ensaio_id] = {
                                                    'tempo_previsto': ensaio_modelo.tempo_previsto,
                                                    'tempo_trabalho': ensaio_modelo.tempo_trabalho
                                                }
                                            except Ensaio.DoesNotExist:
                                                ensaios_cache[ensaio_id] = {
                                                    'tempo_previsto': None,
                                                    'tempo_trabalho': None
                                                }
                                        
                                        tempo_trabalho = ensaios_cache[ensaio_id]['tempo_trabalho']
                                        if not tempo_previsto:
                                            tempo_previsto = ensaios_cache[ensaio_id]['tempo_previsto']
                                    
                                    tempo_previsto_total_min += tempo_para_minutos(tempo_previsto)
                                    tempo_trabalho_total_min += tempo_para_minutos(tempo_trabalho)
                                    total_ensaios_executados += 1
                        
                        # Verificar se é um dicionário com campos tempo diretos
                        elif isinstance(campo_json, dict):
                            ensaio_id = campo_json.get('id')
                            ensaio_desc = campo_json.get('descricao', campo_nome.replace('_', ' ').title())
                            tempo_previsto = campo_json.get('tempo_previsto')
                            tempo_trabalho = campo_json.get('tempo_trabalho')
                            
                            # Filtrar por descrição se fornecida
                            if ensaio_descricao and ensaio_descricao.lower() not in ensaio_desc.lower():
                                continue
                            
                            if tempo_previsto or tempo_trabalho:
                                # Buscar do modelo Ensaio se necessário
                                if ensaio_id and not tempo_trabalho:
                                    if ensaio_id not in ensaios_cache:
                                        try:
                                            ensaio_modelo = Ensaio.objects.get(id=ensaio_id)
                                            ensaios_cache[ensaio_id] = {
                                                'tempo_previsto': ensaio_modelo.tempo_previsto,
                                                'tempo_trabalho': ensaio_modelo.tempo_trabalho
                                            }
                                        except Ensaio.DoesNotExist:
                                            ensaios_cache[ensaio_id] = {
                                                'tempo_previsto': None,
                                                'tempo_trabalho': None
                                            }
                                    
                                    tempo_trabalho = ensaios_cache[ensaio_id]['tempo_trabalho']
                                    if not tempo_previsto:
                                        tempo_previsto = ensaios_cache[ensaio_id]['tempo_previsto']
                                
                                tempo_previsto_total_min += tempo_para_minutos(tempo_previsto)
                                tempo_trabalho_total_min += tempo_para_minutos(tempo_trabalho)
                                total_ensaios_executados += 1
                    
                    except (json.JSONDecodeError, TypeError, AttributeError):
                        continue
            
            # Calcular diferença e eficiência
            diferenca_minutos = tempo_trabalho_total_min - tempo_previsto_total_min
            eficiencia = (tempo_previsto_total_min / tempo_trabalho_total_min * 100) if tempo_trabalho_total_min > 0 else 0
            
            return Response({
                'tipo_agrupamento': 'geral',
                'periodo': {
                    'data_inicial': data_inicial,
                    'data_final': data_final
                },
                'totais': {
                    'tempo_previsto_total': minutos_para_horas_str(tempo_previsto_total_min),
                    'tempo_previsto_minutos': round(tempo_previsto_total_min, 2),
                    'tempo_trabalho_total': minutos_para_horas_str(tempo_trabalho_total_min),
                    'tempo_trabalho_minutos': round(tempo_trabalho_total_min, 2),
                    'diferenca': minutos_para_horas_str(abs(diferenca_minutos)),
                    'diferenca_minutos': round(diferenca_minutos, 2),
                    'status': 'No prazo' if diferenca_minutos <= 0 else 'Atrasado',
                    'eficiencia_percentual': round(eficiencia, 2),
                    'total_ensaios_executados': total_ensaios_executados,
                    'total_analises': len(analises_processadas)
                }
            })
    
    @action(detail=False, methods=['post'], url_path='tempo-por-analise')
    def tempo_por_analise(self, request):
        """
        Retorna o tempo total de cada análise (previsto e trabalhado) no período.
        
        Parâmetros esperados (POST):
        - data_inicial: data inicial no formato YYYY-MM-DD (obrigatório)
        - data_final: data final no formato YYYY-MM-DD (obrigatório)
        - analise_ids: lista de IDs de análises específicas (opcional)
        - ensaio_descricao: descrição do ensaio para filtrar (opcional)
        - local_coleta: filtrar por local de coleta da amostra (opcional)
        - laboratorio: filtrar por laboratório da amostra (opcional)
        - apenas_finalizadas: boolean - se True, filtra apenas finalizadas (default: False)
        - agrupar_por: 'analise' (padrão), 'local_coleta' ou 'laboratorio' (opcional)
        - formato_saida: 'json' (padrão) ou 'dataframe' - se dataframe, retorna estrutura para pd.DataFrame
        """
        from django.db.models import Q
        from datetime import datetime
        import json
        
        data = request.data
        data_inicial = data.get('data_inicial')
        data_final = data.get('data_final')
        analise_ids = data.get('analise_ids', [])
        ensaio_descricao = data.get('ensaio_descricao')
        local_coleta = data.get('local_coleta')
        laboratorio = data.get('laboratorio', [])
        apenas_finalizadas = data.get('apenas_finalizadas', False)
        agrupar_por = data.get('agrupar_por', 'analise')  # 'analise', 'local_coleta' ou 'laboratorio'
        formato_saida = data.get('formato_saida', 'json')  # 'json' ou 'dataframe'
        
        # Validações
        if not data_inicial or not data_final:
            return Response({
                "error": "Parâmetros 'data_inicial' e 'data_final' são obrigatórios (formato: YYYY-MM-DD)"
            }, status=400)
        
        try:
            # Validar formato de data sem criar objeto datetime
            datetime.strptime(data_inicial, '%Y-%m-%d')
            datetime.strptime(data_final, '%Y-%m-%d')
            
            # Comparar strings de data diretamente
            if data_inicial > data_final:
                return Response({
                    "error": "A data_inicial deve ser anterior à data_final"
                }, status=400)
        except ValueError:
            return Response({
                "error": "Formato de data inválido. Use YYYY-MM-DD"
            }, status=400)
        
        # Filtrar análises no período
        if apenas_finalizadas:
            queryset = AnaliseEnsaio.objects.filter(
                analise__finalizada_at__gte=data_inicial,
                analise__finalizada_at__lte=data_final,
                analise__finalizada=True
            ).select_related('analise', 'analise__amostra')
        else:
            queryset = AnaliseEnsaio.objects.filter(
                analise__data__gte=data_inicial,
                analise__data__lte=data_final
            ).select_related('analise', 'analise__amostra')
        
        # Filtrar por análises específicas se fornecido
        if analise_ids:
            analise_ids = [int(id) for id in analise_ids]
            queryset = queryset.filter(analise_id__in=analise_ids)
        
        # Filtrar por local de coleta da amostra se fornecido
        if local_coleta:
            if isinstance(local_coleta, list):
                from django.db.models import Q
                filtros_local = Q()
                for local in local_coleta:
                    filtros_local |= Q(analise__amostra__local_coleta__icontains=local)
                queryset = queryset.filter(filtros_local)
            else:
                queryset = queryset.filter(analise__amostra__local_coleta__icontains=local_coleta)
        
        # Filtrar por laboratório da amostra se fornecido
        if laboratorio:
            if isinstance(laboratorio, list):
                from django.db.models import Q
                filtros_lab = Q()
                for lab in laboratorio:
                    filtros_lab |= Q(analise__amostra__laboratorio__icontains=lab)
                queryset = queryset.filter(filtros_lab)
            else:
                queryset = queryset.filter(analise__amostra__laboratorio__icontains=laboratorio)
        
        # Função auxiliar para converter tempo em minutos (reutilizando a mesma do método anterior)
        def tempo_para_minutos(tempo_str):
            if not tempo_str:
                return 0
            
            tempo_str = str(tempo_str).lower().strip()
            total_minutos = 0
            
            try:
                tempo_str = tempo_str.replace('ç', 'c').replace('õ', 'o').replace('ã', 'a')
                
                if 'turno' in tempo_str:
                    numero = ''.join(filter(str.isdigit, tempo_str.split('turno')[0]))
                    if numero:
                        return float(numero) * 8 * 60
                    return 0
                
                if 'hora' in tempo_str or 'h' in tempo_str:
                    if 'hora' in tempo_str:
                        partes = tempo_str.split('hora')
                    else:
                        partes = tempo_str.split('h')
                    
                    numero_str = partes[0].strip()
                    numero = ''.join(filter(lambda x: x.isdigit() or x == '.', numero_str))
                    if numero:
                        horas = float(numero)
                        total_minutos += horas * 60
                    
                    if len(partes) > 1:
                        resto = partes[1]
                        if 'min' in resto:
                            numero_min = ''.join(filter(lambda x: x.isdigit() or x == '.', resto.split('min')[0]))
                            if numero_min:
                                total_minutos += float(numero_min)
                
                elif 'min' in tempo_str:
                    numero = ''.join(filter(lambda x: x.isdigit() or x == '.', tempo_str.split('min')[0]))
                    if numero:
                        total_minutos += float(numero)
                
                elif tempo_str.replace('.', '').replace(',', '').isdigit():
                    total_minutos = float(tempo_str.replace(',', '.'))
                
            except:
                return 0
            
            return total_minutos
        
        def minutos_para_horas_str(minutos):
            if minutos == 0:
                return '0min'
            
            horas = int(minutos // 60)
            mins = int(minutos % 60)
            
            if horas > 0 and mins > 0:
                return f'{horas}h {mins}min'
            elif horas > 0:
                return f'{horas}h'
            else:
                return f'{mins}min'
        
        # Agrupar por análise
        analises_agrupadas = {}
        
        # Criar cache de ensaios do modelo
        from controleQualidade.ensaio.models import Ensaio
        ensaios_cache = {}
        
        for analise_ensaio in queryset:
            analise = analise_ensaio.analise
            analise_id = analise.id
            
            if analise_id not in analises_agrupadas:
                analises_agrupadas[analise_id] = {
                    'analise_id': analise_id,
                    'amostra_numero': analise.amostra.numero if analise.amostra else None,
                    'laboratorio': analise.amostra.laboratorio if (analise.amostra and analise.amostra.laboratorio) else None,
                    'data_finalizacao': str(analise.finalizada_at) if analise.finalizada_at else None,
                    'tempo_previsto_total_minutos': 0,
                    'tempo_trabalho_total_minutos': 0,
                    'quantidade_ensaios': 0,
                    'quantidade_ensaios_diretos': 0,
                    'quantidade_ensaios_calculos': 0,
                    'quantidade_ensaios_campos_json': 0,
                    'ensaios_detalhes': [],
                    'ensaios_por_id': {}  # Rastreia o último ensaio de cada ID
                }
            
            try:
                # Parsear JSON dos ensaios
                if isinstance(analise_ensaio.ensaios_utilizados, list):
                    ensaios_json = analise_ensaio.ensaios_utilizados
                elif isinstance(analise_ensaio.ensaios_utilizados, str):
                    ensaios_json = json.loads(analise_ensaio.ensaios_utilizados)
                else:
                    continue
                
                # Processar cada ensaio (o último sobrescreve os anteriores do mesmo ID)
                for ensaio in ensaios_json:
                    ensaio_id = ensaio.get('id')
                    ensaio_desc = ensaio.get('descricao', 'Sem descrição')
                    tempo_previsto = ensaio.get('tempo_previsto')
                    tempo_trabalho = ensaio.get('tempo_trabalho')
                    
                    # Filtrar por descrição se fornecida
                    if ensaio_descricao and ensaio_descricao.lower() not in ensaio_desc.lower():
                        continue
                    
                    # Se tempo_trabalho não está no JSON, buscar do modelo Ensaio
                    if ensaio_id and not tempo_trabalho:
                        if ensaio_id not in ensaios_cache:
                            try:
                                ensaio_modelo = Ensaio.objects.get(id=ensaio_id)
                                ensaios_cache[ensaio_id] = {
                                    'tempo_previsto': ensaio_modelo.tempo_previsto,
                                    'tempo_trabalho': ensaio_modelo.tempo_trabalho
                                }
                            except Ensaio.DoesNotExist:
                                ensaios_cache[ensaio_id] = {
                                    'tempo_previsto': None,
                                    'tempo_trabalho': None
                                }
                        
                        tempo_trabalho = ensaios_cache[ensaio_id]['tempo_trabalho']
                        if not tempo_previsto:
                            tempo_previsto = ensaios_cache[ensaio_id]['tempo_previsto']
                    
                    tempo_prev_min = tempo_para_minutos(tempo_previsto)
                    tempo_trab_min = tempo_para_minutos(tempo_trabalho)
                    
                    # Criar chave única para este ensaio (id + origem)
                    ensaio_key = f"ensaio_{ensaio_id}"
                    
                    # Armazenar/substituir com o ensaio mais recente
                    analises_agrupadas[analise_id]['ensaios_por_id'][ensaio_key] = {
                        'ensaio_id': ensaio_id,
                        'ensaio_descricao': ensaio_desc,
                        'tempo_previsto_min': tempo_prev_min,
                        'tempo_trabalho_min': tempo_trab_min,
                        'origem': 'ensaio',
                        'tipo_contador': 'diretos'
                    }
            
            except (json.JSONDecodeError, TypeError):
                continue
        
        # Processar ensaios dentro dos cálculos
        if apenas_finalizadas:
            calculos_queryset = AnaliseCalculo.objects.filter(
                analise__finalizada_at__gte=data_inicial,
                analise__finalizada_at__lte=data_final,
                analise__finalizada=True
            ).select_related('analise', 'analise__amostra')
        else:
            calculos_queryset = AnaliseCalculo.objects.filter(
                analise__data__gte=data_inicial,
                analise__data__lte=data_final
            ).select_related('analise', 'analise__amostra')
        
        # Filtrar por análises específicas se fornecido
        if analise_ids:
            calculos_queryset = calculos_queryset.filter(analise_id__in=analise_ids)
        
        # Filtrar por local de coleta da amostra se fornecido
        if local_coleta:
            if isinstance(local_coleta, list):
                from django.db.models import Q
                filtros_local = Q()
                for local in local_coleta:
                    filtros_local |= Q(analise__amostra__local_coleta__icontains=local)
                calculos_queryset = calculos_queryset.filter(filtros_local)
            else:
                calculos_queryset = calculos_queryset.filter(analise__amostra__local_coleta__icontains=local_coleta)
        
        # Filtrar por laboratório da amostra se fornecido
        if laboratorio:
            if isinstance(laboratorio, list):
                from django.db.models import Q
                filtros_lab = Q()
                for lab in laboratorio:
                    filtros_lab |= Q(analise__amostra__laboratorio__icontains=lab)
                calculos_queryset = calculos_queryset.filter(filtros_lab)
            else:
                calculos_queryset = calculos_queryset.filter(analise__amostra__laboratorio__icontains=laboratorio)
        
        for analise_calculo in calculos_queryset:
            analise = analise_calculo.analise
            analise_id = analise.id
            
            # Inicializar se ainda não existe
            if analise_id not in analises_agrupadas:
                analises_agrupadas[analise_id] = {
                    'analise_id': analise_id,
                    'amostra_numero': analise.amostra.numero if analise.amostra else None,
                    'laboratorio': analise.amostra.laboratorio if (analise.amostra and analise.amostra.laboratorio) else None,
                    'data_finalizacao': str(analise.finalizada_at) if analise.finalizada_at else None,
                    'tempo_previsto_total_minutos': 0,
                    'tempo_trabalho_total_minutos': 0,
                    'quantidade_ensaios': 0,
                    'quantidade_ensaios_diretos': 0,
                    'quantidade_ensaios_calculos': 0,
                    'ensaios_detalhes': [],
                    'ensaios_por_id': {}  # Rastreia o último ensaio de cada ID
                }
            
            try:
                # Parsear JSON dos ensaios do cálculo
                if isinstance(analise_calculo.ensaios_utilizados, list):
                    ensaios_json = analise_calculo.ensaios_utilizados
                elif isinstance(analise_calculo.ensaios_utilizados, str):
                    ensaios_json = json.loads(analise_calculo.ensaios_utilizados)
                else:
                    continue
                
                # Processar cada ensaio do cálculo
                for ensaio in ensaios_json:
                    ensaio_id = ensaio.get('id')
                    ensaio_desc = ensaio.get('descricao', 'Sem descrição')
                    tempo_previsto = ensaio.get('tempo_previsto')
                    tempo_trabalho = ensaio.get('tempo_trabalho')
                    
                    # Filtrar por descrição se fornecida
                    if ensaio_descricao and ensaio_descricao.lower() not in ensaio_desc.lower():
                        continue
                    
                    # Se tempo_trabalho não está no JSON, buscar do modelo Ensaio
                    if ensaio_id and not tempo_trabalho:
                        if ensaio_id not in ensaios_cache:
                            try:
                                ensaio_modelo = Ensaio.objects.get(id=ensaio_id)
                                ensaios_cache[ensaio_id] = {
                                    'tempo_previsto': ensaio_modelo.tempo_previsto,
                                    'tempo_trabalho': ensaio_modelo.tempo_trabalho
                                }
                            except Ensaio.DoesNotExist:
                                ensaios_cache[ensaio_id] = {
                                    'tempo_previsto': None,
                                    'tempo_trabalho': None
                                }
                        
                        tempo_trabalho = ensaios_cache[ensaio_id]['tempo_trabalho']
                        if not tempo_previsto:
                            tempo_previsto = ensaios_cache[ensaio_id]['tempo_previsto']
                    
                    tempo_prev_min = tempo_para_minutos(tempo_previsto)
                    tempo_trab_min = tempo_para_minutos(tempo_trabalho)
                    
                    # Criar chave única para este ensaio (id + origem calculo)
                    ensaio_key = f"calculo_{ensaio_id}_{analise_calculo.calculos}"
                    
                    # Armazenar/substituir com o ensaio mais recente
                    analises_agrupadas[analise_id]['ensaios_por_id'][ensaio_key] = {
                        'ensaio_id': ensaio_id,
                        'ensaio_descricao': f"{ensaio_desc} (via {analise_calculo.calculos})",
                        'tempo_previsto_min': tempo_prev_min,
                        'tempo_trabalho_min': tempo_trab_min,
                        'origem': 'calculo',
                        'calculo': analise_calculo.calculos,
                        'tipo_contador': 'calculos'
                    }
            
            except (json.JSONDecodeError, TypeError):
                continue
        
        # Processar campos JSON do modelo Analise que contêm ensaios
        campos_json_analise = [
            'substrato', 'superficial', 'retracao', 'elasticidade', 
            'flexao', 'compressao', 'peneiras', 'peneiras_umidas',
            'variacao_dimensional', 'variacao_massa', 'tracao_normal',
            'tracao_submersa', 'tracao_estufa', 'tracao_tempo_aberto',
            'modulo_elasticidade', 'deslizamento'
        ]
        
        # Buscar todas as análises do período para processar campos JSON
        if apenas_finalizadas:
            analises_periodo = Analise.objects.filter(
                finalizada_at__gte=data_inicial,
                finalizada_at__lte=data_final,
                finalizada=True
            ).select_related('amostra')
        else:
            analises_periodo = Analise.objects.filter(
                data__gte=data_inicial,
                data__lte=data_final
            ).select_related('amostra')
        
        # Filtrar por análises específicas se fornecido
        if analise_ids:
            analises_periodo = analises_periodo.filter(id__in=analise_ids)
        
        # Filtrar por local de coleta da amostra se fornecido
        if local_coleta:
            if isinstance(local_coleta, list):
                from django.db.models import Q
                filtros_local = Q()
                for local in local_coleta:
                    filtros_local |= Q(amostra__local_coleta__icontains=local)
                analises_periodo = analises_periodo.filter(filtros_local)
            else:
                analises_periodo = analises_periodo.filter(amostra__local_coleta__icontains=local_coleta)
        
        # Filtrar por laboratório da amostra se fornecido
        if laboratorio:
            if isinstance(laboratorio, list):
                from django.db.models import Q
                filtros_lab = Q()
                for lab in laboratorio:
                    filtros_lab |= Q(amostra__laboratorio__icontains=lab)
                analises_periodo = analises_periodo.filter(filtros_lab)
            else:
                analises_periodo = analises_periodo.filter(amostra__laboratorio__icontains=laboratorio)
        
        for analise in analises_periodo:
            analise_id = analise.id
            
            # Inicializar se ainda não existe
            if analise_id not in analises_agrupadas:
                analises_agrupadas[analise_id] = {
                    'analise_id': analise_id,
                    'amostra_numero': analise.amostra.numero if analise.amostra else None,
                    'laboratorio': analise.amostra.laboratorio if (analise.amostra and analise.amostra.laboratorio) else None,
                    'data_finalizacao': str(analise.finalizada_at) if analise.finalizada_at else None,
                    'tempo_previsto_total_minutos': 0,
                    'tempo_trabalho_total_minutos': 0,
                    'quantidade_ensaios': 0,
                    'quantidade_ensaios_diretos': 0,
                    'quantidade_ensaios_calculos': 0,
                    'quantidade_ensaios_campos_json': 0,
                    'ensaios_detalhes': [],
                    'ensaios_por_id': {}  # Rastreia o último ensaio de cada ID
                }
            
            # Processar cada campo JSON
            for campo_nome in campos_json_analise:
                campo_valor = getattr(analise, campo_nome, None)
                
                if not campo_valor:
                    continue
                
                try:
                    # Se for string, parsear JSON
                    if isinstance(campo_valor, str):
                        campo_json = json.loads(campo_valor)
                    else:
                        campo_json = campo_valor
                    
                    # Verificar se é uma lista de ensaios
                    if isinstance(campo_json, list):
                        for item in campo_json:
                            if isinstance(item, dict):
                                ensaio_id = item.get('id')
                                ensaio_desc = item.get('descricao', campo_nome.replace('_', ' ').title())
                                tempo_previsto = item.get('tempo_previsto')
                                tempo_trabalho = item.get('tempo_trabalho')
                                
                                # Filtrar por descrição se fornecida
                                if ensaio_descricao and ensaio_descricao.lower() not in ensaio_desc.lower():
                                    continue
                                
                                # Buscar do modelo Ensaio se necessário
                                if ensaio_id and not tempo_trabalho:
                                    if ensaio_id not in ensaios_cache:
                                        try:
                                            ensaio_modelo = Ensaio.objects.get(id=ensaio_id)
                                            ensaios_cache[ensaio_id] = {
                                                'tempo_previsto': ensaio_modelo.tempo_previsto,
                                                'tempo_trabalho': ensaio_modelo.tempo_trabalho
                                            }
                                        except Ensaio.DoesNotExist:
                                            ensaios_cache[ensaio_id] = {
                                                'tempo_previsto': None,
                                                'tempo_trabalho': None
                                            }
                                    
                                    tempo_trabalho = ensaios_cache[ensaio_id]['tempo_trabalho']
                                    if not tempo_previsto:
                                        tempo_previsto = ensaios_cache[ensaio_id]['tempo_previsto']
                                
                                tempo_prev_min = tempo_para_minutos(tempo_previsto)
                                tempo_trab_min = tempo_para_minutos(tempo_trabalho)
                                
                                # Criar chave única para este ensaio
                                ensaio_key = f"json_{campo_nome}_{ensaio_id}"
                                
                                # Armazenar/substituir com o ensaio mais recente
                                analises_agrupadas[analise_id]['ensaios_por_id'][ensaio_key] = {
                                    'ensaio_id': ensaio_id,
                                    'ensaio_descricao': f"{ensaio_desc} ({campo_nome})",
                                    'tempo_previsto_min': tempo_prev_min,
                                    'tempo_trabalho_min': tempo_trab_min,
                                    'origem': 'campo_json',
                                    'campo': campo_nome,
                                    'tipo_contador': 'campos_json'
                                }
                    
                    # Verificar se é um dicionário com campos tempo_previsto/tempo_trabalho diretos
                    elif isinstance(campo_json, dict):
                        ensaio_desc = campo_json.get('descricao', campo_nome.replace('_', ' ').title())
                        tempo_previsto = campo_json.get('tempo_previsto')
                        tempo_trabalho = campo_json.get('tempo_trabalho')
                        
                        # Filtrar por descrição se fornecida
                        if ensaio_descricao and ensaio_descricao.lower() not in ensaio_desc.lower():
                            continue
                        
                        if tempo_previsto or tempo_trabalho:
                            tempo_prev_min = tempo_para_minutos(tempo_previsto)
                            tempo_trab_min = tempo_para_minutos(tempo_trabalho)
                            
                            # Criar chave única para este campo
                            ensaio_key = f"json_{campo_nome}"
                            
                            # Armazenar/substituir com o ensaio mais recente
                            analises_agrupadas[analise_id]['ensaios_por_id'][ensaio_key] = {
                                'ensaio_id': None,
                                'ensaio_descricao': campo_nome.replace('_', ' ').title(),
                                'tempo_previsto_min': tempo_prev_min,
                                'tempo_trabalho_min': tempo_trab_min,
                                'origem': 'campo_json',
                                'campo': campo_nome,
                                'tipo_contador': 'campos_json'
                            }
                
                except (json.JSONDecodeError, TypeError, AttributeError):
                    continue
        
        # Processar ensaios_por_id para criar listas finais e calcular totais
        for analise_id in analises_agrupadas:
            dados = analises_agrupadas[analise_id]
            
            # Processar cada ensaio único e calcular totais
            for ensaio_data in dados['ensaios_por_id'].values():
                tempo_prev_min = ensaio_data['tempo_previsto_min']
                tempo_trab_min = ensaio_data['tempo_trabalho_min']
                
                # Atualizar totais
                dados['tempo_previsto_total_minutos'] += tempo_prev_min
                dados['tempo_trabalho_total_minutos'] += tempo_trab_min
                dados['quantidade_ensaios'] += 1
                
                # Atualizar contadores específicos
                tipo_contador = ensaio_data['tipo_contador']
                if tipo_contador == 'diretos':
                    dados['quantidade_ensaios_diretos'] += 1
                elif tipo_contador == 'calculos':
                    dados['quantidade_ensaios_calculos'] += 1
                elif tipo_contador == 'campos_json':
                    dados['quantidade_ensaios_campos_json'] += 1
                
                # Adicionar aos detalhes formatados
                detalhes = {
                    'ensaio_id': ensaio_data['ensaio_id'],
                    'ensaio_descricao': ensaio_data['ensaio_descricao'],
                    'tempo_previsto': minutos_para_horas_str(tempo_prev_min),
                    'tempo_trabalho': minutos_para_horas_str(tempo_trab_min),
                    'origem': ensaio_data['origem']
                }
                
                # Adicionar campo se existir
                if 'campo' in ensaio_data:
                    detalhes['campo'] = ensaio_data['campo']
                
                dados['ensaios_detalhes'].append(detalhes)
            
            # Remover dicionário temporário
            del dados['ensaios_por_id']
        
        # Formatar resultados
        if agrupar_por == 'local_coleta':
            # Agrupar por local de coleta
            grupos = {}
            for analise_id, dados in analises_agrupadas.items():
                if ensaio_descricao and dados['quantidade_ensaios'] == 0:
                    continue
                
                # Extrair local_coleta da amostra
                amostra = dados.get('amostra_numero', '')
                if amostra:
                    # Assumindo que o local está no formato do número da amostra
                    # Adaptar conforme necessário baseado no formato real
                    partes = amostra.split()
                    local = partes[0] if partes else 'Não especificado'
                else:
                    local = 'Não especificado'
                
                if local not in grupos:
                    grupos[local] = {
                        'local_coleta': local,
                        'tempo_previsto_minutos': 0,
                        'tempo_trabalho_minutos': 0,
                        'quantidade_analises': 0,
                        'laboratorios': set()
                    }
                
                grupos[local]['tempo_previsto_minutos'] += dados['tempo_previsto_total_minutos']
                grupos[local]['tempo_trabalho_minutos'] += dados['tempo_trabalho_total_minutos']
                grupos[local]['quantidade_analises'] += 1
                if dados.get('laboratorio'):
                    grupos[local]['laboratorios'].add(dados['laboratorio'])
            
            # Calcular totais gerais para percentuais
            tempo_previsto_geral = sum(g['tempo_previsto_minutos'] for g in grupos.values())
            tempo_trabalho_geral = sum(g['tempo_trabalho_minutos'] for g in grupos.values())
            
            resultados = []
            for local, grupo_dados in grupos.items():
                tempo_prev_min = grupo_dados['tempo_previsto_minutos']
                tempo_trab_min = grupo_dados['tempo_trabalho_minutos']
                
                # Calcular percentuais
                percentual_previsto = (tempo_prev_min / tempo_previsto_geral * 100) if tempo_previsto_geral > 0 else 0
                percentual_trabalho = (tempo_trab_min / tempo_trabalho_geral * 100) if tempo_trabalho_geral > 0 else 0
                
                resultados.append({
                    'local_coleta': local,
                    'tempo_previsto': minutos_para_horas_str(tempo_prev_min),
                    'tempo_trabalho': minutos_para_horas_str(tempo_trab_min),
                    'laboratorio': ', '.join(sorted(grupo_dados['laboratorios'])) if grupo_dados['laboratorios'] else 'Não especificado',
                    'percentual_previsto': round(percentual_previsto, 2),
                    'percentual_trabalho': round(percentual_trabalho, 2),
                    'tempo_previsto_minutos': round(tempo_prev_min, 2),
                    'tempo_trabalho_minutos': round(tempo_trab_min, 2),
                    'quantidade_analises': grupo_dados['quantidade_analises']
                })
            
            resultados.sort(key=lambda x: x['local_coleta'])
            
            # Adicionar linha de totais aos resultados
            resultados.append({
                'local_coleta': 'TOTAL',
                'tempo_previsto': minutos_para_horas_str(tempo_previsto_geral),
                'tempo_trabalho': minutos_para_horas_str(tempo_trabalho_geral),
                'laboratorio': 'Todos',
                'percentual_previsto': 100.00,
                'percentual_trabalho': 100.00,
                'tempo_previsto_minutos': round(tempo_previsto_geral, 2),
                'tempo_trabalho_minutos': round(tempo_trabalho_geral, 2),
                'quantidade_analises': sum(r['quantidade_analises'] for r in resultados if r['local_coleta'] != 'TOTAL')
            })
            
            diferenca_geral = tempo_trabalho_geral - tempo_previsto_geral
            eficiencia_geral = (tempo_previsto_geral / tempo_trabalho_geral * 100) if tempo_trabalho_geral > 0 else 0
            
            if formato_saida == 'dataframe':
                # Criar DataFrame do pandas com ordem específica das colunas
                df = pd.DataFrame(resultados)
                
                # Reordenar colunas para match exato com o formato solicitado
                colunas_ordenadas = [
                    'local_coleta',
                    'tempo_previsto', 
                    'tempo_trabalho',
                    'laboratorio',
                    'percentual_previsto',
                    'percentual_trabalho'
                ]
                
                # Renomear colunas para formato de exibição
                df_display = df[colunas_ordenadas].copy()
                df_display.columns = [
                    'LOCAL COLETA',
                    'TEMPO PREVISTO',
                    'TEMPO TRABALHO',
                    'LABORATORIO',
                    '% do total previsto',
                    '% do total trabalho'
                ]
                
                # Adicionar linha de totais
                total_row = pd.DataFrame([{
                    'LOCAL COLETA': 'TOTAL',
                    'TEMPO PREVISTO': minutos_para_horas_str(tempo_previsto_geral),
                    'TEMPO TRABALHO': minutos_para_horas_str(tempo_trabalho_geral),
                    'LABORATORIO': 'Todos',
                    '% do total previsto': 100.00,
                    '% do total trabalho': 100.00
                }])
                
                df_display = pd.concat([df_display, total_row], ignore_index=True)
                
                return Response({
                    'agrupamento': 'local_coleta',
                    'formato': 'dataframe',
                    'dataframe': df_display.to_dict('records'),
                    'dataframe_html': df_display.to_html(index=False, classes='table table-striped'),
                    'colunas': df_display.columns.tolist(),
                    'periodo': {
                        'data_inicial': data_inicial,
                        'data_final': data_final
                    },
                    'totais': {
                        'tempo_previsto_total': minutos_para_horas_str(tempo_previsto_geral),
                        'tempo_previsto_minutos': round(tempo_previsto_geral, 2),
                        'tempo_trabalho_total': minutos_para_horas_str(tempo_trabalho_geral),
                        'tempo_trabalho_minutos': round(tempo_trabalho_geral, 2),
                        'diferenca': minutos_para_horas_str(abs(diferenca_geral)),
                        'diferenca_minutos': round(diferenca_geral, 2),
                        'percentual_previsto': 100.00,
                        'percentual_trabalho': 100.00
                    },
                    'metadados': {
                        'quantidade_analises_total': sum(r['quantidade_analises'] for r in resultados),
                        'total_grupos': len(resultados)
                    }
                })
            
            return Response({
                'agrupamento': 'local_coleta',
                'total_grupos': len(resultados),
                'periodo': {
                    'data_inicial': data_inicial,
                    'data_final': data_final
                },
                'totais_gerais': {
                    'tempo_previsto_total': minutos_para_horas_str(tempo_previsto_geral),
                    'tempo_previsto_minutos': round(tempo_previsto_geral, 2),
                    'tempo_trabalho_total': minutos_para_horas_str(tempo_trabalho_geral),
                    'tempo_trabalho_minutos': round(tempo_trabalho_geral, 2),
                    'diferenca': minutos_para_horas_str(abs(diferenca_geral)),
                    'diferenca_minutos': round(diferenca_geral, 2),
                    'status': 'No prazo' if diferenca_geral <= 0 else 'Atrasado',
                    'eficiencia_percentual': round(eficiencia_geral, 2)
                },
                'resultados': resultados
            })
        
        elif agrupar_por == 'laboratorio':
            # Agrupar por laboratório
            grupos = {}
            for analise_id, dados in analises_agrupadas.items():
                if ensaio_descricao and dados['quantidade_ensaios'] == 0:
                    continue
                
                lab = dados.get('laboratorio', 'Não especificado')
                if not lab:
                    lab = 'Não especificado'
                
                if lab not in grupos:
                    grupos[lab] = {
                        'laboratorio': lab,
                        'tempo_previsto_minutos': 0,
                        'tempo_trabalho_minutos': 0,
                        'quantidade_analises': 0,
                        'locais_coleta': set()
                    }
                
                grupos[lab]['tempo_previsto_minutos'] += dados['tempo_previsto_total_minutos']
                grupos[lab]['tempo_trabalho_minutos'] += dados['tempo_trabalho_total_minutos']
                grupos[lab]['quantidade_analises'] += 1
                
                # Extrair local_coleta
                amostra = dados.get('amostra_numero', '')
                if amostra:
                    partes = amostra.split()
                    local = partes[0] if partes else None
                    if local:
                        grupos[lab]['locais_coleta'].add(local)
            
            # Calcular totais gerais para percentuais
            tempo_previsto_geral = sum(g['tempo_previsto_minutos'] for g in grupos.values())
            tempo_trabalho_geral = sum(g['tempo_trabalho_minutos'] for g in grupos.values())
            
            resultados = []
            for lab, grupo_dados in grupos.items():
                tempo_prev_min = grupo_dados['tempo_previsto_minutos']
                tempo_trab_min = grupo_dados['tempo_trabalho_minutos']
                
                # Calcular percentuais
                percentual_previsto = (tempo_prev_min / tempo_previsto_geral * 100) if tempo_previsto_geral > 0 else 0
                percentual_trabalho = (tempo_trab_min / tempo_trabalho_geral * 100) if tempo_trabalho_geral > 0 else 0
                
                resultados.append({
                    'laboratorio': lab,
                    'tempo_previsto': minutos_para_horas_str(tempo_prev_min),
                    'tempo_trabalho': minutos_para_horas_str(tempo_trab_min),
                    'local_coleta': ', '.join(sorted(grupo_dados['locais_coleta'])) if grupo_dados['locais_coleta'] else 'Não especificado',
                    'percentual_previsto': round(percentual_previsto, 2),
                    'percentual_trabalho': round(percentual_trabalho, 2),
                    'tempo_previsto_minutos': round(tempo_prev_min, 2),
                    'tempo_trabalho_minutos': round(tempo_trab_min, 2),
                    'quantidade_analises': grupo_dados['quantidade_analises']
                })
            
            resultados.sort(key=lambda x: x['laboratorio'])
            
            # Adicionar linha de totais aos resultados
            resultados.append({
                'laboratorio': 'TOTAL',
                'tempo_previsto': minutos_para_horas_str(tempo_previsto_geral),
                'tempo_trabalho': minutos_para_horas_str(tempo_trabalho_geral),
                'local_coleta': 'Todos',
                'percentual_previsto': 100.00,
                'percentual_trabalho': 100.00,
                'tempo_previsto_minutos': round(tempo_previsto_geral, 2),
                'tempo_trabalho_minutos': round(tempo_trabalho_geral, 2),
                'quantidade_analises': sum(r['quantidade_analises'] for r in resultados if r['laboratorio'] != 'TOTAL')
            })
            
            diferenca_geral = tempo_trabalho_geral - tempo_previsto_geral
            eficiencia_geral = (tempo_previsto_geral / tempo_trabalho_geral * 100) if tempo_trabalho_geral > 0 else 0
            
            if formato_saida == 'dataframe':
                # Criar DataFrame do pandas com ordem específica das colunas
                df = pd.DataFrame(resultados)
                
                # Reordenar colunas para formato de laboratório
                colunas_ordenadas = [
                    'laboratorio',
                    'tempo_previsto', 
                    'tempo_trabalho',
                    'local_coleta',
                    'percentual_previsto',
                    'percentual_trabalho'
                ]
                
                # Renomear colunas para formato de exibição
                df_display = df[colunas_ordenadas].copy()
                df_display.columns = [
                    'LABORATORIO',
                    'TEMPO PREVISTO',
                    'TEMPO TRABALHO',
                    'LOCAL COLETA',
                    '% do total previsto',
                    '% do total trabalho'
                ]
                
                # Adicionar linha de totais
                total_row = pd.DataFrame([{
                    'LABORATORIO': 'TOTAL',
                    'TEMPO PREVISTO': minutos_para_horas_str(tempo_previsto_geral),
                    'TEMPO TRABALHO': minutos_para_horas_str(tempo_trabalho_geral),
                    'LOCAL COLETA': 'Todos',
                    '% do total previsto': 100.00,
                    '% do total trabalho': 100.00
                }])
                
                df_display = pd.concat([df_display, total_row], ignore_index=True)
                
                return Response({
                    'agrupamento': 'laboratorio',
                    'formato': 'dataframe',
                    'dataframe': df_display.to_dict('records'),
                    'dataframe_html': df_display.to_html(index=False, classes='table table-striped'),
                    'colunas': df_display.columns.tolist(),
                    'periodo': {
                        'data_inicial': data_inicial,
                        'data_final': data_final
                    },
                    'totais': {
                        'tempo_previsto_total': minutos_para_horas_str(tempo_previsto_geral),
                        'tempo_previsto_minutos': round(tempo_previsto_geral, 2),
                        'tempo_trabalho_total': minutos_para_horas_str(tempo_trabalho_geral),
                        'tempo_trabalho_minutos': round(tempo_trabalho_geral, 2),
                        'diferenca': minutos_para_horas_str(abs(diferenca_geral)),
                        'diferenca_minutos': round(diferenca_geral, 2),
                        'percentual_previsto': 100.00,
                        'percentual_trabalho': 100.00
                    },
                    'metadados': {
                        'quantidade_analises_total': sum(r['quantidade_analises'] for r in resultados),
                        'total_grupos': len(resultados)
                    }
                })
            
            return Response({
                'agrupamento': 'laboratorio',
                'total_grupos': len(resultados),
                'periodo': {
                    'data_inicial': data_inicial,
                    'data_final': data_final
                },
                'totais_gerais': {
                    'tempo_previsto_total': minutos_para_horas_str(tempo_previsto_geral),
                    'tempo_previsto_minutos': round(tempo_previsto_geral, 2),
                    'tempo_trabalho_total': minutos_para_horas_str(tempo_trabalho_geral),
                    'tempo_trabalho_minutos': round(tempo_trabalho_geral, 2),
                    'diferenca': minutos_para_horas_str(abs(diferenca_geral)),
                    'diferenca_minutos': round(diferenca_geral, 2),
                    'status': 'No prazo' if diferenca_geral <= 0 else 'Atrasado',
                    'eficiencia_percentual': round(eficiencia_geral, 2)
                },
                'resultados': resultados
            })
        
        else:
            # Agrupar por análise (comportamento padrão)
            resultados = []
            for analise_id, dados in analises_agrupadas.items():
                # Se ensaio_descricao foi fornecido e a análise não tem nenhum ensaio correspondente, pular
                if ensaio_descricao and dados['quantidade_ensaios'] == 0:
                    continue
                
                tempo_prev_min = dados['tempo_previsto_total_minutos']
                tempo_trab_min = dados['tempo_trabalho_total_minutos']
                
                # Calcular diferença e eficiência
                diferenca_minutos = tempo_trab_min - tempo_prev_min
                eficiencia = (tempo_prev_min / tempo_trab_min * 100) if tempo_trab_min > 0 else 0
                
                resultados.append({
                    'analise_id': dados['analise_id'],
                    'amostra_numero': dados['amostra_numero'],
                    'laboratorio': dados['laboratorio'],
                    'data_finalizacao': dados['data_finalizacao'],
                    'tempo_previsto_total': minutos_para_horas_str(tempo_prev_min),
                    'tempo_previsto_minutos': round(tempo_prev_min, 2),
                    'tempo_trabalho_total': minutos_para_horas_str(tempo_trab_min),
                    'tempo_trabalho_minutos': round(tempo_trab_min, 2),
                    # 'diferenca': minutos_para_horas_str(abs(diferenca_minutos)),
                    # 'diferenca_minutos': round(diferenca_minutos, 2),
                    # 'status': 'No prazo' if diferenca_minutos <= 0 else 'Atrasado',
                    # 'eficiencia_percentual': round(eficiencia, 2),
                    # 'quantidade_ensaios': dados['quantidade_ensaios'],
                    # 'quantidade_ensaios_diretos': dados['quantidade_ensaios_diretos'],
                    # 'quantidade_ensaios_calculos': dados['quantidade_ensaios_calculos'],
                    # 'quantidade_ensaios_campos_json': dados.get('quantidade_ensaios_campos_json', 0),
                    # 'ensaios_detalhes': dados['ensaios_detalhes']
                })
            
            # Ordenar por ID da análise (mais recente primeiro)
            resultados.sort(key=lambda x: x['analise_id'], reverse=True)
            
            # Calcular totais gerais de todas as análises
            tempo_previsto_geral = sum(r['tempo_previsto_minutos'] for r in resultados)
            tempo_trabalho_geral = sum(r['tempo_trabalho_minutos'] for r in resultados)
            diferenca_geral = tempo_trabalho_geral - tempo_previsto_geral
            eficiencia_geral = (tempo_previsto_geral / tempo_trabalho_geral * 100) if tempo_trabalho_geral > 0 else 0
            
            if formato_saida == 'dataframe':
                # Criar DataFrame do pandas
                df = pd.DataFrame(resultados)
                
                return Response({
                    'agrupamento': 'analise',
                    'formato': 'dataframe',
                    'dataframe': df.to_dict('records'),
                    'dataframe_html': df.to_html(index=False, classes='table table-striped'),
                    'colunas': df.columns.tolist(),
                    'total_analises': len(resultados),
                    'periodo': {
                        'data_inicial': data_inicial,
                        'data_final': data_final
                    },
                    'totais_gerais': {
                        'tempo_previsto_total': minutos_para_horas_str(tempo_previsto_geral),
                        'tempo_previsto_minutos': round(tempo_previsto_geral, 2),
                        'tempo_trabalho_total': minutos_para_horas_str(tempo_trabalho_geral),
                        'tempo_trabalho_minutos': round(tempo_trabalho_geral, 2),
                        # 'diferenca': minutos_para_horas_str(abs(diferenca_geral)),
                        # 'diferenca_minutos': round(diferenca_geral, 2),
                        # 'status': 'No prazo' if diferenca_geral <= 0 else 'Atrasado',
                        # 'eficiencia_percentual': round(eficiencia_geral, 2)
                    }
                })
            
            return Response({
                'agrupamento': 'analise',
                'total_analises': len(resultados),
                'periodo': {
                    'data_inicial': data_inicial,
                    'data_final': data_final
                },
                'totais_gerais': {
                    'tempo_previsto_total': minutos_para_horas_str(tempo_previsto_geral),
                    'tempo_previsto_minutos': round(tempo_previsto_geral, 2),
                    'tempo_trabalho_total': minutos_para_horas_str(tempo_trabalho_geral),
                    'tempo_trabalho_minutos': round(tempo_trabalho_geral, 2),
                    # 'diferenca': minutos_para_horas_str(abs(diferenca_geral)),
                    # 'diferenca_minutos': round(diferenca_geral, 2),
                    # 'status': 'No prazo' if diferenca_geral <= 0 else 'Atrasado',
                    # 'eficiencia_percentual': round(eficiencia_geral, 2)
                },
                'resultados': resultados
            })
    
class AnaliseCalculoViewSet(viewsets.ModelViewSet):
    queryset = AnaliseCalculo.objects.all()
    serializer_class = AnaliseCalculoSerializer

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='byCalculo')
    def byCalculo(self, request):
        calculos = request.query_params.get('calculo')
        print('Nome',calculos)
        if not calculos:
            return Response({"error": "Calculo parameter is required"}, status=400)
        try:
            resultados = AnaliseCalculo.objects.filter(calculos=calculos)
            serializer = self.get_serializer(resultados, many=True)
            return Response(serializer.data)
        except AnaliseCalculo.DoesNotExist:
            return Response({"error": "Calculo not found"}, status=404)

    @action(detail=False, methods=['post'], url_path='medias-por-periodo')
    def medias_por_periodo(self, request):
        """
        Retorna as médias dos resultados de cálculos agrupados por ensaio/cálculo
        dentro de um período específico.
        
        Parâmetros esperados (POST):
        - calculo: descrição do cálculo (opcional) - agrupa por nome
        - calculos_descricoes: lista de descrições de cálculos (opcional)
        - calculos_ids: lista de IDs de cálculos (opcional) - agrupa por ID
        - produto_ids: lista de IDs de produtos da amostra (opcional)
        - agrupar_por: 'id' ou 'descricao' (padrão: 'id' se calculos_ids fornecido, senão 'descricao')
        - data_inicio: data inicial no formato YYYY-MM-DD
        - data_fim: data final no formato YYYY-MM-DD
        """
        from django.db.models import Avg, Count, Min, Max, Q
        from datetime import datetime
        
        data = request.data
        calculo_descricao = data.get('calculo')
        calculos_descricoes = data.get('calculos_descricoes', [])
        calculos_ids = data.get('calculos_ids', [])
        produto_ids = data.get('produto_ids', [])
        agrupar_por = data.get('agrupar_por', 'id' if calculos_ids else 'descricao')
        data_inicial = data.get('data_inicio')
        data_final = data.get('data_fim')
        
        # Validações
        if not data_inicial or not data_final:
            return Response({
                "error": "Parâmetros 'data_inicial' e 'data_final' são obrigatórios (formato: YYYY-MM-DD)"
            }, status=400)
        
        try:
            # Converter strings de data para objetos datetime
            data_inicial_obj = datetime.strptime(data_inicial, '%Y-%m-%d')
            data_final_obj = datetime.strptime(data_final, '%Y-%m-%d')
            
            # Validar que data inicial é menor que data final
            if data_inicial_obj > data_final_obj:
                return Response({
                    "error": "A data_inicial deve ser anterior à data_final"
                }, status=400)
            
        except ValueError:
            return Response({
                "error": "Formato de data inválido. Use YYYY-MM-DD"
            }, status=400)
        
        # Iniciar queryset base com filtro de período (sem duplicata/reanálise:
        # é a mesma amostra medida de novo e pesaria duas vezes na média)
        queryset = AnaliseCalculo.objects.filter(
            analise__data__gte=data_inicial,
            analise__data__lte=data_final,
            #analise__finalizada=True
        ).select_related('analise', 'analise__amostra')
        queryset = sem_derivadas(queryset, 'analise__amostra__')
        
        # Filtrar por cálculo(s) se fornecido
        if calculos_descricoes:
            if isinstance(calculos_descricoes, list) and len(calculos_descricoes) > 0:
                filtros_calc = Q()
                for desc in calculos_descricoes:
                    filtros_calc |= Q(calculos__icontains=desc)
                queryset = queryset.filter(filtros_calc)
            else:
                queryset = queryset.filter(calculos__icontains=calculos_descricoes)
        elif calculo_descricao:
            queryset = queryset.filter(calculos__icontains=calculo_descricao)
        
        # Filtrar por cálculos se fornecidos
        if calculos_ids:
            calculos_ids = [int(id) for id in calculos_ids]
            filtros_calculos = Q()
            for calculo_id in calculos_ids:
                filtros_calculos |= Q(ensaios_utilizados__icontains=f'"id": {calculo_id}')
            queryset = queryset.filter(filtros_calculos)
        
        # Filtrar por produto da amostra se fornecido
        if produto_ids:
            if isinstance(produto_ids, list):
                queryset = queryset.filter(analise__amostra__produto_amostra_id__in=produto_ids)
            else:
                queryset = queryset.filter(analise__amostra__produto_amostra_id=produto_ids)
        
        # Processar resultados manualmente
        resultados_por_calculo = {}
        
        for analise_calculo in queryset:
            calculo_nome = analise_calculo.calculos
            ensaios_utilizados = analise_calculo.ensaios_utilizados
            analise_id = analise_calculo.analise_id
            amostra_numero = analise_calculo.analise.amostra.numero if analise_calculo.analise.amostra else None
            
            if agrupar_por == 'descricao':
                # Agrupar apenas por descrição do cálculo
                chave = calculo_nome
                
                if chave not in resultados_por_calculo:
                    resultados_por_calculo[chave] = {
                        'nome': calculo_nome,
                        'valores_por_analise': {},  # Rastrear por análise
                        'quantidade': 0
                    }
                
                # Armazenar apenas o último resultado desta análise para este cálculo
                if analise_calculo.resultados is not None:
                    resultados_por_calculo[chave]['valores_por_analise'][analise_id] = {
                        'valor': analise_calculo.resultados,
                        'amostra_numero': amostra_numero
                    }
            else:
                # Agrupar por ID de cálculo
                if not ensaios_utilizados:
                    continue
                
                # Dicionário para rastrear o último resultado de cada cálculo nesta análise
                calculos_nesta_analise = {}
                
                # Encontrar os IDs dos cálculos neste registro (o último sobrescreve)
                for ensaio in ensaios_utilizados:
                    if isinstance(ensaio, dict):
                        ensaio_id = ensaio.get('id')
                        if ensaio_id:
                            # Se calculos_ids foi fornecido, verificar se este ID está na lista
                            if not calculos_ids or ensaio_id in calculos_ids:
                                calculos_nesta_analise[ensaio_id] = True
                
                # Se não encontrou nenhum ID relevante, pular este registro
                if not calculos_nesta_analise:
                    continue
                
                # Agrupar por cada ID de cálculo encontrado
                for calculo_id in calculos_nesta_analise.keys():
                    # Criar chave única combinando ID e nome
                    chave = f"{calculo_id}|{calculo_nome}"
                    
                    if chave not in resultados_por_calculo:
                        resultados_por_calculo[chave] = {
                            'id': calculo_id,
                            'nome': calculo_nome,
                            'valores_por_analise': {},  # Rastrear por análise
                            'quantidade': 0
                        }
                    
                    # Armazenar apenas o último resultado desta análise para este cálculo
                    if analise_calculo.resultados is not None:
                        resultados_por_calculo[chave]['valores_por_analise'][analise_id] = {
                            'valor': analise_calculo.resultados,
                            'amostra_numero': amostra_numero
                        }
        
        # Calcular médias usando apenas um valor por análise
        resultados = []
        for chave, dados in resultados_por_calculo.items():
            # Extrair valores únicos por análise
            valores = []
            detalhes = []
            for analise_id, info in dados['valores_por_analise'].items():
                valores.append(info['valor'])
                detalhes.append({
                    'analise_id': analise_id,
                    'amostra_numero': info['amostra_numero'],
                    'valor': info['valor']
                })
            
            if valores:
                resultado = {
                    'calculo': dados['nome'],
                    'media': round(sum(valores) / len(valores), 4),
                    'quantidade_analises': len(valores),
                    'valor_minimo': min(valores),
                    'valor_maximo': max(valores),
                    'detalhes': detalhes,
                    'periodo': {
                        'data_inicial': data_inicial,
                        'data_final': data_final
                    }
                }
                # Adicionar ID apenas se agrupando por ID
                if agrupar_por == 'id':
                    resultado['calculo_id'] = dados['id']
                
                resultados.append(resultado)
        
        return Response({
            'total_calculos': len(resultados),
            'resultados': resultados
        })
    
    @action(detail=False, methods=['post'], url_path='totais-tempo-por-periodo')
    def totais_tempo_por_periodo(self, request):
        """
        Retorna os totais de tempo previsto e tempo trabalhado dos ensaios
        contidos nos cálculos, agrupados por período e cálculo.
        
        Parâmetros esperados (POST):
        - data_inicial: data inicial no formato YYYY-MM-DD (obrigatório)
        - data_final: data final no formato YYYY-MM-DD (obrigatório)
        - calculo_descricao: descrição do cálculo para filtrar (opcional)
        - calculos_ids: lista de IDs de cálculos (opcional)
        - agrupar_por_calculo: boolean - se True, agrupa por cálculo (default: False)
        """
        from django.db.models import Q
        from datetime import datetime
        import json
        
        data = request.data
        data_inicial = data.get('data_inicial')
        data_final = data.get('data_final')
        calculo_descricao = data.get('calculo_descricao')
        calculos_ids = data.get('calculos_ids', [])
        agrupar_por_calculo = data.get('agrupar_por_calculo', False)
        
        # Validações
        if not data_inicial or not data_final:
            return Response({
                "error": "Parâmetros 'data_inicial' e 'data_final' são obrigatórios (formato: YYYY-MM-DD)"
            }, status=400)
        
        try:
            data_inicial_obj = datetime.strptime(data_inicial, '%Y-%m-%d')
            data_final_obj = datetime.strptime(data_final, '%Y-%m-%d')
            
            if data_inicial_obj > data_final_obj:
                return Response({
                    "error": "A data_inicial deve ser anterior à data_final"
                }, status=400)
        except ValueError:
            return Response({
                "error": "Formato de data inválido. Use YYYY-MM-DD"
            }, status=400)
        
        # Filtrar análises finalizadas no período
        queryset = AnaliseCalculo.objects.filter(
            analise__finalizada_at__gte=data_inicial,
            analise__finalizada_at__lte=data_final,
            analise__finalizada=True
        )
        
        # Filtrar por descrição do cálculo se fornecido
        if calculo_descricao:
            queryset = queryset.filter(calculos__icontains=calculo_descricao)
        
        # Filtrar por IDs de cálculos se fornecidos
        if calculos_ids:
            calculos_ids = [int(id) for id in calculos_ids]
            filtros_calculos = Q()
            for calculo_id in calculos_ids:
                filtros_calculos |= Q(ensaios_utilizados__icontains=f'"id": {calculo_id}')
            queryset = queryset.filter(filtros_calculos)
        
        # Função auxiliar para converter tempo em minutos
        def tempo_para_minutos(tempo_str):
            """
            Converte string de tempo para minutos.
            Formatos suportados: 
            - '2h', '30min', '1h30min'
            - '2 Horas', '540 Minutos', '90 minutos'
            - '2 Turnos' (considerando 8h por turno)
            - Números: '120' (assume minutos)
            """
            if not tempo_str:
                return 0
            
            tempo_str = str(tempo_str).lower().strip()
            total_minutos = 0
            
            try:
                # Remover acentos e normalizar
                tempo_str = tempo_str.replace('ç', 'c').replace('õ', 'o').replace('ã', 'a')
                
                # Turnos (8 horas cada)
                if 'turno' in tempo_str:
                    numero = ''.join(filter(str.isdigit, tempo_str.split('turno')[0]))
                    if numero:
                        return float(numero) * 8 * 60
                    return 0
                
                # Horas
                if 'hora' in tempo_str or 'h' in tempo_str:
                    # Separar por 'hora' ou 'h'
                    if 'hora' in tempo_str:
                        partes = tempo_str.split('hora')
                    else:
                        partes = tempo_str.split('h')
                    
                    # Extrair número antes de 'hora' ou 'h'
                    numero_str = partes[0].strip()
                    numero = ''.join(filter(lambda x: x.isdigit() or x == '.', numero_str))
                    if numero:
                        horas = float(numero)
                        total_minutos += horas * 60
                    
                    # Verificar se há minutos depois
                    if len(partes) > 1:
                        resto = partes[1]
                        if 'min' in resto:
                            numero_min = ''.join(filter(lambda x: x.isdigit() or x == '.', resto.split('min')[0]))
                            if numero_min:
                                total_minutos += float(numero_min)
                
                # Minutos
                elif 'min' in tempo_str:
                    numero = ''.join(filter(lambda x: x.isdigit() or x == '.', tempo_str.split('min')[0]))
                    if numero:
                        total_minutos += float(numero)
                
                # Apenas número (assume minutos)
                elif tempo_str.replace('.', '').replace(',', '').isdigit():
                    total_minutos = float(tempo_str.replace(',', '.'))
                
            except Exception as e:
                print(f"Erro ao converter tempo '{tempo_str}': {e}")
                return 0
            
            return total_minutos
        
        def minutos_para_horas_str(minutos):
            """Converte minutos para formato legível (ex: '2h 30min')"""
            if minutos == 0:
                return '0min'
            
            horas = int(minutos // 60)
            mins = int(minutos % 60)
            
            if horas > 0 and mins > 0:
                return f'{horas}h {mins}min'
            elif horas > 0:
                return f'{horas}h'
            else:
                return f'{mins}min'
        
        # Criar cache de ensaios do modelo
        from controleQualidade.ensaio.models import Ensaio
        ensaios_cache = {}
        
        # Processar resultados
        if agrupar_por_calculo:
            # Agrupar por cálculo
            calculos_agrupados = {}
            
            for analise_calculo in queryset:
                calculo_nome = analise_calculo.calculos
                
                if calculo_nome not in calculos_agrupados:
                    calculos_agrupados[calculo_nome] = {
                        'calculo_descricao': calculo_nome,
                        'tempo_previsto_total_minutos': 0,
                        'tempo_trabalho_total_minutos': 0,
                        'quantidade_execucoes': 0,
                        'ensaios_unicos': set()
                    }
                
                try:
                    # Parsear JSON dos ensaios
                    if isinstance(analise_calculo.ensaios_utilizados, list):
                        ensaios_json = analise_calculo.ensaios_utilizados
                    elif isinstance(analise_calculo.ensaios_utilizados, str):
                        ensaios_json = json.loads(analise_calculo.ensaios_utilizados)
                    else:
                        continue
                    
                    # Processar cada ensaio
                    for ensaio in ensaios_json:
                        ensaio_id = ensaio.get('id')
                        tempo_previsto = ensaio.get('tempo_previsto')
                        tempo_trabalho = ensaio.get('tempo_trabalho')
                        
                        if ensaio_id is None:
                            continue
                        
                        # Se tempo_trabalho não está no JSON, buscar do modelo Ensaio
                        if not tempo_trabalho:
                            if ensaio_id not in ensaios_cache:
                                try:
                                    ensaio_modelo = Ensaio.objects.get(id=ensaio_id)
                                    ensaios_cache[ensaio_id] = {
                                        'tempo_previsto': ensaio_modelo.tempo_previsto,
                                        'tempo_trabalho': ensaio_modelo.tempo_trabalho
                                    }
                                except Ensaio.DoesNotExist:
                                    ensaios_cache[ensaio_id] = {
                                        'tempo_previsto': None,
                                        'tempo_trabalho': None
                                    }
                            
                            tempo_trabalho = ensaios_cache[ensaio_id]['tempo_trabalho']
                            # Se tempo_previsto também não está no JSON, usar do modelo
                            if not tempo_previsto:
                                tempo_previsto = ensaios_cache[ensaio_id]['tempo_previsto']
                        
                        calculos_agrupados[calculo_nome]['tempo_previsto_total_minutos'] += tempo_para_minutos(tempo_previsto)
                        calculos_agrupados[calculo_nome]['tempo_trabalho_total_minutos'] += tempo_para_minutos(tempo_trabalho)
                        calculos_agrupados[calculo_nome]['quantidade_execucoes'] += 1
                        calculos_agrupados[calculo_nome]['ensaios_unicos'].add(ensaio_id)
                
                except (json.JSONDecodeError, TypeError):
                    continue
            
            # Formatar resultados
            resultados = []
            for calculo_nome, dados in calculos_agrupados.items():
                tempo_prev_min = dados['tempo_previsto_total_minutos']
                tempo_trab_min = dados['tempo_trabalho_total_minutos']
                
                # Calcular diferença e eficiência
                diferenca_minutos = tempo_trab_min - tempo_prev_min
                eficiencia = (tempo_prev_min / tempo_trab_min * 100) if tempo_trab_min > 0 else 0
                
                resultados.append({
                    'calculo_descricao': dados['calculo_descricao'],
                    'tempo_previsto_total': minutos_para_horas_str(tempo_prev_min),
                    'tempo_previsto_minutos': round(tempo_prev_min, 2),
                    'tempo_trabalho_total': minutos_para_horas_str(tempo_trab_min),
                    'tempo_trabalho_minutos': round(tempo_trab_min, 2),
                    'diferenca': minutos_para_horas_str(abs(diferenca_minutos)),
                    'diferenca_minutos': round(diferenca_minutos, 2),
                    'status': 'No prazo' if diferenca_minutos <= 0 else 'Atrasado',
                    'eficiencia_percentual': round(eficiencia, 2),
                    'quantidade_execucoes': dados['quantidade_execucoes'],
                    'ensaios_diferentes': len(dados['ensaios_unicos'])
                })
            
            # Ordenar por descrição
            resultados.sort(key=lambda x: x['calculo_descricao'])
            
            return Response({
                'tipo_agrupamento': 'por_calculo',
                'total_calculos': len(resultados),
                'periodo': {
                    'data_inicial': data_inicial,
                    'data_final': data_final
                },
                'resultados': resultados
            })
        
        else:
            # Totais gerais (sem agrupar por cálculo)
            tempo_previsto_total_min = 0
            tempo_trabalho_total_min = 0
            total_ensaios_executados = 0
            calculos_processados = set()
            ensaios_unicos = set()
            
            for analise_calculo in queryset:
                calculos_processados.add(analise_calculo.calculos)
                
                try:
                    # Parsear JSON dos ensaios
                    if isinstance(analise_calculo.ensaios_utilizados, list):
                        ensaios_json = analise_calculo.ensaios_utilizados
                    elif isinstance(analise_calculo.ensaios_utilizados, str):
                        ensaios_json = json.loads(analise_calculo.ensaios_utilizados)
                    else:
                        continue
                    
                    # Processar cada ensaio
                    for ensaio in ensaios_json:
                        ensaio_id = ensaio.get('id')
                        tempo_previsto = ensaio.get('tempo_previsto')
                        tempo_trabalho = ensaio.get('tempo_trabalho')
                        
                        # Se tempo_trabalho não está no JSON, buscar do modelo Ensaio
                        if ensaio_id and not tempo_trabalho:
                            if ensaio_id not in ensaios_cache:
                                try:
                                    ensaio_modelo = Ensaio.objects.get(id=ensaio_id)
                                    ensaios_cache[ensaio_id] = {
                                        'tempo_previsto': ensaio_modelo.tempo_previsto,
                                        'tempo_trabalho': ensaio_modelo.tempo_trabalho
                                    }
                                except Ensaio.DoesNotExist:
                                    ensaios_cache[ensaio_id] = {
                                        'tempo_previsto': None,
                                        'tempo_trabalho': None
                                    }
                            
                            tempo_trabalho = ensaios_cache[ensaio_id]['tempo_trabalho']
                            # Se tempo_previsto também não está no JSON, usar do modelo
                            if not tempo_previsto:
                                tempo_previsto = ensaios_cache[ensaio_id]['tempo_previsto']
                        
                        tempo_previsto_total_min += tempo_para_minutos(tempo_previsto)
                        tempo_trabalho_total_min += tempo_para_minutos(tempo_trabalho)
                        total_ensaios_executados += 1
                        if ensaio_id:
                            ensaios_unicos.add(ensaio_id)
                
                except (json.JSONDecodeError, TypeError):
                    continue
            
            # Calcular diferença e eficiência
            diferenca_minutos = tempo_trabalho_total_min - tempo_previsto_total_min
            eficiencia = (tempo_previsto_total_min / tempo_trabalho_total_min * 100) if tempo_trabalho_total_min > 0 else 0
            
            return Response({
                'tipo_agrupamento': 'geral',
                'periodo': {
                    'data_inicial': data_inicial,
                    'data_final': data_final
                },
                'totais': {
                    'tempo_previsto_total': minutos_para_horas_str(tempo_previsto_total_min),
                    'tempo_previsto_minutos': round(tempo_previsto_total_min, 2),
                    'tempo_trabalho_total': minutos_para_horas_str(tempo_trabalho_total_min),
                    'tempo_trabalho_minutos': round(tempo_trabalho_total_min, 2),
                    'diferenca': minutos_para_horas_str(abs(diferenca_minutos)),
                    'diferenca_minutos': round(diferenca_minutos, 2),
                    'status': 'No prazo' if diferenca_minutos <= 0 else 'Atrasado',
                    'eficiencia_percentual': round(eficiencia, 2),
                    'total_ensaios_executados': total_ensaios_executados,
                    'ensaios_diferentes': len(ensaios_unicos),
                    'calculos_diferentes': len(calculos_processados)
                }
            })


###############################################################################################
# URLs e configurações da sua API do Azure OpenAI
AZURE_OPENAI_ENDPOINT = "https://troop-mg863zkh-eastus2.cognitiveservices.azure.com/openai/deployments/o4-mini-labDb/chat/completions?api-version=2025-01-01-preview"
AZURE_OPENAI_DEPLOYMENT = "o4-mini-labDb"
AZURE_OPENAI_API_VERSION = "2024-04-01-preview"

class ChatViewSet(viewsets.ViewSet):
    """
    ViewSet para interagir com a API de Chat do Azure OpenAI.
    """
    @action(detail=False, methods=['post'], url_path='completions')
    def chat_completions(self, request):
        prompt = request.data.get('prompt')

        if not prompt:
            return Response({"error": "Prompt não fornecido"}, status=http_status.HTTP_400_BAD_REQUEST)

        try:
            # 1. Crie o cliente da Azure OpenAI com as credenciais seguras
            client = AzureOpenAI(
                api_version=settings.AZURE_OPENAI_API_VERSION,
                azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
                api_key=settings.OPENAI_API_KEY,
            )

            # 2. Faça a chamada para a API usando o cliente
            response = client.chat.completions.create(
                messages=[
                    {
                        "role": "system",
                        "content": """
                            Você vai receber dados de 
                            resultados de analises e vai verificar se estão de acordo com a Ficha Tecnica que voce vai receber na requisição e tambem vai verifiar se estao de acordo 
                            com as normas NBR recebidas para emissão de um laudo. 
                            Se o produto for Argamassa tipo Assentamento ou Fixação usar NBR 13281-2, 
                            Se for Argamassa tipo Revestimento usar NBR 13281-1,
                            Separe o paracer em uma parte de acordo com a ficha técnica e na outra parte de acordo com as normas NBR.
                            Se estiver tudo em conformidade responda Conforme, se não responsa Nao Conforme
                            e justifique o porquê como os valores exigidos pela ficha técnica e pela norma NBR.
                            Se o produto não for argamassa, utilize a norma mais recenente equivalente ao produto, mas somente informe os valores desta para refferência e informação. Não precisa verificar conformidade.
                        """,
                    },
                    {
                        "role": "user",
                        "content": prompt
                    }
                ],
                model=settings.AZURE_OPENAI_DEPLOYMENT
            )

            # 3. Extraia e retorne a resposta do modelo
            model_response = response.choices[0].message.content

            return Response({"message": model_response}, status=http_status.HTTP_200_OK)

        except APIError as e:
            # Captura erros específicos da API da OpenAI
            return Response(
                {"error": f"Erro da API do Azure OpenAI: {e.status_code} - {e.body.get('message')}"},
                status=http_status.HTTP_500_INTERNAL_SERVER_ERROR
            )
        except Exception as e:
            # Captura outros erros inesperados
            return Response(
                {"error": f"Ocorreu um erro inesperado: {str(e)}"},
                status=http_status.HTTP_500_INTERNAL_SERVER_ERROR
            )
        
#------------------------------------ ------------------------------------############


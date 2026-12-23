"""Ajustes manuais no Vendas e Parcelas (Comissões › Agronegócio), 22/12/2026.

O relatório continua lendo tudo do SGA; o que o comercial corrige à mão fica em
`comercialAgro.AjusteParcelaComissao` e é aplicado por cima, na resposta:

- linha do SGA (chave `item-parcela-R|A`): editar valor, quantidade, descrição, datas,
  cliente ou representante; tirar do relatório (`removida`); ou só anotar uma observação;
- lançamento manual (sem chave): linha nova, que entra no período pela data de
  recebimento (recebida) ou de vencimento (em aberto) — ou pela emissão, na base emissão.

Depois dos ajustes os totais do representante (recebido, aberto, vencido, comissão,
formas de baixa, contagens) e do relatório são refeitos a partir das linhas.
O SGA nunca é alterado.
"""
import datetime as dt
from decimal import Decimal

from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from comercialAgro.models import AjusteParcelaComissao, DecisaoBaixaSemData

# Quem pode mexer: gestão. vendasAgro (os representantes) só vê os ajustes.
GRUPOS_AJUSTE = ('Admin', 'Master', 'comissoesAgroAjuste')
_FORMAS = ('rec_dinheiro', 'rec_compensacao', 'rec_adiantamento', 'rec_outros')


def pode_ajustar(user) -> bool:
    return bool(user and (user.is_superuser or user.groups.filter(name__in=GRUPOS_AJUSTE).exists()))


def chave_linha(item, parcela_num, recebida: bool) -> str:
    return f"{int(item)}-{int(parcela_num)}-{'R' if recebida else 'A'}"


def _br(d: dt.date | None) -> str:
    return d.strftime('%d/%m/%Y') if d else ''


def _info(a: AjusteParcelaComissao) -> dict:
    return {'id': a.id, 'observacao': a.observacao, 'removida': a.removida,
            'manual': not a.chave, 'original': a.original or None,
            'por': (a.alterado_por or a.criado_por).get_full_name() or (a.alterado_por or a.criado_por).username
            if (a.alterado_por or a.criado_por) else '',
            'em': a.alterado_em.isoformat() if a.alterado_em else None}


def _editar(linha: dict, a: AjusteParcelaComissao, recebida: bool) -> dict:
    """Aplica os campos preenchidos do ajuste numa linha do SGA (as formas de baixa acompanham o valor)."""
    novo = dict(linha)
    if a.valor is not None and abs(float(a.valor) - linha['valor']) > 0.004:
        v = float(a.valor)
        if recebida:
            fator = v / linha['valor'] if linha['valor'] else 0
            soma = 0.0
            for f in _FORMAS:
                novo[f] = round(float(linha.get(f) or 0) * fator, 2)
                soma += novo[f]
            if not linha['valor']:
                novo['rec_outros'] = v
            else:
                novo['rec_outros'] = round(novo.get('rec_outros', 0) + (v - soma), 2)
        novo['valor'] = round(v, 2)
        novo['parcial'] = False
    if a.quantidade is not None:
        novo['quantidade'] = float(a.quantidade)
    if a.descricao:
        novo['descricao'] = a.descricao
    if a.nota_fiscal:
        novo['nota_fiscal'] = a.nota_fiscal
    if a.data_emissao:
        novo['data_emissao'] = _br(a.data_emissao)
    if recebida and a.data_recebimento:
        novo['data_recebimento'] = _br(a.data_recebimento)
    if a.vencimento:
        novo['vencimento'] = _br(a.vencimento)
        if not recebida:
            novo['vencida'] = a.vencimento < dt.date.today()
    return novo


def _linha_manual(a: AjusteParcelaComissao) -> dict:
    v = float(a.valor or 0)
    linha = {
        'parcela': a.parcela or '1/1', 'nota_fiscal': a.nota_fiscal or 0, 'data_emissao': _br(a.data_emissao),
        'descricao': a.descricao or 'Lançamento manual', 'quantidade': float(a.quantidade or 0),
        'unitario': round(v / float(a.quantidade), 2) if a.quantidade else 0.0,
        'valor_parcela': v, 'devolvido': 0.0, 'vencimento': _br(a.vencimento), 'titulo': 0, 'rep_sga': None,
        'valor': v, 'parcial': False, 'chave': '', 'ajuste': _info(a),
    }
    if a.recebida:
        linha.update(rec_dinheiro=0.0, rec_compensacao=0.0, rec_adiantamento=0.0, rec_outros=v,
                     data_recebimento=_br(a.data_recebimento) or 'sem data')
    else:
        linha['vencida'] = bool(a.vencimento and a.vencimento < dt.date.today())
    return linha


def _manual_no_periodo(a: AjusteParcelaComissao, inicio: dt.date, fim: dt.date, base: str) -> bool:
    data_base = a.data_recebimento if a.recebida else a.vencimento
    no_base = bool(data_base and inicio <= data_base <= fim)
    na_emissao = bool(a.data_emissao and inicio <= a.data_emissao <= fim)
    if base == 'emissao':
        return na_emissao
    if base == 'ambos':
        return no_base or na_emissao
    return no_base


def aplicar(representantes: list, *, data_inicio: str, data_fim: str, base: str, situacao: str,
            filtro_rep: str, taxa: float, venda_direta: str) -> bool:
    """Aplica os ajustes em `representantes` (no lugar) e refaz os totais de quem foi mexido.

    Devolve se algo mudou (sem ajuste, os números ficam exatamente os do SGA)."""
    ajustes = list(AjusteParcelaComissao.objects.select_related('criado_por', 'alterado_por'))
    por_chave = {a.chave: a for a in ajustes if a.chave}
    inicio, fim = dt.date.fromisoformat(data_inicio), dt.date.fromisoformat(data_fim)

    reps = {r['representante']: r for r in representantes}
    mexidos: set[str] = set()
    movidas: list[tuple[str, str, int | None, dict, bool]] = []  # (rep, cliente, código, linha, recebida)

    for r in representantes:
        r.setdefault('removidas', [])
        for c in r['clientes']:
            for campo, recebida in (('recebidas', True), ('abertas', False)):
                ficam = []
                for linha in c[campo]:
                    a = por_chave.get(linha.get('chave', ''))
                    if not a:
                        ficam.append(linha)
                        continue
                    mexidos.add(r['representante'])
                    if a.removida:
                        r['removidas'].append({**linha, 'cliente': c['nome'], 'recebida': recebida, 'ajuste': _info(a)})
                        continue
                    nova = _editar(linha, a, recebida)
                    nova['ajuste'] = _info(a)
                    destino_rep = (a.representante or r['representante']).strip().upper()
                    destino_cli = (a.cliente or c['nome']).strip()
                    if destino_rep != r['representante'] or destino_cli != c['nome']:
                        movidas.append((destino_rep, destino_cli, c['codigo'] if destino_cli == c['nome'] else None, nova, recebida))
                    else:
                        ficam.append(nova)
                c[campo] = ficam

    # Lançamentos manuais do período.
    for a in ajustes:
        if a.chave or a.removida or not _manual_no_periodo(a, inicio, fim, base):
            continue
        if (situacao == 'recebidas' and not a.recebida) or (situacao == 'abertas' and a.recebida):
            continue
        movidas.append(((a.representante or venda_direta).strip().upper(), (a.cliente or 'Sem cliente').strip(), None,
                        _linha_manual(a), a.recebida))

    for nome_rep, nome_cli, cod, linha, recebida in movidas:
        if filtro_rep and nome_rep != filtro_rep:
            continue
        r = reps.get(nome_rep)
        if r is None:
            r = reps[nome_rep] = {
                'representante': nome_rep, 'master': '', 'venda_direta': nome_rep == venda_direta, 'notas_corrigidas': 0,
                'clientes': [], 'taxa': taxa, 'estorno_devolucao': 0.0, 'devolucoes': [], 'total_devolvido': 0.0,
                'canceladas': [], 'total_cancelado': 0.0, 'titulos': {}, 'removidas': [],
            }
            representantes.append(r)
        c = next((x for x in r['clientes'] if x['nome'] == nome_cli), None)
        if c is None:
            c = {'codigo': cod, 'nome': nome_cli, 'recebidas': [], 'abertas': []}
            r['clientes'].append(c)
        c['recebidas' if recebida else 'abertas'].append(linha)
        mexidos.add(nome_rep)

    for r in representantes:
        if r['representante'] in mexidos:
            refazer_totais(r, taxa)
    return bool(mexidos)


def refazer_totais(r: dict, taxa: float) -> None:
    for c in r['clientes']:
        c['total_recebido'] = round(sum(l['valor'] for l in c['recebidas']), 2)
        c['total_aberto'] = round(sum(l['valor'] for l in c['abertas']), 2)
    r['clientes'] = [c for c in r['clientes'] if c['recebidas'] or c['abertas']]
    r['clientes'].sort(key=lambda c: c['total_recebido'], reverse=True)
    rec = [l for c in r['clientes'] for l in c['recebidas']]
    ab = [l for c in r['clientes'] for l in c['abertas']]
    r['total_recebido'] = round(sum(l['valor'] for l in rec), 2)
    r['total_aberto'] = round(sum(l['valor'] for l in ab), 2)
    r['total_vencido'] = round(sum(l['valor'] for l in ab if l.get('vencida')), 2)
    for f in _FORMAS:
        r[f] = round(sum(float(l.get(f) or 0) for l in rec), 2)
    r['comissao_recebido'] = 0.0 if r.get('venda_direta') else round(r['total_recebido'] * taxa / 100.0, 2)
    r['comissao'] = round(r['comissao_recebido'] - (r.get('estorno_devolucao') or 0.0), 2)
    r['qtd_clientes'] = len(r['clientes'])
    r['qtd_notas'] = len({l['nota_fiscal'] for l in rec + ab if l['nota_fiscal']})
    r['qtd_parcelas_recebidas'] = len(rec)
    r['qtd_parcelas_abertas'] = len(ab)


# ── API ──────────────────────────────────────────────────────────────────────

class AjusteSerializer(serializers.ModelSerializer):
    class Meta:
        model = AjusteParcelaComissao
        fields = ['id', 'chave', 'removida', 'representante', 'cliente', 'nota_fiscal', 'descricao', 'parcela',
                  'quantidade', 'valor', 'data_emissao', 'data_recebimento', 'vencimento', 'recebida',
                  'observacao', 'original', 'criado_em', 'alterado_em']
        read_only_fields = ['id', 'criado_em', 'alterado_em']

    def validate(self, d):
        chave = d.get('chave', getattr(self.instance, 'chave', ''))
        if not chave:  # lançamento manual
            valor = d.get('valor', getattr(self.instance, 'valor', None))
            if valor is None or Decimal(valor) <= 0:
                raise serializers.ValidationError({'valor': 'Informe o valor do lançamento.'})
            recebida = d.get('recebida', getattr(self.instance, 'recebida', True))
            data = d.get('data_recebimento' if recebida else 'vencimento',
                         getattr(self.instance, 'data_recebimento' if recebida else 'vencimento', None))
            if not data and not d.get('data_emissao', getattr(self.instance, 'data_emissao', None)):
                raise serializers.ValidationError({'data_recebimento': 'Informe a data (recebimento, vencimento ou emissão).'})
            if not (d.get('representante') or getattr(self.instance, 'representante', '')):
                raise serializers.ValidationError({'representante': 'Escolha o representante.'})
        return d


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def ajustes(request):
    """GET: todos os ajustes (com quem fez). POST: cria — numa linha do SGA, um só por chave (atualiza o que existir)."""
    if request.method == 'GET':
        return Response(AjusteSerializer(AjusteParcelaComissao.objects.all(), many=True).data)
    if not pode_ajustar(request.user):
        return Response({'detail': 'Só a gestão pode ajustar o relatório.'}, status=403)
    chave = (request.data.get('chave') or '').strip()
    existente = AjusteParcelaComissao.objects.filter(chave=chave).first() if chave else None
    s = AjusteSerializer(existente, data=request.data, partial=bool(existente))
    s.is_valid(raise_exception=True)
    a = s.save(**({'alterado_por': request.user} if existente else {'criado_por': request.user, 'alterado_por': request.user}))
    return Response(AjusteSerializer(a).data, status=status.HTTP_200_OK if existente else status.HTTP_201_CREATED)


@api_view(['PATCH', 'DELETE'])
@permission_classes([IsAuthenticated])
def ajuste(request, pk: int):
    """PATCH: muda o ajuste. DELETE: desfaz (a linha volta a ser a do SGA; o lançamento manual some)."""
    if not pode_ajustar(request.user):
        return Response({'detail': 'Só a gestão pode ajustar o relatório.'}, status=403)
    a = AjusteParcelaComissao.objects.filter(pk=pk).first()
    if a is None:
        return Response({'detail': 'Ajuste não encontrado.'}, status=404)
    if request.method == 'DELETE':
        a.delete()
        return Response(status=204)
    s = AjusteSerializer(a, data=request.data, partial=True)
    s.is_valid(raise_exception=True)
    return Response(AjusteSerializer(s.save(alterado_por=request.user)).data)



# ── Baixa sem data: usar ou não no cálculo (23/12/2026) ──────────────────────

def decisoes_baixa_sem_data() -> dict:
    return {d.titulo: d for d in DecisaoBaixaSemData.objects.select_related('criado_por', 'alterado_por')}


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def decisao_baixa_sem_data(request):
    """Grava a decisão de um ou vários títulos: [{titulo, usar, data (AAAA-MM-DD ou vazio), observacao}]."""
    if not pode_ajustar(request.user):
        return Response({'detail': 'Só a gestão pode decidir.'}, status=403)
    itens = request.data if isinstance(request.data, list) else [request.data]
    gravados = 0
    for it in itens:
        try:
            titulo = int(it.get('titulo'))
            data = dt.date.fromisoformat(it['data']) if it.get('data') else None
        except (TypeError, ValueError, KeyError):
            return Response({'detail': 'Título ou data inválidos.'}, status=400)
        d, novo = DecisaoBaixaSemData.objects.get_or_create(titulo=titulo, defaults={'criado_por': request.user})
        d.usar = bool(it.get('usar'))
        d.data = data
        d.observacao = str(it.get('observacao') or '')[:2000]
        d.alterado_por = request.user
        d.save()
        gravados += 1
    return Response({'gravados': gravados})

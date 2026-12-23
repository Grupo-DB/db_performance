"""
Pós Compra (17/12/2026): acompanhamento das ordens de compra emitidas no SGA.

O SGA dá a ordem (fornecedor, itens, previsão, notas recebidas); o Manager guarda só a forma de pagamento
combinada e a observação da conferência (AcompanhamentoOC).

Acesso: os mesmos grupos que acompanham compras no Suprimentos (ver suprimentos-grupos.ts no front).
comprasClientes/comprasCliente (grupos antigos, só leitura) veem e não editam.
"""
from datetime import date, timedelta

from django.utils import timezone
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from . import erp
from .models import AcompanhamentoOC

GRUPOS_VER = ('Admin', 'Master', 'comprasGestor', 'comprasEditor', 'comprasComprador', 'comprasClientes', 'comprasCliente')
GRUPOS_EDITAR = ('Admin', 'Master', 'comprasGestor', 'comprasEditor', 'comprasComprador')
MAX_DIAS = 400


def _no_grupo(user, grupos) -> bool:
    return bool(user and user.is_authenticated and (user.is_superuser or user.groups.filter(name__in=grupos).exists()))


class PodeVer(BasePermission):
    message = 'Pós Compra: peça acesso ao gestor de Suprimentos.'

    def has_permission(self, request, view):
        return _no_grupo(request.user, GRUPOS_VER)


def _data(texto, padrao: date) -> date:
    try:
        return date.fromisoformat(str(texto)[:10]) if texto else padrao
    except ValueError:
        return padrao


def periodo(params, hoje: date | None = None) -> tuple[date, date]:
    """Padrão: do dia 1º do mês até hoje. No máximo ~13 meses (a consulta é por período)."""
    hoje = hoje or date.today()
    inicio = _data(params.get('inicio'), hoje.replace(day=1))
    fim = _data(params.get('fim'), hoje)
    if fim < inicio:
        inicio, fim = fim, inicio
    if (fim - inicio).days > MAX_DIAS:
        inicio = fim - timedelta(days=MAX_DIAS)
    return inicio, fim


def _usuario(u):
    if not u:
        return None
    return {'id': u.id, 'nome': (u.get_full_name() or u.username).strip()}


def _acomp_dict(a: AcompanhamentoOC | None) -> dict:
    if not a:
        return {'pagamento': '', 'observacao': '', 'previsao_manual': None, 'atualizado_em': None, 'atualizado_por': None,
                'observacao_em': None, 'observacao_por': None}
    return {'pagamento': a.pagamento, 'observacao': a.observacao,
            'observacao_em': a.observacao_em, 'observacao_por': _usuario(a.observacao_por),
            'previsao_manual': a.previsao_manual.isoformat() if a.previsao_manual else None,
            'atualizado_em': a.atualizado_em, 'atualizado_por': _usuario(a.atualizado_por)}


def _mesclar(o: dict, a: AcompanhamentoOC | None) -> dict:
    """Ordem do SGA + o que o Manager guardou. `previsao` passa a ser a personalizada quando houver;
    a do SGA fica em `previsao_sga`."""
    d = {**o, **_acomp_dict(a), 'previsao_sga': o.get('previsao')}
    if d['previsao_manual']:
        d['previsao'] = d['previsao_manual']
    return d


class Base(APIView):
    permission_classes = [PodeVer]

    def handle_exception(self, exc):
        if isinstance(exc, erp.ErpIndisponivel):
            return Response({'detail': f'O SGA não respondeu agora. Tente de novo em instantes. ({exc})'}, status=503)
        return super().handle_exception(exc)


class OrdensView(Base):
    def get(self, request):
        inicio, fim = periodo(request.query_params)
        base = request.query_params.get('base', 'emissao')
        ordens = erp.ordens(inicio, fim, base)
        acomps = {a.oc: a for a in AcompanhamentoOC.objects.filter(oc__in=[o['oc'] for o in ordens])
                  .select_related('atualizado_por', 'observacao_por')}
        out = [_mesclar(o, acomps.get(o['oc'])) for o in ordens]
        return Response({
            'inicio': inicio, 'fim': fim, 'base': 'aprovacao' if base == 'aprovacao' else 'emissao', 'ordens': out,
            'compradores': sorted({o['comprador'] for o in ordens if o['comprador']}),
            'pode_editar': _no_grupo(request.user, GRUPOS_EDITAR),
            'gerado_em': timezone.now(),
        })


class OrdemView(Base):
    def get(self, request, oc: int):
        o = erp.ordem(oc)
        if not o:
            return Response({'detail': f'Ordem de compra {oc} não encontrada no SGA (ou não é uma ordem emitida).'},
                            status=404)
        a = AcompanhamentoOC.objects.select_related('atualizado_por', 'observacao_por').filter(oc=oc).first()
        return Response({**_mesclar(o, a), 'pode_editar': _no_grupo(request.user, GRUPOS_EDITAR)})


class AcompanhamentoView(Base):
    """PUT com `pagamento`, `observacao` e/ou `previsao` (AAAA-MM-DD; vazio/null volta à do SGA): grava só o que veio."""

    def put(self, request, oc: int):
        if not _no_grupo(request.user, GRUPOS_EDITAR):
            return Response({'detail': 'Você pode consultar, mas não alterar o Pós Compra.'}, status=403)
        dados = request.data or {}
        campos = {}
        if 'pagamento' in dados:
            campos['pagamento'] = str(dados.get('pagamento') or '').strip()[:120]
        if 'observacao' in dados:
            campos['observacao'] = str(dados.get('observacao') or '').strip()[:2000]
        if 'previsao' in dados:
            bruto = str(dados.get('previsao') or '').strip()[:10]
            if bruto:
                try:
                    campos['previsao_manual'] = date.fromisoformat(bruto)
                except ValueError:
                    return Response({'detail': 'Data de previsão inválida (use AAAA-MM-DD).'}, status=400)
                if not (2000 <= campos['previsao_manual'].year <= 2100):
                    return Response({'detail': 'Data de previsão fora do intervalo.'}, status=400)
            else:
                campos['previsao_manual'] = None
        if not campos:
            return Response({'detail': 'Nada para gravar (pagamento, observacao ou previsao).'}, status=400)
        a, _ = AcompanhamentoOC.objects.get_or_create(oc=oc)
        if 'observacao' in campos and campos['observacao'] != a.observacao:
            a.observacao_por = request.user if campos['observacao'] else None
            a.observacao_em = timezone.now() if campos['observacao'] else None
        for k, v in campos.items():
            setattr(a, k, v)
        a.atualizado_por = request.user
        a.save()
        return Response({'oc': oc, **_acomp_dict(a)})

    patch = put


# ── Material enviado para conserto (18/12/2026) ──
from .models import MaterialConserto  # noqa: E402

_SITS = dict(MaterialConserto.SITUACOES)


def _conserto_dict(c: MaterialConserto, ocs: dict) -> dict:
    return {
        'id': c.id, 'oc': c.oc, 'oc_ok': (c.oc in ocs) if c.oc else None, 'oc_info': ocs.get(c.oc) if c.oc else None,
        'codigo': c.codigo, 'nome': c.nome, 'comprador': c.comprador, 'fornecedor': c.fornecedor,
        'data_envio': c.data_envio, 'situacao': c.situacao, 'situacao_nome': _SITS.get(c.situacao, c.situacao),
        'previsao': c.previsao, 'pagamento': c.pagamento, 'observacao': c.observacao, 'recebido_em': c.recebido_em,
        'criado_por': _usuario(c.criado_por), 'criado_em': c.criado_em,
        'atualizado_por': _usuario(c.atualizado_por), 'atualizado_em': c.atualizado_em,
        'origem': c.origem, 'nf_numero': c.nf_numero, 'quantidade': c.quantidade,
        'valor': float(c.valor) if c.valor is not None else None,
        'retorno_nf': c.retorno_nf, 'retorno_data': c.retorno_data, 'quant_retornada': c.quant_retornada,
    }


# Remessas do SGA entram na lista a partir desta data (antes disso há centenas sem retorno casado).
CORTE_SGA = date(2026, 10, 1)


def sincronizar_sga(hoje: date | None = None) -> None:
    """Cria a linha de cada remessa nova e marca como Recebido o que já voltou por nota de retorno.
    Sobe ErpIndisponivel se o SGA não responder (a lista segue com o que já está gravado)."""
    remessas = erp.remessas_conserto(CORTE_SGA)
    if not remessas:
        return
    existentes = {c.chave_sga: c for c in MaterialConserto.objects.filter(chave_sga__in=[m['chave'] for m in remessas])}
    novos = []
    for m in remessas:
        voltou = m['retorno_nf'] and m['quant_retornada'] >= (m['quant'] or 1) - 1e-9
        c = existentes.get(m['chave'])
        if c is None:
            novos.append(MaterialConserto(
                origem='sga', chave_sga=m['chave'], nf_numero=m['nf'] or None, codigo=str(m['item'] or ''),
                nome=(m['nome'] or f"Item {m['item']}")[:200], fornecedor=(m['fornecedor'] or '')[:200],
                data_envio=m['data'], quantidade=m['quant'], valor=m['total'] or None,
                retorno_nf=m['retorno_nf'], retorno_data=m['retorno_data'], quant_retornada=m['quant_retornada'],
                situacao=MaterialConserto.RECEBIDO if voltou else MaterialConserto.ENVIADO,
                recebido_em=m['retorno_data'] if voltou else None))
            continue
        mudou = (c.retorno_nf, c.retorno_data, c.quant_retornada) != (m['retorno_nf'], m['retorno_data'], m['quant_retornada'])
        if mudou:
            c.retorno_nf, c.retorno_data, c.quant_retornada = m['retorno_nf'], m['retorno_data'], m['quant_retornada']
        if voltou and c.situacao != MaterialConserto.RECEBIDO:
            c.situacao, c.recebido_em, mudou = MaterialConserto.RECEBIDO, m['retorno_data'], True
        if mudou:
            c.save(update_fields=['retorno_nf', 'retorno_data', 'quant_retornada', 'situacao', 'recebido_em', 'atualizado_em'])
    if novos:
        MaterialConserto.objects.bulk_create(novos, ignore_conflicts=True)


def _ocs_do_sga(ocs) -> dict:
    """Conferir a OC é extra: SGA fora do ar não derruba a lista (oc_ok vira None)."""
    try:
        return erp.ordens_existentes(ocs)
    except erp.ErpIndisponivel:
        return None


def _data_ou_erro(bruto, campo):
    bruto = str(bruto or '').strip()[:10]
    if not bruto:
        return None, None
    try:
        d = date.fromisoformat(bruto)
    except ValueError:
        return None, f'{campo}: data inválida (use AAAA-MM-DD).'
    if not (2000 <= d.year <= 2100):
        return None, f'{campo}: data fora do intervalo.'
    return d, None


def _aplicar_conserto(c: MaterialConserto, dados) -> str | None:
    """Grava só os campos que vieram. Devolve a mensagem de erro, se houver."""
    for campo, tam in (('codigo', 30), ('nome', 200), ('comprador', 80), ('fornecedor', 200), ('pagamento', 120)):
        if campo in dados:
            setattr(c, campo, str(dados.get(campo) or '').strip()[:tam])
    if 'observacao' in dados:
        c.observacao = str(dados.get('observacao') or '').strip()[:2000]
    if 'oc' in dados:
        bruto = ''.join(ch for ch in str(dados.get('oc') or '') if ch.isdigit())[:9]
        c.oc = int(bruto) if bruto else None
    for campo, rot in (('data_envio', 'Data de envio'), ('previsao', 'Previsão de recebimento')):
        if campo in dados:
            d, erro = _data_ou_erro(dados.get(campo), rot)
            if erro:
                return erro
            setattr(c, campo, d)
    if 'situacao' in dados:
        sit = str(dados.get('situacao') or '')
        if sit not in _SITS:
            return 'Situação inválida.'
        if sit == MaterialConserto.RECEBIDO and c.situacao != sit:
            c.recebido_em = date.today()
        elif sit != MaterialConserto.RECEBIDO:
            c.recebido_em = None
        c.situacao = sit
    if not (c.nome or '').strip():
        c.nome = c.codigo or ''
    if not c.nome:
        return 'Informe o código ou o nome do item.'
    return None


class ConsertosView(Base):
    """GET: os em aberto (?todos=1 inclui os recebidos). POST: inclui."""

    def get(self, request):
        sga_ok = True
        try:
            sincronizar_sga()
        except erp.ErpIndisponivel:
            sga_ok = False
        qs = MaterialConserto.objects.select_related('criado_por', 'atualizado_por')
        if request.query_params.get('todos') not in ('1', 'true'):
            qs = qs.exclude(situacao=MaterialConserto.RECEBIDO)
        lista = list(qs[:2000])
        ocs = _ocs_do_sga([c.oc for c in lista if c.oc])
        return Response({
            'itens': [_conserto_dict(c, ocs or {}) | ({'oc_ok': None} if ocs is None and c.oc else {}) for c in lista],
            'sga_ok': sga_ok and ocs is not None, 'corte_sga': CORTE_SGA,
            'compradores': sorted({c.comprador for c in lista if c.comprador}),
            'pode_editar': _no_grupo(request.user, GRUPOS_EDITAR),
        })

    def post(self, request):
        if not _no_grupo(request.user, GRUPOS_EDITAR):
            return Response({'detail': 'Você pode consultar, mas não alterar o Pós Compra.'}, status=403)
        c = MaterialConserto(criado_por=request.user, atualizado_por=request.user)
        erro = _aplicar_conserto(c, request.data or {})
        if erro:
            return Response({'detail': erro}, status=400)
        c.save()
        return Response(_conserto_dict(c, _ocs_do_sga([c.oc]) or {}), status=201)


class ConsertoView(Base):
    def _pegar(self, pk):
        return MaterialConserto.objects.select_related('criado_por', 'atualizado_por').filter(pk=pk).first()

    def patch(self, request, pk: int):
        if not _no_grupo(request.user, GRUPOS_EDITAR):
            return Response({'detail': 'Você pode consultar, mas não alterar o Pós Compra.'}, status=403)
        c = self._pegar(pk)
        if not c:
            return Response({'detail': 'Material não encontrado.'}, status=404)
        erro = _aplicar_conserto(c, request.data or {})
        if erro:
            return Response({'detail': erro}, status=400)
        c.atualizado_por = request.user
        c.save()
        return Response(_conserto_dict(c, _ocs_do_sga([c.oc]) or {}))

    put = patch

    def delete(self, request, pk: int):
        if not _no_grupo(request.user, GRUPOS_EDITAR):
            return Response({'detail': 'Você pode consultar, mas não alterar o Pós Compra.'}, status=403)
        c = MaterialConserto.objects.filter(pk=pk).first()
        if c and c.origem == 'sga':
            return Response({'detail': 'Este material veio da nota de remessa do SGA e voltaria na próxima leitura. '
                                       'Para tirá-lo da lista, marque a situação "Recebido".'}, status=400)
        MaterialConserto.objects.filter(pk=pk).delete()
        return Response(status=204)


class ConferirOcView(Base):
    """GET ?oc=123: a OC existe no SGA? Devolve fornecedor e comprador para preencher o formulário."""

    def get(self, request):
        bruto = ''.join(ch for ch in str(request.query_params.get('oc') or '') if ch.isdigit())[:9]
        if not bruto:
            return Response({'detail': 'Informe o número da OC.'}, status=400)
        info = erp.ordens_existentes([int(bruto)]).get(int(bruto))
        return Response({'oc': int(bruto), 'existe': bool(info), **(info or {})})


class ItemSgaView(Base):
    def get(self, request, codigo: int):
        it = erp.item_sga(codigo)
        if not it:
            return Response({'detail': f'Item {codigo} não encontrado no SGA.'}, status=404)
        return Response(it)

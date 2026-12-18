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
        return {'pagamento': '', 'observacao': '', 'previsao_manual': None, 'atualizado_em': None, 'atualizado_por': None}
    return {'pagamento': a.pagamento, 'observacao': a.observacao,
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
        ordens = erp.ordens(inicio, fim)
        acomps = {a.oc: a for a in AcompanhamentoOC.objects.filter(oc__in=[o['oc'] for o in ordens])
                  .select_related('atualizado_por')}
        out = [_mesclar(o, acomps.get(o['oc'])) for o in ordens]
        return Response({
            'inicio': inicio, 'fim': fim, 'ordens': out,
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
        a = AcompanhamentoOC.objects.select_related('atualizado_por').filter(oc=oc).first()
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
        for k, v in campos.items():
            setattr(a, k, v)
        a.atualizado_por = request.user
        a.save()
        return Response({'oc': oc, **_acomp_dict(a)})

    patch = put

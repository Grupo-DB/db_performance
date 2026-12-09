import logging
import unicodedata
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.utils import timezone
from django.shortcuts import get_object_or_404
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from . import erp_filial, regras, sincronizacao
from .models import (FILIAL_MPA, AnotacaoMatriz, AvisoReajuste, CapacidadeCarregamento, CargaAvulsa, ConfigFilial,
                     FormaEntrega, FreteCidade, InfoEntregaCliente, ItemProgramacao, MovimentoEstoque, Motorista,
                     NotaIgnorada, PrecoTabela, ProdutoFilial, Programacao, Reajuste, nome_usuario)
from .serializers import fotos_dos_produtos, fotos_por_codigo
from .serializers import (AnotacaoMatrizSerializer, AvisoReajusteSerializer, CargaAvulsaSerializer,
                          ConfigFilialSerializer, FormaEntregaSerializer, FreteCidadeSerializer,
                          InfoEntregaClienteSerializer, MovimentoEstoqueSerializer, MotoristaSerializer,
                          PrecoTabelaSerializer, ProdutoFilialSerializer, ProgramacaoSerializer, ReajusteSerializer)

logger = logging.getLogger(__name__)

GRUPOS_GESTOR = {'Admin', 'Master', 'filialGestor'}
GRUPOS_OPERADOR = {'filialOperador'}
MSG_SGA = 'Não consegui consultar o Minerion/SGA agora. Tente de novo em instantes.'


# ── Papéis ──────────────────────────────────────────────────────────────────

def _grupos(user) -> set[str]:
    if not user or not user.is_authenticated:
        return set()
    if not hasattr(user, '_grupos_filial'):
        user._grupos_filial = set(user.groups.values_list('name', flat=True))
    return user._grupos_filial


def eh_gestor(user) -> bool:
    return bool(user and user.is_authenticated and (user.is_superuser or _grupos(user) & GRUPOS_GESTOR))


def eh_operador(user) -> bool:
    return eh_gestor(user) or bool(_grupos(user) & GRUPOS_OPERADOR)


class PodeUsar(BasePermission):
    """Operador ou gestor da filial. O projeto não tem permissão padrão: toda view declara a sua."""

    message = 'Acesso restrito à equipe da filial (grupos filialOperador / filialGestor).'

    def has_permission(self, request, view):
        return eh_operador(request.user)


class GestorEscreve(BasePermission):
    """Todos da filial leem; só o gestor grava (cadastros e configuração)."""

    message = 'Só o gestor da filial altera os cadastros.'

    def has_permission(self, request, view):
        if not eh_operador(request.user):
            return False
        return request.method in SAFE_METHODS or eh_gestor(request.user)


def _filial(request) -> int:
    try:
        return int(request.query_params.get('filial') or request.data.get('filial') or FILIAL_MPA)
    except (TypeError, ValueError, AttributeError):
        return FILIAL_MPA


def _config(filial: int) -> ConfigFilial:
    config, _ = ConfigFilial.objects.get_or_create(filial=filial)
    return config


def _data(valor, padrao=None):
    if not valor:
        return padrao
    try:
        return date.fromisoformat(str(valor)[:10])
    except ValueError:
        return padrao


def _erro_sga(exc):
    logger.exception('Falha ao consultar o SGA: %s', exc)
    return Response({'detail': MSG_SGA}, status=status.HTTP_503_SERVICE_UNAVAILABLE)


def _norm(texto: str) -> str:
    texto = unicodedata.normalize('NFKD', texto or '').encode('ascii', 'ignore').decode()
    return ' '.join(texto.upper().split())


class EuView(APIView):
    permission_classes = [PodeUsar]

    def get(self, request):
        filial = _filial(request)
        config = _config(filial)
        return Response({
            'gestor': eh_gestor(request.user),
            'operador': True,
            'nome': nome_usuario(request.user),
            'filial': filial,
            'filiais': [{'value': c.filial, 'label': c.nome} for c in ConfigFilial.objects.order_by('filial')],
            'config': ConfigFilialSerializer(config).data,
        })


class ConfigView(APIView):
    permission_classes = [GestorEscreve]

    def get(self, request):
        return Response(ConfigFilialSerializer(_config(_filial(request))).data)

    def put(self, request):
        config = _config(_filial(request))
        ser = ConfigFilialSerializer(config, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        return Response(ser.data)

    patch = put


# ── Cadastros ───────────────────────────────────────────────────────────────

class _CadastroFilial(viewsets.ModelViewSet):
    permission_classes = [GestorEscreve]
    model = None

    def get_queryset(self):
        return self.model.objects.filter(filial=_filial(self.request))

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['filial'] = _filial(self.request)
        ctx['config'] = _config(ctx['filial'])
        return ctx

    def perform_create(self, serializer):
        serializer.save(filial=_filial(self.request))


class ProdutoFilialViewSet(_CadastroFilial):
    serializer_class = ProdutoFilialSerializer
    model = ProdutoFilial

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        if self.action == 'list':
            # Uma leitura das fotos do Comercial para a lista toda (sem isso, uma consulta por produto).
            ctx['fotos'] = fotos_dos_produtos(self.get_queryset())
        return ctx

    def perform_create(self, serializer):
        super().perform_create(serializer)
        sincronizacao.remapear_itens(serializer.instance.filial)

    def perform_update(self, serializer):
        super().perform_update(serializer)
        sincronizacao.remapear_itens(serializer.instance.filial)

    def perform_destroy(self, instance):
        if instance.movimentos.exists():
            # PROTECT: com movimento não apaga, desativa (mantém o histórico do estoque).
            instance.ativo = False
            instance.save(update_fields=['ativo'])
            return
        filial = instance.filial
        instance.delete()
        sincronizacao.remapear_itens(filial)

    @action(detail=True, methods=['post', 'delete'], url_path='imagem')
    def imagem(self, request, pk=None):
        """POST multipart `arquivo` (foto do produto, vira miniatura ≤ 800 px); DELETE tira. Só o gestor (GestorEscreve)."""
        produto = self.get_object()
        antiga = produto.imagem.name if produto.imagem else ''
        if request.method == 'DELETE':
            produto.imagem = ''
        else:
            arq = request.FILES.get('arquivo')
            if not arq:
                raise ValidationError({'arquivo': 'Escolha uma imagem.'})
            if arq.size > 15 * 1024 * 1024:
                raise ValidationError({'arquivo': 'Imagem acima de 15 MB.'})
            try:
                conteudo, ext = regras.miniatura_produto(arq.read())
            except Exception:
                raise ValidationError({'arquivo': 'Não consegui abrir a imagem (use JPG, PNG ou WEBP).'})
            from django.core.files.base import ContentFile
            import uuid
            produto.imagem.save(f'{produto.filial}-{produto.pk}-{uuid.uuid4().hex[:8]}.{ext}', ContentFile(conteudo), save=False)
        produto.save(update_fields=['imagem'])
        if antiga and antiga != (produto.imagem.name if produto.imagem else ''):
            from django.core.files.storage import default_storage
            default_storage.delete(antiga)
        return Response(ProdutoFilialSerializer(produto, context=self.get_serializer_context()).data)

    @action(detail=False, methods=['get'], url_path='nomes-sga')
    def nomes_sga(self, request):
        """Nome no SGA de cada código usado nos produtos (para a tela de cadastro)."""
        cods = {int(c['cod']) for p in self.get_queryset() for c in p.codigos or []}
        try:
            return Response({str(k): v for k, v in erp_filial.nomes_produtos(sorted(cods)).items()})
        except Exception as exc:
            return _erro_sga(exc)


class MotoristaViewSet(_CadastroFilial):
    serializer_class = MotoristaSerializer
    model = Motorista


class FormaEntregaViewSet(_CadastroFilial):
    serializer_class = FormaEntregaSerializer
    model = FormaEntrega


class FreteCidadeViewSet(_CadastroFilial):
    serializer_class = FreteCidadeSerializer
    model = FreteCidade


class InfoEntregaViewSet(_CadastroFilial):
    """Operador também grava: quem fala com o cliente é a filial."""

    permission_classes = [PodeUsar]
    serializer_class = InfoEntregaClienteSerializer
    model = InfoEntregaCliente


class ErpView(viewsets.ViewSet):
    permission_classes = [PodeUsar]

    @action(detail=False, methods=['get'])
    def produtos(self, request):
        busca = (request.query_params.get('busca') or '').strip()
        if len(busca) < 2:
            return Response([])
        try:
            return Response(erp_filial.buscar_produtos(busca))
        except Exception as exc:
            return _erro_sga(exc)

    @action(detail=False, methods=['get'])
    def representantes(self, request):
        try:
            reps = erp_filial.representantes()
            recentes = set(erp_filial.repcods_recentes(_filial(request)))
        except Exception as exc:
            return _erro_sga(exc)
        for r in reps:
            r['na_filial'] = r['cod'] in recentes
        return Response(reps)

    @action(detail=False, methods=['get'])
    def clientes(self, request):
        busca = (request.query_params.get('busca') or '').strip()
        if len(busca) < 2:
            return Response([])
        config = _config(_filial(request))
        try:
            linhas = erp_filial.erp.buscar_clientes(busca, config.repcods_equipe or [], limite=20)
        except Exception as exc:
            return _erro_sga(exc)
        return Response([{'cliente_cod': l['cod'], 'cliente': (l.get('fantasia') or l.get('nome') or '').strip(),
                          'razao': (l.get('nome') or '').strip(), 'cidade': l.get('cidade') or '',
                          'vendedor': l.get('vendedor_carteira') or ''} for l in linhas])


# ── Tabela de preços e aviso de reajuste ────────────────────────────────────

class PrecoTabelaViewSet(_CadastroFilial):
    serializer_class = PrecoTabelaSerializer
    model = PrecoTabela

    def perform_create(self, serializer):
        serializer.save(filial=_filial(self.request), atualizado_por=self.request.user)

    def perform_update(self, serializer):
        serializer.save(atualizado_por=self.request.user)


class ReajusteViewSet(_CadastroFilial):
    """O gestor abre e encerra a rodada; quem avisa os clientes é a equipe (AvisoReajusteViewSet)."""

    serializer_class = ReajusteSerializer
    model = Reajuste

    def get_queryset(self):
        return super().get_queryset().annotate(total=Count('avisos'), avisados=Count('avisos', filter=Q(avisos__avisado=True)))

    @action(detail=True, methods=['post'], url_path='trazer-clientes', permission_classes=[PodeUsar])
    def trazer_clientes(self, request, pk=None):
        """Põe na lista os clientes com pedido da equipe nos últimos N meses (sem repetir quem já está)."""
        reajuste = self.get_object()
        try:
            meses = max(1, min(int(request.data.get('meses') or 6), 24))
        except (TypeError, ValueError):
            meses = 6
        config = _config(reajuste.filial)
        try:
            clientes = erp_filial.clientes_da_equipe(config.repcods_equipe or [], date.today() - timedelta(days=30 * meses))
        except Exception as exc:
            return _erro_sga(exc)
        ja_cod = set(reajuste.avisos.exclude(cliente_cod=None).values_list('cliente_cod', flat=True))
        ja_nome = {_norm(n) for n in reajuste.avisos.values_list('cliente', flat=True)}
        novos = [AvisoReajuste(reajuste=reajuste, cliente_cod=c['cliente_cod'], cliente=c['cliente'][:120].upper(),
                               cidade=c['cidade'][:80], vendedor=c['vendedor'][:80])
                 for c in clientes if c['cliente_cod'] not in ja_cod and _norm(c['cliente']) not in ja_nome]
        AvisoReajuste.objects.bulk_create(novos)
        return Response({'criados': len(novos), 'encontrados': len(clientes)})


class AvisoReajusteViewSet(viewsets.ModelViewSet):
    permission_classes = [PodeUsar]
    serializer_class = AvisoReajusteSerializer

    def get_queryset(self):
        qs = AvisoReajuste.objects.filter(reajuste__filial=_filial(self.request)).select_related('avisado_por')
        reajuste = self.request.query_params.get('reajuste')
        if reajuste and str(reajuste).isdigit():
            qs = qs.filter(reajuste_id=int(reajuste))
        return qs

    def _marcar(self, aviso, avisado):
        aviso.avisado = avisado
        aviso.avisado_em = timezone.now() if avisado else None
        aviso.avisado_por = self.request.user if avisado else None

    def perform_create(self, serializer):
        reajuste = serializer.validated_data['reajuste']
        if reajuste.filial != _filial(self.request):
            raise ValidationError({'reajuste': 'Reajuste de outra filial.'})
        aviso = serializer.save()
        if aviso.avisado:
            self._marcar(aviso, True)
            aviso.save(update_fields=['avisado', 'avisado_em', 'avisado_por'])

    def perform_update(self, serializer):
        antes = serializer.instance.avisado
        aviso = serializer.save()
        if aviso.avisado != antes:
            self._marcar(aviso, aviso.avisado)
            aviso.save(update_fields=['avisado', 'avisado_em', 'avisado_por'])

    @action(detail=False, methods=['post'])
    def marcar(self, request):
        """Marca/desmarca vários de uma vez: {ids: [...], avisado: true}."""
        ids = [int(i) for i in request.data.get('ids') or [] if str(i).isdigit()]
        avisado = bool(request.data.get('avisado', True))
        n = 0
        for aviso in self.get_queryset().filter(pk__in=ids).exclude(avisado=avisado):
            self._marcar(aviso, avisado)
            aviso.save(update_fields=['avisado', 'avisado_em', 'avisado_por'])
            n += 1
        return Response({'alterados': n})


# ── Programação ─────────────────────────────────────────────────────────────

def _carregar_progs(qs):
    return list(qs.select_related('forma', 'motorista', 'atualizado_por')
                .prefetch_related(Prefetch('itens', queryset=ItemProgramacao.objects.select_related('produto'))))


def _totais(progs) -> dict[int, tuple]:
    totais = {}
    for p in progs:
        peso = paletes = 0.0
        itens = list(p.itens.all())
        for i in itens:
            peso += float(i.peso_kg or 0)
            paletes += regras.paletes_item(float(i.quantidade or 0), i.produto)
        totais[p.pk] = (peso, paletes, len(itens))
    return totais


def _infos(progs, filial) -> dict[int, list[str]]:
    infos = list(InfoEntregaCliente.objects.filter(filial=filial))
    por_cod = defaultdict(list)
    por_nome = defaultdict(list)
    for i in infos:
        if i.cliente_cod:
            por_cod[i.cliente_cod].append(i.observacao)
        por_nome[_norm(i.cliente)].append(i.observacao)
    saida = {}
    for p in progs:
        achado = list(por_cod.get(p.cliente_cod, [])) if p.cliente_cod else []
        nome = _norm(p.cliente)
        if not achado and nome:
            for chave, obs in por_nome.items():
                if chave and (chave == nome or (len(chave) >= 4 and chave in nome)):
                    achado.extend(obs)
        if achado:
            saida[p.pk] = list(dict.fromkeys(achado))
    return saida


def contexto_progs(progs, config) -> dict:
    """Totais, alertas e observações de entrega — sempre sobre o conjunto ativo inteiro (viagens e espaços)."""
    ativos = _carregar_progs(Programacao.objects.filter(filial=config.filial, cancelado=False)
                             .filter(Q(data_saida__isnull=True) | Q(data_saida__gte=date.today() - timedelta(days=45))))
    todos = {p.pk: p for p in ativos}
    for p in progs:
        todos.setdefault(p.pk, p)
    lista = list(todos.values())
    totais = _totais(lista)
    return {
        'totais': totais,
        'alertas': regras.alertas(lista, totais, config),
        'infos': _infos(progs, config.filial),
        'config': config,
        'filial': config.filial,
    }


class ProgramacaoViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                         mixins.UpdateModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    permission_classes = [PodeUsar]
    serializer_class = ProgramacaoSerializer

    def get_queryset(self):
        return Programacao.objects.filter(filial=_filial(self.request))

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        filial = _filial(self.request)
        ctx['filial'] = filial
        ctx['config'] = _config(filial)
        return ctx

    def _sincronizar(self, filial, forcar=False):
        try:
            return sincronizacao.sincronizar(filial, forcar=forcar), None
        except Exception as exc:
            logger.exception('Sincronização da filial %s falhou: %s', filial, exc)
            return None, MSG_SGA

    def list(self, request, *args, **kwargs):
        filial = _filial(request)
        config = _config(filial)
        p = request.query_params
        sinc, erro = self._sincronizar(filial, forcar=p.get('sincronizar') == '1')
        aba = p.get('aba', 'abertos')
        qs = self.get_queryset()
        if aba == 'abertos':
            qs = qs.filter(cancelado=False, data_saida__isnull=True)
        elif aba == 'saidas':
            ini = _data(p.get('inicio'), date.today() - timedelta(days=7))
            fim = _data(p.get('fim'), date.today())
            qs = qs.filter(cancelado=False, data_saida__gte=ini, data_saida__lte=fim)
        elif aba == 'cancelados':
            qs = qs.filter(cancelado=True, atualizado_em__date__gte=date.today() - timedelta(days=60))
        else:
            qs = qs.filter(Q(data_saida__isnull=True) | Q(data_saida__gte=date.today() - timedelta(days=60)))
        progs = _carregar_progs(qs)
        ctx = {**self.get_serializer_context(), **contexto_progs(progs, config)}
        dados = ProgramacaoSerializer(progs, many=True, context=ctx).data
        resumo = defaultdict(int)
        for d in dados:
            resumo[d['status']] += 1
            if d['alertas']:
                resumo['com_alerta'] += 1
        return Response({'resultados': dados, 'resumo': resumo, 'sincronizacao': sinc, 'erro_sga': erro})

    def retrieve(self, request, *args, **kwargs):
        prog = self.get_object()
        progs = _carregar_progs(Programacao.objects.filter(pk=prog.pk))
        ctx = {**self.get_serializer_context(), **contexto_progs(progs, _config(prog.filial))}
        dados = ProgramacaoSerializer(progs[0], context=ctx).data
        if prog.pedido_sga:
            try:
                dados['notas_sga'] = erp_filial.notas_dos_pedidos([prog.pedido_sga]).get(prog.pedido_sga, [])
            except Exception:
                dados['notas_sga'] = None
        return Response(dados)

    def _resposta(self, prog, http=status.HTTP_200_OK):
        progs = _carregar_progs(Programacao.objects.filter(pk=prog.pk))
        ctx = {**self.get_serializer_context(), **contexto_progs(progs, _config(prog.filial))}
        return Response(ProgramacaoSerializer(progs[0], context=ctx).data, status=http)

    def perform_create(self, serializer):
        serializer.save(atualizado_por=self.request.user)

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        self.perform_create(ser)
        return self._resposta(ser.instance, status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        prog = self.get_object()
        ser = self.get_serializer(prog, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save(atualizado_por=request.user)
        return self._resposta(prog)

    def destroy(self, request, *args, **kwargs):
        prog = self.get_object()
        if not prog.manual:
            return Response({'detail': 'Pedido do SGA não se apaga: marque como cancelado.'},
                            status=status.HTTP_400_BAD_REQUEST)
        prog.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=['post'])
    def sincronizar(self, request):
        sinc, erro = self._sincronizar(_filial(request), forcar=True)
        if erro:
            return Response({'detail': erro}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response(sinc)

    @action(detail=False, methods=['post'])
    def lote(self, request):
        """
        Mesma alteração em vários pedidos: marcar saída (``data_saida``), desfazer
        saída (``data_saida: null``), agendar (``data_prevista``/``motorista``/``viagem``).
        """
        ids = request.data.get('ids') or []
        campos = {k: v for k, v in (request.data.get('campos') or {}).items()
                  if k in ('data_saida', 'data_prevista', 'motorista', 'viagem', 'forma', 'cancelado')}
        if not ids or not campos:
            return Response({'detail': 'Informe os pedidos e o que mudar.'}, status=status.HTTP_400_BAD_REQUEST)
        progs = list(self.get_queryset().filter(pk__in=ids))
        erros = {}
        with transaction.atomic():
            for prog in progs:
                ser = self.get_serializer(prog, data=campos, partial=True)
                if ser.is_valid():
                    ser.save(atualizado_por=request.user)
                else:
                    erros[prog.pk] = ser.errors
        return Response({'alterados': len(progs) - len(erros), 'erros': erros})

    @action(detail=False, methods=['post'])
    def ordenar(self, request):
        """Ordem de entrega dentro da viagem: lista de ids na ordem nova."""
        ids = request.data.get('ids') or []
        progs = {p.pk: p for p in self.get_queryset().filter(pk__in=ids)}
        with transaction.atomic():
            for ordem, pk in enumerate(ids):
                p = progs.get(int(pk))
                if p and p.ordem_viagem != ordem:
                    Programacao.objects.filter(pk=p.pk).update(ordem_viagem=ordem)
        return Response({'ok': True})

    @action(detail=True, methods=['post'], url_path='vincular-pedido')
    def vincular_pedido(self, request, pk=None):
        """
        Lançamento manual que ganhou número no SGA. Se o pedido já tem programação
        (veio do SGA), a programação manual passa para ele e a manual some.
        """
        prog = self.get_object()
        if not prog.manual:
            return Response({'detail': 'Este pedido já é do SGA.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            numero = int(request.data.get('pedido_sga'))
        except (TypeError, ValueError):
            return Response({'detail': 'Informe o número do pedido.'}, status=status.HTTP_400_BAD_REQUEST)
        alvo = Programacao.objects.filter(filial=prog.filial, pedido_sga=numero).first()
        campos = ('forma_id', 'data_prevista', 'motorista_id', 'viagem', 'ordem_viagem', 'espaco_retira',
                  'data_saida', 'observacao')
        with transaction.atomic():
            if alvo:
                for c in campos:
                    if getattr(prog, c) not in (None, ''):
                        setattr(alvo, c, getattr(prog, c))
                if prog.data_saida and not alvo.data_saida:
                    alvo.data_saida = prog.data_saida
                alvo.atualizado_por = request.user
                alvo.save()
                prog.delete()
                resultado = alvo
            else:
                prog.pedido_sga = numero
                prog.manual = False
                prog.sga_saldo = True
                prog.atualizado_por = request.user
                prog.save()
                resultado = prog
        try:
            sincronizacao.sincronizar(resultado.filial, forcar=True)
        except Exception:
            logger.exception('Sincronização depois de vincular o pedido %s falhou', numero)
        resultado.refresh_from_db()
        return self._resposta(resultado)


class AgendaView(APIView):
    """AGENDA MUNCK: dia → motorista → viagem, com peso e paletes contra a capacidade."""

    permission_classes = [PodeUsar]

    def get(self, request):
        filial = _filial(request)
        config = _config(filial)
        inicio = _data(request.query_params.get('inicio'), regras.segunda(date.today()))
        dias = min(14, max(1, int(request.query_params.get('dias') or 6)))
        fim = inicio + timedelta(days=dias - 1)
        progs = _carregar_progs(Programacao.objects.filter(
            filial=filial, cancelado=False, forma__agenda_munck=True, data_prevista__gte=inicio, data_prevista__lte=fim))
        pendentes = _carregar_progs(Programacao.objects.filter(
            filial=filial, cancelado=False, forma__agenda_munck=True, data_saida__isnull=True)
            .filter(Q(data_prevista__isnull=True) | Q(motorista__isnull=True)))
        ctx = {**contexto_progs(progs + pendentes, config), 'filial': filial}
        ser = lambda ps: ProgramacaoSerializer(ps, many=True, context=ctx).data  # noqa: E731
        totais = ctx['totais']
        motoristas = list(Motorista.objects.filter(filial=filial, ativo=True))
        usados = {p.motorista_id for p in progs if p.motorista_id}
        motoristas += [m for m in Motorista.objects.filter(pk__in=usados, ativo=False)]
        dias_saida = []
        for k in range(dias):
            d = inicio + timedelta(days=k)
            linhas = []
            for m in motoristas:
                viagens = []
                for v in range(1, max(1, config.viagens_por_dia) + 1):
                    ps = sorted([p for p in progs if p.data_prevista == d and p.motorista_id == m.pk and max(1, p.viagem) == v],
                                key=lambda p: (p.ordem_viagem, p.pk))
                    peso = sum(totais[p.pk][0] for p in ps)
                    paletes = sum(totais[p.pk][1] for p in ps)
                    excede = (peso > float(config.munck_peso_max_kg) + 0.001) or (paletes > float(config.munck_paletes_max) + 0.001)
                    viagens.append({'viagem': v, 'peso_kg': round(peso, 1), 'paletes': round(paletes, 2),
                                    'situacao': 'EXCEDE' if excede else ('OK' if ps else '-'), 'pedidos': ser(ps)})
                linhas.append({'motorista': m.pk, 'nome': m.nome, 'ativo': m.ativo, 'viagens': viagens})
            # Agendado para o dia sem motorista (ainda não entra em viagem nenhuma).
            soltos = [p for p in progs if p.data_prevista == d and not p.motorista_id]
            dias_saida.append({'data': d.isoformat(), 'motoristas': linhas, 'sem_motorista': ser(soltos)})
        return Response({
            'inicio': inicio.isoformat(), 'fim': fim.isoformat(),
            'capacidade': {'peso_kg': float(config.munck_peso_max_kg), 'paletes': float(config.munck_paletes_max),
                           'viagens': config.viagens_por_dia},
            'dias': dias_saida,
            'pendentes': ser([p for p in pendentes if not p.data_prevista]),
        })


class RetiraView(APIView):
    """Quadro da RETIRA: espaço 1..N, quem ocupa e quem está esperando espaço."""

    permission_classes = [PodeUsar]

    def get(self, request):
        filial = _filial(request)
        config = _config(filial)
        progs = _carregar_progs(Programacao.objects.filter(
            filial=filial, cancelado=False, forma__retira=True, data_saida__isnull=True))
        ctx = contexto_progs(progs, config)
        dados = {d['id']: d for d in ProgramacaoSerializer(progs, many=True, context=ctx).data}
        espacos = []
        for n in range(1, config.espacos_retira + 1):
            ocup = [dados[p.pk] for p in progs if p.espaco_retira == n]
            espacos.append({'espaco': n, 'ocupado': bool(ocup), 'pedidos': ocup})
        fora = [dados[p.pk] for p in progs if p.espaco_retira and p.espaco_retira > config.espacos_retira]
        aguardando = [dados[p.pk] for p in progs if not p.espaco_retira]
        return Response({'espacos': espacos, 'aguardando': aguardando, 'fora_do_quadro': fora,
                         'livres': sum(1 for e in espacos if not e['ocupado'])})


# ── Estoque ─────────────────────────────────────────────────────────────────

def _demanda(filial, config, produtos):
    hoje = date.today()
    desde = regras.semanas_da_demanda(hoje, config.semanas_demanda)[0]
    vendas = erp_filial.vendas_por_dia(filial, desde)
    return regras.demanda(produtos, vendas, config, hoje)


class EstoqueView(APIView):
    permission_classes = [PodeUsar]

    def get(self, request):
        filial = _filial(request)
        config = _config(filial)
        produtos = list(ProdutoFilial.objects.filter(filial=filial, ativo=True))
        avisos = []
        try:
            demanda = _demanda(filial, config, produtos)
        except Exception:
            logger.exception('Demanda da filial %s indisponível', filial)
            demanda, avisos = {}, avisos + ['Sem a venda do SGA agora: mínimo e máximo sugeridos ficaram de fora.']
        try:
            sga = erp_filial.estoque_sga(filial)
        except Exception:
            logger.exception('Estoque do SGA da filial %s indisponível', filial)
            sga, avisos = None, avisos + ['Sem o saldo do SGA agora para comparar.']
        semana = regras.segunda(_data(request.query_params.get('semana'), date.today()))
        movimentos = list(MovimentoEstoque.objects.filter(filial=filial))
        progs = _carregar_progs(Programacao.objects.filter(filial=filial, cancelado=False))
        linhas = regras.estoque(produtos, config, movimentos, progs, demanda, sga, semana=semana)
        fotos = fotos_dos_produtos(produtos)
        for l in linhas:
            f = fotos.get(l['produto']) or {}
            l['imagem'], l['miniatura'], l['imagem_origem'] = f.get('imagem'), f.get('miniatura'), f.get('origem')
        resumo = {
            'abaixo_minimo': sum(1 for l in linhas if l['situacao'] == 'ABAIXO DO MÍNIMO'),
            'acima_maximo': sum(1 for l in linhas if l['situacao'] == 'ACIMA DO MÁXIMO'),
            'falta': sum(1 for l in linhas if l['situacao'] in ('FALTA P/ PEDIDOS', 'SALDO NEGATIVO')),
            'paletes_repor': sum(l['repor_paletes'] for l in linhas),
        }
        return Response({
            'data_saldo_inicial': config.data_saldo_inicial.isoformat() if config.data_saldo_inicial else None,
            'semana': semana.isoformat(),
            'linhas': linhas,
            'resumo': resumo,
            'avisos': avisos,
        })


class DemandaView(APIView):
    permission_classes = [PodeUsar]

    def get(self, request):
        filial = _filial(request)
        config = _config(filial)
        produtos = list(ProdutoFilial.objects.filter(filial=filial, ativo=True))
        try:
            demanda = _demanda(filial, config, produtos)
        except Exception as exc:
            return _erro_sga(exc)
        semanas = regras.semanas_da_demanda(date.today(), config.semanas_demanda)
        return Response({
            'semanas': [s.isoformat() for s in semanas],
            'parametros': {
                'dias_uteis_semana': config.dias_uteis_semana,
                'cobertura_min_dias': float(config.cobertura_min_dias),
                'cobertura_max_dias': float(config.cobertura_max_dias),
                'semanas_regular': config.semanas_regular,
                'semanas_ocasional': config.semanas_ocasional,
            },
            'produtos': [{'produto': p.pk, 'nome': p.nome, 'un_palete': float(p.un_palete),
                          'codigos': p.codigos, **demanda[p.pk]} for p in produtos],
        })


class MovimentoEstoqueViewSet(viewsets.ModelViewSet):
    permission_classes = [PodeUsar]
    serializer_class = MovimentoEstoqueSerializer

    def get_queryset(self):
        qs = MovimentoEstoque.objects.filter(filial=_filial(self.request)).select_related('produto', 'criado_por')
        p = self.request.query_params
        ini, fim = _data(p.get('inicio')), _data(p.get('fim'))
        if ini:
            qs = qs.filter(data__gte=ini)
        if fim:
            qs = qs.filter(data__lte=fim)
        if p.get('produto'):
            qs = qs.filter(produto_id=p.get('produto'))
        if p.get('tipo'):
            qs = qs.filter(tipo=p.get('tipo'))
        return qs[:1000]

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['filial'] = _filial(self.request)
        return ctx

    def perform_create(self, serializer):
        serializer.save(filial=_filial(self.request), criado_por=self.request.user)

    def perform_destroy(self, instance):
        if instance.nota_sga:
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': 'Entrada vinda do SGA: desfaça o recebimento da nota em Transferências.'})
        instance.delete()


class TransferenciasView(APIView):
    """
    Notas de transferência do SGA para a filial: a caminho (ainda não lançadas),
    recebidas (com data e quem lançou) e ignoradas.
    """

    permission_classes = [PodeUsar]

    def get(self, request):
        filial = _filial(request)
        config = _config(filial)
        dias = min(120, max(1, int(request.query_params.get('dias') or 30)))
        try:
            notas = erp_filial.transferencias(filial, config.cliente_sga_destino, date.today() - timedelta(days=dias))
        except Exception as exc:
            return _erro_sga(exc)
        mapa = regras.mapa_codigos(ProdutoFilial.objects.filter(filial=filial))
        recebidas = defaultdict(list)
        for m in MovimentoEstoque.objects.filter(filial=filial, nota_sga__in=[n['nota'] for n in notas]).select_related('criado_por'):
            recebidas[m.nota_sga].append(m)
        ignoradas = {i.nota_sga: i for i in NotaIgnorada.objects.filter(filial=filial, nota_sga__in=[n['nota'] for n in notas])}
        for n in notas:
            for i in n['itens']:
                par = mapa.get(i['cod'])
                i['produto'] = par[0].pk if par else None
                i['produto_nome'] = par[0].nome if par else None
                i['quantidade_filial'] = round(i['quantidade'] * (par[1] if par else 1), 2)
            movs = recebidas.get(n['nota'])
            ign = ignoradas.get(n['nota'])
            if movs:
                n['situacao'] = 'RECEBIDA'
                n['recebida_em'] = movs[0].data.isoformat()
                n['recebida_por'] = nome_usuario(movs[0].criado_por)
            elif ign:
                n['situacao'] = 'IGNORADA'
                n['motivo'] = ign.motivo
            else:
                n['situacao'] = 'A_CAMINHO'
            n['sem_produto'] = sum(1 for i in n['itens'] if i['produto'] is None)
        return Response({'notas': notas, 'origens': {0: 'Matriz', 3: 'UP ATM', 5: 'CD MFL', 1: 'CD MPA'}})


class TransferenciaAcaoView(APIView):
    permission_classes = [PodeUsar]

    def post(self, request, acao):
        filial = _filial(request)
        config = _config(filial)
        try:
            nota = int(request.data.get('nota'))
        except (TypeError, ValueError):
            return Response({'detail': 'Informe a nota.'}, status=status.HTTP_400_BAD_REQUEST)
        if acao == 'desfazer':
            with transaction.atomic():
                n = MovimentoEstoque.objects.filter(filial=filial, nota_sga=nota).delete()[0]
                n += NotaIgnorada.objects.filter(filial=filial, nota_sga=nota).delete()[0]
            return Response({'removidos': n})
        if MovimentoEstoque.objects.filter(filial=filial, nota_sga=nota).exists():
            return Response({'detail': 'Esta nota já foi recebida.'}, status=status.HTTP_400_BAD_REQUEST)
        if acao == 'ignorar':
            NotaIgnorada.objects.get_or_create(filial=filial, nota_sga=nota,
                                               defaults={'motivo': (request.data.get('motivo') or '')[:255],
                                                         'criado_por': request.user})
            return Response({'ok': True})
        if acao != 'receber':
            return Response(status=status.HTTP_404_NOT_FOUND)
        data = _data(request.data.get('data'), date.today())
        try:
            notas = erp_filial.transferencias(filial, config.cliente_sga_destino, date.today() - timedelta(days=150))
        except Exception as exc:
            return _erro_sga(exc)
        alvo = next((n for n in notas if n['nota'] == nota), None)
        if alvo is None:
            return Response({'detail': 'Nota de transferência não encontrada no SGA.'}, status=status.HTTP_404_NOT_FOUND)
        produtos = {p.pk: p for p in ProdutoFilial.objects.filter(filial=filial)}
        # Códigos novos (ex.: produto que a ATM passou a mandar com outro código): o operador vincula aqui.
        vinculos = request.data.get('vincular') or {}
        with transaction.atomic():
            for cod, pid in vinculos.items():
                produto = produtos.get(int(pid)) if pid else None
                if produto is None:
                    continue
                if int(cod) not in {int(c['cod']) for c in produto.codigos or []}:
                    produto.codigos = [*(produto.codigos or []), {'cod': int(cod), 'fator': 1}]
                    produto.save(update_fields=['codigos'])
            mapa = regras.mapa_codigos(ProdutoFilial.objects.filter(filial=filial))
            faltam = [i for i in alvo['itens'] if i['cod'] not in mapa]
            if faltam:
                transaction.set_rollback(True)
                return Response({'detail': 'Há itens da nota sem produto da filial. Vincule antes de receber.',
                                 'sem_produto': faltam}, status=status.HTTP_400_BAD_REQUEST)
            NotaIgnorada.objects.filter(filial=filial, nota_sga=nota).delete()
            origem = {0: 'Matriz', 3: 'UP ATM', 5: 'CD MFL'}.get(alvo['origem'], f"Filial {alvo['origem']}")
            for i in alvo['itens']:
                produto, fator = mapa[i['cod']]
                MovimentoEstoque.objects.create(
                    filial=filial, produto=produto, data=data, tipo=MovimentoEstoque.TRANSF,
                    quantidade=Decimal(str(round(i['quantidade'] * fator, 2))), nota_sga=nota,
                    nota_numero=alvo['numero'], origem=origem, observacao=(alvo['carga'] or '')[:255],
                    criado_por=request.user,
                )
        if vinculos:
            sincronizacao.remapear_itens(filial)
        return Response({'ok': True, 'itens': len(alvo['itens'])})


# ── Matriz ──────────────────────────────────────────────────────────────────

class MatrizPedidosView(APIView):
    permission_classes = [PodeUsar]

    def get(self, request):
        filial = _filial(request)
        config = _config(filial)
        dias = min(180, max(7, int(request.query_params.get('dias') or 60)))
        reps = config.repcods_equipe or []
        if not reps:
            return Response({'pedidos': [], 'aviso': 'Escolha os vendedores da equipe em Cadastros → Configurações.'})
        try:
            pedidos = erp_filial.pedidos_matriz(reps, date.today() - timedelta(days=dias))
        except Exception as exc:
            return _erro_sga(exc)
        anot = {a.pedido_sga: a for a in AnotacaoMatriz.objects.filter(pedido_sga__in=[p['pedido'] for p in pedidos])}
        for p in pedidos:
            a = anot.get(p['pedido'])
            p['frete'] = a.frete if a else ''
            p['observacao'] = a.observacao if a else ''
        return Response({'pedidos': pedidos, 'aviso': None})


class MatrizAnotacaoView(APIView):
    permission_classes = [PodeUsar]

    def put(self, request, pedido):
        a, _ = AnotacaoMatriz.objects.get_or_create(pedido_sga=int(pedido))
        ser = AnotacaoMatrizSerializer(a, data={**request.data, 'pedido_sga': int(pedido)}, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save(atualizado_por=request.user)
        return Response(ser.data)

    patch = put


class MatrizCargasView(APIView):
    permission_classes = [PodeUsar]

    def get(self, request):
        filial = _filial(request)
        config = _config(filial)
        inicio = _data(request.query_params.get('inicio'), regras.segunda(date.today()))
        fim = _data(request.query_params.get('fim'), inicio + timedelta(days=5))
        if (fim - inicio).days > 31:
            fim = inicio + timedelta(days=31)
        try:
            cargas = erp_filial.cargas_periodo(inicio, fim, config.repcods_equipe or [], config.cliente_sga_destino,
                                               todas=request.query_params.get('todas') == '1', lotacoes=_lotacoes(config))
        except Exception as exc:
            return _erro_sga(exc)
        avulsas = list(CargaAvulsa.objects.filter(filial=filial, data__gte=inicio, data__lte=fim))
        capacidades = {c.data: c for c in CapacidadeCarregamento.objects.filter(filial=filial, data__gte=inicio, data__lte=fim)}
        dias = [inicio + timedelta(days=i) for i in range((fim - inicio).days + 1)]
        for c in cargas:
            c['conta_capacidade'] = regras.volumes_capacidade(c) if c.get('da_equipe') else 0
        return Response({
            'inicio': inicio.isoformat(), 'fim': fim.isoformat(), 'cargas': cargas,
            'avulsas': CargaAvulsaSerializer(avulsas, many=True).data,
            'capacidade_padrao': config.carregamento_capacidade_dia,
            'carregamento': regras.carregamento_por_dia(dias, cargas, avulsas, capacidades, config.carregamento_capacidade_dia),
        })


def _lotacoes(config) -> dict[int, float]:
    """CARFTVEIC → lotação (t) configurada: 1 carreta, 2 caminhão."""
    return {1: float(config.lotacao_carreta_t), 2: float(config.lotacao_caminhao_t)}


class MatrizFotoProdutoView(APIView):
    """
    Gestor da filial põe/troca a foto de um produto do SGA direto do esquema da carga. A foto vai para o catálogo
    do Comercial (pedidosVenda.FotoProduto), o mesmo que o Estoque e o pedido usam.
    """
    permission_classes = [GestorEscreve]

    def post(self, request):
        from pedidosVenda.models import FotoProduto
        from pedidosVenda.serializers import FotoProdutoSerializer

        try:
            codigo = int(request.data.get('codigo'))
        except (TypeError, ValueError):
            return Response({'detail': 'Informe o código do produto.'}, status=400)
        arquivo = request.FILES.get('arquivo')
        if not arquivo:
            return Response({'detail': 'Envie a foto.'}, status=400)
        if arquivo.size > 15 * 1024 * 1024:
            return Response({'detail': 'Foto acima de 15 MB.'}, status=400)
        atual = next((f for f in FotoProduto.objects.all() if codigo in [int(c) for c in f.codigos or []]), None)
        dados = {'arquivo': arquivo}
        if atual is None:
            dados.update(codigos=[codigo], descricao=(request.data.get('descricao') or '')[:150])
        ser = FotoProdutoSerializer(atual, data=dados, partial=atual is not None, context={'request': request})
        ser.is_valid(raise_exception=True)
        foto = ser.save(enviado_por=request.user)
        return Response({'codigo': codigo, 'imagem': f'/media/{foto.imagem.name}',
                         'miniatura': f'/media/{(foto.miniatura or foto.imagem).name}'})


class MatrizCargaDetalheView(APIView):
    """Produtos de cada entrega de uma carga composta (esquema de montagem), com a foto do produto quando houver."""
    permission_classes = [PodeUsar]

    def get(self, request, carga):
        config = _config(_filial(request))
        try:
            cabecalho = erp_filial.cargas_periodo(None, None, config.repcods_equipe or [], config.cliente_sga_destino,
                                                  carga=carga, lotacoes=_lotacoes(config))
            itens = erp_filial.itens_carga(carga)
        except Exception as exc:
            return _erro_sga(exc)
        fotos = fotos_por_codigo()
        for lista in itens.values():
            for i in lista:
                f = fotos.get(i['codigo'])
                i['miniatura'] = f['miniatura'] if f else None
        return Response({'carga': cabecalho[0] if cabecalho else None, 'itens': {str(k): v for k, v in itens.items()}})


class MatrizCapacidadeView(APIView):
    """Capacidade de um dia: {data, capacidade, observacao}; capacidade vazia volta ao padrão."""

    permission_classes = [PodeUsar]

    def put(self, request):
        filial = _filial(request)
        dia = _data(request.data.get('data'))
        if not dia:
            return Response({'detail': 'Informe o dia.'}, status=status.HTTP_400_BAD_REQUEST)
        valor = request.data.get('capacidade')
        if valor in (None, ''):
            CapacidadeCarregamento.objects.filter(filial=filial, data=dia).delete()
            return Response({'data': dia.isoformat(), 'capacidade': None})
        try:
            capacidade = int(Decimal(str(valor)))
        except Exception:
            return Response({'detail': 'Capacidade inválida.'}, status=status.HTTP_400_BAD_REQUEST)
        if capacidade < 0 or capacidade > 100000:
            return Response({'detail': 'Capacidade fora do esperado.'}, status=status.HTTP_400_BAD_REQUEST)
        obj, _ = CapacidadeCarregamento.objects.update_or_create(
            filial=filial, data=dia,
            defaults={'capacidade': capacidade, 'observacao': (request.data.get('observacao') or '')[:255]})
        return Response({'data': dia.isoformat(), 'capacidade': obj.capacidade, 'observacao': obj.observacao})


class CargaAvulsaViewSet(_CadastroFilial):
    permission_classes = [PodeUsar]
    serializer_class = CargaAvulsaSerializer
    model = CargaAvulsa

    def perform_create(self, serializer):
        serializer.save(filial=_filial(self.request), criado_por=self.request.user)

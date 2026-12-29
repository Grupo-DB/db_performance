"""API do Financeiro (prefixo /api/financas/)."""
import hashlib
import mimetypes
import os
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from . import regras as R
from .models import ItemCartao, LeituraPublicacao, NotificacaoFinancas, PrestacaoCartao, Publicacao


def _erro(msg, st=status.HTTP_400_BAD_REQUEST):
    return Response({'detail': msg}, status=st)


def _d(v):
    return v.isoformat() if v else None


def _segunda(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _data(txt):
    try:
        return date.fromisoformat(str(txt)[:10])
    except (TypeError, ValueError):
        return None


# ───────────── perfil ─────────────

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def eu(request):
    u = request.user
    return Response({'portador': R.eh_portador(u), 'credito': R.eh_credito(u), 'publicador': R.eh_publicador(u),
                     'planejamento': R.ve_canal(u, 'PLANEJAMENTO'), 'nome': R.nome(u),
                     'tipos': [{'value': v, 'label': l} for v, l in ItemCartao.TIPOS]})


# ───────────── cartão corporativo ─────────────

def ser_item(i: ItemCartao):
    return {'id': i.pk, 'data': _d(i.data), 'tipo': i.tipo, 'tipo_nome': i.get_tipo_display(), 'descricao': i.descricao,
            'valor': str(i.valor), 'tem_comprovante': bool(i.comprovante), 'comprovante_nome': i.comprovante_nome,
            'conferencia': i.conferencia, 'motivo_glosa': i.motivo_glosa}


def ser_prestacao(p: PrestacaoCartao, itens=True):
    lista = list(p.itens.all()) if itens or not hasattr(p, 'n_itens') else []
    if itens or not hasattr(p, 'n_itens'):
        total = sum((i.valor for i in lista), Decimal(0))
        glosado = sum((i.valor for i in lista if i.conferencia == 'GLOSADO'), Decimal(0))
        n, sem_comp = len(lista), sum(1 for i in lista if not i.comprovante)
    else:
        total, glosado, n, sem_comp = p.total or Decimal(0), p.glosado or Decimal(0), p.n_itens, p.n_sem_comp
    d = {'id': p.pk, 'usuario': p.usuario_id, 'usuario_nome': R.nome(p.usuario), 'semana_inicio': _d(p.semana_inicio),
         'semana_fim': _d(p.semana_fim), 'cartao_final': p.cartao_final, 'observacao': p.observacao, 'status': p.status,
         'status_nome': p.get_status_display(), 'enviada_em': _d(p.enviada_em), 'devolvida_em': _d(p.devolvida_em),
         'motivo_devolucao': p.motivo_devolucao, 'conferida_por': R.nome(p.conferida_por), 'conferida_em': _d(p.conferida_em),
         'parecer': p.parecer, 'total': str(total), 'glosado': str(glosado), 'aprovado': str(total - glosado),
         'n_itens': n, 'n_sem_comprovante': sem_comp, 'criado_em': _d(p.criado_em)}
    if itens:
        d['itens'] = [ser_item(i) for i in lista]
    return d


def _pode_ver(user, p: PrestacaoCartao) -> bool:
    return p.usuario_id == user.pk or R.eh_credito(user)


def _editavel_pelo_dono(user, p: PrestacaoCartao) -> bool:
    return p.usuario_id == user.pk and p.status in ('RASCUNHO', 'DEVOLVIDA')


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def prestacoes(request):
    u = request.user
    if request.method == 'POST':
        if not R.eh_portador(u):
            return _erro('Só quem tem cartão corporativo (grupo CartaoCorporativo) faz prestação.', 403)
        ini = _segunda(_data(request.data.get('semana_inicio')) or timezone.localdate())
        p, _ = PrestacaoCartao.objects.get_or_create(usuario=u, semana_inicio=ini, defaults={'semana_fim': ini + timedelta(days=6)})
        return Response(ser_prestacao(p), status=201)
    qs = PrestacaoCartao.objects.select_related('usuario', 'usuario__colaborador', 'conferida_por').annotate(
        total=Sum('itens__valor'), glosado=Sum('itens__valor', filter=Q(itens__conferencia='GLOSADO')),
        n_itens=Count('itens'), n_sem_comp=Count('itens', filter=Q(itens__comprovante='')))
    todas = request.query_params.get('todas') == '1' and R.eh_credito(u)
    if not todas:
        qs = qs.filter(usuario=u)
    else:
        qs = qs.exclude(status='RASCUNHO')
        st = request.query_params.get('status')
        if st:
            qs = qs.filter(status__in=st.split(','))
        de, ate = _data(request.query_params.get('de')), _data(request.query_params.get('ate'))
        if de:
            qs = qs.filter(semana_inicio__gte=_segunda(de))
        if ate:
            qs = qs.filter(semana_inicio__lte=ate)
    return Response([ser_prestacao(p, itens=False) for p in qs[:500]])


@api_view(['GET', 'PATCH', 'DELETE'])
@permission_classes([IsAuthenticated])
def prestacao(request, pk):
    p = get_object_or_404(PrestacaoCartao.objects.select_related('usuario', 'conferida_por'), pk=pk)
    u = request.user
    if not _pode_ver(u, p):
        return _erro('Prestação de outra pessoa.', 404)
    if request.method == 'GET':
        return Response(ser_prestacao(p))
    if not _editavel_pelo_dono(u, p):
        return _erro('Depois de enviada, só o Crédito mexe (ou devolve para você corrigir).', 403)
    if request.method == 'DELETE':
        if p.status != 'RASCUNHO':
            return _erro('Só dá para apagar a prestação que ainda não foi enviada.')
        p.delete()
        return Response(status=204)
    if 'cartao_final' in request.data:
        cf = ''.join(ch for ch in str(request.data.get('cartao_final') or '') if ch.isdigit())
        if cf and len(cf) != 4:
            return _erro('Informe os 4 últimos dígitos do cartão.')
        p.cartao_final = cf
    if 'observacao' in request.data:
        p.observacao = str(request.data.get('observacao') or '')[:2000]
    p.save()
    return Response(ser_prestacao(p))


def _ler_item(dados, arquivo, item: ItemCartao):
    d = _data(dados.get('data')) if 'data' in dados else item.data
    if not d:
        return 'Informe a data da despesa.'
    if d > timezone.localdate() + timedelta(days=1):
        return 'A data da despesa está no futuro.'
    tipo = dados.get('tipo', item.tipo)
    if tipo not in dict(ItemCartao.TIPOS):
        return 'Escolha o tipo da despesa.'
    descricao = str(dados.get('descricao', item.descricao) or '').strip()[:200]
    if tipo == 'OUTROS' and not descricao:
        return 'Em "Outros", diga o que foi a despesa.'
    try:
        valor = Decimal(str(dados.get('valor', item.valor)).replace(',', '.'))
    except (InvalidOperation, TypeError):
        return 'Valor inválido.'
    if valor <= 0 or valor > 100000:
        return 'Valor deve ser maior que zero.'
    if arquivo:
        ext = os.path.splitext(arquivo.name)[1].lower()
        if ext not in R.EXT_COMPROVANTE:
            return 'Comprovante em foto (JPG/PNG) ou PDF.'
        if arquivo.size > R.TAMANHO_MAX_COMPROVANTE:
            return 'Comprovante com mais de 12 MB.'
    item.data, item.tipo, item.descricao, item.valor = d, tipo, descricao, valor.quantize(Decimal('0.01'))
    if arquivo:
        if item.comprovante:
            item.comprovante.delete(save=False)
        item.comprovante, item.comprovante_nome = arquivo, arquivo.name[:200]
    elif str(dados.get('remover_comprovante') or '') in ('1', 'true') and item.comprovante:
        item.comprovante.delete(save=False)
        item.comprovante, item.comprovante_nome = None, ''
    return None


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def itens(request, pk):
    p = get_object_or_404(PrestacaoCartao, pk=pk)
    if not _editavel_pelo_dono(request.user, p):
        return _erro('Esta prestação não está aberta para você mexer.', 403)
    item = ItemCartao(prestacao=p)
    erro = _ler_item(request.data, request.FILES.get('comprovante'), item)
    if erro:
        return _erro(erro)
    item.save()
    return Response(ser_item(item), status=201)


@api_view(['PATCH', 'DELETE'])
@permission_classes([IsAuthenticated])
def item(request, pk):
    i = get_object_or_404(ItemCartao.objects.select_related('prestacao'), pk=pk)
    if not _editavel_pelo_dono(request.user, i.prestacao):
        return _erro('Esta prestação não está aberta para você mexer.', 403)
    if request.method == 'DELETE':
        if i.comprovante:
            i.comprovante.delete(save=False)
        i.delete()
        return Response(status=204)
    erro = _ler_item(request.data, request.FILES.get('comprovante'), i)
    if erro:
        return _erro(erro)
    if i.conferencia == 'GLOSADO':  # corrigiu depois da devolução: volta a conferir
        i.conferencia, i.motivo_glosa = 'PENDENTE', ''
    i.save()
    return Response(ser_item(i))


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def comprovante(request, pk):
    i = get_object_or_404(ItemCartao.objects.select_related('prestacao'), pk=pk)
    if not _pode_ver(request.user, i.prestacao) or not i.comprovante:
        return _erro('Comprovante não encontrado.', 404)
    tipo = mimetypes.guess_type(i.comprovante.name)[0] or 'application/octet-stream'
    r = FileResponse(i.comprovante.open('rb'), content_type=tipo)
    r['Content-Disposition'] = f'inline; filename="{os.path.basename(i.comprovante_nome or i.comprovante.name)}"'
    r['X-Content-Type-Options'] = 'nosniff'
    return r


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def prestacao_acao(request, pk, acao):
    p = get_object_or_404(PrestacaoCartao.objects.select_related('usuario'), pk=pk)
    u = request.user
    agora = timezone.now()
    periodo = f'{p.semana_inicio:%d/%m} a {p.semana_fim:%d/%m}'
    if acao == 'enviar':
        if not _editavel_pelo_dono(u, p):
            return _erro('Esta prestação não está aberta para envio.', 403)
        itens_ = list(p.itens.all())
        if not itens_:
            return _erro('Lance ao menos uma despesa antes de enviar.')
        reenvio = p.status == 'DEVOLVIDA'
        p.status, p.enviada_em = 'ENVIADA', agora
        p.save(update_fields=['status', 'enviada_em', 'atualizado_em'])
        total = sum((i.valor for i in itens_), Decimal(0))
        R.avisar(R.conferentes().exclude(pk=u.pk), 'ENVIADA',
                 f'{R.nome(p.usuario)} {"reenviou" if reenvio else "enviou"} a prestação do cartão ({periodo}): '
                 f'{len(itens_)} despesa(s), R$ {total:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.'),
                 f'/financeiro/conferencia?id={p.pk}', 'Cartão corporativo', prestacao=p)
        return Response(ser_prestacao(p))
    if not R.eh_credito(u):
        return _erro('Só o Crédito confere as prestações.', 403)
    if acao == 'conferir-item':
        it = get_object_or_404(ItemCartao, pk=request.data.get('item'), prestacao=p)
        conf = request.data.get('conferencia')
        if conf not in ('PENDENTE', 'OK', 'GLOSADO'):
            return _erro('Conferência inválida.')
        motivo = str(request.data.get('motivo') or '').strip()[:300]
        if conf == 'GLOSADO' and not motivo:
            return _erro('Diga o motivo da glosa (ex.: sem cupom fiscal).')
        if p.status not in ('ENVIADA',):
            return _erro('Só dá para conferir prestação enviada.')
        it.conferencia, it.motivo_glosa = conf, motivo if conf == 'GLOSADO' else ''
        it.save(update_fields=['conferencia', 'motivo_glosa'])
        return Response(ser_prestacao(p))
    if acao == 'devolver':
        motivo = str(request.data.get('motivo') or '').strip()
        if not motivo:
            return _erro('Diga o que precisa corrigir.')
        if p.status != 'ENVIADA':
            return _erro('Só dá para devolver prestação enviada.')
        p.status, p.devolvida_em, p.motivo_devolucao = 'DEVOLVIDA', agora, motivo[:2000]
        p.save(update_fields=['status', 'devolvida_em', 'motivo_devolucao', 'atualizado_em'])
        R.avisar([p.usuario], 'DEVOLVIDA', f'Prestação do cartão ({periodo}) devolvida: {motivo}'[:300],
                 f'/financeiro/cartao?id={p.pk}', 'Cartão corporativo', prestacao=p)
        return Response(ser_prestacao(p))
    if acao == 'concluir':
        if p.status != 'ENVIADA':
            return _erro('Só dá para concluir prestação enviada.')
        pend = p.itens.filter(conferencia='PENDENTE').count()
        if pend:
            return _erro(f'Falta conferir {pend} despesa(s): marque cada uma como conferida ou glosada.')
        p.status, p.conferida_por, p.conferida_em = 'CONFERIDA', u, agora
        p.parecer = str(request.data.get('parecer') or '').strip()[:2000]
        p.save(update_fields=['status', 'conferida_por', 'conferida_em', 'parecer', 'atualizado_em'])
        glos = p.itens.filter(conferencia='GLOSADO').aggregate(n=Count('id'), v=Sum('valor'))
        extra = f' · {glos["n"]} glosada(s)' if glos['n'] else ''
        R.avisar([p.usuario], 'CONFERIDA', f'Prestação do cartão ({periodo}) conferida pelo Crédito{extra}.',
                 f'/financeiro/cartao?id={p.pk}', 'Cartão corporativo', prestacao=p)
        return Response(ser_prestacao(p))
    if acao == 'reabrir':
        if p.status != 'CONFERIDA':
            return _erro('Só dá para reabrir prestação conferida.')
        p.status, p.conferida_por, p.conferida_em = 'ENVIADA', None, None
        p.save(update_fields=['status', 'conferida_por', 'conferida_em', 'atualizado_em'])
        return Response(ser_prestacao(p))
    return _erro('Ação desconhecida.', 404)


# ───────────── apresentações ─────────────

def ser_publicacao(p: Publicacao, user=None, lidas=None, n_leituras=None):
    d = {'id': p.pk, 'canal': p.canal, 'canal_nome': p.get_canal_display(), 'titulo': p.titulo, 'referencia': _d(p.referencia),
         'observacao': p.observacao, 'arquivo_nome': p.arquivo_nome, 'tamanho': p.tamanho,
         'publicado_por': R.nome(p.publicado_por), 'publicado_em': _d(p.publicado_em),
         'lida': (p.pk in lidas) if lidas is not None else None}
    if n_leituras is not None:
        d['n_leituras'] = n_leituras
    return d


def _ler_html(arquivo) -> tuple[bytes | None, str | None]:
    if not arquivo:
        return None, 'Escolha o arquivo HTML da apresentação.'
    if os.path.splitext(arquivo.name)[1].lower() not in ('.html', '.htm'):
        return None, 'O arquivo precisa ser .html.'
    if arquivo.size > R.TAMANHO_MAX_HTML:
        return None, 'Arquivo com mais de 20 MB.'
    dados = arquivo.read()
    try:
        txt = dados.decode('utf-8')
    except UnicodeDecodeError:
        txt = dados.decode('latin-1')
    if '<html' not in txt[:5000].lower() and '<!doctype' not in txt[:5000].lower():
        return None, 'Não parece uma página HTML.'
    return dados, None


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def publicacoes(request):
    u = request.user
    if request.method == 'POST':
        canal = request.data.get('canal')
        if canal not in dict(Publicacao.CANAIS):
            return _erro('Escolha o tipo de apresentação.')
        if not R.eh_publicador(u):
            return _erro('Só o Financeiro publica (grupo FinanceiroPublicador).', 403)
        dados, erro = _ler_html(request.FILES.get('arquivo'))
        if erro:
            return _erro(erro)
        ref = _data(request.data.get('referencia'))
        if not ref:
            return _erro('Informe a data de referência.')
        titulo = str(request.data.get('titulo') or '').strip()[:200]
        if not titulo:
            return _erro('Dê um título para a apresentação.')
        sha = hashlib.sha256(dados).hexdigest()
        if Publicacao.objects.filter(canal=canal, sha256=sha, ativa=True).exists():
            return _erro('Este mesmo arquivo já foi publicado.', 409)
        from django.core.files.base import ContentFile
        nome_arq = request.FILES['arquivo'].name[:200]
        with transaction.atomic():
            p = Publicacao(canal=canal, titulo=titulo, referencia=ref, observacao=str(request.data.get('observacao') or '')[:2000],
                           arquivo_nome=nome_arq, tamanho=len(dados), sha256=sha, publicado_por=u)
            p.arquivo.save(f'{canal.lower()}-{ref:%Y%m%d}-{sha[:10]}.html', ContentFile(dados), save=False)
            p.save()
            rota = '/financeiro/planejamento' if canal == 'PLANEJAMENTO' else '/financeiro/inadimplencia'
            avisados = 0
            if str(request.data.get('avisar', '1')) not in ('0', 'false'):
                avisados = R.avisar(R.leitores_do_canal(canal).exclude(pk=u.pk), 'PUBLICACAO',
                                    f'{p.get_canal_display()}: {titulo}', f'{rota}?id={p.pk}', p.get_canal_display(), publicacao=p)
        d = ser_publicacao(p)
        d['avisados'] = avisados
        return Response(d, status=201)
    canal = request.query_params.get('canal')
    if canal not in dict(Publicacao.CANAIS):
        return _erro('Informe o canal.')
    if not R.ve_canal(u, canal):
        return _erro('Apresentação restrita aos Gerentes Executivos e à Direção.', 403)
    qs = Publicacao.objects.filter(canal=canal, ativa=True).select_related('publicado_por')
    lidas = set(LeituraPublicacao.objects.filter(usuario=u, publicacao__canal=canal).values_list('publicacao_id', flat=True))
    n_leit = None
    if R.eh_publicador(u):
        n_leit = dict(LeituraPublicacao.objects.filter(publicacao__canal=canal).values('publicacao')
                      .annotate(n=Count('id')).values_list('publicacao', 'n'))
    return Response([ser_publicacao(p, u, lidas, (n_leit.get(p.pk, 0) if n_leit is not None else None)) for p in qs[:300]])


@api_view(['GET', 'DELETE'])
@permission_classes([IsAuthenticated])
def publicacao(request, pk):
    p = get_object_or_404(Publicacao.objects.select_related('publicado_por'), pk=pk, ativa=True)
    u = request.user
    if not R.ve_canal(u, p.canal):
        return _erro('Apresentação restrita aos Gerentes Executivos e à Direção.', 403)
    if request.method == 'DELETE':
        if not R.eh_publicador(u):
            return _erro('Só o Financeiro remove.', 403)
        p.ativa = False
        p.save(update_fields=['ativa'])
        NotificacaoFinancas.objects.filter(publicacao=p, lido=False).update(lido=True)
        return Response(status=204)
    d = ser_publicacao(p)
    if R.eh_publicador(u):
        d['leitores'] = [{'nome': R.nome(l.usuario), 'em': _d(l.primeira_em)}
                         for l in p.leituras.select_related('usuario', 'usuario__colaborador').order_by('primeira_em')]
    return Response(d)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def publicacao_html(request, pk):
    """O HTML em si. O front mostra num iframe sandbox SEM allow-same-origin: os scripts da apresentação
    rodam, mas não alcançam o token do Manager. ?baixar=1 devolve como anexo."""
    p = get_object_or_404(Publicacao, pk=pk, ativa=True)
    u = request.user
    if not R.ve_canal(u, p.canal):
        return _erro('Apresentação restrita aos Gerentes Executivos e à Direção.', 403)
    try:
        LeituraPublicacao.objects.get_or_create(publicacao=p, usuario=u)
    except IntegrityError:
        pass
    NotificacaoFinancas.objects.filter(usuario=u, publicacao=p, lido=False).update(lido=True)
    with p.arquivo.open('rb') as f:
        dados = f.read()
    r = HttpResponse(dados, content_type='text/html; charset=utf-8')
    r['Content-Security-Policy'] = 'sandbox allow-scripts allow-popups allow-modals allow-downloads'
    r['X-Content-Type-Options'] = 'nosniff'
    if request.query_params.get('baixar') == '1':
        r['Content-Disposition'] = f'attachment; filename="{p.arquivo_nome}"'
    return r


# ───────────── sino ─────────────

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def notificacoes(request):
    limite = timezone.now() - timedelta(days=60)
    qs = NotificacaoFinancas.objects.filter(usuario=request.user, criado_em__gte=limite)[:100]
    return Response([{'id': n.pk, 'tipo': n.tipo, 'tipo_rotulo': n.get_tipo_display(), 'mensagem': n.mensagem, 'url': n.url,
                      'lido': n.lido, 'criado_em': _d(n.criado_em)} for n in qs])


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def notificacoes_lidas(request):
    ids = request.data.get('notificacao_ids')
    qs = NotificacaoFinancas.objects.filter(usuario=request.user, lido=False)
    if ids != 'todas':
        if not isinstance(ids, list):
            return _erro('notificacao_ids: lista de ids ou "todas".')
        qs = qs.filter(id__in=[int(i) for i in ids if str(i).isdigit()])
    return Response({'marcadas': qs.update(lido=True)})

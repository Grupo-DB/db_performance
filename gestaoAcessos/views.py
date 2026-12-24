"""API da Gestão de Acessos (prefixo /api/acessos/). Visibilidade conforme o ADM.22 item 16."""
from datetime import date, timedelta

from django.contrib.auth.models import Group, User
from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from . import regras as R
from .models import (CLASSIFICACOES, Acesso, Conta, Evento, GestorSetor, Incidente, ItemRevisao, Movimentacao, Notificacao,
                     Recurso, RequisicaoTitular, Revisao, Solicitacao)


def _erro(msg, st=status.HTTP_400_BAD_REQUEST):
    return Response({'detail': msg}, status=st)


def _proibido(msg='Sem permissão.'):
    return _erro(msg, status.HTTP_403_FORBIDDEN)


def _u(u):
    return {'id': u.pk, 'nome': R.nome(u)} if u else None


def _d(v):
    return v.isoformat() if v else None


# ───────────── serialização ─────────────

def ser_recurso(r: Recurso, completo=True, n_acessos=None):
    d = {'id': r.pk, 'nome': r.nome, 'ambiente': r.ambiente, 'ambiente_nome': r.get_ambiente_display(), 'tipo': r.tipo,
         'tipo_nome': r.get_tipo_display(), 'classificacao': r.classificacao, 'classificacao_nome': r.get_classificacao_display(),
         'dono': _u(r.dono), 'substituto': _u(r.substituto), 'sensivel': r.sensivel, 'ativo': r.ativo, 'comite': r.comite}
    if completo:
        d.update({'caminho': r.caminho, 'descricao': r.descricao, 'grupo': r.grupo_id, 'grupo_nome': r.grupo.name if r.grupo_id else '',
                  'dono_aprovado': r.dono_aprovado, 'dono_aprovado_por': _u(r.dono_aprovado_por), 'dono_aprovado_em': _d(r.dono_aprovado_em),
                  'ultima_revisao_em': _d(r.ultima_revisao_em)})
    if n_acessos is not None:
        d['n_acessos'] = n_acessos
    return d


def ser_conta(c: Conta):
    col = c.colaborador
    return {'id': c.pk, 'ambiente': c.ambiente, 'ambiente_nome': c.get_ambiente_display(), 'login': c.login, 'tipo': c.tipo,
            'tipo_nome': c.get_tipo_display(), 'pessoa': c.nome_exibicao, 'colaborador': c.colaborador_id,
            'setor': col.setor.nome if col and col.setor_id else '', 'colaborador_ativo': bool(col.situacao) if col else None,
            'nome_pessoa': c.nome_pessoa, 'usuario': _u(c.usuario), 'responsavel': _u(c.responsavel),
            'situacao': c.situacao, 'situacao_nome': c.get_situacao_display(), 'bloqueada_em': _d(c.bloqueada_em),
            'bloqueio_temporario': c.bloqueio_temporario, 'senha_trocada_em': _d(c.senha_trocada_em), 'saneamento': c.saneamento,
            'saneamento_obs': c.saneamento_obs, 'observacao': c.observacao,
            'ultimo_login': _d(c.usuario.last_login) if c.usuario_id else None}


def ser_acesso(a: Acesso, com_conta=True, com_recurso=True):
    d = {'id': a.pk, 'nivel': a.nivel, 'nivel_nome': a.get_nivel_display(), 'origem': a.origem, 'origem_nome': a.get_origem_display(),
         'termino': _d(a.termino), 'ativo': a.ativo, 'concedido_em': _d(a.concedido_em), 'revogado_em': _d(a.revogado_em),
         'validacao_pendente': a.validacao_pendente, 'recurso_id': a.recurso_id, 'conta_id': a.conta_id}
    if com_recurso:
        d['recurso'] = ser_recurso(a.recurso, completo=False)
    if com_conta:
        d['conta'] = ser_conta(a.conta)
    return d


def ser_solicitacao(s: Solicitacao, user=None, completo=False):
    d = {'id': s.pk, 'tipo': s.tipo, 'tipo_nome': s.get_tipo_display(), 'situacao': s.situacao, 'situacao_nome': s.get_situacao_display(),
         'origem': s.origem, 'origem_nome': s.get_origem_display(), 'descricao': R.descrever(s),
         'recurso': ser_recurso(s.recurso, completo=False) if s.recurso_id else None, 'conta': ser_conta(s.conta) if s.conta_id else None,
         'acesso': s.acesso_id, 'nivel': s.nivel, 'nivel_nome': s.get_nivel_display() if s.nivel else '', 'termino': _d(s.termino),
         'justificativa': s.justificativa, 'emergencial': s.emergencial, 'solicitante': _u(s.solicitante), 'solicitado_em': _d(s.solicitado_em),
         'prazo_autorizacao': _d(s.prazo_autorizacao), 'autorizador': _u(s.autorizador), 'autorizado_em': _d(s.autorizado_em),
         'decisao_obs': s.decisao_obs, 'prazo_execucao': _d(s.prazo_execucao), 'executor': _u(s.executor), 'executado_em': _d(s.executado_em),
         'execucao_obs': s.execucao_obs}
    agora = timezone.now()
    d['atrasada'] = bool((s.situacao == 'AGUARDANDO_DONO' and s.prazo_autorizacao and s.prazo_autorizacao < agora)
                         or (s.situacao == 'AUTORIZADA' and s.prazo_execucao and s.prazo_execucao < agora))
    if user is not None:
        d['pode_autorizar'] = s.situacao == 'AGUARDANDO_DONO' and R.e_dono(user, s.recurso)
        d['pode_executar'] = s.situacao == 'AUTORIZADA' and R.e_ti(user)
        d['pode_cancelar'] = s.situacao in ('AGUARDANDO_DONO', 'AUTORIZADA') and (s.solicitante_id == user.id or R.e_ti(user))
        d['pode_manter'] = s.tipo == 'REVOGAR' and s.situacao == 'AUTORIZADA' and s.origem == 'RH' and R.e_dono(user, s.recurso)
        d['aplica_no_manager'] = bool(s.conta_id and s.conta.ambiente == 'MANAGER' and (
            s.tipo in ('BLOQUEAR_CONTA', 'DESBLOQUEAR_CONTA', 'EXCLUIR_CONTA', 'CRIAR_CONTA')
            or (s.recurso_id and s.recurso.grupo_id and s.conta.usuario_id)))
    if completo:
        d['eventos'] = [{'quando': _d(e.quando), 'usuario': R.nome(e.usuario) or 'Sistema', 'acao': e.acao, 'descricao': e.descricao}
                        for e in s.eventos.select_related('usuario').order_by('quando')]
    return d


SOL_REL = ['recurso__dono', 'recurso__substituto', 'recurso__grupo', 'conta__colaborador__setor', 'conta__usuario', 'conta__responsavel',
           'solicitante', 'autorizador', 'executor']


# ───────────── quem sou / painel ─────────────

def _papeis(user):
    return {'ti': R.e_ti(user), 'gerencia': R.e_gerencia(user), 'auditoria': R.e_auditoria(user), 'rh': R.e_rh(user), 'dpo': R.e_dpo(user),
            'gestor': bool(R.setores_geridos(user)), 'dono': Recurso.objects.filter(Q(dono=user) | Q(substituto=user), ativo=True).exists(),
            'visao_completa': R.visao_completa(user)}


def _contadores(user):
    p = _papeis(user)
    autorizar = Solicitacao.objects.filter(situacao='AGUARDANDO_DONO').filter(Q(recurso__dono=user) | Q(recurso__substituto=user)).count()
    executar = Solicitacao.objects.filter(situacao='AUTORIZADA').count() if p['ti'] else 0
    revisoes = sum(1 for r in Revisao.objects.filter(concluida_em__isnull=True).select_related('recurso') if R.pode_revisar(r, user))
    validar = Acesso.objects.filter(ativo=True, validacao_pendente=True).filter(Q(recurso__dono=user) | Q(recurso__substituto=user)).count()
    aprovar_donos = Recurso.objects.filter(ativo=True, dono__isnull=False, dono_aprovado=False).count() if p['gerencia'] else 0
    incidentes = Incidente.objects.exclude(situacao='ENCERRADO').count() if p['dpo'] else 0
    requisicoes = RequisicaoTitular.objects.filter(situacao__in=['RECEBIDA', 'EM_ANDAMENTO']).count() if p['dpo'] else 0
    return {'autorizar': autorizar, 'executar': executar, 'revisoes': revisoes, 'validar': validar, 'aprovar_donos': aprovar_donos,
            'incidentes': incidentes, 'requisicoes': requisicoes,
            'total': autorizar + executar + revisoes + validar + aprovar_donos}


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def eu(request):
    return Response({'usuario': _u(request.user), 'papeis': _papeis(request.user), 'contadores': _contadores(request.user)})


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def painel(request):
    user = request.user
    meus = Acesso.objects.filter(ativo=True).filter(Q(conta__usuario=user) | Q(conta__colaborador__user=user)).select_related('recurso__dono', 'recurso__substituto', 'conta__colaborador__setor', 'conta__usuario', 'conta__responsavel')
    minhas_contas = Conta.objects.filter(Q(usuario=user) | Q(colaborador__user=user)).exclude(situacao='EXCLUIDA').select_related('colaborador__setor', 'usuario', 'responsavel')
    autorizar = Solicitacao.objects.filter(situacao='AGUARDANDO_DONO').filter(Q(recurso__dono=user) | Q(recurso__substituto=user)).select_related(*SOL_REL)
    meus_pedidos = Solicitacao.objects.filter(solicitante=user).select_related(*SOL_REL)[:15]
    validar = Acesso.objects.filter(ativo=True, validacao_pendente=True).filter(Q(recurso__dono=user) | Q(recurso__substituto=user)).select_related('recurso__dono', 'recurso__substituto', 'conta__colaborador__setor', 'conta__usuario', 'conta__responsavel')
    revisoes = [r for r in Revisao.objects.filter(concluida_em__isnull=True).select_related('recurso', 'revisor') if R.pode_revisar(r, user)]
    meus_recursos = Recurso.objects.filter(Q(dono=user) | Q(substituto=user), ativo=True).select_related('dono', 'substituto', 'grupo', 'dono_aprovado_por') \
        .annotate(n=Count('acessos', filter=Q(acessos__ativo=True)))
    return Response({
        'papeis': _papeis(user), 'contadores': _contadores(user),
        'meus_acessos': [ser_acesso(a, com_conta=False) | {'conta_ambiente': a.conta.get_ambiente_display(), 'conta_login': a.conta.login} for a in meus],
        'minhas_contas': [ser_conta(c) for c in minhas_contas],
        'autorizar': [ser_solicitacao(s, user) for s in autorizar],
        'meus_pedidos': [ser_solicitacao(s, user) for s in meus_pedidos],
        'validar': [ser_acesso(a) for a in validar],
        'revisoes': [ser_revisao(r) for r in revisoes],
        'meus_recursos': [ser_recurso(r, n_acessos=r.n) for r in meus_recursos],
    })


# ───────────── recursos ─────────────

def _recursos_visiveis(user):
    qs = Recurso.objects.select_related('dono', 'substituto', 'grupo', 'dono_aprovado_por')
    if R.visao_completa(user):
        return qs
    meus = Acesso.objects.filter(ativo=True).filter(Q(conta__usuario=user) | Q(conta__colaborador__user=user)).values('recurso_id')
    return qs.filter(ativo=True).filter(Q(sensivel=False) | Q(dono=user) | Q(substituto=user) | Q(pk__in=meus))


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def recursos(request):
    user = request.user
    if request.method == 'GET':
        qs = _recursos_visiveis(user)
        ver_n = R.visao_completa(user)
        if ver_n:
            qs = qs.annotate(n=Count('acessos', filter=Q(acessos__ativo=True)))
        return Response([ser_recurso(r, n_acessos=r.n if ver_n else None) for r in qs])
    if not R.e_ti(user):
        return _proibido('A criação de recursos (inclusive pasta nova na raiz) é feita pela TI.')
    return _salvar_recurso(Recurso(), request)


def _salvar_recurso(r: Recurso, request):
    d = request.data
    for campo in ('nome', 'ambiente', 'tipo', 'caminho', 'descricao', 'classificacao'):
        if campo in d:
            setattr(r, campo, (d.get(campo) or '').strip() if isinstance(d.get(campo), str) else d.get(campo))
    for campo in ('sensivel', 'ativo'):
        if campo in d:
            setattr(r, campo, bool(d.get(campo)))
    if 'grupo' in d:
        r.grupo = Group.objects.filter(pk=d.get('grupo')).first() if d.get('grupo') else None
    if not r.nome:
        return _erro('Dê um nome ao recurso.')
    if r.ambiente not in ('REDE', 'MINERION', 'MANAGER') or r.tipo not in dict(Recurso.TIPOS):
        return _erro('Ambiente/tipo inválidos.')
    if r.classificacao not in dict(CLASSIFICACOES):
        return _erro('Classificação inválida.')
    if r.tipo == 'PASTA_COMITE' and r.classificacao != 'RESTRITA':
        r.classificacao = 'RESTRITA'
    novo = not r.pk
    with transaction.atomic():
        r.save()
        if 'dono' in d or 'substituto' in d:
            try:
                R.nomear_dono(r, request.user, d.get('dono', r.dono_id), d.get('substituto', r.substituto_id))
            except R.RegraViolada as e:
                transaction.set_rollback(True)
                return _erro(str(e))
        R.registrar(request.user, 'recurso', f'Recurso "{r.nome}" {"criado" if novo else "alterado"} — {r.get_classificacao_display()}', recurso=r)
    r.refresh_from_db()
    return Response(ser_recurso(r), status=201 if novo else 200)


@api_view(['GET', 'PUT'])
@permission_classes([IsAuthenticated])
def recurso(request, pk):
    user = request.user
    r = get_object_or_404(Recurso.objects.select_related('dono', 'substituto', 'grupo', 'dono_aprovado_por'), pk=pk)
    if request.method == 'PUT':
        if R.e_ti(user):
            return _salvar_recurso(r, request)
        if R.e_gerencia(user) and set(request.data) <= {'dono', 'substituto'}:
            return _salvar_recurso(r, request)
        if R.e_dono(user, r) and set(request.data) <= {'classificacao', 'descricao'}:
            # O dono da informação define o nível; só ele reduz (ADM.24 item 2).
            return _salvar_recurso(r, request)
        return _proibido()
    ver_quem = R.visao_completa(user) or R.e_dono(user, r)
    if not ver_quem and not _recursos_visiveis(user).filter(pk=r.pk).exists():
        return _erro('Recurso não encontrado.', 404)
    d = ser_recurso(r)
    d['pode_editar'] = R.e_ti(user)
    d['pode_classificar'] = R.e_ti(user) or R.e_dono(user, r)
    if ver_quem:
        if R.e_gerencia(user) or R.e_auditoria(user):
            R.registrar(user, 'consulta', f'Consultou quem acessa "{r.nome}"', recurso=r)
        acessos = r.acessos.select_related('conta__colaborador__setor', 'conta__usuario', 'conta__responsavel', 'recurso').order_by('-ativo', 'conta__login')
        d['acessos'] = [ser_acesso(a, com_recurso=False) for a in acessos]
        d['eventos'] = [{'quando': _d(e.quando), 'usuario': R.nome(e.usuario) or 'Sistema', 'acao': e.acao, 'descricao': e.descricao}
                        for e in r.eventos.select_related('usuario')[:60]]
    return Response(d)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def recurso_aprovar_dono(request, pk):
    r = get_object_or_404(Recurso, pk=pk)
    try:
        R.aprovar_dono(r, request.user)
    except R.RegraViolada as e:
        return _erro(str(e))
    return Response({'ok': True})


# ───────────── pessoas, contas, equipe ─────────────

def _contas_visiveis(user):
    qs = Conta.objects.select_related('colaborador__setor', 'usuario', 'responsavel')
    if R.visao_completa(user) or R.e_rh(user):
        return qs
    setores = R.setores_geridos(user)
    return qs.filter(Q(colaborador__setor_id__in=setores) | Q(responsavel=user) | Q(usuario=user) | Q(colaborador__user=user))


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def contas(request):
    user = request.user
    if request.method == 'POST':
        # Cadastro direto (saneamento / carga inicial) — só a TI. O fluxo normal é a solicitação CRIAR_CONTA.
        if not R.e_ti(user):
            return _proibido('Contas novas entram por solicitação (o gestor registra; a TI cria).')
        from avaliacoes.management.models import Colaborador
        d = request.data
        c = Conta(ambiente=d.get('ambiente'), login=(d.get('login') or '').strip(), tipo=d.get('tipo') or 'PESSOAL',
                  nome_pessoa=(d.get('nome_pessoa') or '').strip(), situacao=d.get('situacao') or 'ATIVA',
                  observacao=d.get('observacao') or '')
        if c.ambiente not in ('REDE', 'MINERION', 'MANAGER'):
            return _erro('Escolha o ambiente.')
        if d.get('colaborador'):
            c.colaborador = Colaborador.objects.filter(pk=d['colaborador']).first()
        if d.get('usuario'):
            c.usuario = User.objects.filter(pk=d['usuario']).first()
        if d.get('responsavel'):
            c.responsavel = User.objects.filter(pk=d['responsavel']).first()
        if not (c.login or c.nome_pessoa or c.colaborador_id or c.usuario_id):
            return _erro('Informe o login ou a pessoa.')
        c.save()
        R.registrar(user, 'conta', f'Conta cadastrada pela TI: {c}', conta=c)
        return Response(ser_conta(Conta.objects.select_related('colaborador__setor', 'usuario', 'responsavel').get(pk=c.pk)), status=201)
    qs = _contas_visiveis(user)
    if request.GET.get('ambiente'):
        qs = qs.filter(ambiente=request.GET['ambiente'])
    if request.GET.get('incluir_excluidas') != '1':
        qs = qs.exclude(situacao='EXCLUIDA')
    return Response([ser_conta(c) for c in qs])


@api_view(['GET', 'PATCH'])
@permission_classes([IsAuthenticated])
def conta(request, pk):
    user = request.user
    c = get_object_or_404(_contas_visiveis(user), pk=pk)
    if request.method == 'PATCH':
        d = request.data
        if R.e_ti(user):
            for campo in ('login', 'nome_pessoa', 'observacao', 'saneamento', 'saneamento_obs', 'tipo'):
                if campo in d:
                    setattr(c, campo, d.get(campo) or '')
            if 'senha_trocada_em' in d:
                c.senha_trocada_em = date.fromisoformat(d['senha_trocada_em'][:10]) if d.get('senha_trocada_em') else None
            if 'usuario' in d:
                c.usuario = User.objects.filter(pk=d.get('usuario')).first() if d.get('usuario') else None
            if 'responsavel' in d:
                c.responsavel = User.objects.filter(pk=d.get('responsavel')).first() if d.get('responsavel') else None
            if 'colaborador' in d:
                from avaliacoes.management.models import Colaborador
                c.colaborador = Colaborador.objects.filter(pk=d.get('colaborador')).first() if d.get('colaborador') else None
        elif c.responsavel_id == user.id and set(d) <= {'senha_trocada_em'}:
            c.senha_trocada_em = date.fromisoformat(d['senha_trocada_em'][:10]) if d.get('senha_trocada_em') else None
        elif c.colaborador_id and R.e_gestor_de(user, c.colaborador) and set(d) <= {'saneamento', 'saneamento_obs'}:
            c.saneamento = d.get('saneamento', c.saneamento) or ''
            c.saneamento_obs = d.get('saneamento_obs', c.saneamento_obs) or ''
        else:
            return _proibido()
        if c.saneamento not in dict(Conta.SANEAMENTO):
            return _erro('Classificação de saneamento inválida.')
        c.save()
        R.registrar(user, 'conta', f'Conta alterada: {c} ({", ".join(sorted(d))})', conta=c)
    d = ser_conta(c)
    d['acessos'] = [ser_acesso(a, com_conta=False) for a in c.acessos.select_related('recurso__dono', 'recurso__substituto').order_by('-ativo', 'recurso__nome')]
    d['solicitacoes'] = [ser_solicitacao(s, user) for s in c.solicitacoes.select_related(*SOL_REL)[:30]]
    return Response(d)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def equipe(request):
    """Pessoas (cadastro do RH) com as contas e os acessos: gestor vê a equipe; TI/Gerência/Auditoria/RH, todos."""
    from avaliacoes.management.models import Colaborador
    user = request.user
    qs = Colaborador.objects.select_related('setor', 'cargo')
    todos = R.visao_completa(user) or R.e_rh(user)
    if not todos:
        setores = R.setores_geridos(user)
        if not setores:
            return Response({'pessoas': [], 'genericas': [], 'setores': []})
        qs = qs.filter(setor_id__in=setores)
    if request.GET.get('inativos') != '1':
        qs = qs.filter(Q(situacao=True) | Q(contas_acesso__situacao='ATIVA')).distinct()
    if request.GET.get('setor'):
        qs = qs.filter(setor_id=request.GET['setor'])
    contas_qs = Conta.objects.exclude(situacao='EXCLUIDA').select_related('usuario', 'responsavel', 'colaborador__setor')
    acessos_qs = Acesso.objects.filter(ativo=True).select_related('recurso__dono', 'recurso__substituto')
    por_col = {}
    for c in contas_qs.filter(colaborador__in=qs):
        por_col.setdefault(c.colaborador_id, []).append(c)
    ac_por_conta = {}
    for a in acessos_qs.filter(conta__colaborador__in=qs):
        ac_por_conta.setdefault(a.conta_id, []).append(a)
    pessoas = []
    for col in qs.order_by('nome'):
        cs = por_col.get(col.pk, [])
        pessoas.append({'id': col.pk, 'nome': col.nome, 'setor': col.setor.nome if col.setor_id else '', 'setor_id': col.setor_id,
                        'cargo': col.cargo.nome if col.cargo_id else '', 'ativo': bool(col.situacao), 'data_demissao': _d(col.data_demissao),
                        'contas': [ser_conta(c) | {'acessos': [ser_acesso(a, com_conta=False) for a in ac_por_conta.get(c.pk, [])]} for c in cs]})
    gen = contas_qs.exclude(tipo='PESSOAL')
    if not todos:
        gen = gen.filter(responsavel=user)
    ac_gen = {}
    for a in acessos_qs.filter(conta__in=gen):
        ac_gen.setdefault(a.conta_id, []).append(a)
    from avaliacoes.management.models import Setor
    setores = Setor.objects.all() if todos else Setor.objects.filter(pk__in=R.setores_geridos(user))
    return Response({'pessoas': pessoas,
                     'genericas': [ser_conta(c) | {'acessos': [ser_acesso(a, com_conta=False) for a in ac_gen.get(c.pk, [])]} for c in gen],
                     'setores': [{'id': s.pk, 'nome': s.nome} for s in setores.order_by('nome')]})


# ───────────── solicitações ─────────────

@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def solicitacoes(request):
    user = request.user
    if request.method == 'POST':
        try:
            s = R.criar_solicitacao(user, request.data)
        except R.RegraViolada as e:
            return _erro(str(e))
        except (ValueError, TypeError):
            return _erro('Dados inválidos.')
        return Response(ser_solicitacao(Solicitacao.objects.select_related(*SOL_REL).get(pk=s.pk), user), status=201)
    qs = Solicitacao.objects.select_related(*SOL_REL)
    if not R.visao_completa(user):
        setores = R.setores_geridos(user)
        qs = qs.filter(Q(solicitante=user) | Q(recurso__dono=user) | Q(recurso__substituto=user) | Q(conta__usuario=user)
                       | Q(conta__colaborador__user=user) | Q(conta__colaborador__setor_id__in=setores) | Q(conta__responsavel=user))
    filtro = request.GET.get('filtro')
    if filtro == 'autorizar':
        qs = qs.filter(situacao='AGUARDANDO_DONO').filter(Q(recurso__dono=user) | Q(recurso__substituto=user))
    elif filtro == 'executar':
        qs = qs.filter(situacao='AUTORIZADA')
    elif filtro == 'abertas':
        qs = qs.filter(situacao__in=['AGUARDANDO_DONO', 'AUTORIZADA'])
    dias = int(request.GET.get('dias') or 180)
    if filtro not in ('autorizar', 'executar', 'abertas'):
        qs = qs.filter(Q(solicitado_em__gte=timezone.now() - timedelta(days=dias)) | Q(situacao__in=['AGUARDANDO_DONO', 'AUTORIZADA']))
    return Response([ser_solicitacao(s, user) for s in qs.distinct()[:1000]])


def _sol_visivel(user, pk):
    s = get_object_or_404(Solicitacao.objects.select_related(*SOL_REL, 'acesso', 'movimentacao'), pk=pk)
    if R.visao_completa(user) or user.id in (s.solicitante_id, s.conta.usuario_id if s.conta_id else None, s.conta.responsavel_id if s.conta_id else None) \
            or (s.recurso_id and R.e_dono(user, s.recurso)) or (s.conta_id and s.conta.colaborador_id and (R.e_gestor_de(user, s.conta.colaborador)
                                                                                                       or s.conta.colaborador.user_id == user.id)):
        return s
    return None


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def solicitacao(request, pk):
    s = _sol_visivel(request.user, pk)
    if not s:
        return _erro('Solicitação não encontrada.', 404)
    return Response(ser_solicitacao(s, request.user, completo=True))


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def solicitacao_acao(request, pk, acao):
    user = request.user
    s = _sol_visivel(user, pk)
    if not s:
        return _erro('Solicitação não encontrada.', 404)
    d = request.data
    try:
        if acao == 'autorizar':
            R.autorizar(s, user, bool(d.get('aprovar')), d.get('nivel') or '', d.get('obs') or '')
        elif acao == 'executar':
            R.executar(s, user, d.get('obs') or '', aplicar=d.get('aplicar', True) is not False, dados=d)
        elif acao == 'cancelar':
            R.cancelar(s, user, d.get('obs') or '')
        elif acao == 'manter':
            R.manter_temporario(s, user, d.get('termino') or '', d.get('obs') or '')
        else:
            return _erro('Ação desconhecida.', 404)
    except R.RegraViolada as e:
        return _erro(str(e))
    except (ValueError, TypeError):
        return _erro('Dados inválidos.')
    s.refresh_from_db()
    return Response(ser_solicitacao(Solicitacao.objects.select_related(*SOL_REL).get(pk=s.pk), user, completo=True))


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def acesso_validar(request, pk):
    a = get_object_or_404(Acesso.objects.select_related('recurso', 'conta'), pk=pk)
    try:
        R.validar_emergencial(a, request.user, bool(request.data.get('manter')), request.data.get('obs') or '')
    except R.RegraViolada as e:
        return _erro(str(e))
    return Response({'ok': True})


# ───────────── matriz ─────────────

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def matriz(request):
    user = request.user
    if not R.visao_completa(user):
        return _proibido('A matriz completa é da TI, da Gerência Executiva e da Auditoria. Donos veem a do recurso; gestores, a da equipe.')
    ambiente = request.GET.get('ambiente') or ''
    rec = Recurso.objects.filter(ativo=True).select_related('dono', 'substituto')
    contas_qs = Conta.objects.exclude(situacao='EXCLUIDA').select_related('colaborador__setor', 'usuario', 'responsavel')
    ac = Acesso.objects.filter(ativo=True)
    if ambiente:
        rec, contas_qs, ac = rec.filter(ambiente=ambiente), contas_qs.filter(ambiente=ambiente), ac.filter(recurso__ambiente=ambiente)
    R.registrar(user, 'consulta-matriz', f'Consultou a Matriz de Acesso completa{f" ({ambiente})" if ambiente else ""}')
    return Response({'recursos': [ser_recurso(r, completo=False) for r in rec],
                     'contas': [ser_conta(c) for c in contas_qs],
                     'acessos': list(ac.values('id', 'recurso_id', 'conta_id', 'nivel', 'termino', 'validacao_pendente')),
                     'gerado_em': _d(timezone.now())})


# ───────────── revisões ─────────────

def ser_revisao(r: Revisao, itens=False):
    d = {'id': r.pk, 'escopo': r.escopo, 'escopo_nome': r.get_escopo_display(), 'ciclo': r.ciclo,
         'recurso': ser_recurso(r.recurso, completo=False) if r.recurso_id else None, 'revisor': _u(r.revisor),
         'criada_em': _d(r.criada_em), 'prazo': _d(r.prazo), 'concluida_em': _d(r.concluida_em), 'concluida_por': _u(r.concluida_por),
         'atrasada': not r.concluida_em and r.prazo < timezone.localdate()}
    if itens:
        d['itens'] = [{'id': it.pk, 'decisao': it.decisao, 'nivel_novo': it.nivel_novo, 'observacao': it.observacao,
                       'acesso': ser_acesso(it.acesso)} for it in r.itens.select_related(
            'acesso__recurso__dono', 'acesso__recurso__substituto', 'acesso__conta__colaborador__setor', 'acesso__conta__usuario', 'acesso__conta__responsavel')]
    else:
        d['n_itens'] = r.itens.count()
    return d


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def revisoes(request):
    user = request.user
    if request.method == 'POST':
        if not R.e_ti(user):
            return _proibido('A TI gera as revisões.')
        n = R.gerar_revisoes(request.data.get('ciclo') or None, user)
        return Response({'criadas': n})
    qs = Revisao.objects.select_related('recurso__dono', 'recurso__substituto', 'revisor', 'concluida_por')
    lista = [r for r in qs[:500] if R.visao_completa(user) or R.pode_revisar(r, user)]
    return Response({'revisoes': [ser_revisao(r) for r in lista], 'ciclo_atual': R.ciclo_de(timezone.localdate()), 'pode_gerar': R.e_ti(user)})


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def revisao(request, pk):
    user = request.user
    r = get_object_or_404(Revisao.objects.select_related('recurso__dono', 'recurso__substituto', 'revisor', 'concluida_por'), pk=pk)
    if not (R.visao_completa(user) or R.pode_revisar(r, user)):
        return _erro('Revisão não encontrada.', 404)
    if request.method == 'POST':
        try:
            R.concluir_revisao(r, user, request.data.get('decisoes') or [])
        except R.RegraViolada as e:
            return _erro(str(e))
        r.refresh_from_db()
    d = ser_revisao(r, itens=True)
    d['pode_revisar'] = not r.concluida_em and R.pode_revisar(r, user)
    return Response(d)


# ───────────── movimentações do RH ─────────────

def ser_mov(m: Movimentacao):
    contas_ = list(Conta.objects.filter(colaborador=m.colaborador).exclude(situacao='EXCLUIDA'))
    return {'id': m.pk, 'tipo': m.tipo, 'tipo_nome': m.get_tipo_display(), 'colaborador': {'id': m.colaborador_id, 'nome': m.colaborador.nome,
            'setor': m.colaborador.setor.nome if m.colaborador.setor_id else ''}, 'data': _d(m.data),
            'setor_novo': m.setor_novo.nome if m.setor_novo_id else '', 'observacao': m.observacao, 'registrado_por': _u(m.registrado_por),
            'registrado_em': _d(m.registrado_em), 'concluida_em': _d(m.concluida_em),
            'contas': [{'id': c.pk, 'ambiente_nome': c.get_ambiente_display(), 'login': c.login, 'situacao': c.situacao,
                        'situacao_nome': c.get_situacao_display()} for c in contas_],
            'pendentes': m.solicitacoes.filter(situacao__in=['AGUARDANDO_DONO', 'AUTORIZADA']).count(),
            'arquivos_confirmados_por': _u(m.arquivos_confirmados_por), 'arquivos_confirmados_em': _d(m.arquivos_confirmados_em),
            'arquivos_destino': m.arquivos_destino}


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def movimentacoes(request):
    user = request.user
    if request.method == 'POST':
        try:
            m = R.registrar_movimentacao(user, request.data)
        except R.RegraViolada as e:
            return _erro(str(e))
        except (ValueError, TypeError):
            return _erro('Dados inválidos.')
        return Response(ser_mov(m), status=201)
    qs = Movimentacao.objects.select_related('colaborador__setor', 'setor_novo', 'registrado_por', 'arquivos_confirmados_por')
    if not (R.visao_completa(user) or R.e_rh(user)):
        setores = R.setores_geridos(user)
        qs = qs.filter(Q(colaborador__setor_id__in=setores) | Q(setor_novo_id__in=setores))
    return Response({'movimentacoes': [ser_mov(m) for m in qs[:300]], 'pode_registrar': R.e_rh(user) or R.e_ti(user)})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def movimentacao_arquivos(request, pk):
    user = request.user
    m = get_object_or_404(Movimentacao.objects.select_related('colaborador'), pk=pk, tipo='DESLIGAMENTO')
    if not (R.e_gestor_de(user, m.colaborador) or R.e_ti(user)):
        return _proibido('Quem confirma o destino dos arquivos é o gestor do setor.')
    destino = (request.data.get('destino') or '').strip()
    if not destino:
        return _erro('Diga para quem/onde foram os arquivos.')
    m.arquivos_confirmados_por, m.arquivos_confirmados_em, m.arquivos_destino = user, timezone.now(), destino[:300]
    m.save()
    R.registrar(user, 'arquivos', f'Arquivos de {m.colaborador.nome}: {destino}')
    return Response(ser_mov(m))


# ───────────── eventos, gestores, opções, notificações ─────────────

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def eventos(request):
    user = request.user
    if not R.visao_completa(user):
        return _proibido()
    qs = Evento.objects.select_related('usuario', 'recurso', 'conta')
    if request.GET.get('acao'):
        qs = qs.filter(acao=request.GET['acao'])
    if request.GET.get('q'):
        qs = qs.filter(descricao__icontains=request.GET['q'])
    dias = int(request.GET.get('dias') or 90)
    qs = qs.filter(quando__gte=timezone.now() - timedelta(days=dias))
    return Response([{'id': e.pk, 'quando': _d(e.quando), 'usuario': R.nome(e.usuario) or 'Sistema', 'acao': e.acao, 'descricao': e.descricao,
                      'solicitacao': e.solicitacao_id, 'recurso': e.recurso.nome if e.recurso_id else ''} for e in qs[:2000]])


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def gestores_setor(request):
    user = request.user
    if request.method == 'POST':
        if not (R.e_ti(user) or R.e_rh(user)):
            return _proibido()
        from avaliacoes.management.models import Setor
        setor = Setor.objects.filter(pk=request.data.get('setor')).first()
        gestor = User.objects.filter(pk=request.data.get('gestor'), is_active=True).first()
        if not setor or not gestor:
            return _erro('Escolha o setor e o gestor.')
        g, _ = GestorSetor.objects.get_or_create(setor=setor, gestor=gestor)
        R.registrar(user, 'gestor', f'{R.nome(gestor)} definido(a) como gestor(a) do setor {setor.nome}')
    if not (R.visao_completa(user) or R.e_rh(user)):
        return _proibido()
    return Response([{'id': g.pk, 'setor': {'id': g.setor_id, 'nome': g.setor.nome, 'filial': str(g.setor.filial) if g.setor.filial_id else ''},
                      'gestor': _u(g.gestor)} for g in GestorSetor.objects.select_related('setor__filial', 'gestor').order_by('setor__nome')])


@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def gestor_setor(request, pk):
    if not (R.e_ti(request.user) or R.e_rh(request.user)):
        return _proibido()
    g = get_object_or_404(GestorSetor.objects.select_related('setor', 'gestor'), pk=pk)
    R.registrar(request.user, 'gestor', f'{R.nome(g.gestor)} deixou de ser gestor(a) do setor {g.setor.nome}')
    g.delete()
    return Response(status=204)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def opcoes(request):
    """Listas dos seletores. Colaboradores: só de quem pode registrar contas/movimentações."""
    from avaliacoes.management.models import Colaborador, Setor
    user = request.user
    d = {'usuarios': [{'id': u.pk, 'nome': R.nome(u), 'login': u.username} for u in User.objects.filter(is_active=True).order_by('first_name', 'username')],
         'classificacoes': [{'valor': k, 'rotulo': v} for k, v in CLASSIFICACOES]}
    if R.e_ti(user) or R.e_rh(user) or R.visao_completa(user):
        cols = Colaborador.objects.all()
        d['setores'] = [{'id': s.pk, 'nome': s.nome} for s in Setor.objects.order_by('nome')]
    else:
        setores = R.setores_geridos(user)
        cols = Colaborador.objects.filter(setor_id__in=setores)
        d['setores'] = [{'id': s.pk, 'nome': s.nome} for s in Setor.objects.filter(pk__in=setores).order_by('nome')]
    d['colaboradores'] = [{'id': c.pk, 'nome': c.nome, 'setor': c.setor.nome if c.setor_id else '', 'ativo': bool(c.situacao)}
                          for c in cols.select_related('setor').order_by('-situacao', 'nome')[:3000]]
    if R.e_ti(user):
        d['grupos'] = [{'id': g.pk, 'nome': g.name} for g in Group.objects.order_by('name')]
    return Response(d)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def importar_manager(request):
    """Carga inicial do DB Manager (ADM.22 item 18): grupo → recurso, usuário → conta, participação → acesso.

    Não mexe em nada do Manager; recursos entram sem dono (não recebem acesso novo até a nomeação)."""
    user = request.user
    if not R.e_ti(user):
        return _proibido()
    excluir = set(request.data.get('ignorar_grupos') or [])
    criados = {'recursos': 0, 'contas': 0, 'acessos': 0}
    with transaction.atomic():
        rec_por_grupo = {r.grupo_id: r for r in Recurso.objects.filter(ambiente='MANAGER', grupo__isnull=False)}
        for g in Group.objects.exclude(name__in=excluir):
            if g.pk not in rec_por_grupo:
                rec_por_grupo[g.pk] = Recurso.objects.create(nome=g.name, ambiente='MANAGER', tipo='APP_MANAGER', grupo=g, caminho=f'Grupo {g.name}')
                criados['recursos'] += 1
        conta_por_user = {c.usuario_id: c for c in Conta.objects.filter(ambiente='MANAGER', usuario__isnull=False).exclude(situacao='EXCLUIDA')}
        from avaliacoes.management.models import Colaborador
        col_por_user = {c.user_id: c for c in Colaborador.objects.filter(user__isnull=False)}
        for u in User.objects.prefetch_related('groups'):
            c = conta_por_user.get(u.pk)
            if not c:
                c = Conta.objects.create(ambiente='MANAGER', login=u.username, usuario=u, colaborador=col_por_user.get(u.pk),
                                         situacao='ATIVA' if u.is_active else 'BLOQUEADA', tipo='PESSOAL')
                conta_por_user[u.pk] = c
                criados['contas'] += 1
            tem = set(Acesso.objects.filter(conta=c, ativo=True).values_list('recurso_id', flat=True))
            for g in u.groups.all():
                r = rec_por_grupo.get(g.pk)
                if r and r.pk not in tem:
                    Acesso.objects.create(recurso=r, conta=c, nivel='ESCRITA' if g.name in ('Admin', 'Master') else 'LEITURA', origem='INICIAL')
                    criados['acessos'] += 1
        R.registrar(user, 'importacao', f'Carga inicial do DB Manager: {criados}')
    return Response(criados)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def notificacoes(request):
    qs = Notificacao.objects.filter(usuario=request.user, criado_em__gte=timezone.now() - timedelta(days=60))[:100]
    return Response([{'id': n.pk, 'tipo': n.tipo, 'mensagem': n.mensagem, 'link': n.link, 'lido': n.lido, 'criado_em': _d(n.criado_em)} for n in qs])


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def notificacoes_lidas(request):
    ids = request.data.get('notificacao_ids')
    qs = Notificacao.objects.filter(usuario=request.user, lido=False)
    if ids != 'todas':
        qs = qs.filter(pk__in=ids or [])
    return Response({'marcadas': qs.update(lido=True)})


# ───────────── ADM.23 ─────────────

def ser_incidente(i: Incidente, dpo=False):
    d = {'id': i.pk, 'tipo': i.tipo, 'tipo_nome': i.get_tipo_display(), 'detectado_em': _d(i.detectado_em), 'comunicado_em': _d(i.comunicado_em),
         'comunicado_por': _u(i.comunicado_por), 'area': i.area, 'descricao': i.descricao, 'dados_envolvidos': i.dados_envolvidos,
         'titulares_estimados': i.titulares_estimados, 'dados_sensiveis': i.dados_sensiveis, 'situacao': i.situacao,
         'situacao_nome': i.get_situacao_display(),
         'no_prazo': (i.comunicado_em - i.detectado_em) <= timedelta(hours=2) if i.comunicado_em and i.detectado_em else None}
    if dpo:
        d.update({'risco': i.risco, 'risco_nome': i.get_risco_display(), 'avaliacao': i.avaliacao, 'medidas': i.medidas,
                  'diretoria_acionada': i.diretoria_acionada, 'anpd_notificada_em': _d(i.anpd_notificada_em),
                  'titulares_notificados_em': _d(i.titulares_notificados_em), 'referencia_vencyone': i.referencia_vencyone,
                  'encerrado_em': _d(i.encerrado_em)})
    return d


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def incidentes(request):
    user = request.user
    dpo = R.e_dpo(user)
    if request.method == 'POST':
        d = request.data
        desc = (d.get('descricao') or '').strip()
        if not desc:
            return _erro('Descreva o que aconteceu.')
        try:
            from django.utils.dateparse import parse_datetime
            det = parse_datetime(str(d.get('detectado_em') or '')) or timezone.now()
            if timezone.is_naive(det):
                det = timezone.make_aware(det)
        except (ValueError, TypeError):
            return _erro('Data da detecção inválida.')
        if det > timezone.now() + timedelta(minutes=5):
            return _erro('A detecção não pode ser no futuro.')
        i = Incidente.objects.create(tipo=d.get('tipo') if d.get('tipo') in dict(Incidente.TIPOS) else 'OUTRO', detectado_em=det,
                                     comunicado_por=user, area=(d.get('area') or '')[:100], descricao=desc,
                                     dados_envolvidos=d.get('dados_envolvidos') or '', dados_sensiveis=bool(d.get('dados_sensiveis')),
                                     titulares_estimados=d.get('titulares_estimados') or None)
        R.registrar(user, 'incidente', f'Incidente #{i.pk} comunicado ({i.get_tipo_display()})')
        R.notificar(R.usuarios_dpo(), 'INCIDENTE', f'Incidente com dados pessoais comunicado por {R.nome(user)}: {desc[:120]}',
                    '/acessos/privacidade', email=True)
        return Response(ser_incidente(i, dpo), status=201)
    qs = Incidente.objects.select_related('comunicado_por')
    if not dpo:
        qs = qs.filter(comunicado_por=user)
    return Response({'incidentes': [ser_incidente(i, dpo) for i in qs[:300]], 'dpo': dpo})


@api_view(['PATCH'])
@permission_classes([IsAuthenticated])
def incidente(request, pk):
    if not R.e_dpo(request.user):
        return _proibido('A avaliação do incidente é do Encarregado de Dados.')
    i = get_object_or_404(Incidente, pk=pk)
    d = request.data
    for campo in ('situacao', 'risco', 'avaliacao', 'medidas', 'referencia_vencyone', 'area', 'dados_envolvidos'):
        if campo in d:
            setattr(i, campo, d.get(campo) or '')
    for campo in ('diretoria_acionada', 'dados_sensiveis'):
        if campo in d:
            setattr(i, campo, bool(d.get(campo)))
    for campo in ('anpd_notificada_em', 'titulares_notificados_em'):
        if campo in d:
            setattr(i, campo, date.fromisoformat(d[campo][:10]) if d.get(campo) else None)
    if 'titulares_estimados' in d:
        i.titulares_estimados = d.get('titulares_estimados') or None
    if i.situacao not in dict(Incidente.SITUACOES) or i.risco not in dict(Incidente.RISCOS):
        return _erro('Situação/risco inválidos.')
    i.encerrado_em = timezone.now() if i.situacao == 'ENCERRADO' and not i.encerrado_em else (i.encerrado_em if i.situacao == 'ENCERRADO' else None)
    i.save()
    R.registrar(request.user, 'incidente', f'Incidente #{i.pk}: {i.get_situacao_display()}, risco {i.get_risco_display() or "a avaliar"}')
    return Response(ser_incidente(i, True))


def ser_req(q: RequisicaoTitular):
    hoje = timezone.localdate()
    return {'id': q.pk, 'titular': q.titular, 'tipo_titular': q.tipo_titular, 'contato': q.contato, 'tipo': q.tipo, 'tipo_nome': q.get_tipo_display(),
            'canal': q.canal, 'canal_nome': q.get_canal_display(), 'detalhe': q.detalhe, 'recebida_em': _d(q.recebida_em), 'prazo': _d(q.prazo),
            'identidade_validada': q.identidade_validada, 'situacao': q.situacao, 'situacao_nome': q.get_situacao_display(),
            'resposta': q.resposta, 'respondida_em': _d(q.respondida_em), 'registrada_por': _u(q.registrada_por),
            'dias_restantes': (q.prazo - hoje).days if q.situacao in ('RECEBIDA', 'EM_ANDAMENTO') else None}


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def requisicoes(request):
    if not R.e_dpo(request.user):
        return _proibido('Requisições de titulares são do Encarregado de Dados — encaminhe a ele (dpo@grupodb.com.br).')
    if request.method == 'POST':
        q = RequisicaoTitular()
        resp = _salvar_req(q, request)
        return resp
    return Response([ser_req(q) for q in RequisicaoTitular.objects.select_related('registrada_por')[:500]])


def _salvar_req(q: RequisicaoTitular, request):
    d = request.data
    novo = not q.pk
    for campo in ('titular', 'tipo_titular', 'contato', 'tipo', 'canal', 'detalhe', 'situacao', 'resposta'):
        if campo in d:
            setattr(q, campo, (d.get(campo) or '').strip())
    if 'identidade_validada' in d:
        q.identidade_validada = bool(d.get('identidade_validada'))
    try:
        if 'recebida_em' in d or novo:
            q.recebida_em = date.fromisoformat(str(d.get('recebida_em') or timezone.localdate())[:10])
            q.prazo = q.recebida_em + timedelta(days=15)
        if 'respondida_em' in d:
            q.respondida_em = date.fromisoformat(d['respondida_em'][:10]) if d.get('respondida_em') else None
    except ValueError:
        return _erro('Data inválida.')
    if not q.titular or q.tipo not in dict(RequisicaoTitular.TIPOS):
        return _erro('Informe o titular e o tipo da requisição.')
    if q.situacao in ('RESPONDIDA', 'INDEFERIDA'):
        if not q.resposta:
            return _erro('Registre a resposta dada ao titular.')
        if not q.identidade_validada and q.situacao == 'RESPONDIDA':
            return _erro('Valide a identidade do solicitante antes de responder.')
        q.respondida_em = q.respondida_em or timezone.localdate()
    if novo:
        q.registrada_por = request.user
    q.save()
    R.registrar(request.user, 'titular', f'Requisição de titular #{q.pk} ({q.get_tipo_display()}): {q.get_situacao_display()}')
    return Response(ser_req(q), status=201 if novo else 200)


@api_view(['PATCH'])
@permission_classes([IsAuthenticated])
def requisicao(request, pk):
    if not R.e_dpo(request.user):
        return _proibido()
    return _salvar_req(get_object_or_404(RequisicaoTitular, pk=pk), request)

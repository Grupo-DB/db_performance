"""Regras do ADM.22 / ADM.23 / ADM.24 num lugar só (as views só traduzem HTTP).

Quem é quem:
- TI (executor): Admin, Master, GestaoTI — executa, não autoriza; vê tudo.
- Gerência Executiva (GerenciaExecutiva): visão completa só leitura (consultas registradas), acesso
  emergencial, aprova a nomeação dos donos, revisa os acessos da TI, recebe as escaladas.
- Auditoria (AuditoriaAcessos): visão completa só leitura, consultas registradas.
- RH (RH, RHGestor): registra admissão, transferência, afastamento e desligamento.
- Encarregado de Dados (ProtecaoDados): incidentes e requisições dos titulares.
- Gestor do setor: quem está em GestorSetor — gerencia a equipe.
- Dono do recurso: Recurso.dono / substituto — autoriza e revisa.
"""
import logging
from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import (ORDEM_CLASSIFICACAO, Acesso, Conta, Evento, GestorSetor, ItemRevisao, Movimentacao, Notificacao,
                     Recurso, Revisao, Solicitacao)

log = logging.getLogger(__name__)

GRUPOS_TI = {'Admin', 'Master', 'GestaoTI'}
GRUPO_GERENCIA = 'GerenciaExecutiva'
GRUPO_AUDITORIA = 'AuditoriaAcessos'
GRUPOS_RH = {'RH', 'RHGestor'}
GRUPO_DPO = 'ProtecaoDados'
LINK = 'https://managerdb.com.br'


class RegraViolada(Exception):
    """Pedido que o procedimento não permite: a mensagem vai para a tela."""


# ───────────── papéis ─────────────

def grupos(user) -> set:
    if not getattr(user, 'is_authenticated', False):
        return set()
    if not hasattr(user, '_grupos_acesso'):
        user._grupos_acesso = set(user.groups.values_list('name', flat=True))
    return user._grupos_acesso


def e_ti(user) -> bool:
    return bool(user.is_superuser or grupos(user) & GRUPOS_TI)


def e_gerencia(user) -> bool:
    return GRUPO_GERENCIA in grupos(user)


def e_auditoria(user) -> bool:
    return GRUPO_AUDITORIA in grupos(user)


def e_rh(user) -> bool:
    return bool(grupos(user) & GRUPOS_RH)


def e_dpo(user) -> bool:
    return bool(GRUPO_DPO in grupos(user) or user.is_superuser or grupos(user) & {'Admin', 'Master'})


def visao_completa(user) -> bool:
    """TI, Gerência Executiva e Auditoria enxergam tudo (as duas últimas só leitura)."""
    return e_ti(user) or e_gerencia(user) or e_auditoria(user)


def setores_geridos(user) -> list[int]:
    return list(GestorSetor.objects.filter(gestor=user).values_list('setor_id', flat=True))


def e_gestor_de(user, colaborador) -> bool:
    return bool(colaborador and colaborador.setor_id in setores_geridos(user))


def e_dono(user, recurso: Recurso) -> bool:
    return bool(recurso and user.id and user.id in (recurso.dono_id, recurso.substituto_id))


def usuarios_ti():
    return User.objects.filter(is_active=True).filter(Q(groups__name='GestaoTI')).distinct()


def usuarios_gerencia():
    return User.objects.filter(is_active=True, groups__name=GRUPO_GERENCIA).distinct()


def usuarios_dpo():
    return User.objects.filter(is_active=True, groups__name=GRUPO_DPO).distinct()


def gestores_do_setor(setor_id):
    return User.objects.filter(is_active=True, setores_geridos__setor_id=setor_id).distinct()


def nome(u) -> str:
    if not u:
        return ''
    return (u.get_full_name() or u.username).strip()


# ───────────── prazos ─────────────

def somar_dias_uteis(inicio: datetime, dias: int) -> datetime:
    """Soma dias úteis (seg–sex). Sem tabela de feriados: o atraso de um feriado é tolerado."""
    d = inicio
    while dias > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            dias -= 1
    return d


def ciclo_de(d: date) -> str:
    return f'{d.year}-{1 if d.month <= 6 else 2}'


# ───────────── registro e avisos ─────────────

def registrar(usuario, acao: str, descricao: str, solicitacao=None, recurso=None, conta=None):
    Evento.objects.create(usuario=usuario if getattr(usuario, 'pk', None) else None, acao=acao, descricao=descricao[:2000],
                          solicitacao=solicitacao, recurso=recurso or (solicitacao.recurso if solicitacao else None),
                          conta=conta or (solicitacao.conta if solicitacao else None))


def ja_avisado(usuario, chave: str, dias: int) -> bool:
    return Notificacao.objects.filter(usuario=usuario, chave=chave, criado_em__gte=timezone.now() - timedelta(days=dias)).exists()


def notificar(usuarios, tipo: str, mensagem: str, link: str = '/acessos', email: bool = False, chave: str = ''):
    vistos = set()
    for u in usuarios:
        if not u or u.pk in vistos or not u.is_active:
            continue
        vistos.add(u.pk)
        Notificacao.objects.create(usuario=u, tipo=tipo, mensagem=mensagem[:300], link=link, chave=chave)
        if email and u.email:
            _email(u, mensagem, link)


def _email(u, mensagem, link):
    try:
        url = f'{LINK}{link}'
        html = (f'<div style="font-family:Arial,sans-serif;font-size:14px;color:#1e293b">'
                f'<p>Olá, {nome(u)}.</p><p>{mensagem}</p>'
                f'<p><a href="{url}" style="display:inline-block;padding:10px 16px;background:#0f766e;color:#fff;border-radius:6px;'
                f'text-decoration:none">Abrir no DB Manager</a></p>'
                f'<p style="color:#64748b;font-size:12px">Gestão de Acessos (ADM.22) — mensagem automática.</p></div>')
        msg = EmailMultiAlternatives(subject=f'[INTERNA] Gestão de Acessos: {mensagem[:90]}', body=f'{mensagem}\n\n{url}', to=[u.email])
        msg.attach_alternative(html, 'text/html')
        msg.send(fail_silently=True)
    except Exception:  # e-mail nunca derruba o fluxo
        log.exception('gestaoAcessos: falha ao enviar e-mail')


def descrever(s: Solicitacao) -> str:
    alvo = s.conta.nome_exibicao if s.conta_id else ''
    if s.tipo in ('CONCEDER', 'ALTERAR'):
        return f'{s.get_tipo_display()} {s.get_nivel_display().lower()} em "{s.recurso.nome}" para {alvo}'
    if s.tipo == 'REVOGAR':
        return f'Revogar o acesso de {alvo} a "{s.recurso.nome}"'
    return f'{s.get_tipo_display()} ({s.conta.get_ambiente_display()}) — {alvo}'


# ───────────── solicitações ─────────────

def _pendente_igual(tipo, conta, recurso=None, acesso=None):
    qs = Solicitacao.objects.filter(tipo=tipo, conta=conta, situacao__in=['AGUARDANDO_DONO', 'AUTORIZADA'])
    if recurso is not None:
        qs = qs.filter(recurso=recurso)
    if acesso is not None:
        qs = qs.filter(acesso=acesso)
    return qs.exists()


def _pode_solicitar_para(user, conta: Conta, recurso: Recurso | None = None) -> bool:
    if e_ti(user):
        return True
    if recurso is not None and e_dono(user, recurso):
        return True
    if conta.colaborador_id and e_gestor_de(user, conta.colaborador):
        return True
    if conta.tipo != 'PESSOAL' and conta.responsavel_id == user.id:
        return True
    # O gestor pode pedir para si (ADM.22 3.d) — com autorização do dono.
    return bool(conta.usuario_id == user.id and setores_geridos(user))


def _prazos_autorizados(s: Solicitacao, autorizador, agora=None):
    agora = agora or timezone.now()
    s.situacao = 'AUTORIZADA'
    s.autorizador = autorizador
    s.autorizado_em = agora
    s.prazo_execucao = somar_dias_uteis(agora, 1)


@transaction.atomic
def criar_solicitacao(user, dados: dict) -> Solicitacao:
    tipo = dados.get('tipo')
    justificativa = (dados.get('justificativa') or '').strip()
    agora = timezone.now()
    if tipo not in dict(Solicitacao.TIPOS):
        raise RegraViolada('Tipo de solicitação inválido.')
    if e_auditoria(user) and not e_ti(user) and not e_gerencia(user):
        raise RegraViolada('A Auditoria só consulta.')

    s = Solicitacao(tipo=tipo, solicitante=user, justificativa=justificativa, origem=dados.get('origem') or 'MANUAL')

    if tipo == 'CRIAR_CONTA':
        return _criar_conta(user, s, dados)

    conta = Conta.objects.select_related('colaborador', 'usuario').filter(pk=dados.get('conta')).first()
    if not conta:
        raise RegraViolada('Escolha a conta.')
    s.conta = conta

    if tipo in ('BLOQUEAR_CONTA', 'DESBLOQUEAR_CONTA', 'EXCLUIR_CONTA'):
        if not (_pode_solicitar_para(user, conta) or e_rh(user)):
            raise RegraViolada('Só o gestor da pessoa, o responsável pela conta, o RH ou a TI pedem isso.')
        if tipo == 'EXCLUIR_CONTA' and conta.responsavel_id and conta.responsavel_id != user.id and not e_ti(user):
            raise RegraViolada('A exclusão é registrada pelo mesmo gestor que registrou a criação da conta (ADM.22 item 8).')
        esperado = {'BLOQUEAR_CONTA': ['ATIVA'], 'DESBLOQUEAR_CONTA': ['BLOQUEADA'], 'EXCLUIR_CONTA': ['ATIVA', 'BLOQUEADA']}[tipo]
        if conta.situacao not in esperado:
            raise RegraViolada(f'A conta está {conta.get_situacao_display().lower()}.')
        if _pendente_igual(tipo, conta):
            raise RegraViolada('Já existe um pedido igual em andamento.')
        if not justificativa:
            raise RegraViolada('Escreva o motivo.')
        _prazos_autorizados(s, None, agora)
        s.save()
        _ao_criar(s, user)
        return s

    recurso = Recurso.objects.select_related('dono', 'substituto').filter(pk=dados.get('recurso'), ativo=True).first()
    if tipo in ('ALTERAR', 'REVOGAR'):
        acesso = Acesso.objects.select_related('recurso').filter(pk=dados.get('acesso'), conta=conta, ativo=True).first()
        if not acesso:
            raise RegraViolada('Acesso não encontrado (pode já ter sido revogado).')
        recurso = acesso.recurso
        s.acesso = acesso
    if not recurso:
        raise RegraViolada('Escolha o recurso.')
    s.recurso = recurso
    if recurso.ambiente != conta.ambiente:
        raise RegraViolada(f'"{recurso.nome}" é do ambiente {recurso.get_ambiente_display()}; a conta escolhida é de {conta.get_ambiente_display()}.')

    emergencial = bool(dados.get('emergencial'))
    if recurso.comite:
        # Pastas dos comitês: só o próprio comitê pede; nada de emergencial (ADM.22 item 14).
        if emergencial:
            raise RegraViolada('O acesso emergencial não se aplica às pastas dos comitês.')
        if not e_dono(user, recurso):
            raise RegraViolada('Acessos às pastas do comitê só por solicitação do próprio comitê.')
    elif emergencial:
        if not e_gerencia(user):
            raise RegraViolada('Só a Gerência Executiva autoriza acesso emergencial.')
    elif not _pode_solicitar_para(user, conta, recurso):
        raise RegraViolada('Você pode pedir acessos para a sua equipe, para os recursos de que é dono e para contas pelas quais responde.')

    if tipo == 'REVOGAR':
        if _pendente_igual('REVOGAR', conta, acesso=s.acesso):
            raise RegraViolada('A revogação já foi pedida.')
        if not justificativa:
            raise RegraViolada('Escreva o motivo.')
        _prazos_autorizados(s, user if e_dono(user, recurso) else None, agora)
        s.save()
        _ao_criar(s, user)
        return s

    nivel = dados.get('nivel') or 'LEITURA'
    if nivel not in ('LEITURA', 'ESCRITA', 'ADMIN'):
        raise RegraViolada('Nível inválido.')
    s.nivel = nivel
    if conta.situacao not in ('ATIVA', 'SOLICITADA'):
        raise RegraViolada('A conta não está ativa.')
    if not recurso.dono_id:
        raise RegraViolada('Recurso sem dono não recebe novos acessos (ADM.22 item 3). Peça à TI para nomear o dono.')
    if nivel == 'ADMIN' and not (conta.usuario_id and e_ti(conta.usuario)):
        raise RegraViolada('Administração é exclusiva da TI.')
    nivel_rec = ORDEM_CLASSIFICACAO.get(recurso.classificacao, 1)
    if conta.tipo != 'PESSOAL' and nivel_rec >= ORDEM_CLASSIFICACAO['CONFIDENCIAL']:
        raise RegraViolada(f'Contas {conta.get_tipo_display().lower()}s não acessam informação {recurso.get_classificacao_display().lower()} '
                           '(ADM.22 item 11 / ADM.24).')
    if not justificativa:
        raise RegraViolada('A justificativa é obrigatória' + (' — Escrita precisa dizer por que criar ou alterar conteúdo.' if nivel == 'ESCRITA' else '.'))
    termino = dados.get('termino') or None
    if termino:
        termino = date.fromisoformat(str(termino)[:10])
        if termino <= timezone.localdate():
            raise RegraViolada('A data de término precisa ser futura.')
    s.termino = termino
    existente = Acesso.objects.filter(recurso=recurso, conta=conta, ativo=True).first()
    if tipo == 'CONCEDER' and existente:
        raise RegraViolada(f'{conta.nome_exibicao} já tem {existente.get_nivel_display().lower()} neste recurso — use "Alterar nível".')
    if tipo == 'ALTERAR' and s.acesso.nivel == nivel and not termino:
        raise RegraViolada('O nível escolhido é o atual.')
    if _pendente_igual(tipo, conta, recurso=recurso):
        raise RegraViolada('Já existe um pedido igual aguardando.')

    if emergencial:
        s.emergencial = True
        s.origem = 'EMERGENCIAL'
        _prazos_autorizados(s, user, agora)
    elif e_dono(user, recurso):
        # Gestor que também é dono: pede e autoriza numa etapa só (ADM.22 3.d).
        _prazos_autorizados(s, user, agora)
    else:
        s.situacao = 'AGUARDANDO_DONO'
        s.prazo_autorizacao = somar_dias_uteis(agora, 2)
    s.save()
    _ao_criar(s, user)
    return s


def _criar_conta(user, s: Solicitacao, dados):
    from avaliacoes.management.models import Colaborador
    ambiente = dados.get('ambiente')
    if ambiente not in ('REDE', 'MINERION', 'MANAGER'):
        raise RegraViolada('Escolha o ambiente.')
    tipo_conta = dados.get('tipo_conta') or 'PESSOAL'
    colaborador = Colaborador.objects.filter(pk=dados.get('colaborador')).first() if dados.get('colaborador') else None
    nome_pessoa = (dados.get('nome_pessoa') or '').strip()
    if tipo_conta == 'PESSOAL' and not (colaborador or nome_pessoa):
        raise RegraViolada('Conta pessoal precisa da pessoa (do cadastro do RH, ou o nome do prestador).')
    if tipo_conta != 'PESSOAL':
        colaborador = None
        if not nome_pessoa and not dados.get('login'):
            raise RegraViolada('Dê um nome à conta (ex.: Balança 1).')
        if not s.justificativa:
            raise RegraViolada('Conta genérica só quando não há alternativa de conta pessoal: explique o posto/equipamento.')
    if not (e_ti(user) or e_rh(user) or (colaborador and e_gestor_de(user, colaborador)) or (tipo_conta != 'PESSOAL' and setores_geridos(user))):
        raise RegraViolada('Contas são registradas pelo gestor do setor da pessoa (ou pela TI).')
    if colaborador and Conta.objects.filter(colaborador=colaborador, ambiente=ambiente).exclude(situacao='EXCLUIDA').exists():
        raise RegraViolada(f'{colaborador.nome} já tem conta em {dict(Conta._meta.get_field("ambiente").choices)[ambiente]}.')
    conta = Conta.objects.create(ambiente=ambiente, tipo=tipo_conta, colaborador=colaborador, nome_pessoa=nome_pessoa,
                                 login=(dados.get('login') or '').strip()[:150], responsavel=user, situacao='SOLICITADA')
    s.conta = conta
    _prazos_autorizados(s, None)
    s.save()
    _ao_criar(s, user)
    # Acessos iniciais pedidos junto (seguem o fluxo de concessão do item 6).
    for ini in dados.get('acessos_iniciais') or []:
        try:
            criar_solicitacao(user, {'tipo': 'CONCEDER', 'conta': conta.pk, 'recurso': ini.get('recurso'), 'nivel': ini.get('nivel') or 'LEITURA',
                                     'justificativa': s.justificativa or 'Acesso inicial da função'})
        except RegraViolada as e:
            registrar(user, 'aviso', f'Acesso inicial não pedido: {e}', conta=conta)
    return s


def _ao_criar(s: Solicitacao, user):
    registrar(user, 'solicitou', descrever(s) + (f' — {s.justificativa}' if s.justificativa else ''), solicitacao=s)
    link = f'/acessos/solicitacoes?id={s.pk}'
    if s.situacao == 'AGUARDANDO_DONO':
        notificar([s.recurso.dono], 'AUTORIZAR', f'{nome(user)} pediu: {descrever(s)}. Autorize em até 2 dias úteis.', link, email=True)
    elif s.situacao == 'AUTORIZADA':
        urgente = s.emergencial or s.origem == 'RH'
        notificar(usuarios_ti(), 'EXECUTAR', ('URGENTE — ' if urgente else '') + f'Para executar: {descrever(s)}.', '/acessos/execucao', email=urgente)
        if s.emergencial and s.recurso and s.recurso.dono:
            notificar([s.recurso.dono], 'EMERGENCIAL', f'Acesso emergencial autorizado pela Gerência: {descrever(s)}. Valide ou mande revogar.',
                      '/acessos/inicio', email=True)


@transaction.atomic
def autorizar(s: Solicitacao, user, aprovar: bool, nivel: str = '', obs: str = '') -> Solicitacao:
    if s.situacao != 'AGUARDANDO_DONO':
        raise RegraViolada('Esta solicitação não está aguardando autorização.')
    if not e_dono(user, s.recurso):
        raise RegraViolada('Só o dono do recurso (ou o substituto) autoriza.')
    if not aprovar and not obs.strip():
        raise RegraViolada('Diga por que negou.')
    agora = timezone.now()
    if aprovar:
        if nivel and nivel != s.nivel:
            if nivel == 'ADMIN' and not (s.conta.usuario_id and e_ti(s.conta.usuario)):
                raise RegraViolada('Administração é exclusiva da TI.')
            registrar(user, 'ajustou', f'Nível ajustado de {s.get_nivel_display()} para {dict(Acesso._meta.get_field("nivel").choices)[nivel]}', solicitacao=s)
            s.nivel = nivel
        _prazos_autorizados(s, user, agora)
    else:
        s.situacao = 'NEGADA'
        s.autorizador = user
        s.autorizado_em = agora
    s.decisao_obs = obs.strip()
    s.save()
    registrar(user, 'autorizou' if aprovar else 'negou', descrever(s) + (f' — {s.decisao_obs}' if s.decisao_obs else ''), solicitacao=s)
    if aprovar:
        notificar(usuarios_ti(), 'EXECUTAR', f'Autorizado por {nome(user)}: {descrever(s)}.', '/acessos/execucao')
    else:
        notificar([s.solicitante], 'NEGADA', f'{nome(user)} negou: {descrever(s)} — {s.decisao_obs}', f'/acessos/solicitacoes?id={s.pk}')
    return s


def _grupo_em_uso(conta: Conta, grupo_id, exceto_acesso_id=None) -> bool:
    qs = Acesso.objects.filter(conta=conta, ativo=True, recurso__grupo_id=grupo_id)
    if exceto_acesso_id:
        qs = qs.exclude(pk=exceto_acesso_id)
    return qs.exists()


@transaction.atomic
def executar(s: Solicitacao, user, obs: str = '', aplicar: bool = True, dados: dict | None = None, automatico=False) -> Solicitacao:
    """A TI aplica o que foi autorizado. No DB Manager, `aplicar` põe/tira o grupo (ou ativa/desativa o usuário) aqui mesmo."""
    dados = dados or {}
    if s.situacao != 'AUTORIZADA':
        raise RegraViolada('Só se executa o que está autorizado.')
    if not automatico:
        if not e_ti(user):
            raise RegraViolada('A execução é da TI.')
        # Segregação (ADM.22 3.d e responsabilidades da TI).
        if s.conta.usuario_id == user.id and s.tipo in ('CONCEDER', 'ALTERAR', 'DESBLOQUEAR_CONTA', 'CRIAR_CONTA') \
                and (not s.autorizador_id or s.autorizador_id == user.id):
            raise RegraViolada('A TI não concede acesso a si própria sem autorização registrada de outra pessoa.')
        if s.autorizador_id == user.id and s.tipo in ('CONCEDER', 'ALTERAR'):
            raise RegraViolada('Quem autorizou não executa (segregação de funções): peça a outra pessoa da TI.')
    conta = s.conta
    agora = timezone.now()
    gerenciado = conta.ambiente == 'MANAGER' and aplicar
    feito = []

    if s.tipo == 'CONCEDER':
        a = Acesso.objects.create(recurso=s.recurso, conta=conta, nivel=s.nivel, termino=s.termino,
                                  origem={'EMERGENCIAL': 'EMERGENCIAL', 'DONO': 'DONO'}.get(s.origem, 'SOLICITACAO'),
                                  validacao_pendente=s.emergencial)
        s.acesso = a
        if gerenciado and s.recurso.grupo_id and conta.usuario_id:
            conta.usuario.groups.add(s.recurso.grupo)
            feito.append(f'grupo "{s.recurso.grupo.name}" adicionado ao usuário {conta.usuario.username}')
    elif s.tipo == 'ALTERAR':
        s.acesso.nivel = s.nivel
        if s.termino:
            s.acesso.termino = s.termino
        s.acesso.save()
    elif s.tipo == 'REVOGAR':
        a = s.acesso
        a.ativo = False
        a.revogado_em = agora
        a.validacao_pendente = False
        a.save()
        if gerenciado and a.recurso.grupo_id and conta.usuario_id and not _grupo_em_uso(conta, a.recurso.grupo_id, a.pk):
            conta.usuario.groups.remove(a.recurso.grupo)
            feito.append(f'grupo "{a.recurso.grupo.name}" retirado do usuário {conta.usuario.username}')
    elif s.tipo == 'CRIAR_CONTA':
        login = (dados.get('login') or conta.login or '').strip()
        if conta.ambiente == 'MANAGER':
            uid = dados.get('usuario') or conta.usuario_id
            u = User.objects.filter(pk=uid).first() if uid else None
            if not u:
                raise RegraViolada('Ligue a conta ao usuário do DB Manager (crie o usuário na tela de usuários e escolha aqui).')
            if Conta.objects.filter(usuario=u, ambiente='MANAGER').exclude(pk=conta.pk).exclude(situacao='EXCLUIDA').exists():
                raise RegraViolada(f'O usuário {u.username} já está ligado a outra conta.')
            conta.usuario = u
            login = login or u.username
        if not login:
            raise RegraViolada('Informe o login criado.')
        conta.login = login[:150]
        conta.situacao = 'ATIVA'
        conta.save()
        # As concessões pedidas junto já podem ser executadas.
    elif s.tipo == 'BLOQUEAR_CONTA':
        conta.situacao = 'BLOQUEADA'
        conta.bloqueada_em = agora
        conta.bloqueio_temporario = bool(s.movimentacao_id and s.movimentacao.tipo == 'AFASTAMENTO')
        conta.save()
        if gerenciado and conta.usuario_id:
            User.objects.filter(pk=conta.usuario_id).update(is_active=False)
            feito.append(f'usuário {conta.usuario.username} desativado')
    elif s.tipo == 'DESBLOQUEAR_CONTA':
        conta.situacao = 'ATIVA'
        conta.bloqueada_em = None
        conta.bloqueio_temporario = False
        conta.save()
        if gerenciado and conta.usuario_id:
            User.objects.filter(pk=conta.usuario_id).update(is_active=True)
            feito.append(f'usuário {conta.usuario.username} reativado')
    elif s.tipo == 'EXCLUIR_CONTA':
        conta.situacao = 'EXCLUIDA'
        conta.excluida_em = agora
        conta.save()
        for a in conta.acessos.filter(ativo=True):
            a.ativo = False
            a.revogado_em = agora
            a.save()
        if gerenciado and conta.usuario_id:
            u = conta.usuario
            u.is_active = False
            u.save(update_fields=['is_active'])
            u.groups.remove(*[g for g in u.groups.all() if g.recursos_acesso.exists()])
            feito.append(f'usuário {u.username} desativado e grupos do Manager retirados')

    s.situacao = 'EXECUTADA'
    s.executor = None if automatico else user
    s.executado_em = agora
    s.execucao_obs = '; '.join(filter(None, [obs.strip(), *feito, 'aplicado automaticamente' if automatico else '']))
    s.save()
    registrar(None if automatico else user, 'executou', descrever(s) + (f' — {s.execucao_obs}' if s.execucao_obs else ''), solicitacao=s)
    avisar = [s.solicitante]
    if conta.usuario_id and s.tipo in ('CONCEDER', 'ALTERAR', 'REVOGAR'):
        avisar.append(conta.usuario)
    notificar(avisar, 'EXECUTADA', f'Concluído: {descrever(s)}.', f'/acessos/solicitacoes?id={s.pk}')
    if s.movimentacao_id:
        verificar_desligamento(s.movimentacao)
    return s


def cancelar(s: Solicitacao, user, obs=''):
    if s.situacao not in ('AGUARDANDO_DONO', 'AUTORIZADA'):
        raise RegraViolada('Só se cancela o que ainda não foi executado.')
    if not (s.solicitante_id == user.id or e_ti(user)):
        raise RegraViolada('Só quem pediu (ou a TI) cancela.')
    if s.origem == 'RH' and s.tipo == 'BLOQUEAR_CONTA' and not e_ti(user):
        raise RegraViolada('Bloqueio de desligamento não se cancela.')
    s.situacao = 'CANCELADA'
    s.decisao_obs = (s.decisao_obs + '\n' if s.decisao_obs else '') + f'Cancelada: {obs}'.strip()
    s.save()
    registrar(user, 'cancelou', descrever(s) + (f' — {obs}' if obs else ''), solicitacao=s)
    return s


def manter_temporario(s: Solicitacao, user, termino: str, obs=''):
    """Transferência de setor: o dono mantém o acesso por um tempo em vez de revogar (ADM.22 item 7)."""
    if s.tipo != 'REVOGAR' or s.situacao != 'AUTORIZADA' or s.origem != 'RH':
        raise RegraViolada('Só vale para revogação por transferência ainda não executada.')
    if not e_dono(user, s.recurso):
        raise RegraViolada('Só o dono do recurso mantém o acesso temporariamente.')
    fim = date.fromisoformat(str(termino)[:10])
    if fim <= timezone.localdate():
        raise RegraViolada('A data de término precisa ser futura.')
    s.acesso.termino = fim
    s.acesso.save()
    s.situacao = 'CANCELADA'
    s.decisao_obs = f'Mantido até {fim:%d/%m/%Y} por {nome(user)}. {obs}'.strip()
    s.autorizador = user
    s.autorizado_em = timezone.now()
    s.save()
    registrar(user, 'manteve', f'{descrever(s)} — mantido até {fim:%d/%m/%Y}', solicitacao=s)
    return s


def validar_emergencial(acesso: Acesso, user, manter: bool, obs=''):
    if not acesso.validacao_pendente or not acesso.ativo:
        raise RegraViolada('Este acesso não está aguardando validação.')
    if not e_dono(user, acesso.recurso):
        raise RegraViolada('Só o dono do recurso valida.')
    acesso.validacao_pendente = False
    acesso.save()
    if manter:
        registrar(user, 'validou', f'Acesso emergencial de {acesso.conta.nome_exibicao} a "{acesso.recurso.nome}" validado. {obs}'.strip(),
                  recurso=acesso.recurso, conta=acesso.conta)
        return None
    return criar_solicitacao(user, {'tipo': 'REVOGAR', 'conta': acesso.conta_id, 'acesso': acesso.pk,
                                    'justificativa': obs or 'Acesso emergencial não validado pelo dono.'})


# ───────────── donos ─────────────

@transaction.atomic
def nomear_dono(recurso: Recurso, user, dono_id, substituto_id):
    if not (e_ti(user) or e_gerencia(user)):
        raise RegraViolada('Donos são nomeados pela TI ou pela Gerência Executiva.')
    dono = User.objects.filter(pk=dono_id).first() if dono_id else None
    sub = User.objects.filter(pk=substituto_id).first() if substituto_id else None
    if dono and sub and dono.pk == sub.pk:
        raise RegraViolada('O substituto precisa ser outra pessoa.')
    mudou = (recurso.dono_id != (dono.pk if dono else None)) or (recurso.substituto_id != (sub.pk if sub else None))
    recurso.dono, recurso.substituto = dono, sub
    if mudou:
        recurso.dono_aprovado = e_gerencia(user)
        recurso.dono_aprovado_por = user if e_gerencia(user) else None
        recurso.dono_aprovado_em = timezone.now() if e_gerencia(user) else None
    recurso.save()
    if mudou:
        registrar(user, 'nomeou', f'Dono de "{recurso.nome}": {nome(dono) or "—"}; substituto: {nome(sub) or "—"}', recurso=recurso)
        if not recurso.dono_aprovado:
            notificar(usuarios_gerencia(), 'APROVAR_DONO', f'Aprovar a nomeação de {nome(dono)} como dono de "{recurso.nome}".', '/acessos/recursos')
        _escrita_do_dono(recurso, user)
    return recurso


def aprovar_dono(recurso: Recurso, user):
    if not e_gerencia(user):
        raise RegraViolada('A nomeação é aprovada pela Gerência Executiva.')
    recurso.dono_aprovado = True
    recurso.dono_aprovado_por = user
    recurso.dono_aprovado_em = timezone.now()
    recurso.save()
    registrar(user, 'aprovou-dono', f'Nomeação de {nome(recurso.dono)} como dono de "{recurso.nome}" aprovada', recurso=recurso)


def _escrita_do_dono(recurso: Recurso, user):
    """O dono recebe Escrita a partir da nomeação (ADM.22 3.d) — vira pendência da TI."""
    for u in filter(None, [recurso.dono]):
        conta = Conta.objects.filter(usuario=u, ambiente=recurso.ambiente).exclude(situacao='EXCLUIDA').first()
        if not conta and recurso.ambiente != 'MANAGER':
            conta = Conta.objects.filter(colaborador__user=u, ambiente=recurso.ambiente).exclude(situacao='EXCLUIDA').first()
        if not conta:
            continue
        atual = Acesso.objects.filter(recurso=recurso, conta=conta, ativo=True).first()
        if atual and atual.nivel in ('ESCRITA', 'ADMIN'):
            continue
        if Solicitacao.objects.filter(recurso=recurso, conta=conta, situacao__in=['AGUARDANDO_DONO', 'AUTORIZADA']).exists():
            continue
        s = Solicitacao(tipo='ALTERAR' if atual else 'CONCEDER', recurso=recurso, conta=conta, acesso=atual, nivel='ESCRITA',
                        justificativa='Dono do recurso recebe Escrita a partir da nomeação (ADM.22 3.d).', solicitante=user, origem='DONO')
        _prazos_autorizados(s, user)
        s.save()
        _ao_criar(s, user)


# ───────────── movimentações do RH ─────────────

@transaction.atomic
def registrar_movimentacao(user, dados: dict) -> Movimentacao:
    from avaliacoes.management.models import Colaborador, Setor
    if not (e_rh(user) or e_ti(user)):
        raise RegraViolada('Movimentações são registradas pelo RH.')
    tipo = dados.get('tipo')
    if tipo not in dict(Movimentacao.TIPOS):
        raise RegraViolada('Tipo inválido.')
    col = Colaborador.objects.filter(pk=dados.get('colaborador')).first()
    if not col:
        raise RegraViolada('Escolha a pessoa.')
    data = date.fromisoformat(str(dados.get('data') or timezone.localdate())[:10])
    setor_novo = Setor.objects.filter(pk=dados.get('setor_novo')).first() if dados.get('setor_novo') else None
    if tipo == 'TRANSFERENCIA' and not setor_novo:
        raise RegraViolada('Informe o setor novo.')
    m = Movimentacao.objects.create(tipo=tipo, colaborador=col, data=data, setor_novo=setor_novo,
                                    observacao=(dados.get('observacao') or '').strip(), registrado_por=user)
    registrar(user, 'rh', f'{m.get_tipo_display()} de {col.nome} em {data:%d/%m/%Y}' + (f' → {setor_novo.nome}' if setor_novo else ''))
    contas = list(Conta.objects.filter(colaborador=col).exclude(situacao='EXCLUIDA'))
    base = {'solicitante': user, 'origem': 'RH', 'movimentacao': m}

    def bloquear(c, motivo):
        if c.situacao != 'ATIVA' or _pendente_igual('BLOQUEAR_CONTA', c):
            return
        s = Solicitacao(tipo='BLOQUEAR_CONTA', conta=c, justificativa=motivo, **base)
        _prazos_autorizados(s, None)
        s.prazo_execucao = timezone.make_aware(datetime.combine(max(data, timezone.localdate()), time(23, 59)))
        s.save()
        _ao_criar(s, user)

    if tipo == 'DESLIGAMENTO':
        for c in contas:
            bloquear(c, f'Desligamento em {data:%d/%m/%Y} — bloquear no mesmo dia (ADM.22 item 8).')
        notificar(gestores_do_setor(col.setor_id), 'RH', f'{col.nome} foi desligado(a). Defina com a TI o destino dos arquivos e pastas antes da exclusão.',
                  '/acessos/movimentacoes', email=True)
        verificar_desligamento(m)
    elif tipo == 'AFASTAMENTO' and dados.get('bloquear'):
        for c in contas:
            bloquear(c, f'Afastamento a partir de {data:%d/%m/%Y} — bloqueio temporário.')
    elif tipo == 'RETORNO':
        for c in contas:
            if c.situacao == 'BLOQUEADA' and c.bloqueio_temporario and not _pendente_igual('DESBLOQUEAR_CONTA', c):
                s = Solicitacao(tipo='DESBLOQUEAR_CONTA', conta=c, justificativa=f'Retorno de afastamento em {data:%d/%m/%Y}.', **base)
                _prazos_autorizados(s, None)
                s.save()
                _ao_criar(s, user)
    elif tipo == 'TRANSFERENCIA':
        for c in contas:
            for a in c.acessos.filter(ativo=True).select_related('recurso'):
                if a.origem == 'DONO' or _pendente_igual('REVOGAR', c, acesso=a):
                    continue
                s = Solicitacao(tipo='REVOGAR', conta=c, recurso=a.recurso, acesso=a,
                                justificativa=f'Transferência para {setor_novo.nome} em {data:%d/%m/%Y} (ADM.22 item 7).', **base)
                _prazos_autorizados(s, None)
                s.prazo_execucao = timezone.make_aware(datetime.combine(max(data, timezone.localdate()), time(23, 59)))
                s.save()
                _ao_criar(s, user)
                if a.recurso.dono:
                    notificar([a.recurso.dono], 'TRANSFERENCIA',
                              f'{col.nome} mudou de setor: o acesso a "{a.recurso.nome}" será revogado. Se precisar manter por um tempo, defina a data de término.',
                              f'/acessos/solicitacoes?id={s.pk}')
        notificar(gestores_do_setor(setor_novo.id), 'RH', f'{col.nome} chegou ao seu setor: solicite os acessos da nova função.', '/acessos/equipe')
    elif tipo == 'ADMISSAO':
        notificar(gestores_do_setor(col.setor_id), 'RH', f'Admissão de {col.nome}: registre as contas e os acessos iniciais.', '/acessos/equipe', email=True)
    return m


def verificar_desligamento(m: Movimentacao):
    if m.tipo != 'DESLIGAMENTO' or m.concluida_em:
        return
    pendentes = Conta.objects.filter(colaborador=m.colaborador, situacao__in=['ATIVA', 'SOLICITADA']).count()
    if pendentes == 0:
        m.concluida_em = timezone.now()
        m.save(update_fields=['concluida_em'])
        registrar(None, 'desligamento-concluido', f'Desligamento de {m.colaborador.nome}: todas as contas bloqueadas')


# ───────────── revisões ─────────────

@transaction.atomic
def gerar_revisoes(ciclo: str | None = None, user=None) -> int:
    hoje = timezone.localdate()
    ciclo = ciclo or ciclo_de(hoje)
    prazo = hoje + timedelta(days=15)
    criadas = 0
    ti_ids = set(User.objects.filter(Q(groups__name__in=GRUPOS_TI) | Q(is_superuser=True)).values_list('id', flat=True))

    def criar(escopo, acessos, recurso=None, revisor=None):
        nonlocal criadas
        acessos = list(acessos)
        if not acessos:
            return
        q = Revisao.objects.filter(ciclo=ciclo, escopo=escopo, recurso=recurso)
        if escopo == 'GENERICAS':
            q = q.filter(revisor=revisor)
        if q.exists():
            return
        r = Revisao.objects.create(escopo=escopo, recurso=recurso, ciclo=ciclo, revisor=revisor, prazo=prazo)
        ItemRevisao.objects.bulk_create([ItemRevisao(revisao=r, acesso=a) for a in acessos])
        criadas += 1
        if revisor:
            notificar([revisor], 'REVISAO', f'Revisão semestral {ciclo}: confirme os acessos de "{recurso.nome if recurso else r.get_escopo_display()}" em até 15 dias.',
                      f'/acessos/revisoes?id={r.pk}', email=True)
        elif escopo == 'TI':
            notificar(usuarios_gerencia(), 'REVISAO', f'Revisão semestral {ciclo}: confirme os acessos da equipe de TI em até 15 dias.',
                      f'/acessos/revisoes?id={r.pk}', email=True)

    ativos = Acesso.objects.filter(ativo=True, conta__situacao__in=['ATIVA', 'BLOQUEADA']).select_related('conta', 'recurso')
    for rec in Recurso.objects.filter(ativo=True).select_related('dono'):
        da = [a for a in ativos if a.recurso_id == rec.pk and a.conta.tipo == 'PESSOAL' and a.conta.usuario_id not in ti_ids]
        if rec.dono_id:
            criar('RECURSO', da, recurso=rec, revisor=rec.dono)
    criar('TI', [a for a in ativos if a.conta.usuario_id in ti_ids])
    por_resp = {}
    for a in ativos:
        if a.conta.tipo != 'PESSOAL' and a.conta.responsavel_id:
            por_resp.setdefault(a.conta.responsavel_id, []).append(a)
    for uid, lista in por_resp.items():
        criar('GENERICAS', lista, revisor=User.objects.get(pk=uid))
    if user:
        registrar(user, 'revisao', f'Revisões do ciclo {ciclo} geradas: {criadas}')
    return criadas


def pode_revisar(r: Revisao, user) -> bool:
    if r.escopo == 'TI':
        return e_gerencia(user)
    if r.escopo == 'RECURSO' and r.recurso and e_dono(user, r.recurso):
        return True
    return r.revisor_id == user.id


@transaction.atomic
def concluir_revisao(r: Revisao, user, decisoes: list[dict]) -> Revisao:
    if r.concluida_em:
        raise RegraViolada('Revisão já concluída.')
    if not pode_revisar(r, user):
        raise RegraViolada('Esta revisão é de outra pessoa.')
    por_id = {d.get('item'): d for d in decisoes}
    itens = list(r.itens.select_related('acesso__conta', 'acesso__recurso'))
    for it in itens:
        d = por_id.get(it.pk) or {}
        it.decisao = d.get('decisao') or it.decisao
        it.nivel_novo = d.get('nivel_novo') or ''
        it.observacao = (d.get('observacao') or '')[:300]
        if it.decisao not in ('MANTER', 'ALTERAR', 'REVOGAR'):
            raise RegraViolada('Decida todos os acessos (manter, alterar ou revogar).')
        if it.decisao == 'ALTERAR' and it.nivel_novo not in ('LEITURA', 'ESCRITA', 'ADMIN'):
            raise RegraViolada('Escolha o nível novo dos acessos alterados.')
        it.save()
    for it in itens:
        a = it.acesso
        if it.decisao == 'MANTER' or not a.ativo:
            continue
        tipo = 'REVOGAR' if it.decisao == 'REVOGAR' else 'ALTERAR'
        if _pendente_igual(tipo, a.conta, acesso=a):
            continue
        s = Solicitacao(tipo=tipo, conta=a.conta, recurso=a.recurso, acesso=a, nivel=it.nivel_novo if tipo == 'ALTERAR' else '',
                        justificativa=f'Revisão semestral {r.ciclo}' + (f': {it.observacao}' if it.observacao else ''),
                        solicitante=user, origem='REVISAO', item_revisao=it)
        _prazos_autorizados(s, user)
        s.save()
        _ao_criar(s, user)
    r.concluida_em = timezone.now()
    r.concluida_por = user
    r.save()
    if r.recurso:
        Recurso.objects.filter(pk=r.recurso_id).update(ultima_revisao_em=timezone.localdate())
    mud = sum(1 for it in itens if it.decisao != 'MANTER')
    registrar(user, 'revisou', f'Revisão {r.ciclo} de "{r.recurso.nome if r.recurso else r.get_escopo_display()}" concluída: '
                               f'{len(itens) - mud} mantidos, {mud} alterados/revogados', recurso=r.recurso)
    return r

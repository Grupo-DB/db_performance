"""Rotina diária do ADM.22/ADM.23 (management command `rotina_acessos`, cron às 7h).

1. Autorização vencida (2 dias úteis) → avisa o substituto; mais 2 dias úteis → Gerência Executiva.
2. Execução da TI vencida (1 dia útil) → lembra a TI.
3. Acesso temporário vencido → revoga (DB Manager: automático; demais: pendência da TI).
4. Revisões semestrais: gera em janeiro e julho; não concluídas em 15 dias → Gerência Executiva.
5. Contas do DB Manager sem acesso há 90 dias → gestor responsável confirma ou bloqueia.
6. Contas bloqueadas por desligamento há 90 dias → prontas para exclusão (gestor confirma os arquivos).
7. Contas genéricas com senha trocada há mais de 6 meses → responsável.
8. Requisições de titulares perto do prazo de 15 dias e incidentes sem análise → Encarregado de Dados.
"""
from datetime import timedelta

from django.contrib.auth.models import User
from django.utils import timezone

from . import regras as R
from .models import Acesso, Conta, Incidente, Movimentacao, Revisao, RequisicaoTitular, Solicitacao


def rodar(agora=None) -> dict:
    agora = agora or timezone.now()
    hoje = timezone.localtime(agora).date()
    rel = {k: 0 for k in ['substituto', 'gerencia', 'ti', 'vencidos', 'revisoes', 'revisoes_atrasadas', 'sem_uso', 'exclusao',
                          'genericas', 'titulares', 'incidentes']}

    for s in Solicitacao.objects.filter(situacao='AGUARDANDO_DONO', prazo_autorizacao__lt=agora).select_related('recurso__substituto'):
        if not s.escalada_substituto_em:
            R.notificar([s.recurso.substituto or s.recurso.dono], 'ATRASO', f'Pedido sem autorização no prazo: {R.descrever(s)}.',
                        f'/acessos/solicitacoes?id={s.pk}', email=True)
            s.escalada_substituto_em = agora
            s.save(update_fields=['escalada_substituto_em'])
            rel['substituto'] += 1
        elif not s.escalada_gerencia_em and R.somar_dias_uteis(s.escalada_substituto_em, 2) < agora:
            R.notificar(R.usuarios_gerencia(), 'ATRASO', f'Pedido parado com o dono e o substituto: {R.descrever(s)}.',
                        f'/acessos/solicitacoes?id={s.pk}', email=True)
            s.escalada_gerencia_em = agora
            s.save(update_fields=['escalada_gerencia_em'])
            rel['gerencia'] += 1

    atrasadas = list(Solicitacao.objects.filter(situacao='AUTORIZADA', prazo_execucao__lt=agora, lembrete_ti_em__isnull=True))
    if atrasadas:
        R.notificar(R.usuarios_ti(), 'ATRASO', f'{len(atrasadas)} execução(ões) passaram do prazo de 1 dia útil.', '/acessos/execucao', email=True)
        Solicitacao.objects.filter(pk__in=[s.pk for s in atrasadas]).update(lembrete_ti_em=agora)
        rel['ti'] = len(atrasadas)

    for a in Acesso.objects.filter(ativo=True, termino__lt=hoje).select_related('recurso', 'conta'):
        if Solicitacao.objects.filter(acesso=a, tipo='REVOGAR', situacao__in=['AGUARDANDO_DONO', 'AUTORIZADA']).exists():
            continue
        s = Solicitacao(tipo='REVOGAR', conta=a.conta, recurso=a.recurso, acesso=a, origem='VENCIMENTO',
                        justificativa=f'Acesso temporário venceu em {a.termino:%d/%m/%Y} (ADM.22 item 9).')
        R._prazos_autorizados(s, None, agora)
        s.save()
        R.registrar(None, 'vencimento', R.descrever(s), solicitacao=s)
        if a.conta.ambiente == 'MANAGER' and a.recurso.grupo_id and a.conta.usuario_id:
            R.executar(s, None, automatico=True)
        else:
            R.notificar(R.usuarios_ti(), 'EXECUTAR', f'Acesso temporário vencido: {R.descrever(s)}.', '/acessos/execucao')
        rel['vencidos'] += 1

    if hoje.month in (1, 7):
        rel['revisoes'] = R.gerar_revisoes(R.ciclo_de(hoje))
    for r in Revisao.objects.filter(concluida_em__isnull=True, prazo__lt=hoje, escalada_em__isnull=True).select_related('recurso', 'revisor'):
        R.notificar(R.usuarios_gerencia(), 'ATRASO', f'Revisão {r.ciclo} não concluída em 15 dias: '
                    f'"{r.recurso.nome if r.recurso else r.get_escopo_display()}" ({R.nome(r.revisor) or "Gerência"}).',
                    f'/acessos/revisoes?id={r.pk}', email=True)
        r.escalada_em = agora
        r.save(update_fields=['escalada_em'])
        rel['revisoes_atrasadas'] += 1

    limite = agora - timedelta(days=90)
    for c in Conta.objects.filter(ambiente='MANAGER', situacao='ATIVA', usuario__isnull=False, criado_em__lt=limite).select_related('usuario', 'colaborador'):
        ultimo = c.usuario.last_login or c.usuario.date_joined
        if ultimo and ultimo >= limite:
            continue
        resp = [c.responsavel] if c.responsavel_id else list(R.gestores_do_setor(c.colaborador.setor_id)) if c.colaborador_id else []
        resp = resp or list(R.usuarios_ti())
        chave = f'sem-uso:{c.pk}'
        if any(R.ja_avisado(u, chave, 30) for u in resp):
            continue
        R.notificar(resp, 'SEM_USO', f'A conta {c.login} ({c.nome_exibicao}) está sem acesso há mais de 90 dias: confirme ou peça o bloqueio.',
                    '/acessos/equipe', chave=chave)
        rel['sem_uso'] += 1

    for m in Movimentacao.objects.filter(tipo='DESLIGAMENTO', concluida_em__lt=limite).select_related('colaborador'):
        if not Conta.objects.filter(colaborador=m.colaborador, situacao='BLOQUEADA').exists():
            continue
        chave = f'excluir:{m.pk}'
        quem = list(R.gestores_do_setor(m.colaborador.setor_id)) + list(R.usuarios_ti())
        if any(R.ja_avisado(u, chave, 30) for u in quem):
            continue
        msg = (f'{m.colaborador.nome}: 90 dias do bloqueio. ' + ('Arquivos confirmados — a TI pode excluir as contas.' if m.arquivos_confirmados_em
                                                                 else 'O gestor precisa confirmar a transferência/guarda dos arquivos para a exclusão.'))
        R.notificar(quem, 'EXCLUSAO', msg, '/acessos/movimentacoes', chave=chave)
        rel['exclusao'] += 1

    seis = hoje - timedelta(days=182)
    for c in Conta.objects.filter(tipo='GENERICA', situacao='ATIVA').select_related('responsavel'):
        if c.senha_trocada_em and c.senha_trocada_em >= seis:
            continue
        quem = [c.responsavel] if c.responsavel_id else list(R.usuarios_ti())
        chave = f'senha:{c.pk}'
        if any(R.ja_avisado(u, chave, 30) for u in quem):
            continue
        R.notificar(quem, 'SENHA', f'Troque a senha da conta genérica {c.login or c.nome_pessoa} (troca semestral — ADM.22 item 11).', '/acessos/equipe', chave=chave)
        rel['genericas'] += 1

    for q in RequisicaoTitular.objects.filter(situacao__in=['RECEBIDA', 'EM_ANDAMENTO'], prazo__lte=hoje + timedelta(days=3)):
        chave = f'titular:{q.pk}:{q.prazo}'
        dpo = list(R.usuarios_dpo())
        if any(R.ja_avisado(u, chave, 2) for u in dpo):
            continue
        atraso = 'VENCIDA' if q.prazo < hoje else f'vence {q.prazo:%d/%m}'
        R.notificar(dpo, 'TITULAR', f'Requisição de {q.titular} ({q.get_tipo_display()}) {atraso}.', '/acessos/privacidade?aba=requisicoes',
                    email=True, chave=chave)
        rel['titulares'] += 1

    for i in Incidente.objects.filter(situacao='COMUNICADO', comunicado_em__lt=agora - timedelta(hours=24)):
        chave = f'incidente:{i.pk}'
        dpo = list(R.usuarios_dpo())
        if any(R.ja_avisado(u, chave, 1) for u in dpo):
            continue
        R.notificar(dpo, 'INCIDENTE', f'Incidente #{i.pk} comunicado há mais de 24 h ainda sem análise.', '/acessos/privacidade', email=True, chave=chave)
        rel['incidentes'] += 1
    return rel

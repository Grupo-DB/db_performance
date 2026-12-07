"""Cadastro de colaboradores × Acompanhamento do período de experiência (07/12/2026).

Pedido do RH: as duas telas andam juntas.

* Entrada automática — colaborador ATIVO, admitido há menos de 90 dias (o contrato de
  experiência é 30 + 60) e com contrato que tem experiência entra sozinho no
  acompanhamento, com as etapas de 30 e 90 dias. Se já existe um acompanhamento solto
  (da planilha, sem colaborador) com o mesmo nome, ele é LIGADO em vez de duplicado.
* Desligamento — colaborador inativado com experiência em andamento: as etapas
  pendentes viram "Desligado" (a situação da pessoa sai das etapas, ver
  ``Acompanhamento.atualizar_situacao``). A observação da etapa leva ``MARCA_DESLIGADO``
  para dar para desfazer se o colaborador for reativado (ex.: inativado por engano ou
  pela sincronização da folha).

A entrada automática só dispara em EVENTO (colaborador criado, reativado ou com a
admissão alterada) e não numa varredura diária: assim um acompanhamento que o RH
excluiu de propósito não volta sozinho a cada edição do cadastro. Para o estoque de
quem já estava cadastrado antes disto: ``manage.py sincronizar_experiencia``.
"""
import logging
from datetime import date, timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import DIAS_PRORROGACAO, Acompanhamento, AvaliacaoJovemAprendiz, ConviteAutoavaliacao, Etapa, ParticipanteJovemAprendiz
from .regras import chave_nome, vencimentos

logger = logging.getLogger(__name__)

MARCA_DESLIGADO = '[Desligado no cadastro de colaboradores]'
# Contratos sem período de experiência (lista fixa da tela de colaboradores).
CONTRATOS_SEM_EXPERIENCIA = ('APRENDIZ', 'ESTAGI', 'TERCEIR')


def _hoje() -> date:
    return timezone.localdate()


def admissao(colaborador) -> date | None:
    d = colaborador.data_admissao
    if not d:
        return None
    if hasattr(d, 'tzinfo') and d.tzinfo is not None:
        d = timezone.localtime(d)
    return d.date() if hasattr(d, 'date') else d


def tem_experiencia(colaborador, hoje: date | None = None) -> bool:
    """Ativo, contrato com experiência e admissão dentro dos 90 dias do contrato."""
    if not colaborador.situacao:
        return False
    contrato = chave_nome(colaborador.tipocontrato or '')
    if any(p in contrato for p in CONTRATOS_SEM_EXPERIENCIA):
        return False
    adm = admissao(colaborador)
    if not adm:
        return False
    hoje = hoje or _hoje()
    return adm >= hoje - timedelta(days=DIAS_PRORROGACAO - 1)


def _dados(colaborador) -> dict:
    return {
        'nome': colaborador.nome.strip(),
        'setor': getattr(colaborador.setor, 'nome', '') or '',
        'cargo': getattr(colaborador.cargo, 'nome', '') or '',
        'data_admissao': admissao(colaborador),
    }


@transaction.atomic
def garantir_acompanhamento(colaborador, hoje: date | None = None) -> tuple[Acompanhamento | None, str]:
    """(acompanhamento, 'criado' | 'ligado' | 'existe' | 'fora')."""
    if not tem_experiencia(colaborador, hoje):
        return None, 'fora'
    adm = admissao(colaborador)
    existente = (Acompanhamento.objects.filter(colaborador=colaborador)
                 .filter(data_admissao__gte=adm - timedelta(days=DIAS_PRORROGACAO)).first()
                 or Acompanhamento.objects.filter(colaborador=colaborador, data_admissao=None).first())
    if existente:
        return existente, 'existe'
    # Lançado à mão ou pela planilha só com o nome: liga em vez de duplicar.
    chave = chave_nome(colaborador.nome)
    for solto in Acompanhamento.objects.filter(colaborador=None).exclude(situacao=Acompanhamento.DESLIGADO):
        if chave_nome(solto.nome) == chave and (not solto.data_admissao or abs((solto.data_admissao - adm).days) <= 31):
            solto.colaborador = colaborador
            if not solto.data_admissao:
                solto.data_admissao = adm
            solto.save(update_fields=['colaborador', 'data_admissao', 'atualizado_em'])
            return solto, 'ligado'
    a = Acompanhamento.objects.create(colaborador=colaborador, **_dados(colaborador))
    for tipo, venc in vencimentos(adm).items():
        Etapa.objects.create(acompanhamento=a, tipo=tipo, vencimento=venc)
    return a, 'criado'


@transaction.atomic
def marcar_desligado(colaborador) -> int:
    """Etapas pendentes de quem ainda estava em experiência viram "Desligado". Devolve quantas."""
    n = 0
    hoje = _hoje().strftime('%d/%m/%Y')
    for a in Acompanhamento.objects.filter(colaborador=colaborador,
                                           situacao__in=[Acompanhamento.EM_ANDAMENTO, Acompanhamento.AFASTADO]):
        for e in a.etapas.filter(situacao__in=[Etapa.PENDENTE, Etapa.AFASTADO]):
            e.situacao = Etapa.DESLIGADO
            e.observacao = f'{e.observacao}\n{MARCA_DESLIGADO} {hoje}'.strip()
            e.save(update_fields=['situacao', 'observacao'])
            n += 1
        if a.situacao == Acompanhamento.AFASTADO:
            a.situacao = Acompanhamento.EM_ANDAMENTO      # libera a derivação pelas etapas
            a.save(update_fields=['situacao', 'atualizado_em'])
        a.atualizar_situacao()
    return n


@transaction.atomic
def desfazer_desligado(colaborador) -> int:
    """Reativado: volta para pendente só o que ``marcar_desligado`` mexeu."""
    n = 0
    for a in Acompanhamento.objects.filter(colaborador=colaborador, situacao=Acompanhamento.DESLIGADO):
        for e in a.etapas.filter(situacao=Etapa.DESLIGADO, observacao__contains=MARCA_DESLIGADO):
            linhas = [l for l in e.observacao.splitlines() if MARCA_DESLIGADO not in l]
            e.situacao = Etapa.PENDENTE
            e.observacao = '\n'.join(linhas).strip()
            e.save(update_fields=['situacao', 'observacao'])
            n += 1
        a.atualizar_situacao()
    return n


# ── Programa Jovem Aprendiz (07/12/2026) ─────────────────────────────────────
# Mesma ideia: contrato "Jovem Aprendiz" entra sozinho no programa, em EVENTO (criado,
# reativado, ou o contrato passou a ser de aprendiz) — retirado pelo RH não volta numa
# edição comum. Inativado no cadastro sai do programa (ativo=False); reativado volta.

def eh_aprendiz(colaborador) -> bool:
    return 'APRENDIZ' in chave_nome(colaborador.tipocontrato or '')


@transaction.atomic
def garantir_participante(colaborador) -> tuple[ParticipanteJovemAprendiz | None, str]:
    """(participante, 'criado' | 'ligado' | 'reativado' | 'existe' | 'fora')."""
    if not (colaborador.situacao and eh_aprendiz(colaborador)):
        return None, 'fora'
    p = ParticipanteJovemAprendiz.objects.filter(colaborador=colaborador).order_by('-id').first()
    if p:
        if p.ativo:
            return p, 'existe'
        p.ativo = True
        p.save(update_fields=['ativo', 'atualizado_em'])
        return p, 'reativado'
    dados = _dados(colaborador)
    chave = chave_nome(colaborador.nome)
    for solto in ParticipanteJovemAprendiz.objects.filter(colaborador=None):
        if chave_nome(solto.nome) == chave:
            solto.colaborador, solto.ativo = colaborador, True
            solto.save(update_fields=['colaborador', 'ativo', 'atualizado_em'])
            return solto, 'ligado'
    p = ParticipanteJovemAprendiz.objects.create(colaborador=colaborador, nome=dados['nome'], setor=dados['setor'],
                                                 data_inicio=dados['data_admissao'])
    return p, 'criado'


def sair_do_programa(colaborador) -> int:
    return ParticipanteJovemAprendiz.objects.filter(colaborador=colaborador, ativo=True).update(ativo=False)


def pendencias_participantes(apenas_ativos: bool = True) -> list[dict]:
    """Cada jovem do programa com a última avaliação do instrutor, a última autoavaliação
    e o link de autoavaliação em aberto (se houver)."""
    qs = ParticipanteJovemAprendiz.objects.all()
    if apenas_ativos:
        qs = qs.filter(ativo=True)
    participantes = list(qs)
    ids = [p.colaborador_id for p in participantes if p.colaborador_id]
    chaves = {chave_nome(p.nome) for p in participantes}

    def chave_av(colab_id, nome):
        return ('c', colab_id) if colab_id else ('n', chave_nome(nome))

    ultima: dict[tuple, dict] = {}
    avs = AvaliacaoJovemAprendiz.objects.filter(Q(colaborador_id__in=ids) | Q(colaborador=None)).order_by('data', 'id')
    for a in avs:
        if not a.colaborador_id and chave_nome(a.nome) not in chaves:
            continue
        for k in {chave_av(a.colaborador_id, a.nome), ('n', chave_nome(a.nome))}:
            ultima.setdefault(k, {})[a.tipo] = {'id': a.id, 'data': a.data.isoformat()}
    links: dict[tuple, dict] = {}
    agora = timezone.now()
    for c in ConviteAutoavaliacao.objects.filter(respondido_em=None, cancelado=False, expira_em__gt=agora).order_by('criado_em'):
        for k in {chave_av(c.colaborador_id, c.nome), ('n', chave_nome(c.nome))}:
            links[k] = {'id': c.id, 'expira_em': c.expira_em.isoformat()}

    saida = []
    for p in participantes:
        ks = [chave_av(p.colaborador_id, p.nome), ('n', chave_nome(p.nome))]
        av = next((ultima[k] for k in ks if k in ultima), {})
        link = next((links[k] for k in ks if k in links), None)
        saida.append({
            'id': p.id, 'colaborador': p.colaborador_id, 'nome': p.nome, 'setor': p.setor,
            'data_inicio': p.data_inicio.isoformat() if p.data_inicio else None,
            'ativo': p.ativo, 'origem': p.origem,
            'instrutor': av.get(AvaliacaoJovemAprendiz.INSTRUTOR),
            'auto': av.get(AvaliacaoJovemAprendiz.AUTO),
            'link_aberto': link,
        })
    return saida


def ao_salvar_colaborador(colaborador, antes: dict | None) -> None:
    """Chamado pelo post_save do Colaborador. ``antes`` = {situacao, data_admissao, tipocontrato}
    gravados (None = colaborador novo). Erro aqui não pode impedir o cadastro de salvar."""
    try:
        _jovem_aprendiz(colaborador, antes)
    except Exception:
        logger.exception('aprendizes: falha ao sincronizar o colaborador %s com o Programa Jovem Aprendiz', colaborador.pk)
    try:
        ativo = bool(colaborador.situacao)
        era_ativo = bool(antes and antes.get('situacao'))
        if antes and era_ativo and not ativo:
            marcar_desligado(colaborador)
            return
        if not ativo:
            return
        if antes and not era_ativo:
            desfazer_desligado(colaborador)
        if antes is None or not era_ativo or antes.get('data_admissao') != colaborador.data_admissao:
            garantir_acompanhamento(colaborador)
    except Exception:
        logger.exception('aprendizes: falha ao sincronizar o colaborador %s com o acompanhamento', colaborador.pk)


def _jovem_aprendiz(colaborador, antes: dict | None) -> None:
    ativo = bool(colaborador.situacao)
    era_ativo = bool(antes and antes.get('situacao'))
    if antes and era_ativo and not ativo:
        sair_do_programa(colaborador)
        return
    if not ativo or not eh_aprendiz(colaborador):
        return
    era_aprendiz = bool(antes) and 'APRENDIZ' in chave_nome(antes.get('tipocontrato') or '')
    if antes is None or not era_ativo or not era_aprendiz:
        garantir_participante(colaborador)


def resumo_por_colaborador() -> dict[int, dict]:
    """{colaborador_id: resumo do acompanhamento mais recente} para a tela de colaboradores."""
    res: dict[int, dict] = {}
    qs = (Acompanhamento.objects.exclude(colaborador=None).prefetch_related('etapas')
          .order_by('colaborador_id', '-data_admissao', '-id'))
    for a in qs:
        if a.colaborador_id in res:
            continue
        pendentes = sorted((e for e in a.etapas.all() if e.situacao == Etapa.PENDENTE), key=lambda e: e.vencimento)
        prox = pendentes[0] if pendentes else None
        res[a.colaborador_id] = {
            'id': a.id,
            'situacao': a.situacao,
            'situacao_rotulo': a.get_situacao_display(),
            'proxima': ({'tipo': prox.tipo, 'tipo_rotulo': prox.get_tipo_display(),
                         'vencimento': prox.vencimento.isoformat()} if prox else None),
        }
    return res

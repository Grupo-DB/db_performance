"""
Mural da Manutenção Pesada (16/12/2026).

Acesso: ver = Admin, Master, ManutencaoPesada, ManutencaoPesadaMural, ManutencaoPainel;
editar (situação e vínculos) = Admin, Master, ManutencaoPesada. Grupos criados na migration 0002.
"""
import io
from datetime import date, datetime, timedelta

from django.core.files.base import ContentFile
from django.db import transaction
from django.http import FileResponse, Http404
from PIL import Image, ImageOps, UnidentifiedImageError
from django.utils import timezone
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from . import erp, regras
from .models import (GRAVIDADES, OPERANDO, PARADO, PRIVADO, SISTEMAS, SITUACOES, FotoEquipamento, HistoricoSituacao,
                     ProblemaEquipamento, SituacaoEquipamento, VinculoOS)

GRUPOS_VER = ('Admin', 'Master', 'ManutencaoPesada', 'ManutencaoPesadaMural', 'ManutencaoPainel')
GRUPOS_EDITAR = ('Admin', 'Master', 'ManutencaoPesada')
NOMES = dict(SITUACOES)
NOMES_GRAVIDADE = dict(GRAVIDADES)
PESO_GRAVIDADE = {'CRITICO': 4, 'ALTO': 3, 'MEDIO': 2, 'BAIXO': 1}


def _no_grupo(user, grupos) -> bool:
    return bool(user and user.is_authenticated and (user.is_superuser or user.groups.filter(name__in=grupos).exists()))


class PodeVer(BasePermission):
    message = 'Manutenção Pesada: peça acesso ao grupo ManutencaoPesada.'

    def has_permission(self, request, view):
        if not _no_grupo(request.user, GRUPOS_VER):
            return False
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            self.message = 'Só o grupo ManutencaoPesada altera o mural.'
            return _no_grupo(request.user, GRUPOS_EDITAR)
        return True


def _usuario(u):
    if not u:
        return None
    return {'id': u.id, 'nome': (u.get_full_name() or u.username)}


def _situacao_dict(s: SituacaoEquipamento | None) -> dict:
    if not s:
        return {'situacao': OPERANDO, 'situacao_nome': NOMES[OPERANDO], 'problema': '', 'previsao_retorno': None,
                'desde': None, 'atualizado_em': None, 'atualizado_por': None}
    return {'situacao': s.situacao, 'situacao_nome': NOMES[s.situacao], 'problema': s.problema,
            'previsao_retorno': s.previsao_retorno, 'desde': s.desde, 'atualizado_em': s.atualizado_em,
            'atualizado_por': _usuario(s.atualizado_por)}


def _resumo_os(o: dict | None, numero: int) -> dict:
    if not o:
        return {'os': numero, 'situacao': None, 'situacao_nome': 'Não encontrada no SGA'}
    return {k: o.get(k) for k in ('os', 'situacao', 'situacao_nome', 'descricao', 'titulo', 'tipo', 'tipo_nome',
                                  'classe_nome', 'solicitada_em', 'aberta_em', 'programada_para', 'fim_em',
                                  'responsavel', 'dias', 'prioridade')}


def _problema_dict(p: ProblemaEquipamento) -> dict:
    return {'id': p.id, 'titulo': p.titulo, 'detalhe': p.detalhe, 'sistema': p.sistema, 'gravidade': p.gravidade,
            'gravidade_nome': NOMES_GRAVIDADE.get(p.gravidade, p.gravidade), 'identificado_em': p.identificado_em,
            'resolvido_em': p.resolvido_em, 'resolvido_por': _usuario(p.resolvido_por), 'criado_em': p.criado_em,
            'criado_por': _usuario(p.criado_por)}


def _seguro(func, padrao):
    """Dado de apoio (horímetro, preventiva, oficina) não derruba a tela se o SGA falhar."""
    try:
        return func()
    except erp.ErpIndisponivel:
        return padrao


def _horimetros() -> dict[int, dict]:
    from combustivel.lubrificacao import horimetros
    return horimetros(erp.leituras_diesel(60))


def _preventivas_por_equipamento(codigos: set[int]) -> dict[int, list[dict]]:
    from manutencaoOS import erp as os_erp
    por: dict[int, list[dict]] = {}
    for i in os_erp.pendentes_preventivas()['itens']:
        if i['equipamento'] in codigos:
            por.setdefault(i['equipamento'], []).append(
                {k: i[k] for k in ('plano', 'plano_nome', 'por', 'periodo', 'resta', 'vencida', 'proxima_data',
                                   'atraso_dias', 'ultima_em', 'ultima_os', 'os_ativa')})
    for lst in por.values():
        lst.sort(key=lambda p: (not p['vencida'], p['resta'] if p['por'] == 'horas' else 1e9))
    return por


def _proxima(planos: list[dict]) -> dict | None:
    """A preventiva mais próxima por horas (a que o painel mostra)."""
    horas = [p for p in planos if p['por'] == 'horas']
    return horas[0] if horas else (planos[0] if planos else None)


def _fotos(codigos: set[int]) -> dict[int, dict]:
    """Que foto cada equipamento tem: a do Manager vence a do SGA. ``v`` muda quando a foto muda (cache do navegador)."""
    out = {f.equipamento: {'origem': 'manager', 'v': int(f.enviada_em.timestamp())}
           for f in FotoEquipamento.objects.filter(equipamento__in=codigos)}
    for c in _seguro(erp.com_foto_sga, set()):
        if c in codigos and c not in out:
            out[c] = {'origem': 'sga', 'v': 0}
    return out


def _dias_desde(iso: str | None) -> int | None:
    return (date.today() - date.fromisoformat(iso[:10])).days if iso else None


class Base(APIView):
    permission_classes = [PodeVer]

    def handle_exception(self, exc):
        if isinstance(exc, erp.ErpIndisponivel):
            return Response({'detail': f'O SGA não respondeu agora. Tente de novo em instantes. ({exc})'}, status=503)
        return super().handle_exception(exc)

    def _equipamento(self, cod: int) -> dict | None:
        return next((e for e in erp.equipamentos() if e['cod'] == cod), None)


def _assinatura_os() -> str:
    """Quais equipamentos estão parados por OS aberta (cache de 2 min do painel de OS): a TV troca quando
    uma OS abre ou fecha no SGA."""
    eqs = {e['cod'] for e in erp.equipamentos()}
    agora = datetime.now()
    pares = sorted((cod, (regras.os_que_para(l, agora) or {}).get('os')) for cod, l in erp.ativas_por_equipamento(eqs).items())
    return ','.join(f'{c}:{o}' for c, o in pares if o)


class VersaoMuralView(APIView):
    """17/12/2026: assinatura barata do que é marcado no Manager (situação, problemas, OS ligadas, fotos).
    O modo TV pergunta a cada 10 s e recarrega o mural na hora quando muda. Não toca o SGA."""
    permission_classes = [PodeVer]

    def get(self, request):
        from django.db.models import Count, Max, Q
        partes = [
            SituacaoEquipamento.objects.aggregate(n=Count('id'), m=Max('atualizado_em')),
            HistoricoSituacao.objects.aggregate(n=Count('id'), m=Max('id')),
            ProblemaEquipamento.objects.aggregate(n=Count('id'), m=Max('id'), r=Max('resolvido_em'),
                                                  a=Count('id', filter=Q(resolvido_em__isnull=True))),
            VinculoOS.objects.aggregate(n=Count('id'), m=Max('id')),
            FotoEquipamento.objects.aggregate(n=Count('id'), m=Max('enviada_em')),
            {'os': _seguro(_assinatura_os, '')},
        ]
        return Response({'versao': '|'.join(str(sorted(p.items())) for p in partes)})


class MuralView(Base):
    def get(self, request):
        equipamentos = erp.equipamentos()
        codigos = {e['cod'] for e in equipamentos}
        situacoes = {s.equipamento: s for s in SituacaoEquipamento.objects.filter(equipamento__in=codigos)
                     .select_related('atualizado_por')}
        vinculos: dict[int, list[int]] = {}
        for v in VinculoOS.objects.filter(equipamento__in=codigos):
            vinculos.setdefault(v.equipamento, []).append(v.os)
        ativas = erp.ativas_por_equipamento(codigos)
        resumo_os = erp.por_numeros([n for lst in vinculos.values() for n in lst])
        problemas: dict[int, list[ProblemaEquipamento]] = {}
        for p in ProblemaEquipamento.objects.filter(equipamento__in=codigos, resolvido_em__isnull=True):
            problemas.setdefault(p.equipamento, []).append(p)
        probl_sga = _seguro(erp.problemas_sga, {})
        horimetros = _seguro(_horimetros, {})
        oficina = _seguro(lambda: erp.ultima_oficina(codigos), {})
        preventivas = _seguro(lambda: _preventivas_por_equipamento(codigos), {})
        fotos = _fotos(codigos)

        out, contagem = [], {k: 0 for k, _ in SITUACOES}
        agora_os = datetime.now()
        for e in equipamentos:
            s = situacoes.get(e['cod'])
            ats = ativas.get(e['cod'], [])
            sit = regras.aplicar_os(_situacao_dict(s), regras.os_que_para(ats, agora_os), NOMES[PARADO])
            contagem[sit['situacao']] += 1
            vinc = [_resumo_os(resumo_os.get(n), n) for n in vinculos.get(e['cod'], [])]
            out.append({
                **e, **sit,
                'os_ativas': len(ats),
                # 17/12/2026: as próprias OS abertas (o modo TV mostra o número no ladrilho de quem está operando)
                'os_abertas': [_resumo_os(o, o['os']) for o in sorted(ats, key=lambda o: o['os'], reverse=True)[:5]],
                'corretivas_ativas': sum(1 for o in ats if o['tipo'] in ('C', 'R')),
                'vinculadas': vinc,
                'vinculadas_resolvidas': sit['situacao'] != OPERANDO and regras.vinculadas_resolvidas(vinc),
                'sugestao': regras.sugestao_relevante(regras.sugestao(ats), sit['situacao']),
                'problemas_abertos': [{'titulo': p.titulo, 'gravidade': p.gravidade, 'sistema': p.sistema}
                                      for p in sorted(problemas.get(e['cod'], []), key=lambda p: -PESO_GRAVIDADE[p.gravidade])],
                # 18/12/2026: defeitos lançados nas OS corretivas abertas do SGA (só os ainda não feitos)
                'problemas_sga': [{'titulo': p['titulo'], 'os': p['os'], 'classe': p['classe']}
                                  for p in probl_sga.get(e['cod'], []) if not p['feito']],
                'horimetro': (horimetros.get(e['cod']) or {}).get('horimetro'),
                'ultima_oficina': oficina.get(e['cod']),
                'dias_sem_oficina': _dias_desde(oficina.get(e['cod'])),
                'proxima_preventiva': _proxima(preventivas.get(e['cod'], [])),
                'foto': fotos.get(e['cod']),
            })
        return Response({'equipamentos': out, 'resumo': contagem, 'total': len(out),
                         'pode_editar': _no_grupo(request.user, GRUPOS_EDITAR), 'gerado_em': timezone.now()})


class EquipamentoView(Base):
    def get(self, request, cod: int):
        e = self._equipamento(cod)
        if not e:
            return Response({'detail': 'Equipamento não encontrado (ou não é VEC / está inativo no SGA).'}, status=404)
        s = SituacaoEquipamento.objects.select_related('atualizado_por').filter(equipamento=cod).first()
        vinculos = list(VinculoOS.objects.filter(equipamento=cod).select_related('criado_por'))
        ativas = erp.ativas_por_equipamento({cod}).get(cod, [])
        resumo = erp.por_numeros([v.os for v in vinculos])
        vinculadas = [{**_resumo_os(resumo.get(v.os), v.os), 'vinculo_id': v.id, 'observacao': v.observacao,
                       'vinculada_em': v.criado_em, 'vinculada_por': _usuario(v.criado_por)} for v in vinculos]
        ligadas = {v.os for v in vinculos}
        recentes = [_resumo_os(o, o['os']) for o in erp.recentes(cod) if o['situacao'] in (4, 5)][:15]
        historico = [{'situacao': h.situacao, 'situacao_nome': NOMES[h.situacao], 'problema': h.problema,
                      'previsao_retorno': h.previsao_retorno, 'evento': h.evento, 'em': h.em,
                      'usuario': _usuario(h.usuario)}
                     for h in HistoricoSituacao.objects.filter(equipamento=cod).select_related('usuario')[:40]]
        sit = regras.aplicar_os(_situacao_dict(s), regras.os_que_para(ativas, datetime.now()), NOMES[PARADO])
        hoje = date.today()
        leituras = _seguro(lambda: erp.leituras_diesel(60), [])
        from combustivel.lubrificacao import horimetros
        hr = horimetros([l for l in leituras if l.get('equipamento') == cod]).get(cod)
        agora = timezone.now()
        hist_disp = list(HistoricoSituacao.objects.filter(equipamento=cod, em__gte=agora - timedelta(days=400))
                         .values_list('em', 'situacao'))
        oficina = _seguro(lambda: erp.ultima_oficina({cod}), {}).get(cod)
        problemas = ProblemaEquipamento.objects.filter(equipamento=cod).select_related('criado_por', 'resolvido_por')
        problemas = [p for p in problemas if not p.resolvido_em or p.resolvido_em >= agora - timedelta(days=90)]
        return Response({
            **e, **sit,
            'foto': _fotos({cod}).get(cod),
            'problemas': [_problema_dict(p) for p in problemas],
            'problemas_sga': _seguro(erp.problemas_sga, {}).get(cod, []),
            'compras': _seguro(lambda: erp.compras(cod), None),
            'diesel': regras.diesel(leituras, cod, hoje) if leituras else None,
            'horimetro': hr,
            'preventivas': _seguro(lambda: _preventivas_por_equipamento({cod}), {}).get(cod, []),
            'ultima_oficina': oficina,
            'dias_sem_oficina': _dias_desde(oficina),
            'disponibilidade': regras.disponibilidade(hist_disp, agora),
            'vinculadas': vinculadas,
            'vinculadas_resolvidas': sit['situacao'] != OPERANDO and regras.vinculadas_resolvidas(vinculadas),
            'ativas': [{**_resumo_os(o, o['os']), 'vinculada': o['os'] in ligadas} for o in ativas],
            'recentes': recentes,
            'historico': historico,
            'sugestao': regras.sugestao_relevante(regras.sugestao(ativas), sit['situacao']),
            'pode_editar': _no_grupo(request.user, GRUPOS_EDITAR),
        })


class SituacaoView(Base):
    def put(self, request, cod: int):
        e = self._equipamento(cod)
        if not e:
            return Response({'detail': 'Equipamento não encontrado.'}, status=404)
        situacao = str(request.data.get('situacao') or '').upper()
        if situacao not in NOMES:
            return Response({'detail': 'Situação inválida.'}, status=400)
        problema = str(request.data.get('problema') or '').strip()
        abertos = ProblemaEquipamento.objects.filter(equipamento=cod, resolvido_em__isnull=True)
        if situacao != OPERANDO and not problema and not abertos.exists():
            return Response({'detail': 'Registre ao menos um problema do equipamento.'}, status=400)
        prev = request.data.get('previsao_retorno') or None
        try:
            prev = date.fromisoformat(str(prev)[:10]) if prev else None
        except ValueError:
            return Response({'detail': 'Previsão de retorno inválida.'}, status=400)
        if situacao == OPERANDO:
            prev = None
        with transaction.atomic():
            s, _ = SituacaoEquipamento.objects.select_for_update().get_or_create(
                equipamento=cod, defaults={'tag': e['tag']})
            mudou = s.situacao != situacao
            if mudou:
                s.desde = timezone.now()
            s.situacao, s.problema, s.previsao_retorno, s.tag = situacao, problema, prev, e['tag']
            s.atualizado_por = request.user
            s.save()
            evento = (f'Passou para {NOMES[situacao]}' if mudou else 'Atualizou o problema/previsão')
            if situacao == OPERANDO:
                # Liberado para operar: o que estava aberto foi resolvido.
                n = abertos.update(resolvido_em=timezone.now(), resolvido_por=request.user)
                if n:
                    evento += f' ({n} problema{"s" if n > 1 else ""} dado{"s" if n > 1 else ""} como resolvido{"s" if n > 1 else ""})'
            HistoricoSituacao.objects.create(equipamento=cod, situacao=situacao, problema=problema,
                                             previsao_retorno=prev, evento=evento, usuario=request.user)
        return Response(_situacao_dict(s))


class VinculosView(Base):
    def post(self, request, cod: int):
        e = self._equipamento(cod)
        if not e:
            return Response({'detail': 'Equipamento não encontrado.'}, status=404)
        try:
            numero = int(request.data.get('os'))
        except (TypeError, ValueError):
            return Response({'detail': 'Informe o número da OS.'}, status=400)
        if numero <= 0:
            return Response({'detail': 'Informe o número da OS.'}, status=400)
        if VinculoOS.objects.filter(equipamento=cod, os=numero).exists():
            return Response({'detail': f'A OS {numero} já está vinculada.'}, status=400)
        o = erp.por_numeros([numero]).get(numero)
        if not o:
            return Response({'detail': f'OS {numero} não encontrada no SGA.'}, status=404)
        obs = str(request.data.get('observacao') or '').strip()[:300]
        v = VinculoOS.objects.create(equipamento=cod, os=numero, observacao=obs, criado_por=request.user)
        s = SituacaoEquipamento.objects.filter(equipamento=cod).first()
        HistoricoSituacao.objects.create(equipamento=cod, situacao=s.situacao if s else OPERANDO,
                                         problema=s.problema if s else '', evento=f'Vinculou a OS {numero}',
                                         usuario=request.user)
        outro = o.get('equipamento') and o['equipamento'] != cod
        return Response({'vinculo_id': v.id, **_resumo_os(o, numero),
                         'aviso': f"A OS {numero} é do equipamento {o.get('tag')} no SGA." if outro else ''}, status=201)


class VinculoView(Base):
    def delete(self, request, cod: int, vid: int):
        v = VinculoOS.objects.filter(equipamento=cod, id=vid).first()
        if not v:
            return Response(status=404)
        s = SituacaoEquipamento.objects.filter(equipamento=cod).first()
        HistoricoSituacao.objects.create(equipamento=cod, situacao=s.situacao if s else OPERANDO,
                                         problema=s.problema if s else '', evento=f'Desvinculou a OS {v.os}',
                                         usuario=request.user)
        v.delete()
        return Response(status=204)


def _ler_problema(dados, parcial=False) -> tuple[dict, str | None]:
    out = {}
    if 'titulo' in dados or not parcial:
        titulo = str(dados.get('titulo') or '').strip()[:160]
        if not titulo:
            return {}, 'Informe o problema (título curto).'
        out['titulo'] = titulo
    if 'detalhe' in dados:
        out['detalhe'] = str(dados.get('detalhe') or '').strip()[:4000]
    if 'sistema' in dados:
        out['sistema'] = str(dados.get('sistema') or '').strip()[:40]
    if 'gravidade' in dados or not parcial:
        g = str(dados.get('gravidade') or 'MEDIO').upper()
        if g not in NOMES_GRAVIDADE:
            return {}, 'Gravidade inválida.'
        out['gravidade'] = g
    if dados.get('identificado_em'):
        try:
            out['identificado_em'] = date.fromisoformat(str(dados['identificado_em'])[:10])
        except ValueError:
            return {}, 'Data inválida.'
    return out, None


def _registrar(cod: int, evento: str, user):
    s = SituacaoEquipamento.objects.filter(equipamento=cod).first()
    HistoricoSituacao.objects.create(equipamento=cod, situacao=s.situacao if s else OPERANDO,
                                     problema=s.problema if s else '', evento=evento[:200], usuario=user)


class ProblemasView(Base):
    def get(self, request, cod: int):
        return Response({'sistemas': SISTEMAS, 'gravidades': [{'valor': k, 'nome': v} for k, v in GRAVIDADES]})

    def post(self, request, cod: int):
        e = self._equipamento(cod)
        if not e:
            return Response({'detail': 'Equipamento não encontrado.'}, status=404)
        dados, erro = _ler_problema(request.data)
        if erro:
            return Response({'detail': erro}, status=400)
        p = ProblemaEquipamento.objects.create(equipamento=cod, criado_por=request.user, **dados)
        _registrar(cod, f'Problema: {p.titulo} ({NOMES_GRAVIDADE[p.gravidade]})', request.user)
        return Response(_problema_dict(p), status=201)


class ProblemaView(Base):
    def patch(self, request, cod: int, pid: int):
        p = ProblemaEquipamento.objects.filter(equipamento=cod, id=pid).first()
        if not p:
            return Response(status=404)
        acao = request.data.get('acao')
        if acao == 'resolver':
            if not p.resolvido_em:
                p.resolvido_em, p.resolvido_por = timezone.now(), request.user
                p.save(update_fields=['resolvido_em', 'resolvido_por'])
                _registrar(cod, f'Resolvido: {p.titulo}', request.user)
        elif acao == 'reabrir':
            if p.resolvido_em:
                p.resolvido_em, p.resolvido_por = None, None
                p.save(update_fields=['resolvido_em', 'resolvido_por'])
                _registrar(cod, f'Reaberto: {p.titulo}', request.user)
        else:
            dados, erro = _ler_problema(request.data, parcial=True)
            if erro:
                return Response({'detail': erro}, status=400)
            for k, v in dados.items():
                setattr(p, k, v)
            p.save()
        return Response(_problema_dict(p))

    def delete(self, request, cod: int, pid: int):
        p = ProblemaEquipamento.objects.filter(equipamento=cod, id=pid).first()
        if not p:
            return Response(status=404)
        _registrar(cod, f'Apagou o problema: {p.titulo}', request.user)
        p.delete()
        return Response(status=204)


class FotoView(Base):
    """GET: a foto (Manager, senão a do SGA convertida e guardada por 7 dias); ``?tam=p`` miniatura.
    POST (campo ``foto``): envia pelo Manager. DELETE: apaga a do Manager (volta a do SGA, se houver)."""
    LADOS = {'p': 200, 'g': 900}
    VALIDADE_SGA = timedelta(days=7)

    @staticmethod
    def _jpeg(bruta: bytes, lado: int) -> bytes:
        img = Image.open(io.BytesIO(bruta))
        img = ImageOps.exif_transpose(img).convert('RGB')
        img.thumbnail((lado, lado))
        saida = io.BytesIO()
        img.save(saida, 'JPEG', quality=82, optimize=True)
        return saida.getvalue()

    @staticmethod
    def _resposta(arq):
        resp = FileResponse(arq, content_type='image/jpeg')
        resp['Cache-Control'] = 'private, max-age=86400'
        resp['X-Content-Type-Options'] = 'nosniff'
        return resp

    def get(self, request, cod: int):
        tam = 'p' if request.query_params.get('tam') == 'p' else 'g'
        lado = self.LADOS[tam]
        f = FotoEquipamento.objects.filter(equipamento=cod).first()
        if f:
            nome = f'cache/m{cod}_{int(f.enviada_em.timestamp())}_{tam}.jpg'
            if not PRIVADO.exists(nome):
                with f.foto.open('rb') as arq:
                    PRIVADO.save(nome, ContentFile(self._jpeg(arq.read(), lado)))
            return self._resposta(PRIVADO.open(nome, 'rb'))
        nome = f'cache/s{cod}_{tam}.jpg'
        try:
            novo = not PRIVADO.exists(nome) or timezone.now() - PRIVADO.get_modified_time(nome) > self.VALIDADE_SGA
        except OSError:
            novo = True
        if novo:
            try:
                bruta = erp.foto_sga(cod)
            except erp.ErpIndisponivel:
                bruta = None
                if not PRIVADO.exists(nome):
                    return Response({'detail': 'SGA indisponível.'}, status=503)
            if bruta is None and not PRIVADO.exists(nome):
                raise Http404
            if bruta is not None:
                try:
                    jpeg = self._jpeg(bruta, lado)
                except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                    raise Http404
                if PRIVADO.exists(nome):
                    PRIVADO.delete(nome)
                PRIVADO.save(nome, ContentFile(jpeg))
        return self._resposta(PRIVADO.open(nome, 'rb'))

    def post(self, request, cod: int):
        from combustivel.serializers import FotoSegura
        from rest_framework import serializers as drf
        if not self._equipamento(cod):
            return Response({'detail': 'Equipamento não encontrado.'}, status=404)
        arq = request.FILES.get('foto')
        if not arq:
            return Response({'detail': 'Escolha uma foto.'}, status=400)
        try:
            jpeg = FotoSegura().to_internal_value(arq)     # JPEG novo, sem metadados (GPS some)
        except drf.ValidationError as exc:
            return Response({'detail': ' '.join(str(m) for m in exc.detail)}, status=400)
        f = FotoEquipamento.objects.filter(equipamento=cod).first()
        antiga = f.foto.name if f else None
        if not f:
            f = FotoEquipamento(equipamento=cod)
        f.enviada_por = request.user
        f.foto.save('foto.jpg', jpeg, save=False)
        f.save()
        if antiga and antiga != f.foto.name:
            PRIVADO.delete(antiga)
        _registrar(cod, 'Trocou a foto do equipamento', request.user)
        return Response({'origem': 'manager', 'v': int(f.enviada_em.timestamp())}, status=201)

    def delete(self, request, cod: int):
        f = FotoEquipamento.objects.filter(equipamento=cod).first()
        if not f:
            return Response(status=404)
        f.foto.delete(save=False)
        f.delete()
        _registrar(cod, 'Removeu a foto enviada pelo Manager', request.user)
        return Response(_fotos({cod}).get(cod) or {'origem': None})


class OrdemView(Base):
    def get(self, request, numero: int):
        d = erp.detalhe_os(numero)
        if d is None:
            return Response({'detail': f'OS {numero} não encontrada no SGA.'}, status=404)
        return Response(d)

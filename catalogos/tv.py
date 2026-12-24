"""24/12/2026 — Modo TV do Suprimentos: painéis salvos no servidor (a TV só abre o link).

Ver/abrir: qualquer grupo do Suprimentos (GRUPOS_ALMOXARIFADO). Criar, editar, apagar: quem altera o
almoxarifado (GRUPOS_ALMOXARIFADO_EDITAR). Os dados de cada bloco vêm dos endpoints de cada tela, com
a permissão de quem está logado na TV.
"""
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .models import PainelTv
from .views import GRUPOS_ALMOXARIFADO_EDITAR, _almox_acesso

MAX_CONFIG = 200_000   # caracteres do JSON (um painel normal tem poucos KB)


def _pode_editar(user) -> bool:
    return bool(user.is_superuser or user.groups.filter(name__in=GRUPOS_ALMOXARIFADO_EDITAR).exists())


def _nome_usuario(u):
    if not u:
        return None
    return (u.get_full_name() or u.username).strip()


def _dict(p: PainelTv, completo=True) -> dict:
    d = {
        'id': p.id, 'nome': p.nome,
        'telas': len((p.config or {}).get('telas') or []),
        'criado_por': _nome_usuario(p.criado_por), 'atualizado_por': _nome_usuario(p.atualizado_por),
        'criado_em': p.criado_em, 'atualizado_em': p.atualizado_em,
    }
    if completo:
        d['config'] = p.config
    return d


def _validar(dados):
    nome = str(dados.get('nome') or '').strip()[:80]
    config = dados.get('config')
    if not nome:
        return None, None, 'Dê um nome ao painel.'
    if not isinstance(config, dict) or not isinstance(config.get('telas'), list):
        return None, None, 'Configuração inválida.'
    import json
    if len(json.dumps(config)) > MAX_CONFIG:
        return None, None, 'Painel grande demais.'
    return nome, config, None


@api_view(['GET', 'POST'])
def paineis_tv(request):
    erro = _almox_acesso(request)
    if erro:
        return erro
    if request.method == 'GET':
        qs = PainelTv.objects.select_related('criado_por', 'atualizado_por')
        return Response({'paineis': [_dict(p, completo=False) for p in qs], 'pode_editar': _pode_editar(request.user)})
    if not _pode_editar(request.user):
        return Response({'erro': 'Sem permissão para criar painel de TV.'}, status=status.HTTP_403_FORBIDDEN)
    nome, config, msg = _validar(request.data)
    if msg:
        return Response({'erro': msg}, status=status.HTTP_400_BAD_REQUEST)
    p = PainelTv.objects.create(nome=nome, config=config, criado_por=request.user, atualizado_por=request.user)
    return Response({**_dict(p), 'pode_editar': True}, status=status.HTTP_201_CREATED)


@api_view(['GET', 'PUT', 'DELETE'])
def painel_tv(request, pk):
    erro = _almox_acesso(request)
    if erro:
        return erro
    p = get_object_or_404(PainelTv.objects.select_related('criado_por', 'atualizado_por'), pk=pk)
    pode = _pode_editar(request.user)
    if request.method == 'GET':
        return Response({**_dict(p), 'pode_editar': pode})
    if not pode:
        return Response({'erro': 'Sem permissão para alterar painel de TV.'}, status=status.HTTP_403_FORBIDDEN)
    if request.method == 'DELETE':
        p.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    nome, config, msg = _validar(request.data)
    if msg:
        return Response({'erro': msg}, status=status.HTTP_400_BAD_REQUEST)
    p.nome, p.config, p.atualizado_por = nome, config, request.user
    p.save()
    return Response({**_dict(p), 'pode_editar': True})

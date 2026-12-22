from django.db.models import Prefetch
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from avaliacoes.management.models import Colaborador

from .importacao import importar
from .models import Ativo, AtribuicaoLicenca, ContaLicenca, HistoricoResponsavel, Manutencao, TratamentoDados
from .permissions import IsGestaoTI, IsProtecaoDados
from .regras import recalcular_preventiva, resumo
from .serializers import (
    AtivoSerializer, AtribuicaoLicencaSerializer, ContaLicencaSerializer, HistoricoResponsavelSerializer,
    ManutencaoSerializer, TratamentoDadosSerializer,
)


class AtivoViewSet(viewsets.ModelViewSet):
    permission_classes = [IsGestaoTI]
    serializer_class = AtivoSerializer

    def get_queryset(self):
        qs = Ativo.objects.select_related('colaborador', 'alterado_por').prefetch_related(
            Prefetch('licencas', queryset=AtribuicaoLicenca.objects.select_related('conta')))
        tipo = self.request.query_params.get('tipo')
        if tipo:
            qs = qs.filter(tipo__in=tipo.split(','))
        return qs

    def perform_create(self, serializer):
        serializer.save(alterado_por=self.request.user)

    def perform_update(self, serializer):
        antes = self.get_object()
        nome_antes, setor_antes = antes.responsavel_nome, antes.setor
        obj = serializer.save(alterado_por=self.request.user)
        # Troca de responsável: o anterior vai para o histórico.
        if nome_antes and nome_antes.strip().lower() != (obj.responsavel_nome or '').strip().lower():
            HistoricoResponsavel.objects.create(ativo=obj, responsavel_nome=nome_antes, setor=setor_antes,
                                                observacao=f'Trocado por {obj.responsavel_nome or "ninguém"}')

    @action(detail=True, methods=['get'])
    def detalhe(self, request, pk=None):
        ativo = self.get_object()
        return Response({
            'manutencoes': ManutencaoSerializer(ativo.manutencoes.select_related('criado_por'), many=True).data,
            'historico': HistoricoResponsavelSerializer(ativo.historico.all(), many=True).data,
        })

    @action(detail=False, methods=['get'])
    def resumo(self, request):
        return Response(resumo())

    @action(detail=False, methods=['post'])
    def importar(self, request):
        return Response(importar(request.data or {}, request.user))

    @action(detail=False, methods=['get'])
    def colaboradores(self, request):
        """Colaboradores ativos para ligar ao equipamento."""
        dados = (Colaborador.objects.filter(situacao=True).select_related('setor')
                 .order_by('nome').values('id', 'nome', 'setor__nome', 'email'))
        return Response([{'id': c['id'], 'nome': c['nome'], 'setor': c['setor__nome'] or '', 'email': c['email'] or ''} for c in dados])


class ManutencaoViewSet(viewsets.ModelViewSet):
    permission_classes = [IsGestaoTI]
    serializer_class = ManutencaoSerializer

    def get_queryset(self):
        qs = Manutencao.objects.select_related('ativo', 'criado_por')
        if self.request.query_params.get('ativo'):
            qs = qs.filter(ativo_id=self.request.query_params['ativo'])
        return qs

    def perform_create(self, serializer):
        recalcular_preventiva(serializer.save(criado_por=self.request.user).ativo)

    def perform_update(self, serializer):
        recalcular_preventiva(serializer.save().ativo)

    def perform_destroy(self, instance):
        ativo = instance.ativo
        instance.delete()
        if not ativo.manutencoes.filter(tipo='PREVENTIVA').exists():
            ativo.ultima_preventiva = ativo.proxima_preventiva = None
            ativo.save(update_fields=['ultima_preventiva', 'proxima_preventiva'])
        else:
            recalcular_preventiva(ativo)


class HistoricoResponsavelViewSet(viewsets.ModelViewSet):
    permission_classes = [IsGestaoTI]
    serializer_class = HistoricoResponsavelSerializer
    queryset = HistoricoResponsavel.objects.all()
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']


class ContaLicencaViewSet(viewsets.ModelViewSet):
    permission_classes = [IsGestaoTI]
    serializer_class = ContaLicencaSerializer
    queryset = ContaLicenca.objects.prefetch_related(
        Prefetch('atribuicoes', queryset=AtribuicaoLicenca.objects.select_related('ativo')))


class AtribuicaoLicencaViewSet(viewsets.ModelViewSet):
    permission_classes = [IsGestaoTI]
    serializer_class = AtribuicaoLicencaSerializer
    queryset = AtribuicaoLicenca.objects.select_related('ativo', 'conta')


class TratamentoDadosViewSet(viewsets.ModelViewSet):
    permission_classes = [IsProtecaoDados]
    serializer_class = TratamentoDadosSerializer
    queryset = TratamentoDados.objects.all()

import io

from django.core.files.base import ContentFile
from django.db.models import Prefetch
from django.http import HttpResponse
from PIL import Image, ImageOps, UnidentifiedImageError
from rest_framework import serializers, status
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from avaliacoes.management.models import Colaborador, Filial

from .importacao import importar
from .models import Ativo, AtribuicaoLicenca, FotoAtivo, ContaLicenca, HistoricoResponsavel, Manutencao, TratamentoDados
from .permissions import IsGestaoTI, IsProtecaoDados
from .regras import recalcular_preventiva, resumo
from .serializers import (
    AtivoSerializer, AtribuicaoLicencaSerializer, FotoAtivoSerializer, ContaLicencaSerializer, HistoricoResponsavelSerializer,
    ManutencaoSerializer, TratamentoDadosSerializer,
)


class AtivoViewSet(viewsets.ModelViewSet):
    permission_classes = [IsGestaoTI]
    serializer_class = AtivoSerializer

    def get_queryset(self):
        qs = Ativo.objects.select_related('colaborador', 'alterado_por', 'filial').prefetch_related(
            Prefetch('licencas', queryset=AtribuicaoLicenca.objects.select_related('conta')),
            Prefetch('fotos', queryset=FotoAtivo.objects.only('id', 'ativo_id', 'ordem')))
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
                 .order_by('nome').values('id', 'nome', 'setor__nome', 'email', 'filial_id'))
        return Response([{'id': c['id'], 'nome': c['nome'], 'setor': c['setor__nome'] or '', 'email': c['email'] or '',
                          'filial': c['filial_id']} for c in dados])

    @action(detail=False, methods=['get'])
    def filiais(self, request):
        return Response([{'id': f.id, 'nome': f.nome} for f in Filial.objects.filter(ativa=True).order_by('nome')])

    @action(detail=False, methods=['post'])
    def lote(self, request):
        """Muda filial / setor / local de vários equipamentos de uma vez."""
        ids = [int(i) for i in request.data.get('ids') or [] if str(i).isdigit()]
        campos = {}
        if 'filial' in request.data:
            f = request.data.get('filial')
            campos['filial'] = Filial.objects.filter(pk=f).first() if f else None
        for c in ('setor', 'local'):
            if c in request.data:
                campos[c] = str(request.data.get(c) or '').strip()[:100 if c == 'local' else 80]
        if not ids or not campos:
            return Response({'detail': 'Escolha equipamentos e o que mudar.'}, status=status.HTTP_400_BAD_REQUEST)
        n = Ativo.objects.filter(pk__in=ids).update(alterado_por=request.user, **campos)
        return Response({'alterados': n})


FOTO_MAX_BYTES = 15 * 1024 * 1024


def _jpeg(img, lado):
    copia = img.copy()
    copia.thumbnail((lado, lado))
    saida = io.BytesIO()
    copia.save(saida, 'JPEG', quality=80, optimize=True)
    return saida.getvalue()


class FotoAtivoViewSet(viewsets.ModelViewSet):
    """Fotos: regravadas em JPEG sem EXIF (some o GPS da câmera) e com miniatura para a lista."""
    permission_classes = [IsGestaoTI]
    serializer_class = FotoAtivoSerializer
    http_method_names = ['get', 'post', 'patch', 'delete']

    def get_queryset(self):
        qs = FotoAtivo.objects.all()
        if self.request.query_params.get('ativo'):
            qs = qs.filter(ativo_id=self.request.query_params['ativo'])
        return qs

    def create(self, request, *args, **kwargs):
        arquivo = request.FILES.get('arquivo')
        ativo = Ativo.objects.filter(pk=request.data.get('ativo')).first()
        if not arquivo or not ativo:
            return Response({'detail': 'Envie a foto e o equipamento.'}, status=status.HTTP_400_BAD_REQUEST)
        if arquivo.size > FOTO_MAX_BYTES:
            return Response({'detail': 'Foto maior que 15 MB.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            img = Image.open(arquivo)
            if (img.format or '').upper() not in ('JPEG', 'PNG', 'WEBP', 'MPO', 'HEIF', 'HEIC'):
                raise serializers.ValidationError('Envie uma foto JPEG, PNG ou WebP.')
            if img.width * img.height > 80_000_000:
                raise serializers.ValidationError('Foto com resolução grande demais.')
            img = ImageOps.exif_transpose(img).convert('RGB')
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            return Response({'detail': 'O arquivo não é uma foto válida.'}, status=status.HTTP_400_BAD_REQUEST)
        ordem = (ativo.fotos.order_by('-ordem').values_list('ordem', flat=True).first() or 0) + 1
        foto = FotoAtivo(ativo=ativo, legenda=str(request.data.get('legenda') or '')[:120], ordem=ordem, criado_por=request.user)
        foto.arquivo.save('foto.jpg', ContentFile(_jpeg(img, 1600)), save=False)
        foto.miniatura.save('mini.jpg', ContentFile(_jpeg(img, 320)), save=False)
        foto.save()
        return Response(FotoAtivoSerializer(foto).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'])
    def arquivo(self, request, pk=None):
        foto = self.get_object()
        campo = foto.miniatura if request.query_params.get('tam') == 'mini' and foto.miniatura else foto.arquivo
        try:
            with campo.open('rb') as f:
                dados = f.read()
        except FileNotFoundError:
            return Response(status=status.HTTP_404_NOT_FOUND)
        resp = HttpResponse(dados, content_type='image/jpeg')
        resp['Cache-Control'] = 'private, max-age=86400'
        return resp

    @action(detail=True, methods=['post'])
    def capa(self, request, pk=None):
        """Põe a foto como capa (primeira da ordem)."""
        foto = self.get_object()
        outras = list(foto.ativo.fotos.exclude(pk=foto.pk))
        foto.ordem = 0
        foto.save(update_fields=['ordem'])
        for i, f in enumerate(outras, start=1):
            if f.ordem != i:
                f.ordem = i
                f.save(update_fields=['ordem'])
        return Response({'ok': True})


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

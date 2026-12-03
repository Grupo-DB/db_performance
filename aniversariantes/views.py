from collections import defaultdict
from datetime import date

from django.db import transaction
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from .models import TAMANHOS_CAMISETA, Evento, Homenageado
from .permissions import IsRHAniversariantes
from .regras import colaboradores_ativos, dados_colaborador, sugestoes
from .serializers import EventoSerializer, HomenageadoSerializer


def _data(texto):
    try:
        return date.fromisoformat(str(texto)[:10]) if texto else None
    except ValueError:
        return None


class EventoViewSet(viewsets.ModelViewSet):
    permission_classes = [IsRHAniversariantes]
    serializer_class = EventoSerializer
    queryset = Evento.objects.all()

    @action(detail=True, methods=['get'])
    def sugestoes(self, request, pk=None):
        """
        Colaboradores ativos que fazem aniversário de admissão no período (padrão: o do evento),
        com os anos que completam. Quem já está no evento não aparece. É só sugestão.
        """
        evento = self.get_object()
        inicio = _data(request.query_params.get('inicio')) or evento.periodo_inicio
        fim = _data(request.query_params.get('fim')) or evento.periodo_fim
        if not inicio or not fim or inicio > fim:
            return Response({'detail': 'Informe o período (início e fim).'}, status=status.HTTP_400_BAD_REQUEST)
        ja = evento.homenageados.exclude(colaborador__isnull=True).values_list('colaborador_id', flat=True)
        sem_admissao = colaboradores_ativos().filter(data_admissao__isnull=True).count()
        return Response({'inicio': inicio, 'fim': fim, 'sem_admissao': sem_admissao,
                         'sugestoes': sugestoes(inicio, fim, ja)})

    @action(detail=True, methods=['post'])
    def adicionar(self, request, pk=None):
        """Lança vários de uma vez: ``{itens: [{colaborador, anos}]}`` (vindos da sugestão)."""
        evento = self.get_object()
        itens = request.data.get('itens') or []
        ids = [i.get('colaborador') for i in itens if i.get('colaborador')]
        colaboradores = {c.id: c for c in colaboradores_ativos().filter(id__in=ids)}
        ja = set(evento.homenageados.filter(colaborador_id__in=ids).values_list('colaborador_id', flat=True))
        criados, ignorados = [], []
        with transaction.atomic():
            for item in itens:
                c = colaboradores.get(item.get('colaborador'))
                try:
                    anos = int(item.get('anos') or 0)
                except (TypeError, ValueError):
                    anos = 0
                if not c or c.id in ja or not 1 <= anos <= 70:
                    ignorados.append(item.get('colaborador'))
                    continue
                dados = dados_colaborador(c)
                dados['colaborador_id'] = dados.pop('colaborador')
                criados.append(Homenageado.objects.create(evento=evento, anos=anos, **dados))
                ja.add(c.id)
        return Response({'criados': len(criados), 'ignorados': len(ignorados),
                         'homenageados': HomenageadoSerializer(criados, many=True).data},
                        status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'])
    def resumo(self, request, pk=None):
        """Para o pedido: por ano comemorado, quantos, tamanhos das camisetas e o que falta pedir/entregar."""
        evento = self.get_object()
        grupos = defaultdict(lambda: {'quantidade': 0, 'tamanhos': defaultdict(int), 'sem_tamanho': 0,
                                      'brindes_a_pedir': 0, 'camisetas_a_pedir': 0, 'a_entregar': 0})
        lista = list(evento.homenageados.all())
        for h in lista:
            g = grupos[h.anos]
            g['quantidade'] += 1
            if h.tamanho_camiseta:
                g['tamanhos'][h.tamanho_camiseta] += 1
            else:
                g['sem_tamanho'] += 1
            g['brindes_a_pedir'] += not h.brinde_pedido
            g['camisetas_a_pedir'] += not h.camiseta_pedida
            g['a_entregar'] += not h.entregue
        por_anos = [{'anos': anos, **g, 'tamanhos': dict(g['tamanhos'])} for anos, g in sorted(grupos.items())]
        return Response({
            'tamanhos': TAMANHOS_CAMISETA,
            'por_anos': por_anos,
            'homenageados': len(lista),
            'brindes_a_pedir': sum(not h.brinde_pedido for h in lista),
            'camisetas_a_pedir': sum(not h.camiseta_pedida for h in lista),
            'sem_tamanho': sum(not h.tamanho_camiseta for h in lista),
            'a_entregar': sum(not h.entregue for h in lista),
        })

    @action(detail=False, methods=['get'])
    def colaboradores(self, request):
        """Busca de colaborador ativo para lançar à mão (nome, setor, cargo, admissão)."""
        q = (request.query_params.get('q') or '').strip()
        qs = colaboradores_ativos()
        if q:
            qs = qs.filter(nome__icontains=q)
        return Response([dados_colaborador(c) for c in qs[:20]])


class HomenageadoViewSet(viewsets.ModelViewSet):
    permission_classes = [IsRHAniversariantes]
    serializer_class = HomenageadoSerializer

    def get_queryset(self):
        qs = Homenageado.objects.all()
        evento = self.request.query_params.get('evento')
        return qs.filter(evento_id=evento) if evento else qs

    @action(detail=False, methods=['post'])
    def marcar(self, request):
        """Marca em lote: ``{ids: [...], campo: brinde_pedido|camiseta_pedida|entregue, valor: true}``."""
        campo = request.data.get('campo')
        if campo not in ('brinde_pedido', 'camiseta_pedida', 'entregue'):
            return Response({'detail': 'Campo inválido.'}, status=status.HTTP_400_BAD_REQUEST)
        ids = request.data.get('ids') or []
        n = Homenageado.objects.filter(id__in=ids).update(**{campo: bool(request.data.get('valor', True))})
        return Response({'atualizados': n})

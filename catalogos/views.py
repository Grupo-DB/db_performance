import base64
import re
import logging
import os
import threading
from email.mime.image import MIMEImage
from io import BytesIO

import django_filters
import pandas as pd
from sqlalchemy import create_engine, text

from rest_framework import viewsets, status
from rest_framework.decorators import action, api_view
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from django.contrib.auth.models import User
from django.conf import settings
from django.db.models import Count
from django.core.mail import EmailMultiAlternatives
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt
from django_filters.rest_framework import DjangoFilterBackend

from .models import (
    Fabricante, Equipamento, Veiculo, Secao, Item, Pedido, ItemPedido, AnexoPedido,
    ItemPedidoNaoCatalogado, PedidoNotificacao, CatalogoPDF, ItemErpCatalogo, EquipamentoCatalogo,
)
logger = logging.getLogger(__name__)

from .serializers import (
    FabricanteSerializer, EquipamentoSerializer,
    VeiculoListSerializer, VeiculoDetailSerializer, VeiculoCreateUpdateSerializer,
    SecaoSerializer, SecaoCreateUpdateSerializer,
    ItemListSerializer, ItemDetailSerializer, ItemCreateUpdateSerializer,
    PedidoListSerializer, PedidoDetailSerializer, PedidoCreateSerializer,
    PedidoUpdateStatusSerializer, PedidoNotificacaoSerializer,
    AnexoPedidoSerializer, ItemPedidoNaoCatalogadoSerializer,
    CatalogoPDFSerializer, ItemErpCatalogoSerializer,
    EquipamentoCatalogoSerializer,
)

# ---------------------------------------------------------------------------
# Configuração ERP
#usar este ip para o env local 45.6.118.50:65530
# ---------------------------------------------------------------------------
_ERP_CONN = (
    'mssql+pyodbc://DBCONSULTA:%21%40%23123qweQWE@172.10.27.51:1433/DB'
    '?driver=ODBC+Driver+17+for+SQL+Server'
)

_CONSULTA_PRODUTOS_SQL = text("""
    SELECT
        GALMCOD,
        GALMNOME,
        ESTQCOD,
        ESTQNOME,
        ESTQREF   REF,
        ESPSIGLA,
        MESTNOME  MARCA,
        COALESCE(QESTQESTOQUE, 0) ESTOQUE,
        COALESCE(QESTQCUSTO,   0) CUSTO,
        CASE WHEN QESTQLOC1 IS NOT NULL THEN QESTQLOC1 ELSE ESTQLOC1 END ALMOXARIFADO,
        CASE WHEN QESTQLOC2 IS NOT NULL THEN QESTQLOC2 ELSE ESTQLOC2 END PRATELEIRA,
        CASE WHEN QESTQLOC3 IS NOT NULL THEN QESTQLOC3 ELSE ESTQLOC3 END COLUNA,
        CASE WHEN QESTQLOC4 IS NOT NULL THEN QESTQLOC4 ELSE ESTQLOC4 END BOX
    FROM ESTOQUE
    JOIN ESPECIE           ON ESPCOD  = ESTQESP
    LEFT JOIN QUANTESTOQUE ON QESTQESTQ = ESTQCOD AND QESTQEMP = 1 AND QESTQFIL = 0
    JOIN GRUPOALMOXARIFADO ON GALMCOD   = ESTQGALM
    LEFT JOIN MARCAESTOQUE ON MESTCOD   = ESTQMEST
    WHERE ESTQGALM IN (
        SELECT G1.GALMCOD
        FROM GRUPOALMOXARIFADO G1
        LEFT JOIN GRUPOALMOXARIFADO G2 ON G2.GALMCOD = G1.GALMGALMPAI
        LEFT JOIN GRUPOALMOXARIFADO G3 ON G3.GALMCOD = G2.GALMGALMPAI
        LEFT JOIN GRUPOALMOXARIFADO G4 ON G4.GALMCOD = G3.GALMGALMPAI
        LEFT JOIN GRUPOALMOXARIFADO G5 ON G5.GALMCOD = G4.GALMGALMPAI
        LEFT JOIN GRUPOALMOXARIFADO G6 ON G6.GALMCOD = G5.GALMGALMPAI
        WHERE G1.GALMBLOQ <> 'S'
    )
    ORDER BY GALMNOME, GALMCOD, ESTQNOME, ESTQCOD
""")

_CONSULTA_IMAGEM_SQL = text("""
    SELECT ESTQFFOTO
    FROM ESTOQUEFOTO
    WHERE ESTQFESTQ = :cod_produto
""")


def _get_erp_engine():
    return create_engine(_ERP_CONN)


def _bmp_bytes_to_base64_png(image_data) -> str | None:
    """Converte dados BMP (bytes ou hex string '0x...') para PNG em base64."""
    try:
        from PIL import Image

        if isinstance(image_data, (bytes, bytearray)):
            raw = bytes(image_data)
        elif isinstance(image_data, str) and image_data.startswith('0x'):
            raw = bytes.fromhex(image_data[2:])
        else:
            return None

        img = Image.open(BytesIO(raw))
        buf = BytesIO()
        img.save(buf, format='PNG')
        return base64.b64encode(buf.getvalue()).decode('utf-8')
    except Exception:
        return None


def _df_to_records(df: pd.DataFrame) -> list:
    """Converte DataFrame para list de dicts serializáveis (NaN → None)."""
    return df.where(pd.notna(df), other=None).to_dict(orient='records')


# ---------------------------------------------------------------------------
# Views ERP
# ---------------------------------------------------------------------------

@csrf_exempt
@api_view(['GET', 'POST'])
def consultar_produtos(request):
    """
    Retorna a lista de produtos do ERP como JSON.
    Suporta filtro opcional por ?busca= (nome/referência).
    Inclui cod_catalogo e url do catálogo PDF se houver mapeamento cadastrado.
    """
    try:
        engine = _get_erp_engine()
        df = pd.read_sql(_CONSULTA_PRODUTOS_SQL, engine)
    except Exception as exc:
        return Response({'erro': f'Falha na consulta ao Minerion/SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)

    busca = (request.GET.get('busca') or request.data.get('busca', '')).strip()
    if busca:
        mask = (
            df['ESTQNOME'].str.contains(busca, case=False, na=False) |
            df['REF'].str.contains(busca, case=False, na=False)
        )
        df = df[mask]

    records = _df_to_records(df)

    # Enriquecer com mapeamento por MARCA do ERP — case-insensitive via upper() no Python
    # Carrega todos os mapeamentos (tabela pequena) e indexa por upper() para evitar mismatches
    mapeamentos_eq = {
        m.equipamento.upper(): m
        for m in EquipamentoCatalogo.objects.select_related('catalogo').all()
    }

    for record in records:
        marca = str(record.get('MARCA') or '')
        mapa = mapeamentos_eq.get(marca.upper())
        if mapa and mapa.catalogo:
            record['equipamento_nome'] = mapa.equipamento
            record['catalogo_id'] = mapa.catalogo.id
            record['catalogo_titulo'] = mapa.catalogo.titulo
            record['catalogo_arquivo'] = (
                request.build_absolute_uri(mapa.catalogo.arquivo.url)
                if mapa.catalogo.arquivo else None
            )
        else:
            record['equipamento_nome'] = marca
            record['catalogo_id'] = None
            record['catalogo_titulo'] = None
            record['catalogo_arquivo'] = None

    return Response(records)


@csrf_exempt
@api_view(['GET', 'POST'])
def consultar_imagem_produto(request):
    """
    Retorna a imagem do produto em base64 PNG.
    Parâmetro: cod_produto (GET query ou POST body).
    """
    cod_produto = request.GET.get('cod_produto') or request.data.get('cod_produto')
    if not cod_produto:
        return Response({'erro': "'cod_produto' é obrigatório."}, status=status.HTTP_400_BAD_REQUEST)

    try:
        engine = _get_erp_engine()
        df = pd.read_sql(_CONSULTA_IMAGEM_SQL, engine, params={'cod_produto': cod_produto})
    except Exception as exc:
        return Response({'erro': f'Falha na consulta ao Minerion/SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)

    if df.empty or df['ESTQFFOTO'].iloc[0] is None:
        return Response({'imagem': None})

    b64 = _bmp_bytes_to_base64_png(df['ESTQFFOTO'].iloc[0])
    if b64 is None:
        return Response({'imagem': None})

    return Response({'imagem': f'data:image/png;base64,{b64}'})


# ---------------------------------------------------------------------------
# ViewSets existentes
# ---------------------------------------------------------------------------

class FabricanteViewSet(viewsets.ModelViewSet):
    queryset = Fabricante.objects.all()
    serializer_class = FabricanteSerializer
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ['nome']
    ordering_fields = ['nome', 'created_at']


class EquipamentoViewSet(viewsets.ModelViewSet):
    queryset = Equipamento.objects.all()
    serializer_class = EquipamentoSerializer
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ['nome']
    ordering_fields = ['nome', 'created_at']
    ordering = ['nome']


class VeiculoViewSet(viewsets.ModelViewSet):
    queryset = Veiculo.objects.all()
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['fabricante', 'equipamento', 'ativo']
    search_fields = ['nome', 'modelo', 'descricao']
    ordering_fields = ['nome', 'modelo', 'created_at']
    ordering = ['nome']

    def get_serializer_class(self):
        if self.action == 'retrieve':
            return VeiculoDetailSerializer
        elif self.action in ['create', 'update', 'partial_update']:
            return VeiculoCreateUpdateSerializer
        return VeiculoListSerializer


class SecaoViewSet(viewsets.ModelViewSet):
    queryset = Secao.objects.all()
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['veiculo', 'ativo']
    search_fields = ['nome', 'descricao']
    ordering_fields = ['nome', 'created_at']
    ordering = ['nome']

    def get_serializer_class(self):
        if self.action in ['create', 'update', 'partial_update']:
            return SecaoCreateUpdateSerializer
        return SecaoSerializer


class ItemViewSet(viewsets.ModelViewSet):
    queryset = Item.objects.all()
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['veiculo', 'secao', 'ativo']
    search_fields = ['nome', 'apelido', 'descricao', 'cod_catalogo', 'cod_minerion', 'referencia']
    ordering_fields = ['nome', 'preco', 'created_at']
    ordering = ['nome']

    def get_serializer_class(self):
        if self.action == 'retrieve':
            return ItemDetailSerializer
        elif self.action in ['create', 'update', 'partial_update']:
            return ItemCreateUpdateSerializer
        return ItemListSerializer


# ---------------------------------------------------------------------------
# Notificações helpers
# ---------------------------------------------------------------------------

_STATUS_NOTIFICACAO = {
    'SOLICITADO':    ('CRIACAO',          'Pedido {ref} foi reenviado para análise.'),
    'ACEITO':        ('STATUS_RECEBIDO',  'Pedido {ref} foi aceito pelo setor de compras.'),
    'REJEITADO':     ('STATUS_REJEITADO', 'Pedido {ref} foi rejeitado.'),
    'COTACAO':       ('STATUS_COTACAO',   'Pedido {ref} está em cotação.'),
    'REALIZADO':     ('STATUS_REALIZADO', 'Pedido {ref} foi realizado.'),
    'EM_TRANSPORTE': ('STATUS_REALIZADO', 'Pedido {ref} está em transporte.'),
    'FINALIZADO':    ('STATUS_REALIZADO', 'Pedido {ref} foi finalizado.'),
}


def _notificar_usuario(pedido, tipo, mensagem):
    PedidoNotificacao.objects.create(
        pedido=pedido,
        usuario_notificado=pedido.usuario,
        tipo=tipo,
        mensagem=mensagem,
    )


def _notificar_compras(pedido, tipo, mensagem):
    """Notifica todos os usuários staff (equipe de compras)."""
    staff = User.objects.filter(is_staff=True, is_active=True).exclude(id=pedido.usuario_id)
    notificacoes = [
        PedidoNotificacao(pedido=pedido, usuario_notificado=u, tipo=tipo, mensagem=mensagem)
        for u in staff
    ]
    PedidoNotificacao.objects.bulk_create(notificacoes)
    from push.servico import avisar
    avisar(notificacoes)


_EMAIL_COMPRAS = ['suprimentos@grupodb.com.br']
_EMAIL_CC      = ['jiangoersch@grupodb.com.br']


def _enviar_email_novo_pedido(pedido):
    # Cores da identidade visual
    AZUL    = '#004EAE'
    LARANJA = '#FFB100'
    VERDE   = '#00B036'
    CIANO   = '#00CFDD'

    itens = list(pedido.itens_pedido.all())
    solicitante = pedido.usuario.get_full_name() or pedido.usuario.username
    data_criacao = pedido.created_at.strftime('%d/%m/%Y %H:%M')

    linhas_txt = '\n'.join(
        f"  - {i.nome_produto or i.cod_erp} | Qtd: {i.quantidade} | "
        f"R$ {float(i.preco_unitario):.2f} un. | Subtotal: R$ {float(i.subtotal):.2f}"
        for i in itens
    )

    linhas_html = ''.join(
        f"<tr style=\"background:{'#f7fbff' if idx % 2 == 0 else '#fff'}\">"
        f"<td style='padding:9px 14px;border-bottom:1px solid #e8eef5;color:#444;font-size:13px'>{i.cod_erp or '-'}</td>"
        f"<td style='padding:9px 14px;border-bottom:1px solid #e8eef5;color:#222;font-size:13px'>{i.nome_produto or '-'}</td>"
        f"<td style='padding:9px 14px;border-bottom:1px solid #e8eef5;text-align:center;color:#444;font-size:13px'>{i.quantidade}</td>"
        f"<td style='padding:9px 14px;border-bottom:1px solid #e8eef5;text-align:right;color:#444;font-size:13px'>R$ {float(i.preco_unitario):.2f}</td>"
        f"<td style='padding:9px 14px;border-bottom:1px solid #e8eef5;text-align:right;font-weight:700;color:{AZUL};font-size:13px'>R$ {float(i.subtotal):.2f}</td>"
        f"</tr>"
        for idx, i in enumerate(itens)
    )

    # --- Itens não catalogados (para cadastrar no ERP) ---
    itens_nc = list(pedido.itens_nao_catalogados.all())
    imagens_nc = []  # (cid, caminho_absoluto)
    linhas_nc_html = ''
    for idx, it in enumerate(itens_nc):
        cid = f"item_nc_{it.id}"
        if it.imagem:
            try:
                caminho = it.imagem.path
                imagens_nc.append((cid, caminho))
                img_cell = (f"<img src='cid:{cid}' alt='{it.nome}' width='72' "
                            f"style='display:block;border:1px solid #f0e2d0;border-radius:6px'>")
            except Exception:
                img_cell = "<span style='color:#aaa;font-size:12px'>imagem indisponível</span>"
        else:
            img_cell = "<span style='color:#aaa;font-size:12px'>sem imagem</span>"
        linhas_nc_html += (
            f"<tr style=\"background:{'#fff7ee' if idx % 2 == 0 else '#fff'}\">"
            f"<td style='padding:9px 14px;border-bottom:1px solid #f0e2d0;color:#222;font-size:13px'>{it.nome}</td>"
            f"<td style='padding:9px 14px;border-bottom:1px solid #f0e2d0;color:#444;font-size:13px'>{it.unidade or '-'}</td>"
            f"<td style='padding:9px 14px;border-bottom:1px solid #f0e2d0;color:#444;font-size:13px'>{it.equipamento or '-'}</td>"
            f"<td style='padding:9px 14px;border-bottom:1px solid #f0e2d0;text-align:center'>{img_cell}</td>"
            f"</tr>"
        )

    secao_nc_html = ''
    if itens_nc:
        secao_nc_html = f"""
  <!-- ===== ITENS NÃO CATALOGADOS ===== -->
  <tr>
    <td style="background:#fff;padding:0 32px 28px;border-left:1px solid #e8eef5;border-right:1px solid #e8eef5">
      <p style="margin:0 0 14px;font-size:13px;font-weight:700;color:{LARANJA};text-transform:uppercase;letter-spacing:0.8px">
        Itens não catalogados &mdash; cadastrar no ERP
      </p>
      <table width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;border:1px solid #f0e2d0;border-radius:8px;overflow:hidden">
        <thead>
          <tr style="background:{LARANJA}">
            <th style="padding:11px 14px;text-align:left;color:#fff;font-size:12px;font-weight:600;letter-spacing:0.3px">Nome</th>
            <th style="padding:11px 14px;text-align:left;color:#fff;font-size:12px;font-weight:600;letter-spacing:0.3px">Unidade</th>
            <th style="padding:11px 14px;text-align:left;color:#fff;font-size:12px;font-weight:600;letter-spacing:0.3px">Equipamento</th>
            <th style="padding:11px 14px;text-align:center;color:#fff;font-size:12px;font-weight:600;letter-spacing:0.3px">Imagem</th>
          </tr>
        </thead>
        <tbody>{linhas_nc_html}</tbody>
      </table>
    </td>
  </tr>"""

    linhas_nc_txt = '\n'.join(
        f"  - {it.nome} | Unidade: {it.unidade or '-'} | Equipamento: {it.equipamento or '-'}"
        for it in itens_nc
    )

    corpo_txt = (
        f"Novo pedido de compra criado no sistema ManagerDB.\n\n"
        f"Número:       {pedido.numero_referencia}\n"
        f"Solicitante:  {solicitante}\n"
        f"Data:         {data_criacao}\n"
        f"Total:        R$ {float(pedido.total):.2f}\n"
        f"Observações:  {pedido.observacoes or '—'}\n\n"
        f"Itens:\n{linhas_txt}\n"
        + (f"\nItens não catalogados (cadastrar no ERP):\n{linhas_nc_txt}\n" if itens_nc else "")
    )

    corpo_html = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#eef2f7;font-family:Arial,Helvetica,sans-serif">
<table width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#eef2f7;padding:32px 16px">
<tr><td align="center">
<table width="620" cellpadding="0" cellspacing="0" border="0" style="max-width:620px;width:100%">

  <!-- ===== HEADER ===== -->
  <!-- Barra de topo colorida -->
  <tr>
    <td style="padding:0;line-height:0;font-size:0;border-radius:12px 12px 0 0;overflow:hidden">
      <table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
        <td width="33%" style="background:{AZUL};height:6px">&nbsp;</td>
        <td width="33%" style="background:{LARANJA};height:6px">&nbsp;</td>
        <td width="34%" style="background:{VERDE};height:6px">&nbsp;</td>
      </tr></table>
    </td>
  </tr>
  <!-- Logo em fundo branco -->
  <tr>
    <td style="background:#ffffff;padding:20px 32px;border-left:1px solid #e8eef5;border-right:1px solid #e8eef5">
      <table width="100%" cellpadding="0" cellspacing="0" border="0">
        <tr>
          <td style="vertical-align:middle">
            <img src="cid:logo_db" alt="Grupo Dagoberto Barcellos" height="72" style="display:block;border:0">
          </td>
          <td align="right" style="vertical-align:middle">
            <p style="margin:0;color:{AZUL};font-size:11px;letter-spacing:1px;text-transform:uppercase;font-weight:700">Sistema ManagerDB</p>
          </td>
        </tr>
      </table>
    </td>
  </tr>

  <!-- Faixa separadora azul -->
  <tr>
    <td style="padding:0;line-height:0;font-size:0">
      <table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
        <td style="background:{AZUL};height:4px">&nbsp;</td>
      </tr></table>
    </td>
  </tr>

  <!-- ===== TÍTULO ===== -->
  <tr>
    <td style="background:#fff;padding:28px 32px 20px">
      <h1 style="margin:0 0 6px;font-size:22px;font-weight:700;color:{AZUL}">Novo Pedido de Compra</h1>
      <p style="margin:0;font-size:14px;color:#888">Referência: <strong style="color:{CIANO}">{pedido.numero_referencia}</strong></p>
    </td>
  </tr>

  <!-- ===== DADOS DO PEDIDO ===== -->
  <tr>
    <td style="background:#fff;padding:0 32px 24px">
      <table width="100%" cellpadding="0" cellspacing="0" border="0"
             style="background:#f0f7ff;border-radius:8px;border-left:4px solid {CIANO}">
        <tr>
          <td style="padding:18px 20px">
            <table width="100%" cellpadding="5" cellspacing="0" border="0" style="font-size:14px">
              <tr>
                <td style="color:#888;width:130px;white-space:nowrap">Solicitante</td>
                <td style="color:#111;font-weight:700">{solicitante}</td>
              </tr>
              <tr>
                <td style="color:#888">Data / Hora</td>
                <td style="color:#333">{data_criacao}</td>
              </tr>
              <tr>
                <td style="color:#888;vertical-align:top">Observações</td>
                <td style="color:#333">{pedido.observacoes or '—'}</td>
              </tr>
            </table>
          </td>
        </tr>
      </table>
    </td>
  </tr>

  <!-- ===== TABELA DE ITENS ===== -->
  <tr>
    <td style="background:#fff;padding:0 32px 28px">
      <p style="margin:0 0 14px;font-size:13px;font-weight:700;color:{AZUL};text-transform:uppercase;letter-spacing:0.8px">
        Itens do Pedido
      </p>
      <table width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;border-radius:8px;overflow:hidden">
        <thead>
          <tr style="background:{AZUL}">
            <th style="padding:11px 14px;text-align:left;color:#fff;font-size:12px;font-weight:600;letter-spacing:0.3px">Código</th>
            <th style="padding:11px 14px;text-align:left;color:#fff;font-size:12px;font-weight:600;letter-spacing:0.3px">Produto</th>
            <th style="padding:11px 14px;text-align:center;color:#fff;font-size:12px;font-weight:600;letter-spacing:0.3px">Qtd</th>
            <th style="padding:11px 14px;text-align:right;color:#fff;font-size:12px;font-weight:600;letter-spacing:0.3px">Unitário</th>
            <th style="padding:11px 14px;text-align:right;color:{LARANJA};font-size:12px;font-weight:600;letter-spacing:0.3px">Subtotal</th>
          </tr>
        </thead>
        <tbody>{linhas_html}</tbody>
        <tfoot>
          <tr style="background:{AZUL}">
            <td colspan="4" style="padding:12px 14px;text-align:right;color:#fff;font-size:14px;font-weight:700">
              Total do Pedido
            </td>
            <td style="padding:12px 14px;text-align:right;color:{LARANJA};font-size:18px;font-weight:700">
              R$ {float(pedido.total):.2f}
            </td>
          </tr>
        </tfoot>
      </table>
    </td>
  </tr>
{secao_nc_html}
  <!-- ===== FOOTER ===== -->
  <tr>
    <td style="background:{AZUL};border-radius:0 0 12px 12px;padding:16px 32px;text-align:center">
      <p style="margin:0;color:rgba(255,255,255,0.5);font-size:11px;letter-spacing:0.3px">
        Email automático gerado pelo sistema ManagerDB &mdash; Grupo Dagoberto Barcellos
      </p>
    </td>
  </tr>

</table>
</td></tr>
</table>
</body>
</html>"""

    msg = EmailMultiAlternatives(
        subject=f'[Novo Pedido] {pedido.numero_referencia} — {solicitante}',
        body=corpo_txt,
        to=_EMAIL_COMPRAS,
        cc=_EMAIL_CC,
    )
    msg.mixed_subtype = 'related'
    msg.attach_alternative(corpo_html, 'text/html')

    logo_path = os.path.join(settings.MEDIA_ROOT, 'logoNovoDb.png')
    if os.path.exists(logo_path):
        with open(logo_path, 'rb') as f:
            logo = MIMEImage(f.read())
        logo.add_header('Content-ID', '<logo_db>')
        logo.add_header('Content-Disposition', 'inline', filename='logoNovoDb.png')
        msg.attach(logo)

    # Imagens dos itens não catalogados (inline via cid:)
    for cid, caminho in imagens_nc:
        try:
            with open(caminho, 'rb') as f:
                img = MIMEImage(f.read())
            img.add_header('Content-ID', f'<{cid}>')
            img.add_header('Content-Disposition', 'inline', filename=os.path.basename(caminho))
            msg.attach(img)
        except Exception:
            pass

    msg.send(fail_silently=True)


def _processar_notificacoes(pedido, novo_status, motivo=None):
    if novo_status not in _STATUS_NOTIFICACAO:
        return
    tipo, template = _STATUS_NOTIFICACAO[novo_status]
    mensagem = template.format(ref=pedido.numero_referencia)
    if novo_status == 'REJEITADO' and motivo:
        mensagem += f' Motivo: {motivo}'

    # Novo pedido solicitado → avisa compras; demais → avisa solicitante
    if novo_status == 'SOLICITADO':
        _notificar_compras(pedido, tipo, mensagem)
    else:
        _notificar_usuario(pedido, tipo, mensagem)


# ---------------------------------------------------------------------------
# ViewSets de Pedido
# ---------------------------------------------------------------------------

class PedidoFilter(django_filters.FilterSet):
    usuario = django_filters.NumberFilter(field_name='usuario__id')

    class Meta:
        model = Pedido
        fields = ['status', 'usuario']


class PedidoViewSet(viewsets.ModelViewSet):
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = PedidoFilter
    ordering_fields = ['created_at', 'numero_referencia', 'status']
    ordering = ['-created_at']
    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        if self.action == 'create':
            return PedidoCreateSerializer
        elif self.action == 'retrieve':
            return PedidoDetailSerializer
        elif self.action == 'update_status':
            return PedidoUpdateStatusSerializer
        return PedidoListSerializer

    def get_queryset(self):
        return Pedido.objects.annotate(
            qtd_itens_nao_catalogados=Count('itens_nao_catalogados')
        )

    def perform_create(self, serializer):
        super().perform_create(serializer)
        pedido = serializer.instance
        # Quando o pedido tem itens não catalogados, o front os envia DEPOIS de criar
        # o pedido; nesse caso o e-mail é disparado por /pedidos/{id}/enviar_email/
        # após os uploads, para já incluí-los. Caso contrário, envia agora.
        adiar = str(self.request.data.get('adiar_email', '')).lower() in ('true', '1')
        if not adiar:
            threading.Thread(
                target=_enviar_email_novo_pedido,
                args=(pedido,),
                daemon=True,
            ).start()

    @action(detail=True, methods=['post'])
    def enviar_email(self, request, pk=None):
        """Dispara o e-mail de novo pedido (usado após o upload dos itens não catalogados)."""
        pedido = self.get_object()
        threading.Thread(
            target=_enviar_email_novo_pedido,
            args=(pedido,),
            daemon=True,
        ).start()
        return Response({'detail': 'E-mail enfileirado.'}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['patch'])
    def update_status(self, request, pk=None):
        pedido = self.get_object()
        serializer = PedidoUpdateStatusSerializer(pedido, data=request.data, partial=True)
        if serializer.is_valid():
            novo_status = serializer.validated_data.get('status', pedido.status)
            motivo = serializer.validated_data.get('motivo_rejeicao')
            serializer.save()
            _processar_notificacoes(pedido, novo_status, motivo=motivo)
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'])
    def assumir(self, request, pk=None):
        pedido = self.get_object()
        pedido.responsavel = request.user
        pedido.save(update_fields=['responsavel'])
        return Response(PedidoDetailSerializer(pedido).data)

    @action(detail=True, methods=['post'])
    def liberar(self, request, pk=None):
        pedido = self.get_object()
        pedido.responsavel = None
        pedido.save(update_fields=['responsavel'])
        return Response(PedidoDetailSerializer(pedido).data)


class PedidoNotificacaoViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = PedidoNotificacaoSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ['lido']
    ordering = ['-created_at']

    def get_queryset(self):
        return PedidoNotificacao.objects.filter(usuario_notificado=self.request.user)

    @action(detail=False, methods=['post'])
    def marcar_como_lido(self, request):
        ids = request.data.get('notificacao_ids', [])
        PedidoNotificacao.objects.filter(
            id__in=ids,
            usuario_notificado=request.user,
        ).update(lido=True)
        return Response({'status': 'notificacoes marcadas como lidas'})

    @action(detail=False, methods=['get'])
    def nao_lidas(self, request):
        count = PedidoNotificacao.objects.filter(
            usuario_notificado=request.user,
            lido=False,
        ).count()
        return Response({'nao_lidas': count})


# ---------------------------------------------------------------------------
# ViewSets de Catálogo
# ---------------------------------------------------------------------------

class CatalogoPDFViewSet(viewsets.ModelViewSet):
    queryset = CatalogoPDF.objects.select_related('veiculo').all()
    serializer_class = CatalogoPDFSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['veiculo']
    search_fields = ['titulo', 'descricao']
    ordering_fields = ['titulo', 'created_at']
    ordering = ['-created_at']


class ItemErpCatalogoViewSet(viewsets.ModelViewSet):
    queryset = ItemErpCatalogo.objects.select_related('catalogo').all()
    serializer_class = ItemErpCatalogoSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['catalogo']
    search_fields = ['cod_erp', 'nome_erp', 'cod_catalogo']
    ordering_fields = ['cod_erp', 'created_at']
    ordering = ['cod_erp']


class EquipamentoCatalogoViewSet(viewsets.ModelViewSet):
    queryset = EquipamentoCatalogo.objects.select_related('catalogo').all()
    serializer_class = EquipamentoCatalogoSerializer
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ['equipamento']
    ordering_fields = ['equipamento', 'created_at']
    ordering = ['equipamento']


class AnexoPedidoViewSet(viewsets.ModelViewSet):
    serializer_class = AnexoPedidoSerializer
    http_method_names = ['get', 'post', 'delete']

    def get_queryset(self):
        return AnexoPedido.objects.filter(pedido_id=self.kwargs['pedido_pk'])

    def perform_create(self, serializer):
        serializer.save(pedido_id=self.kwargs['pedido_pk'])


class ItemPedidoNaoCatalogadoViewSet(viewsets.ModelViewSet):
    """Itens não catalogados de um pedido (nested em /pedidos/{pedido_pk}/)."""
    serializer_class = ItemPedidoNaoCatalogadoSerializer
    http_method_names = ['get', 'post', 'delete']

    def get_queryset(self):
        return ItemPedidoNaoCatalogado.objects.filter(pedido_id=self.kwargs['pedido_pk'])

    def perform_create(self, serializer):
        serializer.save(pedido_id=self.kwargs['pedido_pk'])


@api_view(['GET'])
def serve_catalogo_pdf_inline(request, pk):
    catalogo = get_object_or_404(CatalogoPDF, pk=pk)
    if not catalogo.arquivo:
        raise Http404
    response = FileResponse(catalogo.arquivo.open('rb'), content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="{catalogo.titulo}.pdf"'
    return response


# ---------------------------------------------------------------------------
# Visão geral do almoxarifado (SGA) — ver catalogos/almoxarifado.py
# ---------------------------------------------------------------------------

# 26/11/2026 — acesso por tela do Suprimentos (pedido do Gustavo, WhatsApp 25/11):
#   comprasGestor     (Gustavo, Ryan, Jesse): tudo + edição (mínimo, prazo, painel padrão de Insumos)
#   comprasComprador  (Lucibele, Katriel, Ari): Visão Geral, Catálogo de Itens e Insumos
#   comprasAlmoxarife (conta única do balcão): Visão Geral e Catálogo de Itens
#   comprasPesada     (Abel, por enquanto): só o Catálogo de Itens
#   comprasClientes/comprasCliente: grupos antigos do Minerion, seguem vendo tudo (só leitura).
# Espelho no front: src/app/pages/catalogos/suprimentos-grupos.ts. Grupos criados na migration 0014.
_GRUPOS_SUPRIMENTOS_BASE = {'Admin', 'Master', 'comprasGestor', 'comprasClientes', 'comprasCliente'}
GRUPOS_SUPRIMENTOS_TELA = {
    'visao': _GRUPOS_SUPRIMENTOS_BASE | {'comprasEditor', 'comprasComprador', 'comprasAlmoxarife'},
    'indicadores': set(_GRUPOS_SUPRIMENTOS_BASE),
    'catalogo': _GRUPOS_SUPRIMENTOS_BASE | {'comprasEditor', 'comprasComprador', 'comprasAlmoxarife', 'comprasPesada'},
    'insumos': _GRUPOS_SUPRIMENTOS_BASE | {'comprasComprador'},
    # 26/11/2026: Peças da Oficina — o chefe da oficina pede peças pelo catálogo do fabricante.
    'pecas': _GRUPOS_SUPRIMENTOS_BASE | {'comprasComprador', 'comprasOficina'},
    # 08/12/2026: Itens críticos (as planilhas de acompanhamento do almoxarifado).
    'criticos': _GRUPOS_SUPRIMENTOS_BASE | {'comprasEditor', 'comprasComprador', 'comprasAlmoxarife'},
    # 09/12/2026: Posição do Estoque (relatório 02.1 do SGA).
    'posicao': _GRUPOS_SUPRIMENTOS_BASE | {'comprasEditor', 'comprasComprador', 'comprasAlmoxarife'},
}
# Qualquer tela (ex.: foto do item, usada na Visão Geral, no Catálogo e nos Insumos). O chefe de setor
# (26/11/2026) entra aqui só pela foto: o Insumos dele passa por _insumos_contexto (só os painéis dele).
GRUPOS_ALMOXARIFADO = set().union(*GRUPOS_SUPRIMENTOS_TELA.values()) | {'comprasChefeSetor'}
# Quem altera estoque mínimo e prazo de atenção (o resto só consulta).
# 17/12/2026: comprasEditor (Giovana) vê só Almoxarifado, Catálogo, Itens Críticos e Posição do Estoque e altera nelas.
GRUPOS_ALMOXARIFADO_EDITAR = {'Admin', 'Master', 'comprasGestor', 'comprasEditor'}


def _almox_acesso(request, editar=False, tela=None):
    """None se pode; senão a Response de erro. `tela`: visao | indicadores | catalogo | insumos (None = qualquer)."""
    user = request.user
    if not user.is_authenticated:
        return Response({'erro': 'Não autenticado.'}, status=status.HTTP_401_UNAUTHORIZED)
    if editar:
        grupos = GRUPOS_ALMOXARIFADO_EDITAR
        # 17/12/2026: quem edita só algumas telas (comprasEditor) não altera as que não vê (ex.: Insumos).
        if tela and not (user.is_superuser or user.groups.filter(name__in=GRUPOS_SUPRIMENTOS_TELA[tela]).exists()):
            return Response({'erro': 'Sem acesso a esta tela do Suprimentos.'}, status=status.HTTP_403_FORBIDDEN)
    else:
        grupos = GRUPOS_SUPRIMENTOS_TELA[tela] if tela else GRUPOS_ALMOXARIFADO
    if not (user.is_superuser or user.groups.filter(name__in=grupos).exists()):
        msg = 'Sem permissão para alterar o almoxarifado.' if editar else 'Sem acesso a esta tela do Suprimentos.'
        return Response({'erro': msg}, status=status.HTTP_403_FORBIDDEN)
    return None


def _com_pos_compra(dados, request):
    """18/12/2026: previsão/observação/pagamento do Pós Compra nas compras com OC (ver posCompra/integracao.py).
    Falha aqui não derruba a tela: segue com o que veio do SGA."""
    import copy
    try:
        from posCompra import integracao
        dados = integracao.aplicar(copy.deepcopy(dados))
        if isinstance(dados, dict):
            dados['pode_editar_oc'] = integracao.pode_editar_oc(request.user)
    except Exception:
        logger.exception('pós compra nas compras do almoxarifado')
    return dados


def _almox_pode_editar(user) -> bool:
    return user.is_superuser or user.groups.filter(name__in=GRUPOS_ALMOXARIFADO_EDITAR).exists()


def _criticos_editar_lista(request, lista):
    """
    14/12/2026: lista pessoal — só o dono (com acesso a alguma tela do Suprimentos) mexe, e para os outros ela
    "não existe" (404). Lista da empresa — os grupos de editar do almoxarifado, como antes.
    """
    if lista is not None and lista.dono_id:
        if not request.user.is_authenticated or lista.dono_id != request.user.id:
            return Response({'erro': 'Lista não encontrada.'}, status=status.HTTP_404_NOT_FOUND)
        return _almox_acesso(request)
    return _almox_acesso(request, editar=True)


def _almox_fonte(request):
    """Fonte do mínimo: sga (padrão) | manager."""
    fonte = (request.GET.get('fonte') or 'sga').strip().lower()
    return fonte if fonte in ('sga', 'manager') else 'sga'


def _insumos_painel(request, padrao='meu'):
    """Qual seleção do painel de Insumos: 'meu' (o da pessoa, ou o padrão enquanto não personalizou) |
    'padrao' | 'setor:<id>' (painel de setor, 26/11/2026)."""
    bruto = request.data.get('painel') if request.method in ('POST', 'PUT', 'PATCH') else None
    qual = str(bruto or request.GET.get('painel') or padrao).strip().lower()
    if qual in ('meu', 'padrao') or re.fullmatch(r'setor:\d+', qual):
        return qual
    return padrao


def _insumos_pleno(user) -> bool:
    """Acesso normal ao Insumos (meu painel / padrão), fora os painéis de setor."""
    return user.is_superuser or user.groups.filter(name__in=GRUPOS_SUPRIMENTOS_TELA['insumos']).exists()


def _insumos_contexto(request, padrao='meu', editando=False):
    """(qual, erro). qual = 'meu' | 'padrao' | PainelInsumosSetor.
    Painel de setor: o gestor vê e edita todos; o chefe só VÊ os dele. Quem só é chefe (sem o acesso
    normal) não tem meu/padrão: sem painel pedido, cai no primeiro dele."""
    from .models import PainelInsumosSetor
    user = request.user
    if not user.is_authenticated:
        return None, Response({'erro': 'Não autenticado.'}, status=status.HTTP_401_UNAUTHORIZED)
    gestor = _almox_pode_editar(user)
    qual = _insumos_painel(request, padrao=padrao)
    proibido = Response({'erro': 'Sem acesso a este painel de Insumos.'}, status=status.HTTP_403_FORBIDDEN)
    if qual.startswith('setor:'):
        setor = PainelInsumosSetor.objects.filter(pk=int(qual[6:])).first()
        if setor is None:
            return None, Response({'erro': 'Painel de setor não encontrado.'}, status=status.HTTP_404_NOT_FOUND)
        if gestor:
            return setor, None
        if editando or not setor.responsaveis.filter(pk=user.pk).exists():
            return None, proibido
        return setor, None
    if not _insumos_pleno(user):
        primeiro = None if editando else user.paineis_insumos_setor.order_by('nome', 'id').first()
        return (primeiro, None) if primeiro else (None, proibido)
    if editando and qual == 'padrao' and not gestor:
        return None, Response({'erro': 'Sem permissão para alterar o almoxarifado.'}, status=status.HTTP_403_FORBIDDEN)
    return qual, None


def _almox_filial(bruto):
    """(filial, erro): None = todas."""
    bruto = (bruto if bruto is not None else '0')
    bruto = str(bruto).strip().lower()
    if bruto == 'todas':
        return None, None
    try:
        return int(bruto), None
    except ValueError:
        return None, Response({'erro': "filial deve ser um número ou 'todas'."}, status=status.HTTP_400_BAD_REQUEST)


def _almox_periodo(request):
    """((desde, ate), erro) do consumo médio: ?consumo_desde=&consumo_ate= (AAAA-MM-DD)."""
    from . import almoxarifado
    try:
        return almoxarifado.periodo_consumo(_cat_data(request.GET.get('consumo_desde')),
                                            _cat_data(request.GET.get('consumo_ate'))), None
    except ValueError as exc:
        msg = str(exc) if 'consumo' in str(exc) else 'Datas do consumo inválidas (use AAAA-MM-DD).'
        return None, Response({'erro': msg}, status=status.HTTP_400_BAD_REQUEST)


@api_view(['GET'])
def almoxarifado_resumo(request):
    """
    Cards por grupo de itens, distribuição do valor em estoque e movimentações.

    ?filial=0 (matriz, padrão) | 1 | 3 | … | todas
    &fonte=sga (padrão) | manager — de onde vem o estoque mínimo
    &consumo_desde=&consumo_ate= (AAAA-MM-DD) — período do consumo médio (padrão 90 dias)
    """
    from . import almoxarifado

    if (erro := _almox_acesso(request, tela='visao')):
        return erro
    filial, erro = _almox_filial(request.GET.get('filial'))
    if erro:
        return erro
    periodo, erro = _almox_periodo(request)
    if erro:
        return erro

    try:
        dados = dict(almoxarifado.resumo(filial, _almox_fonte(request), periodo))
        dados['filiais'] = almoxarifado.filiais()
    except Exception as exc:
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)
    dados['pode_editar'] = _almox_pode_editar(request.user)
    return Response(_com_pos_compra(dados, request))


@api_view(['GET'])
def almoxarifado_movimentos_busca(request):
    """17/12/2026: pesquisa em Movimentações recentes (30 dias). ?q=&filial=&fonte= (como o resumo)."""
    from . import almoxarifado

    if (erro := _almox_acesso(request, tela='visao')):
        return erro
    filial, erro = _almox_filial(request.GET.get('filial'))
    if erro:
        return erro
    periodo, erro = _almox_periodo(request)
    if erro:
        return erro
    termo = (request.GET.get('q') or '').strip()[:80]
    try:
        return Response(almoxarifado.buscar_movimentos(filial, _almox_fonte(request), termo, periodo))
    except Exception as exc:
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)


@api_view(['GET'])
def almoxarifado_foto(request, cod):
    """Foto do item (ESTOQUEFOTO do SGA) reduzida: ?lado=360 (64 a 1200). {imagem: data URL | null}."""
    from . import almoxarifado

    if (erro := _almox_acesso(request)):
        return erro
    try:
        lado = int(request.GET.get('lado') or almoxarifado.FOTO_LADO_PADRAO)
    except ValueError:
        return Response({'erro': 'lado deve ser um número.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        jpg = almoxarifado.foto_item(int(cod), lado)
    except Exception as exc:
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)
    resp = Response({'codigo': int(cod),
                     'imagem': f'data:image/jpeg;base64,{base64.b64encode(jpg).decode()}' if jpg else None})
    resp['Cache-Control'] = 'private, max-age=3600'
    return resp


@api_view(['GET'])
def almoxarifado_itens(request):
    """
    Lista de itens: ?filial=0|…|todas &grupo=<GALMCOD, qualquer nível; vazio = todos>
    &lista=abaixo|atencao|sem_minimo|em_compra|sem_foto|todos &fonte=sga|manager
    &consumo_desde=&consumo_ate= (AAAA-MM-DD) — período do consumo médio
    """
    from . import almoxarifado

    if (erro := _almox_acesso(request, tela='visao')):
        return erro
    filial, erro = _almox_filial(request.GET.get('filial'))
    if erro:
        return erro
    lista = (request.GET.get('lista') or 'todos').strip()
    if lista not in almoxarifado.LISTAS:
        return Response({'erro': f"lista deve ser uma de: {', '.join(almoxarifado.LISTAS)}."}, status=status.HTTP_400_BAD_REQUEST)
    grupo = request.GET.get('grupo') or None
    try:
        grupo = int(grupo) if grupo is not None else None
    except ValueError:
        return Response({'erro': 'grupo deve ser um número.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        periodo, erro = _almox_periodo(request)
        if erro:
            return erro
        return Response(_com_pos_compra(almoxarifado.listar_itens(filial, grupo, lista, _almox_fonte(request), periodo), request))
    except Exception as exc:
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)


def _cat_data(bruto):
    from datetime import date as _d
    bruto = (bruto or '').strip()
    if not bruto:
        return None
    return _d.fromisoformat(bruto[:10])


def _cat_int(request, nome):
    v = (request.GET.get(nome) or '').strip()
    return int(v) if v else None


def _cat_filtros(request):
    """Filtros comuns do catálogo (ValueError se algum vier torto)."""
    return {
        'desde': _cat_data(request.GET.get('desde')),
        'ate': _cat_data(request.GET.get('ate')),
        'cc': _cat_int(request, 'cc'),
        'eqp': _cat_int(request, 'eqp'),
        'req': _cat_int(request, 'req'),
    }


@api_view(['GET'])
def almoxarifado_catalogo(request):
    """
    Catálogo de itens: ?filial=0|…|todas &q=<nome/código/referência> &modo=contem|igual &grupo=<GALMCOD>
    &saldo=com|sem &situacao=abaixo|atencao|ok|sem_minimo &foto=com|sem &compra=com|sem
    &baixa=com|sem &parados=1 &desde=&ate=(AAAA-MM-DD, padrão 90 dias) &cc=&eqp=&req=
    &ordem=nome|codigo|saldo|valor|baixado|custo_baixado|ultima_baixa|vezes &pagina=&por_pagina=
    """
    from . import almox_catalogo

    if (erro := _almox_acesso(request, tela='catalogo')):
        return erro
    filial, erro = _almox_filial(request.GET.get('filial'))
    if erro:
        return erro
    g = request.GET
    try:
        filtros = _cat_filtros(request)
        grupo = _cat_int(request, 'grupo')
        pagina = int(g.get('pagina') or 1)
        por_pagina = int(g.get('por_pagina') or 48)
    except ValueError:
        return Response({'erro': 'Filtro inválido (números e datas AAAA-MM-DD).'}, status=status.HTTP_400_BAD_REQUEST)
    ordem = (g.get('ordem') or 'nome').strip()
    if ordem not in almox_catalogo.ORDENS:
        ordem = 'nome'
    try:
        return Response(almox_catalogo.listar(
            filial, q=(g.get('q') or '').strip()[:120], grupo=grupo,
            modo='igual' if g.get('modo') == 'igual' else 'contem',
            saldo=(g.get('saldo') or '').strip(), situacao=(g.get('situacao') or '').strip(),
            foto=(g.get('foto') or '').strip(), compra=(g.get('compra') or '').strip(),
            baixa=(g.get('baixa') or '').strip(), parados=g.get('parados') in ('1', 'true', 'sim'),
            ordem=ordem, pagina=pagina, por_pagina=por_pagina, fonte=_almox_fonte(request), **filtros))
    except Exception as exc:
        logger.exception('catálogo do almoxarifado')
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)


@api_view(['GET'])
def almoxarifado_catalogo_opcoes(request):
    """Opções dos filtros: centros de custo, equipamentos e requisitantes usados nas baixas, e os grupos."""
    from . import almox_catalogo

    if (erro := _almox_acesso(request, tela='catalogo')):
        return erro
    filial, erro = _almox_filial(request.GET.get('filial'))
    if erro:
        return erro
    try:
        return Response(almox_catalogo.opcoes(filial))
    except Exception as exc:
        logger.exception('opções do catálogo do almoxarifado')
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)


@api_view(['GET'])
def almoxarifado_catalogo_item(request, cod):
    """Para onde foi o item: baixas no período (?desde&ate&cc&eqp&req&filial), por destino e por mês."""
    from . import almox_catalogo

    # 26/11/2026: a Peças da Oficina consulta compras e saídas da peça por aqui (chefe da oficina não tem o Catálogo).
    if (erro := _almox_acesso(request, tela='catalogo')) and _almox_acesso(request, tela='pecas'):
        return erro
    filial, erro = _almox_filial(request.GET.get('filial'))
    if erro:
        return erro
    try:
        filtros = _cat_filtros(request)
    except ValueError:
        return Response({'erro': 'Filtro inválido (números e datas AAAA-MM-DD).'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        return Response(_com_pos_compra(almox_catalogo.detalhe(int(cod), filial, fonte=_almox_fonte(request), **filtros), request))
    except Exception as exc:
        logger.exception('detalhe do catálogo do almoxarifado')
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)


@api_view(['POST'])
def almoxarifado_minimos(request):
    """Grava mínimos do Manager na filial: {"filial": 0, "itens": [{"codigo": 123, "minimo": 10}]}; vazio apaga (volta ao do SGA)."""
    from . import almoxarifado

    if (erro := _almox_acesso(request, editar=True)):
        return erro
    filial, erro = _almox_filial(request.data.get('filial'))
    if erro:
        return erro
    if filial is None:
        return Response({'erro': 'Escolha uma filial para alterar o mínimo (não dá em "todas").'}, status=status.HTTP_400_BAD_REQUEST)
    itens = request.data.get('itens')
    if not isinstance(itens, list) or not itens:
        return Response({'erro': 'Mande a lista de itens.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        feitos = almoxarifado.salvar_minimos(filial, itens, request.user)
    except ValueError as exc:
        return Response({'erro': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response({'gravados': feitos})


@api_view(['POST'])
def almoxarifado_prazo(request):
    """Prazo de atenção do grupo: {"grupo": 1703, "dias": 45}; dias vazio = volta a herdar."""
    from . import almoxarifado

    if (erro := _almox_acesso(request, editar=True)):
        return erro
    try:
        grupo = int(request.data.get('grupo'))
    except (TypeError, ValueError):
        return Response({'erro': 'grupo deve ser um número.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        almoxarifado.salvar_prazo(grupo, request.data.get('dias'), request.user)
    except ValueError as exc:
        return Response({'erro': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response({'ok': True})


# ---------------------------------------------------------------------------
# Painel de Insumos de produção — ver catalogos/almox_insumos.py
# ---------------------------------------------------------------------------

@api_view(['GET'])
def almoxarifado_indicadores(request):
    """Painel de indicadores: ?filial=0|…|todas &fonte=sga|manager."""
    from . import almox_indicadores

    if (erro := _almox_acesso(request, tela='indicadores')):
        return erro
    filial, erro = _almox_filial(request.GET.get('filial'))
    if erro:
        return erro
    try:
        dados = dict(almox_indicadores.indicadores(filial, _almox_fonte(request)))
        dados['filiais'] = almox_indicadores.ax.filiais()
    except Exception as exc:
        logger.exception('indicadores do almoxarifado')
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)
    return Response(dados)


@api_view(['GET'])
def almoxarifado_insumos(request):
    """Painel: ?filial=0|…|todas &dias=30|90|180|365 &fonte=sga|manager &painel=meu|padrao."""
    from . import almox_insumos

    qual, erro = _insumos_contexto(request)
    if erro:
        return erro
    filial, erro = _almox_filial(request.GET.get('filial'))
    if erro:
        return erro
    if almox_insumos.eh_setor(qual):
        filial = qual.filial                 # o painel de setor é de uma filial só
    try:
        dias = int(request.GET.get('dias') or almox_insumos.DIAS_PADRAO)
    except ValueError:
        dias = 0
    if dias not in almox_insumos.DIAS_OPCOES:
        return Response({'erro': f'dias deve ser um de: {", ".join(map(str, almox_insumos.DIAS_OPCOES))}.'},
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        dados = almox_insumos.painel(filial, dias, _almox_fonte(request), usuario=request.user, qual=qual)
        dados['filiais'] = almox_insumos.ax.filiais()
    except Exception as exc:
        logger.exception('painel de insumos')
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)
    gestor = _almox_pode_editar(request.user)
    dados['pode_editar'] = gestor
    # Só chefe de setor: sem meu/padrão, sem trocar filial, sem configurar.
    dados['so_setor'] = not _insumos_pleno(request.user)
    dados['paineis_setor'] = [almox_insumos.setor_dict(p) for p in almox_insumos.paineis_visiveis(request.user, gestor)]
    return Response(dados)


@api_view(['GET'])
def almoxarifado_insumos_serie(request, codigo):
    """Consumo de um item em barras: ?filial=0|…|todas &passo=semana|mes|ano (12 semanas, 12 meses, 5 anos)
    &painel=meu|padrao|setor:<id>."""
    from . import almox_insumos

    # ?painel= como no painel (26/11/2026): no de setor a filial é a dele, e quem só é chefe só lê
    # a série de item que está no painel dele.
    qual, erro = _insumos_contexto(request)
    if erro:
        return erro
    filial, erro = _almox_filial(request.GET.get('filial'))
    if erro:
        return erro
    passo = request.GET.get('passo') or 'mes'
    if passo not in almox_insumos.PASSOS_SERIE:
        return Response({'erro': 'passo deve ser semana, mes ou ano.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        if almox_insumos.eh_setor(qual):
            filial = qual.filial
            if not _insumos_pleno(request.user) and not almox_insumos.item_no_setor(codigo, qual):
                return Response({'erro': 'Item fora do painel do seu setor.'}, status=status.HTTP_403_FORBIDDEN)
        return Response(almox_insumos.serie_item(codigo, filial, passo))
    except Exception as exc:
        logger.exception('série do insumo')
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)


@api_view(['POST', 'PUT', 'DELETE'])
def almoxarifado_insumos_monitorados(request):
    """POST {"tipo": "grupo"|"item", "codigo": 1702, "filial": 0|…|"todas", "painel": "meu"|"padrao"} inclui;
    PUT {"ids": [3, 1, 2], "painel": …} reordena; DELETE ?filial=… apaga o painel PRÓPRIO (volta ao padrão).
    "padrao" (o default, como antes do painel por usuário) é só do gestor; "meu" é de qualquer um com acesso."""
    from . import almox_insumos

    if request.method == 'DELETE':
        if not _insumos_pleno(request.user):
            return _almox_acesso(request, tela='insumos')
        filial, erro = _almox_filial(request.GET.get('filial'))
        if erro:
            return erro
        return Response({'removidos': almox_insumos.voltar_ao_padrao(filial, request.user)})
    qual, erro = _insumos_contexto(request, padrao='padrao', editando=True)
    if erro:
        return erro
    if request.method == 'PUT':
        ids = request.data.get('ids')
        if not isinstance(ids, list):
            return Response({'erro': 'Mande a lista de ids.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            almox_insumos.reordenar([int(i) for i in ids], request.user, qual)
        except (TypeError, ValueError):
            return Response({'erro': 'ids devem ser números.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'ok': True})
    filial, erro = _almox_filial(request.data.get('filial', request.GET.get('filial')))
    if erro:
        return erro
    try:
        r = almox_insumos.incluir(str(request.data.get('tipo') or ''), request.data.get('codigo'), request.user, filial, qual)
    except ValueError as exc:
        return Response({'erro': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(r, status=status.HTTP_201_CREATED if r['criado'] else status.HTTP_200_OK)


@api_view(['DELETE', 'PATCH'])
def almoxarifado_insumos_monitorado(request, pk):
    """DELETE tira do painel; PATCH {"foto_item": ESTQCOD|null} escolhe a foto do cartão (null = automática).
    ?painel=meu|padrao (padrão: padrao). Em "meu", um id do padrão vira o do painel próprio (criado na hora)."""
    from . import almox_insumos

    qual, erro = _insumos_contexto(request, padrao='padrao', editando=True)
    if erro:
        return erro
    if request.method == 'PATCH':
        bruto = request.data.get('foto_item')
        try:
            item = None if bruto in (None, '') else int(bruto)
        except (TypeError, ValueError):
            return Response({'erro': 'foto_item deve ser o código do item ou vazio.'}, status=status.HTTP_400_BAD_REQUEST)
        if not almox_insumos.definir_foto(int(pk), item, request.user, qual):
            return Response({'erro': 'Não está no painel.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'ok': True, 'foto_item': item})
    if not almox_insumos.remover(int(pk), request.user, qual):
        return Response({'erro': 'Não está no painel.'}, status=status.HTTP_404_NOT_FOUND)
    return Response(status=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Painéis de Insumos por setor (26/11/2026) — ver almox_insumos.salvar_setor
# ---------------------------------------------------------------------------

@api_view(['GET', 'POST'])
def almoxarifado_insumos_setores(request):
    """GET: painéis de setor visíveis (gestor: todos; chefe: os dele).
    POST {"nome", "filial": 0|…|"todas", "responsaveis": [ids], "copiar_padrao": bool}: cria (só gestor)."""
    from . import almox_insumos

    gestor = _almox_pode_editar(request.user) if request.user.is_authenticated else False
    if request.method == 'GET':
        if not (gestor or (request.user.is_authenticated and request.user.paineis_insumos_setor.exists())):
            return _almox_acesso(request, editar=True, tela='insumos')
        return Response([almox_insumos.setor_dict(p) for p in almox_insumos.paineis_visiveis(request.user, gestor)])
    if (erro := _almox_acesso(request, editar=True, tela='insumos')):
        return erro
    filial, erro = _almox_filial(request.data.get('filial'))
    if erro:
        return erro
    try:
        p = almox_insumos.salvar_setor(request.data, request.user, filial=filial)
    except ValueError as exc:
        return Response({'erro': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(almox_insumos.setor_dict(p), status=status.HTTP_201_CREATED)


@api_view(['PATCH', 'DELETE'])
def almoxarifado_insumos_setor(request, pk):
    """PATCH {"nome"?, "filial"?, "responsaveis"?} altera; DELETE apaga o painel (e as linhas dele). Só gestor."""
    from . import almox_insumos
    from .models import PainelInsumosSetor

    if (erro := _almox_acesso(request, editar=True, tela='insumos')):
        return erro
    p = PainelInsumosSetor.objects.filter(pk=pk).first()
    if p is None:
        return Response({'erro': 'Painel de setor não encontrado.'}, status=status.HTTP_404_NOT_FOUND)
    if request.method == 'DELETE':
        almox_insumos.apagar_setor(p)
        return Response(status=status.HTTP_204_NO_CONTENT)
    filial = almox_insumos._MANTER
    if 'filial' in request.data:
        filial, erro = _almox_filial(request.data.get('filial'))
        if erro:
            return erro
    try:
        p = almox_insumos.salvar_setor(request.data, request.user, painel=p, filial=filial)
    except ValueError as exc:
        return Response({'erro': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(almox_insumos.setor_dict(p))


@api_view(['GET'])
def almoxarifado_insumos_usuarios(request):
    """Usuários ativos para escolher os chefes de um painel de setor: ?busca= (nome ou login). Só gestor."""
    from django.contrib.auth.models import User
    from django.db.models import Q
    from . import almox_insumos

    if (erro := _almox_acesso(request, editar=True, tela='insumos')):
        return erro
    # 26/11/2026: aparece o nome do colaborador (cadastro de Pessoas), não o login.
    qs = User.objects.filter(is_active=True).select_related('colaborador')
    busca = (request.GET.get('busca') or '').strip()
    for parte in busca.split():
        qs = qs.filter(Q(first_name__icontains=parte) | Q(last_name__icontains=parte) | Q(username__icontains=parte)
                       | Q(colaborador__nome__icontains=parte))
    lista = [{'id': u.pk, 'nome': almox_insumos.nome_usuario(u), 'login': u.username} for u in qs[:500]]
    lista.sort(key=lambda x: x['nome'].lower())
    return Response(lista)


# ── Itens críticos (08/12/2026) ─────────────────────────────────────────────

def _criticos_item_dict(it):
    return {'id': it.id, 'lista': it.lista_id, 'codigo': it.codigo, 'secao': it.secao, 'nao_comprar': it.nao_comprar,
            'observacao': it.observacao, 'observacao_em': it.observacao_em.isoformat() if it.observacao_em else None,
            'atencao_dias': it.atencao_dias, 'excesso_dias': it.excesso_dias, 'somar_fabrica': it.somar_fabrica,
            'sem_aviso': it.sem_aviso}


def _criticos_prazo(v, campo: str, minimo: int):
    """'' / None = herda (None); número >= minimo. Levanta ValueError com a mensagem."""
    if v in (None, ''):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError(f'{campo} inválido.')
    if not minimo <= n <= 999:
        raise ValueError(f'{campo} deve ficar entre {minimo} e 999 dias.')
    return n


def _criticos_prazos_ok(atencao, excesso, base_atencao) -> str | None:
    a = atencao or base_atencao
    if excesso and a and excesso <= a:
        return 'O excesso precisa ser maior que o prazo de atenção.'
    return None


@api_view(['GET'])
def almoxarifado_criticos(request):
    """Todas as listas com os itens calculados (estoque, consumo, cobertura, situação, compra)."""
    from . import itens_criticos

    erro = _almox_acesso(request, tela='criticos')
    if erro:
        return erro
    try:
        dados = itens_criticos.painel(usuario=request.user)
    except Exception as exc:
        logger.exception('itens críticos')
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)
    dados['pode_editar'] = _almox_pode_editar(request.user)
    return Response(_com_pos_compra(dados, request))


@api_view(['POST'])
def almoxarifado_criticos_itens(request):
    """Inclui um item do SGA numa lista: {lista, codigo, secao?}."""
    from .models import ItemCritico, ListaCritica

    lista = ListaCritica.objects.filter(pk=request.data.get('lista')).first()
    erro = _criticos_editar_lista(request, lista)
    if erro:
        return erro
    try:
        codigo = int(request.data.get('codigo'))
    except (TypeError, ValueError):
        codigo = 0
    if not lista or codigo <= 0:
        return Response({'erro': 'Informe a lista e o código do item.'}, status=status.HTTP_400_BAD_REQUEST)
    if lista.itens.filter(codigo=codigo).exists():
        return Response({'erro': f'O item {codigo} já está em {lista.nome}.'}, status=status.HTTP_400_BAD_REQUEST)
    from datetime import timedelta
    from django.utils import timezone
    from .itens_criticos import DIAS_NOVO

    ultimo = lista.itens.order_by('-ordem').values_list('ordem', flat=True).first() or 0
    it = ItemCritico.objects.create(lista=lista, codigo=codigo, secao=str(request.data.get('secao') or '')[:60].strip(),
                                    ordem=ultimo + 1, incluido_por=request.user, origem='manual',
                                    novo_ate=timezone.now() + timedelta(days=DIAS_NOVO))
    if codigo in (lista.codigos_fora or []):
        lista.codigos_fora = [c for c in lista.codigos_fora if c != codigo]
        lista.save(update_fields=['codigos_fora'])
    return Response(_criticos_item_dict(it), status=status.HTTP_201_CREATED)


@api_view(['PATCH', 'DELETE'])
def almoxarifado_criticos_item(request, pk):
    """PATCH {observacao} — quem vê a tela; {nao_comprar, secao} — gestor. DELETE tira da lista (gestor)."""
    from django.utils import timezone
    from .models import ItemCritico

    it = ItemCritico.objects.filter(pk=pk).first()
    if not it:
        return Response({'erro': 'Item não encontrado.'}, status=status.HTTP_404_NOT_FOUND)
    estrutura = request.method == 'DELETE' or any(k in request.data for k in ('nao_comprar', 'sem_aviso', 'secao', 'atencao_dias', 'excesso_dias', 'somar_fabrica'))
    if it.lista.dono_id:
        erro = _criticos_editar_lista(request, it.lista)
    else:
        erro = _almox_acesso(request, editar=True) if estrutura else _almox_acesso(request, tela='criticos')
    if erro:
        return erro
    if request.method == 'DELETE':
        lista = it.lista
        if lista.grupos_sga and it.codigo not in (lista.codigos_fora or []):
            # Tirado à mão: não volta sozinho pelo grupo do SGA.
            lista.codigos_fora = sorted([*(lista.codigos_fora or []), it.codigo])
            lista.save(update_fields=['codigos_fora'])
        it.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    if 'observacao' in request.data:
        texto = str(request.data.get('observacao') or '').strip()[:300]
        if texto != it.observacao:
            it.observacao = texto
            it.observacao_por = request.user
            it.observacao_em = timezone.now()
    if 'nao_comprar' in request.data:
        it.nao_comprar = bool(request.data.get('nao_comprar'))
    if 'sem_aviso' in request.data:
        it.sem_aviso = request.data.get('sem_aviso') in (True, 'true', '1', 1)
    if 'somar_fabrica' in request.data:
        it.somar_fabrica = request.data.get('somar_fabrica') in (True, 'true', '1', 1)
    if 'secao' in request.data:
        it.secao = str(request.data.get('secao') or '')[:60].strip()
    try:
        if 'atencao_dias' in request.data:
            it.atencao_dias = _criticos_prazo(request.data.get('atencao_dias'), 'atencao_dias', 1)
        if 'excesso_dias' in request.data:
            it.excesso_dias = _criticos_prazo(request.data.get('excesso_dias'), 'excesso_dias', 0)
    except ValueError as exc:
        return Response({'erro': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    if 'atencao_dias' in request.data or 'excesso_dias' in request.data:
        from .itens_criticos import regra
        rg = regra(it, it.lista)
        msg = _criticos_prazos_ok(rg['atencao_dias'], rg['excesso_dias'], None)
        if msg:
            return Response({'erro': msg}, status=status.HTTP_400_BAD_REQUEST)
    it.save()
    return Response(_criticos_item_dict(it))


def _criticos_lista_campos(dados, lista):
    """Valida e aplica os campos da lista; devolve a mensagem de erro ou None."""
    from . import itens_criticos

    if 'nome' in dados:
        nome = str(dados.get('nome') or '').strip()[:80]
        if not nome:
            return 'Informe o nome da lista.'
        lista.nome = nome
    if dados.get('visualizacao') not in (None, ''):
        # 15/12/2026: em qual visualização a lista aparece.
        from .models import VisualizacaoCritica
        v = VisualizacaoCritica.objects.filter(pk=dados.get('visualizacao')).first() if str(dados.get('visualizacao')).isdigit() else None
        if not v:
            return 'Visualização não encontrada.'
        lista.visualizacao = v
    for campo in ('filial', 'base_dias', 'atencao_dias'):
        if campo in dados:
            try:
                v = int(dados.get(campo))
            except (TypeError, ValueError):
                return f'{campo} inválido.'
            if campo == 'base_dias' and v not in itens_criticos.BASES:
                return f'A média do consumo deve ser de {", ".join(map(str, itens_criticos.BASES))} dias.'
            if campo == 'atencao_dias' and not 1 <= v <= 365:
                return 'O aviso de atenção deve ficar entre 1 e 365 dias.'
            setattr(lista, campo, v)
    if 'excesso_dias' in dados:
        v = dados.get('excesso_dias')
        if v in (None, '', 0, '0'):
            lista.excesso_dias = None
        else:
            try:
                lista.excesso_dias = int(v)
            except (TypeError, ValueError):
                return 'excesso_dias inválido.'
            if lista.excesso_dias <= lista.atencao_dias:
                return 'O excesso precisa ser maior que o prazo de atenção.'
    if 'icone' in dados:
        lista.icone = str(dados.get('icone') or '')[:40]
    if 'regras_secao' in dados:
        bruto = dados.get('regras_secao') or {}
        if not isinstance(bruto, dict):
            return 'regras_secao inválido.'
        regras = {}
        try:
            for secao, r in bruto.items():
                r = r or {}
                at = _criticos_prazo(r.get('atencao_dias'), 'atencao_dias', 1)
                ex = _criticos_prazo(r.get('excesso_dias'), 'excesso_dias', 0)
                msg = _criticos_prazos_ok(at, ex, lista.atencao_dias)
                if msg:
                    return f'{secao}: {msg}'
                if at is not None or ex is not None:
                    regras[str(secao)[:60]] = {k: v for k, v in (('atencao_dias', at), ('excesso_dias', ex)) if v is not None}
        except ValueError as exc:
            return str(exc)
        lista.regras_secao = regras
    return None


@api_view(['POST'])
def almoxarifado_criticos_listas(request):
    """Cria uma lista: {nome, filial, base_dias, atencao_dias, excesso_dias?, pessoal?}. Pessoal: qualquer um do Suprimentos."""
    from .models import ListaCritica

    pessoal = request.data.get('pessoal') in (True, 'true', '1', 1)
    erro = _almox_acesso(request) if pessoal else _almox_acesso(request, editar=True)
    if erro:
        return erro
    lista = ListaCritica(ordem=(ListaCritica.objects.order_by('-ordem').values_list('ordem', flat=True).first() or 0) + 1,
                         dono=request.user if pessoal else None)
    msg = _criticos_lista_campos({'nome': '', **request.data}, lista)
    if msg:
        return Response({'erro': msg}, status=status.HTTP_400_BAD_REQUEST)
    if not lista.visualizacao_id:
        from .models import VisualizacaoCritica
        lista.visualizacao = VisualizacaoCritica.objects.first()
    lista.save()
    from . import itens_criticos
    return Response(itens_criticos.lista_dict(lista), status=status.HTTP_201_CREATED)


def _criticos_vis_nome(request, atual=None):
    from .models import VisualizacaoCritica

    nome = str(request.data.get('nome') or '').strip()[:60]
    if not nome:
        return None, 'Informe o nome da visualização.'
    if VisualizacaoCritica.objects.filter(nome__iexact=nome).exclude(pk=getattr(atual, 'pk', None)).exists():
        return None, 'Já existe uma visualização com esse nome.'
    return nome, None


@api_view(['POST'])
def almoxarifado_criticos_visualizacoes(request):
    """15/12/2026: cria uma visualização {nome} (quem edita as listas da empresa)."""
    from .models import VisualizacaoCritica

    erro = _almox_acesso(request, editar=True)
    if erro:
        return erro
    nome, msg = _criticos_vis_nome(request)
    if msg:
        return Response({'erro': msg}, status=status.HTTP_400_BAD_REQUEST)
    ordem = (VisualizacaoCritica.objects.order_by('-ordem').values_list('ordem', flat=True).first() or 0) + 1
    v = VisualizacaoCritica.objects.create(nome=nome, ordem=ordem, criado_por=request.user)
    return Response({'id': v.id, 'nome': v.nome, 'ordem': v.ordem}, status=status.HTTP_201_CREATED)


@api_view(['PATCH', 'DELETE'])
def almoxarifado_criticos_visualizacao(request, pk):
    """15/12/2026: renomeia {nome} ou apaga (só vazia de listas da empresa; as pessoais vão para a primeira)."""
    from .models import VisualizacaoCritica

    erro = _almox_acesso(request, editar=True)
    if erro:
        return erro
    v = VisualizacaoCritica.objects.filter(pk=pk).first()
    if not v:
        return Response({'erro': 'Visualização não encontrada.'}, status=status.HTTP_404_NOT_FOUND)
    if request.method == 'DELETE':
        if v.listas.filter(dono__isnull=True).exists():
            return Response({'erro': 'Mova ou apague as listas desta visualização antes.'}, status=status.HTTP_400_BAD_REQUEST)
        if VisualizacaoCritica.objects.count() <= 1:
            return Response({'erro': 'Precisa ficar ao menos uma visualização.'}, status=status.HTTP_400_BAD_REQUEST)
        primeira = VisualizacaoCritica.objects.exclude(pk=v.pk).first()
        v.listas.update(visualizacao=primeira)
        v.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    nome, msg = _criticos_vis_nome(request, v)
    if msg:
        return Response({'erro': msg}, status=status.HTTP_400_BAD_REQUEST)
    v.nome = nome
    v.save(update_fields=['nome'])
    return Response({'id': v.id, 'nome': v.nome, 'ordem': v.ordem})


@api_view(['PATCH', 'DELETE'])
def almoxarifado_criticos_lista(request, pk):
    from .models import ListaCritica
    from . import itens_criticos

    lista = ListaCritica.objects.filter(pk=pk).first()
    if not lista:
        return Response({'erro': 'Lista não encontrada.'}, status=status.HTTP_404_NOT_FOUND)
    erro = _criticos_editar_lista(request, lista)
    if erro:
        return erro
    if request.method == 'DELETE':
        lista.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    msg = _criticos_lista_campos(request.data, lista)
    if msg:
        return Response({'erro': msg}, status=status.HTTP_400_BAD_REQUEST)
    removidos = 0
    if 'remover_secoes' in request.data:
        # 10/12/2026: tirar uma seção inteira = tirar os itens dela (não voltam pelo grupo do SGA) e o prazo dela.
        secoes = [str(x)[:60] for x in (request.data.get('remover_secoes') or []) if str(x).strip()]
        if secoes:
            itens = lista.itens.filter(secao__in=secoes)
            cods = list(itens.values_list('codigo', flat=True))
            if lista.grupos_sga and cods:
                lista.codigos_fora = sorted({*(lista.codigos_fora or []), *cods})
            removidos = itens.delete()[0]
            lista.regras_secao = {k: v for k, v in (lista.regras_secao or {}).items() if k not in secoes}
    secionados = 0
    if 'secao_sem_secao' in request.data:
        # 15/12/2026: pôr uma seção em todos os itens da lista que estão "sem seção" (os antigos, incluídos à mão).
        secao = str(request.data.get('secao_sem_secao') or '').strip()[:60]
        if not secao:
            return Response({'erro': 'Informe a seção.'}, status=status.HTTP_400_BAD_REQUEST)
        secionados = lista.itens.filter(secao='').update(secao=secao)
    if 'codigos_fora' in request.data:
        # Só para "deixar voltar" (esvaziar ou tirar alguns): não aceita código que não estava lá.
        manter = {int(c) for c in (request.data.get('codigos_fora') or []) if str(c).isdigit()}
        lista.codigos_fora = [c for c in (lista.codigos_fora or []) if c in manter]
    entraram = 0
    if 'grupos_sga' in request.data:
        bruto = request.data.get('grupos_sga') or []
        try:
            cods = list(dict.fromkeys(int(g.get('codigo') if isinstance(g, dict) else g) for g in bruto))
        except (TypeError, ValueError, AttributeError):
            return Response({'erro': 'grupos_sga inválido.'}, status=status.HTTP_400_BAD_REQUEST)
        antes = set(itens_criticos.codigos_grupos(lista))
        try:
            from . import almoxarifado as ax
            df, erp, _ = ax._preparado(lista.filial)
            nome, _, pai = ax.arvore(erp['grupos'])
        except Exception as exc:
            logger.exception('itens críticos: grupos do SGA')
            return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)
        desconhecidos = [c for c in cods if c not in nome]
        if desconhecidos:
            return Response({'erro': f'Grupo {desconhecidos[0]} não existe no SGA.'}, status=status.HTTP_400_BAD_REQUEST)
        lista.grupos_sga = [{'codigo': c, 'nome': nome[c]} for c in cods]
        lista.save()
        # Grupo recém-escolhido: a carga dele é a base da lista, sem selo "Novo".
        entraram = itens_criticos.sincronizar(lista, df, pai, grupos=[c for c in cods if c not in antes], inicial=True)
    else:
        lista.save()
    return Response({**itens_criticos.lista_dict(lista), 'entraram': entraram, 'removidos': removidos, 'secionados': secionados})


@api_view(['GET'])
def almoxarifado_criticos_grupos(request):
    """Grupos do SGA com item ativo, para a lista acompanhar (?filial)."""
    from . import itens_criticos

    erro = _almox_acesso(request, editar=True)
    if erro:
        return erro
    try:
        filial = int(request.query_params.get('filial') or 0)
    except (TypeError, ValueError):
        filial = 0
    try:
        return Response({'grupos': itens_criticos.grupos_disponiveis(filial)})
    except Exception as exc:
        logger.exception('itens críticos: grupos do SGA')
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)


@api_view(['GET'])
def almoxarifado_posicao(request):
    """Posição do Estoque (relatório 02.1 do SGA): ?filial=0|1|3|5|todas &data=AAAA-MM-DD &grupo= &item=
    &local= &negativo=1 &ordem=grupo,nome,codigo."""
    from . import posicao_estoque

    erro = _almox_acesso(request, tela='posicao')
    if erro:
        return erro
    q = request.query_params
    filial, erro = _almox_filial(q.get('filial'))
    if erro:
        return erro
    dia = None
    if q.get('data'):
        try:
            dia = _cat_data(q.get('data'))
        except ValueError:
            return Response({'erro': 'Data inválida (use AAAA-MM-DD).'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        grupo = int(q.get('grupo')) if q.get('grupo') else None
    except ValueError:
        return Response({'erro': 'Grupo inválido.'}, status=status.HTTP_400_BAD_REQUEST)
    ordem = [o for o in (q.get('ordem') or '').split(',') if o in posicao_estoque.ORDENS]
    try:
        dados = posicao_estoque.posicao(filial, dia, galm=grupo, item=q.get('item') or '', local=q.get('local') or '',
                                        negativo=q.get('negativo') in ('1', 'true', 'sim'), ordem=ordem)
    except Exception as exc:
        logger.exception('posição do estoque')
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)
    return Response(dados)


@api_view(['GET'])
def almoxarifado_criticos_embalagens(request):
    """Resumo das embalagens: custo das baixas do grupo EMBALAGEM ÷ receita bruta, mês a mês (?ano, ?filial)."""
    from . import embalagens_resumo

    erro = _almox_acesso(request, tela='criticos')
    if erro:
        return erro
    try:
        ano = int(request.query_params.get('ano') or 0) or None
        f = request.query_params.get('filial')
        filial = int(f) if f not in (None, '', 'todas') else None
    except ValueError:
        return Response({'erro': 'Parâmetros inválidos.'}, status=status.HTTP_400_BAD_REQUEST)
    if ano and not 2015 <= ano <= 2100:
        return Response({'erro': 'Ano inválido.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        return Response(embalagens_resumo.resumo(ano, filial))
    except Exception as exc:
        logger.exception('resumo das embalagens')
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)


@api_view(['GET'])
def almoxarifado_minhas_listas(request):
    """
    14/12/2026: as listas pessoais de quem pede, só com os códigos (sem SGA) — o Almoxarifado usa para filtrar
    e para marcar/desmarcar o item. Incluir/tirar usa os mesmos endereços dos Itens Críticos.
    """
    from .models import ListaCritica

    erro = _almox_acesso(request)
    if erro:
        return erro
    listas = ListaCritica.objects.filter(dono=request.user).prefetch_related('itens').order_by('ordem', 'id')
    return Response([{'id': l.id, 'nome': l.nome, 'filial': l.filial,
                      'itens': [{'id': it.id, 'codigo': it.codigo} for it in l.itens.all()]} for l in listas])


@api_view(['GET', 'PUT'])
def almoxarifado_observacoes_compra(request):
    """
    14/12/2026: observação compartilhada por compra (requisição × item), ao lado da previsão de entrega.
    GET → {"<requisicao>:<codigo>": {texto, autor, em}} (últimos 400 dias). PUT {requisicao, codigo, texto}
    grava; texto vazio apaga. Fica fora do cache do painel do almoxarifado: muda a toda hora.
    """
    from datetime import timedelta

    from django.utils import timezone

    from .models import ObservacaoCompra

    erro = _almox_acesso(request)
    if erro:
        return erro
    if request.method == 'GET':
        desde = timezone.now() - timedelta(days=400)
        obs = ObservacaoCompra.objects.filter(atualizado_em__gte=desde).select_related('autor')
        return Response({f'{o.requisicao}:{o.codigo}': _obs_compra_dict(o) for o in obs})
    try:
        requisicao, codigo = int(request.data.get('requisicao')), int(request.data.get('codigo'))
    except (TypeError, ValueError):
        return Response({'erro': 'Informe a requisição e o item.'}, status=status.HTTP_400_BAD_REQUEST)
    if requisicao <= 0 or codigo <= 0:
        return Response({'erro': 'Informe a requisição e o item.'}, status=status.HTTP_400_BAD_REQUEST)
    texto = str(request.data.get('texto') or '').strip()[:300]
    if not texto:
        ObservacaoCompra.objects.filter(requisicao=requisicao, codigo=codigo).delete()
        return Response({'chave': f'{requisicao}:{codigo}', 'obs': None})
    o, _ = ObservacaoCompra.objects.update_or_create(requisicao=requisicao, codigo=codigo,
                                                     defaults={'texto': texto, 'autor': request.user})
    return Response({'chave': f'{requisicao}:{codigo}', 'obs': _obs_compra_dict(o)})


@api_view(['GET', 'PUT'])
def almoxarifado_observacoes_item(request):
    """
    16/12/2026: observação compartilhada por item do almoxarifado. GET → {"<codigo>": {texto, autor, em}};
    PUT {codigo, texto} grava; texto vazio apaga.
    """
    from .models import ObservacaoItem

    erro = _almox_acesso(request)
    if erro:
        return erro
    if request.method == 'GET':
        return Response({str(o.codigo): _obs_compra_dict(o) for o in ObservacaoItem.objects.select_related('autor')})
    try:
        codigo = int(request.data.get('codigo'))
    except (TypeError, ValueError):
        return Response({'erro': 'Informe o item.'}, status=status.HTTP_400_BAD_REQUEST)
    if codigo <= 0:
        return Response({'erro': 'Informe o item.'}, status=status.HTTP_400_BAD_REQUEST)
    texto = str(request.data.get('texto') or '').strip()[:300]
    if not texto:
        ObservacaoItem.objects.filter(codigo=codigo).delete()
        return Response({'chave': str(codigo), 'obs': None})
    o, _ = ObservacaoItem.objects.update_or_create(codigo=codigo, defaults={'texto': texto, 'autor': request.user})
    return Response({'chave': str(codigo), 'obs': _obs_compra_dict(o)})


@api_view(['GET'])
def almoxarifado_serie_item(request, codigo):
    """16/12/2026: consumo de um item em barras para o detalhe do Almoxarifado (mesma série do Insumos, mas
    com o acesso do Suprimentos): ?filial=0|…|todas &passo=semana|mes|ano."""
    from . import almox_insumos

    erro = _almox_acesso(request)
    if erro:
        return erro
    filial, erro = _almox_filial(request.GET.get('filial'))
    if erro:
        return erro
    passo = request.GET.get('passo') or 'mes'
    if passo not in almox_insumos.PASSOS_SERIE:
        return Response({'erro': 'passo deve ser semana, mes ou ano.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        return Response(almox_insumos.serie_item(codigo, filial, passo))
    except Exception as exc:
        logger.exception('série do item do almoxarifado')
        return Response({'erro': f'Falha na consulta ao SGA: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)


def _obs_compra_dict(o) -> dict:
    u = o.autor
    return {'texto': o.texto, 'autor': (u.get_full_name() or u.username) if u else '', 'em': o.atualizado_em}

"""App Comercial Agro (pedido de 19/11/2026, protótipo "App Comercial Agro").

Vendedor e representante registram contato com produtor (visita, ligação,
WhatsApp), mantêm o perfil do produtor (área, culturas, calagem, análise de
solo → potencial em t/ano) e fazem cotação. Toda cotação passa pelo gestor
(aprova, recusa ou contrapropõe) — decisão do usuário: "começamos com todas";
a regra "só fora do preço padrão" fica pronta em regras.APROVAR_TODAS.
Aprovada, entra na fila do vendedor interno, que lança no SGA (Minerion) e
informa o nº do pedido; o app lê o pedido no SGA e confere com a cotação.

Módulo separado de Pedidos de Venda (pedidosVenda) por escolha do usuário; só a
leitura do SGA é reaproveitada (pedidosVenda.erp). O app nunca grava no SGA.
"""
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models

from . import regras



def nome_usuario(user) -> str:
    """Nome para mostrar: o do Colaborador (RH), senão first/last name, senão o login.

    01/12/2026: muitos usuários não têm first/last_name e apareciam como "jian.teste".
    Quem lista muitos vendedores deve usar select_related('vendedor__user__colaborador').
    """
    if not user:
        return ''
    try:
        colab = user.colaborador
    except Exception:  # sem Colaborador (RelatedObjectDoesNotExist) ou app de RH fora
        colab = None
    nome = (getattr(colab, 'nome', '') or '').strip()
    return nome.title() if nome else (user.get_full_name() or user.username)

class VendedorAgro(models.Model):
    """Usuário do ManagerDB ↔ códigos REPCOD do SGA (uma pessoa tem um código por região)."""

    PAPEL_CHOICES = [
        ('VENDEDOR', 'Vendedor externo'),
        ('INTERNO', 'Vendedor interno'),   # 14/12/2026: pedido do usuário; só rótulo, nenhuma regra muda por papel
        ('REPRESENTANTE', 'Representante'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='vendedor_agro')
    papel = models.CharField(max_length=15, choices=PAPEL_CHOICES, default='VENDEDOR')
    carteira = models.CharField(max_length=60, blank=True, default='', help_text='Ex.: "C2 · Centro"')
    repcods = models.JSONField(default=list, blank=True, help_text='Códigos REPCOD do SGA')
    municipios = models.JSONField(default=list, blank=True, help_text='Território: códigos IBGE dos municípios do vendedor')
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Vendedor agro'
        verbose_name_plural = 'Vendedores agro'
        ordering = ['user__first_name', 'user__username']

    def __str__(self):
        return self.nome

    @property
    def nome(self) -> str:
        return nome_usuario(self.user)


class MetaAgro(models.Model):
    """Meta de volume do vendedor no ano (safra = ano civil, decisão de 19/11)."""

    vendedor = models.ForeignKey(VendedorAgro, on_delete=models.CASCADE, related_name='metas')
    ano = models.PositiveIntegerField()
    toneladas = models.DecimalField(max_digits=12, decimal_places=1)

    class Meta:
        unique_together = [('vendedor', 'ano')]
        ordering = ['-ano']


class Produtor(models.Model):
    """Cliente da casa (código do SGA) ou prospect. O perfil fica aqui: preenche uma vez, confirma a cada ano."""

    TIPO_CHOICES = [('PRODUTOR', 'Produtor'), ('REVENDA', 'Revenda'), ('COOPERATIVA', 'Cooperativa')]
    FORNECEDOR_CHOICES = [
        ('CONCORRENTE', 'Concorrente local'),
        ('COOPERATIVA', 'Cooperativa'),
        ('REVENDA', 'Revenda'),
        ('NAO_APLICA', 'Não aplica calcário'),
    ]
    FRETE_CHOICES = [('POSTO', 'Posto fazenda'), ('FOB', 'FOB')]
    CADASTRO_CHOICES = [
        ('PROSPECT', 'Prospect'),           # só no app; o interno ainda vai cadastrar no SGA
        ('CADASTRADO', 'Cadastrado no SGA'),
    ]

    nome = models.CharField(max_length=150)
    documento = models.CharField(max_length=20, blank=True, default='')
    whatsapp = models.CharField(max_length=30, blank=True, default='')
    municipio = models.CharField(max_length=80, blank=True, default='')
    tipo = models.CharField(max_length=12, choices=TIPO_CHOICES, default='PRODUTOR')
    cliente_sga = models.IntegerField(null=True, blank=True, unique=True)
    raio_atuacao_km = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text='Revenda/cooperativa: o volume comprado é espalhado pelos municípios neste raio')
    cadastro = models.CharField(max_length=12, choices=CADASTRO_CHOICES, default='PROSPECT', db_index=True)
    # Como entrou no app: já era cliente do SGA ou chegou como prospect (conta "prospects novos").
    origem = models.CharField(max_length=8, choices=[('SGA', 'Cliente do SGA'), ('PROSPECT', 'Prospect')], default='PROSPECT')
    vendedor = models.ForeignKey(VendedorAgro, on_delete=models.SET_NULL, null=True, blank=True, related_name='produtores')

    # Concorrência (o que ele paga hoje)
    fornecedor_atual = models.CharField(max_length=12, choices=FORNECEDOR_CHOICES, blank=True, default='')
    concorrente_nome = models.CharField(max_length=100, blank=True, default='')
    preco_concorrente = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    frete_concorrente = models.CharField(max_length=6, choices=FRETE_CHOICES, blank=True, default='')

    # Perfil do produtor
    area_ha = models.DecimalField(max_digits=10, decimal_places=1, null=True, blank=True)
    # 16/12/2026 (pedido do Lucas): área irrigada por pivô, área arrendada e se produz sementes.
    area_pivo_ha = models.DecimalField(max_digits=10, decimal_places=1, null=True, blank=True)
    area_arrendada_ha = models.DecimalField(max_digits=10, decimal_places=1, null=True, blank=True)
    sementeira = models.BooleanField(null=True, blank=True, help_text='Fazenda sementeira (produtora de sementes)')
    culturas = models.JSONField(default=list, blank=True)
    ciclo_anos = models.PositiveSmallIntegerField(null=True, blank=True, help_text='Aplica calcário a cada N anos; 0 = não aplica')
    ultima_aplicacao = models.PositiveSmallIntegerField(null=True, blank=True)
    dose_t_ha = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    cooperativa = models.CharField(max_length=100, blank=True, default='')
    faz_analise = models.BooleanField(null=True, blank=True)
    laudo = models.FileField(upload_to='comercialAgro/laudos/', null=True, blank=True)
    coleta_oferecida = models.BooleanField(default=False)
    perfil_confirmado_ano = models.PositiveSmallIntegerField(null=True, blank=True)
    # 16/12/2026: prospect criado no celular sem internet (duas visitas offline ao mesmo prospect = um produtor só).
    id_offline = models.CharField(max_length=40, null=True, blank=True, unique=True)

    # Imóvel no CAR (ligado pelo check-in da visita ou pela prospecção)
    car_codigo = models.CharField(max_length=60, blank=True, default='', db_index=True)

    # Pedido de ajuste de cadastro para o interno fazer no SGA (texto livre; vazio = nada pendente)
    ajuste_cadastro = models.TextField(blank=True, default='')
    ajuste_pedido_em = models.DateTimeField(null=True, blank=True)

    criado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)
    cadastrado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    cadastrado_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Produtor'
        verbose_name_plural = 'Produtores'
        ordering = ['nome']

    def __str__(self):
        return self.nome

    @property
    def potencial_t(self) -> float | None:
        return regras.potencial(self.area_ha, self.dose_t_ha, self.ciclo_anos)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # 22/12/2026: car_codigo é o imóvel "principal"; todo imóvel que passa por ele fica na lista do produtor
        # (cliente com várias propriedades). Um imóvel é de um produtor só: o último a ligar fica com ele.
        if self.car_codigo:
            # 29/12/2026: a mesma fazenda pode ser de vários clientes (família com cadastros separados): só acrescenta.
            ImovelProdutor.objects.get_or_create(produtor=self, codigo=self.car_codigo)


class Contato(models.Model):
    """Todo contato termina com próximo passo e data (regra do protótipo)."""

    TIPO_CHOICES = [('VISITA', 'Visita'), ('LIGACAO', 'Ligação'), ('WHATSAPP', 'WhatsApp')]
    RESULTADO_CHOICES = [
        ('INTERESSADO', 'Interessado · pediu cotação'),
        ('RELACIONAMENTO', 'Relacionamento, sem demanda agora'),
        ('PERDIDO', 'Perdido para concorrente'),
    ]

    produtor = models.ForeignKey(Produtor, on_delete=models.CASCADE, related_name='contatos')
    vendedor = models.ForeignKey(VendedorAgro, on_delete=models.SET_NULL, null=True, blank=True, related_name='contatos')
    autor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    tipo = models.CharField(max_length=10, choices=TIPO_CHOICES, default='VISITA')
    data_hora = models.DateTimeField()
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    resultado = models.CharField(max_length=15, choices=RESULTADO_CHOICES)
    observacao = models.TextField(blank=True, default='')
    proximo_passo = models.CharField(max_length=200)
    proximo_data = models.DateField(db_index=True)
    proximo_feito_em = models.DateTimeField(null=True, blank=True)
    # 15/12/2026: cálculo de calagem feito no popup durante o contato (formulário + resultado).
    calagem = models.JSONField(default=dict, blank=True)
    # 16/12/2026: visita registrada sem internet; o 2º envio do mesmo id devolve a mesma visita.
    id_offline = models.CharField(max_length=40, null=True, blank=True, unique=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-data_hora']


class Cotacao(models.Model):
    STATUS_CHOICES = [
        ('AGUARDANDO', 'Aguardando o gestor'),
        ('CONTRAPROPOSTA', 'Contraproposta para responder'),
        ('APROVADA', 'Aprovada · vendedor confirma o pedido'),
        ('CONFIRMADA', 'Pedido confirmado · aguardando lançamento'),
        ('LANCADA', 'Lançada no SGA'),
        ('RECUSADA', 'Recusada'),
        ('DESISTIU', 'Cliente não aceitou'),
    ]
    ABERTOS = ('AGUARDANDO', 'CONTRAPROPOSTA', 'APROVADA', 'CONFIRMADA')
    CONDICAO_CHOICES = [
        ('', 'Sem condição'),
        ('SINAL30', 'Sinal de 30% na programação'),
        ('VOLUME_MIN', 'Volume mínimo'),
    ]

    produtor = models.ForeignKey(Produtor, on_delete=models.PROTECT, related_name='cotacoes')
    contato = models.ForeignKey(Contato, on_delete=models.SET_NULL, null=True, blank=True, related_name='cotacoes')
    vendedor = models.ForeignKey(VendedorAgro, on_delete=models.SET_NULL, null=True, blank=True, related_name='cotacoes')
    autor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='AGUARDANDO', db_index=True)

    produto_cod = models.IntegerField()
    produto_nome = models.CharField(max_length=150)
    unidade = models.CharField(max_length=6, blank=True, default='TN')
    filial = models.IntegerField(default=0)
    volume_t = models.DecimalField(max_digits=12, decimal_places=2)
    retirada = models.DateField(help_text='Mês previsto de retirada (dia 1º)')
    preco = models.DecimalField(max_digits=10, decimal_places=2, help_text='R$/t FOB fábrica')
    preco_padrao = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    prazo_dias = models.PositiveSmallIntegerField(default=0)
    # 10/12/2026: data combinada com o cliente em vez de 30/60/90. O prazo_dias passa a ser
    # os dias de hoje até ela (é o que entra no equivalente à vista e na conferência).
    data_pagamento = models.DateField(null=True, blank=True)
    # 15/12/2026: pagamento em parcelas iguais, cada uma num dia (ISO, em ordem). O prazo_dias vira o
    # prazo médio (é o que entra no equivalente à vista); a conferência usa o último vencimento.
    parcelas = models.JSONField(default=list, blank=True)
    justificativa = models.TextField(blank=True, default='')
    # 15/12/2026: bonificação em R$/t. A nota sai no preço cheio com mais quantidade: o cliente paga
    # volume × preço e leva volume × preço ÷ (preço − bonificação), como se o preço fosse preço − bonificação.
    bonificacao = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    # 16/12/2026: conta da bonificação (planilha do Lucas): MAIS = Q·b ÷ (P − b); COMPLEMENTO = Q·b ÷ P.
    bonificacao_tipo = models.CharField(max_length=12, choices=[('MAIS', '+ Bonificação'), ('COMPLEMENTO', 'Complemento')],
                                        default='MAIS')
    # 16/12/2026: preço de venda de referência da bonificação (padrão R$ 90 no app); vazio = o preço da cotação.
    bonificacao_base = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    # 29/12/2026: frete e espalhação (R$/t) cobrados à parte, como no orçamento em Excel do comercial;
    # entram na aprovação do gestor. Vazio = sem frete (FOB) / sem espalhação.
    frete_t = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    espalhacao_t = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    # Editada pelo vendedor antes do cliente fechar (volta para a regra de aprovação).
    editada_em = models.DateTimeField(null=True, blank=True)
    calagem = models.JSONField(default=dict, blank=True)
    pendencia_credito = models.CharField(max_length=200, blank=True, default='')

    # Decisão do gestor (aprovação, recusa ou contraproposta)
    decidido_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    decidido_em = models.DateTimeField(null=True, blank=True)
    aprovada_direto = models.BooleanField(default=False, help_text='Aprovada na hora (preço padrão) sem passar pelo gestor')
    contra_preco = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    contra_prazo = models.PositiveSmallIntegerField(null=True, blank=True)
    contra_condicao = models.CharField(max_length=12, choices=CONDICAO_CHOICES, blank=True, default='')
    recado = models.TextField(blank=True, default='')
    respondida_em = models.DateTimeField(null=True, blank=True)
    aprovada_em = models.DateTimeField(null=True, blank=True, help_text='Aprovada pelo gestor (ou na hora)')

    # 10/12/2026: aprovada, o vendedor confirma o pedido com o cliente; só aí entra na fila do interno.
    confirmada_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    confirmada_em = models.DateTimeField(null=True, blank=True, help_text='Entrou na fila do interno')

    # Lançamento no SGA pelo interno e conferência
    pedido_sga = models.IntegerField(null=True, blank=True, db_index=True)
    lancado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    lancado_em = models.DateTimeField(null=True, blank=True)
    conferencia = models.JSONField(default=dict, blank=True)
    divergente = models.BooleanField(default=False)
    corrigido_em = models.DateTimeField(null=True, blank=True)
    # Vínculo com o pedido achado sozinho no SGA (cliente + produto, lançado depois da confirmação).
    vinculo_automatico = models.BooleanField(default=False)
    candidatos = models.JSONField(default=list, blank=True, help_text='Pedidos do SGA que podem ser desta cotação (mais de um)')

    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-criado_em']
        verbose_name = 'Cotação'
        verbose_name_plural = 'Cotações'

    @property
    def preco_final(self) -> Decimal:
        """Preço que vale: o da contraproposta aceita ou o pedido."""
        return self.contra_preco if self.contra_preco is not None and self.respondida_em else self.preco

    @property
    def preco_liquido(self) -> Decimal:
        """Preço efetivo por tonelada entregue (é o que vale na aprovação e na margem): ver regras.preco_liquido."""
        return regras.preco_liquido(self.preco_final, self.bonificacao, self.bonificacao_tipo, self.bonificacao_base)

    @property
    def volume_bonificado(self) -> Decimal:
        """Toneladas a mais na nota por causa da bonificação."""
        return regras.volume_bonificado(self.volume_t, self.preco_final, self.bonificacao, self.bonificacao_tipo,
                                        self.bonificacao_base)

    @property
    def volume_nota(self) -> Decimal:
        return self.volume_t + self.volume_bonificado

    @property
    def prazo_final(self) -> int:
        return self.contra_prazo if self.contra_prazo is not None and self.respondida_em else self.prazo_dias


class OrcamentoAgro(models.Model):
    """
    29/12/2026: orçamento entregue ao cliente (modelo "ORÇAMENTO (EXCEL).xlsx"), emitido a partir da cotação.
    Os valores ficam congelados em `dados` na emissão: reimprimir dá o mesmo documento mesmo que a cotação
    ou o cadastro do cliente mudem depois. Número sequencial por ano (numero/ano).
    """
    cotacao = models.ForeignKey(Cotacao, on_delete=models.CASCADE, related_name='orcamentos')
    ano = models.PositiveSmallIntegerField()
    numero = models.PositiveIntegerField()
    validade_dias = models.PositiveSmallIntegerField(default=30)
    forma_pagamento = models.CharField(max_length=120, blank=True, default='')
    observacao = models.TextField(blank=True, default='')
    dados = models.JSONField(default=dict)
    emitido_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    emitido_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-emitido_em']
        constraints = [models.UniqueConstraint(fields=['ano', 'numero'], name='orcamento_agro_numero_ano')]

    def __str__(self):
        return f'Orçamento {self.numero}/{self.ano}'


class AreaPlantada(models.Model):
    """IBGE/PAM (SIDRA tabela 5457, variável 8331): hectares plantados por município, cultura e ano."""

    ano = models.PositiveSmallIntegerField()
    municipio_ibge = models.IntegerField(db_index=True)
    municipio = models.CharField(max_length=80)
    cultura = models.CharField(max_length=30)
    hectares = models.DecimalField(max_digits=12, decimal_places=1)

    class Meta:
        unique_together = [('ano', 'municipio_ibge', 'cultura')]


class ImovelCar(models.Model):
    """Imóvel rural do CAR/SICAR (camada pública sicar_imoveis_rs), guardado ao consultar.

    O CAR público não traz nome nem CPF do dono: o vínculo com o produtor é feito pelo
    vendedor (check-in na visita ou "registrar visita" a partir da prospecção).
    """

    codigo = models.CharField(max_length=60, unique=True)
    municipio_ibge = models.IntegerField(db_index=True)
    municipio = models.CharField(max_length=80)
    area_ha = models.DecimalField(max_digits=12, decimal_places=2)
    modulos_fiscais = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    status = models.CharField(max_length=4, blank=True, default='')
    tipo = models.CharField(max_length=4, blank=True, default='')
    latitude = models.DecimalField(max_digits=9, decimal_places=6)
    longitude = models.DecimalField(max_digits=9, decimal_places=6)
    geometria = models.JSONField(default=dict, blank=True, help_text='GeoJSON (MultiPolygon), coordenadas com 5 casas')
    lavoura_ha = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    lavoura_pct = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    lavoura_ano = models.PositiveSmallIntegerField(null=True, blank=True)
    buscado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-area_ha']


class ImovelProdutor(models.Model):
    """22/12/2026: imóveis do CAR de um produtor (um cliente pode ter várias propriedades).

    Entra pelo car_codigo do produtor (visita, prospecção, check-in) ou pelo "Ligar ao cliente" da prospecção.
    """

    produtor = models.ForeignKey(Produtor, on_delete=models.CASCADE, related_name='imoveis')
    # 29/12/2026: deixou de ser único — a mesma fazenda pode ter vários clientes (pai, filhos, cônjuge com
    # cadastros separados no SGA que compram para o mesmo local). Único é o par produtor + imóvel.
    codigo = models.CharField(max_length=60, db_index=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['criado_em']
        constraints = [models.UniqueConstraint(fields=['produtor', 'codigo'], name='imovel_produtor_unico')]

    def __str__(self):
        return f'{self.produtor} · {self.codigo}'


class BuscaCarMunicipio(models.Model):
    """Quando a lista de imóveis do município foi baixada do CAR (refaz depois de 30 dias)."""

    municipio_ibge = models.IntegerField(unique=True)
    area_minima = models.DecimalField(max_digits=8, decimal_places=1)
    total = models.PositiveIntegerField(default=0)
    buscado_em = models.DateTimeField(auto_now=True)


class CenarioMercado(models.Model):
    """Premissas do potencial da DB no Mercado por município: uma linha só, a oficial, que o gestor salva."""

    t_ha = models.DecimalField('meta da DB (t/ha/ano)', max_digits=6, decimal_places=3, default=0.25)
    dose_t_ha = models.DecimalField('calagem do mercado (t/ha)', max_digits=5, decimal_places=2, default=2)
    ciclo_anos = models.PositiveSmallIntegerField(default=4)
    culturas = models.JSONField(default=list, blank=True, help_text='culturas do IBGE/PAM que entram na área; vazio = todas')
    sem_duplo = models.BooleanField('verão e inverno na mesma terra contam uma vez', default=True)
    crescimento_pct = models.DecimalField('crescimento das vendas (% a.a.)', max_digits=5, decimal_places=1, default=10)
    # Por estado: {"51": {"dose": 3, "ciclo": 3, "consumo_t": 13710700}} — vazio = usa o geral.
    por_uf = models.JSONField(default=dict, blank=True)
    calibrar = models.BooleanField('ajustar o mercado ao consumo real (ABRACAL)', default=False)
    conc_raio_km = models.PositiveSmallIntegerField('raio da concorrência (km)', default=100)
    conc_reducao_pct = models.DecimalField('cada concorrente no raio tira (%)', max_digits=4, decimal_places=1, default=10)
    conc_piso_pct = models.DecimalField('piso do potencial com concorrência (%)', max_digits=4, decimal_places=1, default=40)
    titulares_db = models.JSONField(default=list, blank=True, help_text='Titulares de lavra na ANM que são da DB (não contam como concorrente)')
    capacidade_mes_t = models.DecimalField('capacidade de carregamento (t/mês)', max_digits=10, decimal_places=0, null=True, blank=True)
    atualizado_em = models.DateTimeField(auto_now=True)
    atualizado_por = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    @classmethod
    def atual(cls) -> 'CenarioMercado':
        return cls.objects.order_by('id').first() or cls.objects.create()



class PedreiraAnm(models.Model):
    """Lavra de calcário agrícola ativa na ANM (SIGMINE: uso "Corretivo de solo"/"Fertilizantes",
    fase concessão de lavra ou licenciamento). Ponto = centro do polígono do processo."""

    processo = models.CharField(max_length=20, unique=True)
    fase = models.CharField(max_length=40)
    titular = models.CharField(max_length=120)
    substancia = models.CharField(max_length=60)
    uf = models.CharField(max_length=2, db_index=True)
    area_ha = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    latitude = models.DecimalField(max_digits=9, decimal_places=5)
    longitude = models.DecimalField(max_digits=9, decimal_places=5)
    atualizado_em = models.DateTimeField(auto_now=True)


class UnidadeCalcario(models.Model):
    """Unidade produtora de calcário (empresa × município da mina), com as toneladas vendidas por mês
    declaradas na CFEM (ANM, dados abertos). Base da visão de concorrentes."""

    cnpj = models.CharField(max_length=14, db_index=True)
    nome = models.CharField(max_length=120)
    municipio_ibge = models.IntegerField(db_index=True)
    municipio = models.CharField(max_length=80)
    uf = models.CharField(max_length=2)
    agro = models.BooleanField(default=False, help_text='A empresa tem lavra de calcário com uso "corretivo de solo" na ANM')
    da_db = models.BooleanField(default=False)
    mensal = models.JSONField(default=dict, help_text='{"2025-01": toneladas, …}')
    t_12m = models.FloatField(default=0, help_text='Últimos 12 meses com dado')
    t_12m_anterior = models.FloatField(default=0, help_text='Os 12 meses antes desses')
    ate = models.CharField(max_length=7, blank=True, default='', help_text='Último mês da série (AAAA-MM)')
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('cnpj', 'municipio_ibge')]


class NotificacaoAgro(models.Model):
    """Aviso no sino (e push no celular) de cada passo da cotação."""

    TIPOS = [
        ('NOVA', 'Cotação para aprovar'),
        ('APROVADA', 'Aprovada: confirmar o pedido'),
        ('CONTRAPROPOSTA', 'Contraproposta do gestor'),
        ('RECUSADA', 'Recusada'),
        ('DESISTIU', 'Cliente não aceitou'),
        ('CONFIRMADA', 'Pedido confirmado: lançar no SGA'),
        ('LANCADA', 'Lançada no SGA'),
        ('DIVERGENTE', 'Pedido do SGA diferente da cotação'),
    ]

    usuario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notificacoes_agro')
    cotacao = models.ForeignKey(Cotacao, on_delete=models.CASCADE, related_name='notificacoes')
    tipo = models.CharField(max_length=15, choices=TIPOS)
    mensagem = models.CharField(max_length=300)
    lido = models.BooleanField(default=False, db_index=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-criado_em', '-id')


class AjusteParcelaComissao(models.Model):
    """22/12/2026: ajuste manual no Vendas e Parcelas (Comissões › Agronegócio), por cima do que vem do SGA.

    Linha do SGA (`chave` = item-parcela-R|A): editar valores, tirar do relatório (`removida`) ou só anotar.
    Sem `chave`: lançamento manual (entra no período pela data de recebimento/vencimento ou de emissão).
    Campo vazio (null/'') no ajuste de linha do SGA = mantém o valor do SGA. O SGA não é alterado.
    """

    chave = models.CharField(max_length=60, blank=True, default='', db_index=True)
    removida = models.BooleanField(default=False)
    representante = models.CharField(max_length=120, blank=True, default='')
    cliente = models.CharField(max_length=150, blank=True, default='')
    nota_fiscal = models.IntegerField(null=True, blank=True)
    descricao = models.CharField(max_length=200, blank=True, default='')
    parcela = models.CharField(max_length=10, blank=True, default='')
    quantidade = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    valor = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    data_emissao = models.DateField(null=True, blank=True)
    data_recebimento = models.DateField(null=True, blank=True)
    vencimento = models.DateField(null=True, blank=True)
    recebida = models.BooleanField(default=True, help_text='Lançamento manual: recebida (entra na comissão) ou em aberto')
    observacao = models.TextField(blank=True, default='')
    original = models.JSONField(default=dict, blank=True, help_text='Linha do SGA quando o ajuste foi feito')
    criado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    criado_em = models.DateTimeField(auto_now_add=True)
    alterado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    alterado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['criado_em']

    def __str__(self):
        return f'Ajuste {self.chave or "manual"} · {self.cliente or self.nota_fiscal or ""}'


class DecisaoBaixaSemData(models.Model):
    """23/12/2026: título com baixa SEM DATA no SGA (item de recebimento sem cabeçalho, IRECREC negativo)
    em que o próprio SGA mostra R$ 0 recebido (CRTOTALREC = 0).

    Sem decisão (ou `usar` desligado) o Vendas e Parcelas trata o título como EM ABERTO.
    Com `usar`, conta como recebido na `data` escolhida (vazia = vencimento) e entra na comissão.
    """

    titulo = models.PositiveIntegerField(unique=True, help_text='CRNUM do SGA')
    usar = models.BooleanField(default=False)
    data = models.DateField(null=True, blank=True, help_text='Data em que conta como recebido; vazia = vencimento')
    observacao = models.TextField(blank=True, default='')
    criado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    criado_em = models.DateTimeField(auto_now_add=True)
    alterado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    alterado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['titulo']

    def __str__(self):
        return f'Título {self.titulo}: {"usar" if self.usar else "fora"}'

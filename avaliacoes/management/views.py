from amqp import NotFound
from django.shortcuts import render,HttpResponse
from baseOrcamentaria.orcamento.models import Gestor
from baseOrcamentaria.orcamento.serializers import GestorSerializer
from .vinculos import avaliados_do_avaliador, avaliados_pendentes, avaliados_por_colega, avaliadores_com_pendencias, quem_avaliou
def management(request):
    return HttpResponse(request,'ok')
#import logging
from django.utils import timezone
from django.shortcuts import render, HttpResponse,get_object_or_404
from django.contrib.auth.models import User,Group
from django.contrib.auth import authenticate
from django.contrib.auth import login as login_django
from django.contrib.auth.decorators import login_required 
from rolepermissions.roles import assign_role
from django.shortcuts import render
from django.http import HttpResponse, JsonResponse
from rest_framework.parsers import MultiPartParser,FormParser,FileUploadParser,JSONParser
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated,AllowAny,IsAdminUser,DjangoModelPermissions
from rest_framework.decorators import api_view,authentication_classes, permission_classes,parser_classes,action
from django.views.decorators.csrf import csrf_exempt
from rest_framework.response import Response
from rest_framework import status, viewsets
from .models import Ambiente, Empresa,Area,Cargo,Setor,Colaborador,Filial,TipoContrato,TipoAvaliacao,Avaliacao,Avaliador,Formulario,Pergunta,Avaliado,HistoricoAlteracao
from django.conf import settings
from .serializers import LoginSerializer, UserSerializer,EmpresaSerializer,GroupSerializer,AreaSerializer,SetorSerializer,CargoSerializer,ColaboradorSerializer,FilialSerializer,TipoContratoSerializer,TipoAvaliacaoSerializer,AvaliacaoSerializer,AvaliadorSerializer,PerguntaSerializer,AvaliadoSerializer,AmbienteSerializer,HistoricoAlteracaoSerializer
from.serializers import FormularioCreateSerializer,FormularioUpdateSerializer,FormularioSerializer,NotificationSerializer
from .utils import send_custom_email
from django.core.mail import send_mail
from datetime import datetime
from django.db.models import Exists, OuterRef, Q
from rest_framework.exceptions import ValidationError
from notifications.signals import notify
from rest_framework_simplejwt.tokens import RefreshToken
from django.contrib.auth import get_user_model
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView
from django.contrib.auth.tokens import default_token_generator
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.utils.encoding import force_bytes
from .permissions import IsInGroup
from .tasks import enviar_notificacoes

User = get_user_model()

@api_view(['POST'])
@permission_classes([AllowAny])
def update_password_first_login(request):
    user = request.user
    new_password = request.data.get('new_password')

    if user.primeiro_acesso:
        user.set_password(new_password)
        user.primeiro_acesso = False
        user.save()
        return Response({"message": "Password updated successfully"}, status=status.HTTP_200_OK)
    return Response({"error": "Password reset not required"}, status=status.HTTP_400_BAD_REQUEST)


@api_view(['POST'])
@permission_classes([AllowAny])
def forgot_password(request):
    email = request.data.get('email')
    try:
        colaborador = Colaborador.objects.get(email=email)
        user = colaborador.user
    except Colaborador.DoesNotExist:
        return Response({'error': 'Usuário não encontrado.'}, status=status.HTTP_404_NOT_FOUND)

    token = default_token_generator.make_token(user)
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    reset_link = f"{settings.FRONTEND_URL}/redefinirsenha/{uid}/{token}/"

    send_mail(
        'Redefinição de Senha',
        f'Use o link abaixo para redefinir sua senha:\n{reset_link}',
        settings.DEFAULT_FROM_EMAIL,
        [email],
    )

    return Response({'message': 'Email enviado com sucesso.'}, status=status.HTTP_200_OK)



@api_view(['POST'])
@permission_classes([AllowAny])
def reset_password(request, uidb64, token):
    try:
        uid = urlsafe_base64_decode(uidb64).decode()
        user = User.objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None

    if user is not None and default_token_generator.check_token(user, token):
        new_password = request.data.get('new_password')
        user.set_password(new_password)
        user.save()
        return Response({'message': 'Senha redefinida com sucesso.'}, status=status.HTTP_200_OK)
    else:
        return Response({'error': 'Link inválido ou expirado.'}, status=status.HTTP_400_BAD_REQUEST)



@api_view(['GET'])
#@permission_classes([IsAuthenticated])
def get_users(request):

    if request.method == 'GET':

        users = User.objects.all()                         

        serializer = UserSerializer(users, many=True)       

        return Response(serializer.data)                    
    
    return Response(status=status.HTTP_400_BAD_REQUEST)


## Cadsatra User
@api_view(['POST'])
#@permission_classes([IsAuthenticated])
def create_user(request):
    if request.method == 'POST':
        serializer = UserSerializer(data=request.data)
        if serializer.is_valid():
            user = serializer.save()
            return Response({'message': 'Usuário cadastrado com sucesso!', 'user_id': user.id})
        return Response(status=status.HTTP_400_BAD_REQUEST)




#################-----------------------------------Inserir Pergunta no formulário-------------------===========###################
@api_view(['POST'])
def add_pergunta_formulario(request, formulario_id):
    formulario = Formulario.objects.get(pk=formulario_id)
    pergunta_id = request.data.get('pergunta_id')  # Supondo que você envia o ID da pergunta no corpo da requisição

    try:
        pergunta = Pergunta.objects.get(pk=pergunta_id)
    except Pergunta.DoesNotExist:
        return Response({'error': 'Pergunta não encontrada.'}, status=status.HTTP_404_NOT_FOUND)

    # Verifica se a pergunta já está associada ao formulário
    if formulario.perguntas.filter(pk=pergunta_id).exists():
        return Response({'error': 'Esta pergunta já está associada ao formulário.'}, status=status.HTTP_400_BAD_REQUEST)

    # Adiciona a pergunta ao formulário na tabela intermediária
    formulario.perguntas.add(pergunta)

    # Serializa o formulário atualizado para retornar na resposta
    serializer = FormularioSerializer(formulario)
    return Response(serializer.data, status=status.HTTP_201_CREATED)



###########################----------------------------------------------------------######################


@api_view(['GET'])
def get_perguntas_formularios(request, formulario_id):
    try:
        formulario = Formulario.objects.get(id=formulario_id)
        perguntas = formulario.perguntas.all()  # Obtém todas as perguntas associadas a este formulário
        perguntas_data = [{'id': pergunta.id, 'texto': pergunta.texto,'legenda':pergunta.legenda} for pergunta in perguntas]
        return Response(perguntas_data)
    except Formulario.DoesNotExist:
        return Response({'error': 'Formulário não encontrado'}, status=404)
    except Exception as e:
        return Response({'error': str(e)}, status=500)


#####################################################################

    #get as funções
@api_view(['GET'])
#@permission_classes([IsAuthenticated])
def get_funcao(request):

    if request.method == 'GET':

        funcao = Group.objects.all()                          
        nomes_funcoes = [funcao.name for funcao in funcao]       

        return Response(nomes_funcoes)                    
    
    return Response(status=status.HTTP_400_BAD_REQUEST)



##########------------------------------------------------------------------------------------------------------------------------------------------------------#################
class AvaliadoViewSet(viewsets.ModelViewSet):
    queryset = Avaliado.objects.all()
    serializer_class = AvaliadoSerializer
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        if 'image' in serializer.validated_data:
            image_url = request.build_absolute_uri(instance.image.url)
            return Response({'image_url': image_url, **serializer.data})
        
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'], url_path='transformar_em_avaliado')
    def transformar_em_avaliado(self, request, pk=None):
        colaborador = get_object_or_404(Colaborador, pk=pk)
        formulario_id = request.data.get('formulario_id')

        if not formulario_id:
            return Response({'error': 'Formulário ID é obrigatório.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            formulario = Formulario.objects.get(pk=formulario_id)
        except Formulario.DoesNotExist:
            return Response({'error': 'Formulário não encontrado.'}, status=status.HTTP_404_NOT_FOUND)

        # Transformar o colaborador em avaliado
        avaliado = Avaliado(
            colaborador_ptr=colaborador,
            formulario=formulario,
            empresa=colaborador.empresa,
            filial=colaborador.filial,
            setor=colaborador.setor,
            area=colaborador.area,
            cargo=colaborador.cargo,
            ambiente=colaborador.ambiente,
            tipocontrato=colaborador.tipocontrato,
            nome=colaborador.nome,
            data_admissao=colaborador.data_admissao,
            situacao=colaborador.situacao,
            genero=colaborador.genero,
            estado_civil=colaborador.estado_civil,
            data_nascimento=colaborador.data_nascimento,
            data_troca_setor=colaborador.data_troca_setor,
            data_troca_cargo=colaborador.data_troca_cargo,
            data_demissao=colaborador.data_demissao,
            create_at=colaborador.create_at,
            image=colaborador.image,
            email=colaborador.email
        )
        avaliado.save()

        serializer = self.get_serializer(avaliado)
        return Response(serializer.data, status=status.HTTP_201_CREATED)
    @action(detail=True, methods=['get'])
    def get_avaliado(self, request, pk=None):
        avaliado = self.get_object()
        serializer = self.get_serializer(avaliado)
        return Response(serializer.data)
    @action(detail=False, methods=['get'], url_path='byTipoAvaliacao')
    def by_tipo_avaliacao(self, request):
        tipo_avaliacao_id = request.query_params.get('tipoAvaliacao')
        if not tipo_avaliacao_id:
            return Response({'detail': 'TipoAvaliacao ID is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            tipo_avaliacao = TipoAvaliacao.objects.get(id=tipo_avaliacao_id)
        except TipoAvaliacao.DoesNotExist:
            return Response({'detail': 'TipoAvaliacao not found'}, status=status.HTTP_404_NOT_FOUND)
        
        # Utilizando o campo de relacionamento many-to-many correto
        avaliados = Avaliado.objects.filter(tipoAvaliacao__id=tipo_avaliacao_id)
        serializer = AvaliadoSerializer(avaliados, many=True)
        return Response(serializer.data)
    
    @action(detail=False, methods=['get'],url_path='byAvaliador')
    def byAvaliador(self, request):
        avaliador_id = request.query_params.get('avaliador_id')
        try:
            avaliador = Avaliador.objects.get(id=avaliador_id)  # Busque o objeto Avaliador
        except Avaliador.DoesNotExist:
            raise NotFound('Avaliador não encontrado')  # type: ignore # Levante um erro se o Avaliador não existir
        avaliados = avaliados_do_avaliador(avaliador)
        serializer = AvaliadoSerializer(avaliados, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

     


def _verdadeiro(valor):
    """FormData manda 'false' como texto, e 'false' é truthy em Python."""
    if isinstance(valor, str):
        return valor.strip().lower() in ('true', '1', 'on', 'sim')
    return bool(valor)


def _validar_login(colaborador, username, password):
    """
    Confere o login pedido ANTES de salvar o colaborador, para não gravar o cadastro e
    ignorar o login sem avisar (caso de uma conta que existia sem vínculo e não aparecia
    na edição). `colaborador` é None na criação.
    """
    if not username:
        return
    user_atual = colaborador.user if colaborador else None
    outro = User.objects.filter(username=username).exclude(pk=getattr(user_atual, 'pk', None)).first()
    if outro:
        dono = Colaborador.objects.filter(user=outro).exclude(pk=getattr(colaborador, 'pk', None)).first()
        if dono:
            raise ValidationError({'username': f"O usuário '{username}' já é o acesso de {dono.nome}."})
        # Conta solta: ligar automaticamente deixaria qualquer um que edita cadastros
        # assumir a conta de outra pessoa digitando o login dela.
        raise ValidationError({'username': (
            f"Já existe a conta '{username}' sem colaborador vinculado. "
            "Peça ao administrador para ligá-la a este cadastro, ou use outro nome de usuário.")})
    if not user_atual and not password:
        raise ValidationError({'password': 'Informe uma senha para criar o acesso deste colaborador.'})


def _ajustar_papeis_avaliacao(colaborador, dados):
    """
    Liga/desliga os papéis de avaliador e avaliado pela edição do colaborador.

    Só mexe no que veio no payload (`tornar_avaliador` / `tornar_avaliado`).
    Desligar NÃO apaga o registro — Avaliacao.avaliador/avaliado são CASCADE e
    levariam o histórico —: marca `papel_ativo=False` e desfaz os vínculos
    (individuais, setores e formulários). Religar só volta a marca; os vínculos
    são refeitos nas telas de associação.
    """
    campos_copia = [f.name for f in Colaborador._meta.fields if f.name != 'id']

    if 'tornar_avaliador' in dados:
        quer = _verdadeiro(dados.get('tornar_avaliador'))
        av = Avaliador.objects.filter(colaborador_ptr=colaborador).first()
        if quer and not av:
            Avaliador.objects.create(colaborador_ptr=colaborador, **{f: getattr(colaborador, f) for f in campos_copia})
        elif quer and not av.papel_ativo:
            Avaliador.objects.filter(pk=av.pk).update(papel_ativo=True)
        elif not quer and av and av.papel_ativo:
            av.avaliados.clear()
            av.setores_avaliados.clear()
            Avaliador.objects.filter(pk=av.pk).update(papel_ativo=False)

    if 'tornar_avaliado' in dados:
        quer = _verdadeiro(dados.get('tornar_avaliado'))
        ad = Avaliado.objects.filter(colaborador_ptr=colaborador).first()
        if quer and not ad:
            Avaliado.objects.create(colaborador_ptr=colaborador, **{f: getattr(colaborador, f) for f in campos_copia})
        elif quer and not ad.papel_ativo:
            Avaliado.objects.filter(pk=ad.pk).update(papel_ativo=True)
        elif not quer and ad and ad.papel_ativo:
            ad.avaliadores.clear()
            ad.formulario.clear()
            Avaliado.objects.filter(pk=ad.pk).update(papel_ativo=False)


class ColaboradorViewSet(viewsets.ModelViewSet):
    queryset = Colaborador.objects.all()
    serializer_class = ColaboradorSerializer  
    permission_classes = [DjangoModelPermissions]

    def get_queryset(self):
        # Os *_detalhes aninhados e os papéis davam ~10 consultas por colaborador.
        return (
            Colaborador.objects
            .select_related('empresa', 'filial', 'area', 'setor__filial', 'ambiente__filial', 'cargo', 'user')
            .prefetch_related('ambiente__avaliadores')
            .annotate(
                _is_avaliador=Exists(Avaliador.objects.filter(pk=OuterRef('pk'), papel_ativo=True)),
                _is_avaliado=Exists(Avaliado.objects.filter(pk=OuterRef('pk'), papel_ativo=True)),
                _is_gestor=Exists(Gestor.objects.filter(pk=OuterRef('pk'))),
            )
        )

    def perform_create(self, serializer):
        username = self.request.data.get('username', None)
        password = self.request.data.get('password', None)
        tornar_avaliado = _verdadeiro(self.request.data.get('tornar_avaliado', False))
        tornar_avaliador = _verdadeiro(self.request.data.get('tornar_avaliador', False))
        tornar_gestor = _verdadeiro(self.request.data.get('tornar_gestor', False))

        _validar_login(None, username, password)
        colaborador = serializer.save()
        
        if username and password:
            user = User.objects.create_user(username=username, password=password)
            colaborador.user = user
            colaborador.save()
        
        if tornar_avaliado and not Avaliado.objects.filter(colaborador_ptr=colaborador).exists():
            Avaliado.objects.create(
                colaborador_ptr=colaborador,
                **{field: getattr(colaborador, field) for field in [f.name for f in Colaborador._meta.fields if f.name != 'id']}
            )

        if tornar_avaliador and not Avaliador.objects.filter(colaborador_ptr=colaborador).exists():
            Avaliador.objects.create(
                colaborador_ptr=colaborador,
                **{field: getattr(colaborador, field) for field in [f.name for f in Colaborador._meta.fields if f.name != 'id']}
            )

        if tornar_gestor and not Gestor.objects.filter(colaborador_ptr=colaborador).exists():
            Gestor.objects.create(
                colaborador_ptr=colaborador,
                **{field: getattr(colaborador, field) for field in [f.name for f in Colaborador._meta.fields if f.name != 'id']}
            )

    @action(detail=False, methods=['get'], url_path='byAmbiente')
    def byAmbiente(self, request):
        ambiente_id = request.query_params.get('ambiente_id')
        colaboradores = self.get_queryset().filter(ambiente_id=ambiente_id).order_by('nome')
        serializer = self.get_serializer(colaboradores, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='comUsername')
    def com_username(self, request):
        colaboradores = Colaborador.objects.filter(user__isnull=False)
        serializer = self.get_serializer(colaboradores, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def meInfo(self, request):
        try:
            user = request.user
            colaborador = Colaborador.objects.get(user=user)
            serializer = self.get_serializer(colaborador)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Colaborador.DoesNotExist:
            return Response({"error": "Colaborador não encontrado."}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    def perform_update(self, serializer):
        username = self.request.data.get('username', None)
        password = self.request.data.get('password', None)
        tornar_gestor = _verdadeiro(self.request.data.get('tornar_gestor', False))

        _validar_login(serializer.instance, username, password)
        colaborador = serializer.save()

        # Usuário existente: troca o login e/ou a senha, cada um quando vier.
        # Sem usuário: só cria com os dois (não existe conta sem senha).
        if colaborador.user:
            user = colaborador.user
            alterou = False
            if username and username != user.username:
                if User.objects.filter(username=username).exclude(pk=user.pk).exists():
                    raise ValidationError({'username': 'Este nome de usuário já está em uso.'})
                user.username = username
                alterou = True
            if password:
                user.set_password(password)
                alterou = True
            if alterou:
                user.save()
        elif username and password:
            if User.objects.filter(username=username).exists():
                raise ValidationError({'username': 'Este nome de usuário já está em uso.'})
            user = User.objects.create_user(username=username, password=password)
            colaborador.user = user
            colaborador.save()
        
        _ajustar_papeis_avaliacao(colaborador, self.request.data)

        if tornar_gestor and not Gestor.objects.filter(colaborador_ptr=colaborador).exists():
            Gestor.objects.create(
                colaborador_ptr=colaborador,
                **{field: getattr(colaborador, field) for field in [f.name for f in Colaborador._meta.fields if f.name != 'id']}
            )
                
        
class AvaliadorViewSet(viewsets.ModelViewSet):
    queryset = Avaliador.objects.all()
    serializer_class = AvaliadorSerializer

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)
    @action(detail=True, methods=['post'], url_path='transformar_em_avaliador')
    def transformar_em_avaliador(self, request, pk=None):
        colaborador = get_object_or_404(Colaborador, pk=pk)
        usuario_id = request.data.get('usuario_id')

        if not usuario_id:
            return Response({'error': 'Usuário ID é obrigatório.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            usuario = User.objects.get(pk=usuario_id)
        except User.DoesNotExist:
            return Response({'error': 'Usuário não encontrado.'}, status=status.HTTP_404_NOT_FOUND)

        # Transformar o colaborador em avaliador
        avaliador = Avaliador(
            colaborador_ptr=colaborador,
            usuario=usuario,
            empresa=colaborador.empresa,
            filial=colaborador.filial,
            setor=colaborador.setor,
            area=colaborador.area,
            cargo=colaborador.cargo,
            ambiente=colaborador.ambiente,
            tipocontrato=colaborador.tipocontrato,
            nome=colaborador.nome,
            data_admissao=colaborador.data_admissao,
            situacao=colaborador.situacao,
            genero=colaborador.genero,
            estado_civil=colaborador.estado_civil,
            data_nascimento=colaborador.data_nascimento,
            data_troca_setor=colaborador.data_troca_setor,
            data_troca_cargo=colaborador.data_troca_cargo,
            data_demissao=colaborador.data_demissao,
            create_at=colaborador.create_at,
            image=colaborador.image,
            email=colaborador.email
        )
        avaliador.save()

        serializer = self.get_serializer(avaliador)
        return Response(serializer.data, status=status.HTTP_201_CREATED)
    
    @action(detail=False, methods=['get'], url_path='meus_avaliados')
    def meus_avaliados(self, request):
        try:
            user = request.user
            avaliador = Avaliador.objects.get(user=user)
            avaliados = avaliados_do_avaliador(avaliador)
            serializer = AvaliadoSerializer(avaliados, many=True)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Avaliador.DoesNotExist:
            return Response({"error": "Avaliador não encontrado."}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

       
        
    @action(detail=False, methods=['get'])
    def me(self, request):
        try:
            user = request.user
            avaliador = Avaliador.objects.get(user=user)
            serializer = self.get_serializer(avaliador)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Avaliador.DoesNotExist:
            return Response({"error": "Avaliador não encontrado."}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        
    @action(detail=True, methods=['post'], url_path='add_avaliado')
    def add_avaliado(self, request, pk=None):
        avaliador = self.get_object()
        avaliado_id = request.data.get('avaliado_id')  # Supondo que você envia o ID da pergunta no corpo da requisição

        try:
            avaliado = Avaliado.objects.get(pk=avaliado_id)
        except Pergunta.DoesNotExist:
            return Response({'error': 'Avaliado não encontrado.'}, status=status.HTTP_404_NOT_FOUND)

        # Verifica se a pergunta já está associada ao formulário
        if avaliador.avaliados.filter(pk=avaliado_id).exists():
            return Response({'error': 'Este avaliado já está associado ao avaliador.'}, status=status.HTTP_400_BAD_REQUEST)

        # Adiciona a pergunta ao formulário na tabela intermediária
        avaliador.avaliados.add(avaliado)

        # Serializa o formulário atualizado para retornar na resposta
        serializer = AvaliadorSerializer(avaliador)
        return Response(serializer.data, status=status.HTTP_201_CREATED)    
    
    @action(detail=True, methods=['post'], url_path='remove_avaliado')
    def remove_avaliado(self, request, pk=None):
        avaliador = self.get_object()
        avaliado_id = request.data.get('avaliado_id')

        try:
            avaliado = Avaliado.objects.get(pk=avaliado_id)
        except Avaliado.DoesNotExist:
            return Response({'error': 'Avaliado não encontrado.'}, status=status.HTTP_404_NOT_FOUND)

        if not avaliador.avaliados.filter(pk=avaliado_id).exists():
            return Response({'error': 'Este avaliado não está associado ao avaliador.'}, status=status.HTTP_400_BAD_REQUEST)

        avaliador.avaliados.remove(avaliado)
        serializer = AvaliadorSerializer(avaliador)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='remove_avaliados')
    def remove_avaliados(self, request, pk=None):
        """
        Remove vários avaliados de uma vez. `{"avaliado_ids": [1, 2]}` tira só esses
        (a tela manda os que estão no filtro); sem a lista, tira todos do avaliador.
        Ids que não estão associados são ignorados.
        """
        avaliador = self.get_object()
        ids = request.data.get('avaliado_ids')
        if ids is None:
            removidos = avaliador.avaliados.count()
            avaliador.avaliados.clear()
        else:
            if not isinstance(ids, list):
                return Response({'error': 'avaliado_ids deve ser uma lista.'}, status=status.HTTP_400_BAD_REQUEST)
            alvo = list(avaliador.avaliados.filter(pk__in=ids))
            removidos = len(alvo)
            avaliador.avaliados.remove(*alvo)
        dados = AvaliadorSerializer(avaliador).data
        dados['removidos'] = removidos
        return Response(dados, status=status.HTTP_200_OK)

@permission_classes([IsInGroup])    
class EmpresaViewSet(viewsets.ModelViewSet):
    queryset = Empresa.objects.all()
    serializer_class = EmpresaSerializer
    permission_classes = [DjangoModelPermissions]
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)

class FilialViewSet(viewsets.ModelViewSet):
    queryset = Filial.objects.all()
    serializer_class = FilialSerializer
    permission_classes = [DjangoModelPermissions]    
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)
    @action(detail=False, methods=['get'],url_path='byEmpresa')
    def byEmpresa(self, request):
        empresa_id = request.query_params.get('empresa_id')
        filiais = Filial.objects.filter(empresa_id=empresa_id)
        serializer = self.get_serializer(filiais, many=True)
        return Response(serializer.data)
    
class AreaViewSet(viewsets.ModelViewSet):
    queryset = Area.objects.all()
    serializer_class = AreaSerializer
    permission_classes = [DjangoModelPermissions]
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)
    
    @action(detail=False, methods=['get'],url_path='byFilial')
    def byFilial(self, request):
        filial_id = request.query_params.get('filial_id')
        areas = Area.objects.filter(filial_id=filial_id)
        serializer = self.get_serializer(areas, many=True)
        return Response(serializer.data)        

class SetorViewSet(viewsets.ModelViewSet):
    queryset = Setor.objects.all()
    serializer_class = SetorSerializer  
    permission_classes = [DjangoModelPermissions]      
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)
    
    @action(detail=False, methods=['get'],url_path='byArea')
    def byArea(self, request):
        area_id = request.query_params.get('area_id')
        setores = Setor.objects.filter(area_id=area_id)
        serializer = self.get_serializer(setores, many=True)
        return Response(serializer.data)
    
class AmbienteViewSet(viewsets.ModelViewSet):
    queryset = Ambiente.objects.prefetch_related('avaliadores')
    serializer_class = AmbienteSerializer
    permission_classes = [DjangoModelPermissions]        
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)

    @action(detail=False, methods=['get'],url_path='byFilial')
    def byFilial(self, request):
        filial_id = request.query_params.get('filial_id')
        ambientes = Ambiente.objects.filter(filial_id=filial_id)
        serializer = self.get_serializer(ambientes, many=True)
        return Response(serializer.data) 
    
    @action(detail=False, methods=['get'],url_path='bySetor')
    def bySetor(self, request):
        setor_id = request.query_params.get('setor_id')
        ambientes = Ambiente.objects.filter(setor_id=setor_id)
        serializer = self.get_serializer(ambientes, many=True)
        return Response(serializer.data)

class CargoViewSet(viewsets.ModelViewSet):
    queryset = Cargo.objects.all()
    serializer_class = CargoSerializer
    permission_classes = [DjangoModelPermissions]
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)  

    @action(detail=False, methods=['get'],url_path='byAmbiente')
    def byAmbiente(self, request):
        ambiente_id = request.query_params.get('ambiente_id')
        cargos = Cargo.objects.filter(ambiente_id=ambiente_id)
        serializer = self.get_serializer(cargos, many=True)
        return Response(serializer.data)      

class TipoContratoViewSet(viewsets.ModelViewSet):
    queryset = TipoContrato.objects.all()
    serializer_class = TipoContratoSerializer
    permission_classes = [DjangoModelPermissions]        
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)
    
    @action(detail=False, methods=['get'],url_path='byCargo')
    def byCargo(self, request):
        cargo_id = request.query_params.get('cargo_id')
        tiposcontratos = TipoContrato.objects.filter(cargo_id=cargo_id)
        serializer = self.get_serializer(tiposcontratos, many=True)
        return Response(serializer.data)

class TipoAvaliacaoViewSet(viewsets.ModelViewSet):
    queryset = TipoAvaliacao.objects.all()
    serializer_class = TipoAvaliacaoSerializer  
    permission_classes = [DjangoModelPermissions] 
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)   
        
    @action(detail=False, methods=['get'], url_path='user/(?P<user_id>[^/.]+)')
    def get_by_user(self, request, user_id=None):
        try:
            tipos_avaliacao = TipoAvaliacao.objects.filter(avaliados__id=user_id)
            serializer = self.get_serializer(tipos_avaliacao, many=True)
            return Response(serializer.data)
        except TipoAvaliacao.DoesNotExist:
            return Response({'error': 'Tipo de avaliação não encontrado'}, status=404)

class AvaliacaoViewSet(viewsets.ModelViewSet):
    queryset = Avaliacao.objects.all()
    serializer_class = AvaliacaoSerializer
    permission_classes = [DjangoModelPermissions] 
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)  

    def perform_create(self, serializer):
        if 'feedback' not in self.request.data:
            serializer.save(feedback=False)
        else:
            serializer.save()

    @action(detail=True, methods=['post'])
    def update_feedback(self, request, pk=None):
        try:
            avaliacao = self.get_object()
            avaliacao.feedback = True
            avaliacao.finished_at = timezone.now()
            avaliacao.save()
            return Response({'status': 'success'})
        except Avaliacao.DoesNotExist:
            return Response({'status': 'error', 'message': 'Avaliação não encontrada'}, status=404)
    
        
    @action(detail=False, methods=['get'], url_path='meus_avaliados_sem_avaliacao')
    def meus_avaliados_sem_avaliacao(self, request):
        try:
            user = request.user
            periodo = request.query_params.get('periodo')

            if not periodo:
                return Response({'status': 'error', 'message': 'Período não fornecido'}, status=status.HTTP_400_BAD_REQUEST)

            avaliador = Avaliador.objects.get(user=user)
            avaliados_sem_avaliacao = avaliados_pendentes(avaliador, periodo)

            serializer = AvaliadoSerializer(avaliados_sem_avaliacao, many=True)
            if request.query_params.get('incluir_colegas') not in ('1', 'true'):
                return Response(serializer.data, status=status.HTTP_200_OK)

            # Pendente que outro avaliador já avaliou (vínculo individual, setor em
            # "Todos avaliam"): a tela marca, para não parecer que ninguém avaliou.
            pendentes = serializer.data
            quem = quem_avaliou(avaliados_sem_avaliacao, periodo, exceto=avaliador)
            for item in pendentes:
                item['avaliado_por'] = quem.get(item['id'], [])

            # Nova Avaliação: além dos pendentes, os que um colega do setor
            # ("Basta um") já avaliou — segunda avaliação opcional, sem cobrança.
            por_colega = avaliados_por_colega(avaliador, periodo)
            opcionais = AvaliadoSerializer([a for a, _ in por_colega], many=True).data
            for item, (_, nomes) in zip(opcionais, por_colega):
                item['avaliado_por'] = nomes
            return Response({'pendentes': pendentes, 'por_colega': opcionais}, status=status.HTTP_200_OK)
        except Avaliador.DoesNotExist:
            return Response({"error": "Avaliador não encontrado."}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)



    @action(detail=False, methods=['get'],url_path='byAvaliador')
    def byAvaliador(self, request):
        avaliador_id = request.query_params.get('avaliador_id')
        try:
            avaliador = Avaliador.objects.get(id=avaliador_id)  
        except Avaliador.DoesNotExist:
            raise NotFound('Avaliador não encontrado') 
        avaliados = avaliados_do_avaliador(avaliador)
        serializer = AvaliadoSerializer(avaliados, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='minhas_avaliacoes')
    def minhas_avaliacoes(self, request):
        try:
            user = request.user
            avaliador = Avaliador.objects.get(user=user)
            avaliacoes = Avaliacao.objects.filter(avaliador=avaliador)
            serializer = AvaliacaoSerializer(avaliacoes, many=True)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Avaliador.DoesNotExist:
            return Response({"error": "Avaliador não encontrado."}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)    
    

class PerguntaViewSet(viewsets.ModelViewSet):
    queryset = Pergunta.objects.all()
    serializer_class = PerguntaSerializer  
    permission_classes = [DjangoModelPermissions]   
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)


class FormularioViewSet(viewsets.ModelViewSet):
    queryset = Formulario.objects.all()
    serializer_class = FormularioSerializer 
    permission_classes = [DjangoModelPermissions]
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)

    @action(detail=True, methods=['post'], url_path='add_pergunta')
    def add_pergunta(self, request, pk=None):
        formulario = self.get_object()
        pergunta_id = request.data.get('pergunta_id')  # Supondo que você envia o ID da pergunta no corpo da requisição

        try:
            pergunta = Pergunta.objects.get(pk=pergunta_id)
        except Pergunta.DoesNotExist:
            return Response({'error': 'Pergunta não encontrada.'}, status=status.HTTP_404_NOT_FOUND)

        # Verifica se a pergunta já está associada ao formulário
        if formulario.perguntas.filter(pk=pergunta_id).exists():
            return Response({'error': 'Esta pergunta já está associada ao formulário.'}, status=status.HTTP_400_BAD_REQUEST)

        # Adiciona a pergunta ao formulário na tabela intermediária
        formulario.perguntas.add(pergunta)

        # Serializa o formulário atualizado para retornar na resposta
        serializer = FormularioSerializer(formulario)
        return Response(serializer.data, status=status.HTTP_201_CREATED)
    
    @action(detail=True, methods=['post'], url_path='add_avaliado')
    def add_avaliado(self, request, pk=None):
        formulario = self.get_object()
        avaliado_id = request.data.get('avaliado_id')  # Supondo que você envia o ID da pergunta no corpo da requisição

        try:
            avaliado = Avaliado.objects.get(pk=avaliado_id)
        except Avaliado.DoesNotExist:
            return Response({'error': 'Avaliado não encontrada.'}, status=status.HTTP_404_NOT_FOUND)

        # Verifica se a pergunta já está associada ao formulário
        if formulario.avaliados.filter(pk=avaliado_id).exists():
            return Response({'error': 'Este avaliado já está associada ao formulário.'}, status=status.HTTP_400_BAD_REQUEST)

        # Adiciona a pergunta ao formulário na tabela intermediária
        formulario.avaliados.add(avaliado)

        # Serializa o formulário atualizado para retornar na resposta
        serializer = FormularioSerializer(formulario)
        return Response(serializer.data, status=status.HTTP_201_CREATED)
    
    @action(detail=True, methods=['post'], url_path='remove_pergunta')
    def remove_pergunta(self, request, pk=None):
        formulario = self.get_object()
        pergunta_id = request.data.get('pergunta_id')

        try:
            pergunta = Pergunta.objects.get(pk=pergunta_id)
        except Pergunta.DoesNotExist:
            return Response({'error': 'Pergunta não encontrada.'}, status=status.HTTP_404_NOT_FOUND)

        if not formulario.perguntas.filter(pk=pergunta_id).exists():
            return Response({'error': 'Esta pergunta não está associada ao formulário.'}, status=status.HTTP_400_BAD_REQUEST)

        formulario.perguntas.remove(pergunta)
        serializer = FormularioSerializer(formulario)
        return Response(serializer.data, status=status.HTTP_200_OK)
    
    @action(detail=True, methods=['post'], url_path='remove_avaliado')
    def remove_avaliado(self, request, pk=None):
        formulario = self.get_object()
        avaliado_id = request.data.get('avaliado_id')

        try:
            avaliado = Avaliado.objects.get(pk=avaliado_id)
        except Avaliado.DoesNotExist:
            return Response({'error': 'Avaliado não encontrado.'}, status=status.HTTP_404_NOT_FOUND)

        if not formulario.avaliados.filter(pk=avaliado_id).exists():
            return Response({'error': 'Este avaliado não está associado ao formulário.'}, status=status.HTTP_400_BAD_REQUEST)

        formulario.avaliados.remove(avaliado)
        serializer = FormularioSerializer(formulario)
        return Response(serializer.data, status=status.HTTP_200_OK)

    ##########################################################################################
   
@api_view(['POST'])
def send_email_view(request):
    subject = request.data.get('subject')
    message = request.data.get('message')
    recipient_list = request.data.get('recipients')

    # Converting recipient_list to a list if it's a string
    if isinstance(recipient_list, str):
        recipient_list = [recipient.strip() for recipient in recipient_list.split(',')]

    if not subject or not message or not recipient_list:
        return Response({"error": "All fields are required"}, status=status.HTTP_400_BAD_REQUEST)

    try:
        send_custom_email(subject, message, recipient_list)
        return Response({"success": "Email sent successfully"}, status=status.HTTP_200_OK)
    except Exception as e:
        return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    
    #########################################################################################

def obterTrimestre(data):
    mes = data.month
    if mes in [1, 2, 3]:
        return 'Primeiro trimesmtre'
    elif mes in [4, 5, 6]:
        return 'Segundo trimesmtre'
    elif mes in [7, 8, 9]:
        return 'Terceiro trimesmtre'
    elif mes in [10, 11, 12]:
        return 'Quarto trimesmtre'



@api_view(['POST'])
def send_email_view2(request):
    subject = request.data.get('subject')
    message = request.data.get('message')

    if not subject or not message:
        return Response({"error": "Subject and message are required"}, status=status.HTTP_400_BAD_REQUEST)

    now = timezone.now()
    trimestre_atual = obterTrimestre(now)

    # Avaliadores com algo pendente no trimestre (individual + setor, ver vinculos.py)
    recipient_list = [avaliador.email for avaliador, _ in avaliadores_com_pendencias(trimestre_atual) if avaliador.email]

    if not recipient_list:
        return Response({"error": "No evaluators found without evaluations"}, status=status.HTTP_404_NOT_FOUND)

    try:
        send_custom_email(subject, message, recipient_list)
        return Response({"success": "Email sent successfully"}, status=status.HTTP_200_OK)
    except Exception as e:
        return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    

    


###########################################################################################################################

def obterTrimestre(data):
    mes = data.month
    if mes in [1, 2, 3]:
        return 'Quarto Trimestre'
    elif mes in [4, 5, 6]:
        return 'Primeiro Trimestre'
    elif mes in [7, 8, 9]:
        return 'Segundo Trimestre'
    elif mes in [10, 11, 12]:
        return 'Terceiro Trimestre'

class NotificationViewSet(viewsets.ViewSet):
    def list(self, request):
        notifications = request.user.notifications.unread()
        serializer = NotificationSerializer(notifications, many=True)
        return Response(serializer.data)
    
    

    @action(detail=False, methods=['post'])
    def enviar_notificacoes(self, request):
        task = enviar_notificacoes
        return Response({"success": "Notificações enviadas"}, status=status.HTTP_200_OK)


        
    @action(detail=False, methods=['post'])
    def marcar_como_lidas(self, request):
        request.user.notifications.mark_all_as_read()
        return Response({"success": "Todas as notificações foram marcadas como lidas"}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='marcar_como_lida')
    def marcar_como_lida(self, request, pk=None):
        """Marca UMA notificação como lida.

        O `list` já devolve só as não lidas, então esta é a única forma de um
        card sair da tela para valer: sem ela o "dispensar" valia só enquanto a
        página estava aberta e tudo voltava na recarga.

        Filtra por `request.user`: ninguém marca a notificação de outro.
        """
        notificacao = request.user.notifications.filter(pk=pk).first()
        if notificacao is None:
            return Response({"detail": "Notificação não encontrada."}, status=status.HTTP_404_NOT_FOUND)
        notificacao.mark_as_read()
        return Response({"success": "Notificação marcada como lida"}, status=status.HTTP_200_OK)



    @action(detail=False, methods=['get'])
    def contar_nao_lidas(self, request):
        unread_count = request.user.notifications.unread().count()
        return Response({"unread_count": unread_count}, status=status.HTTP_200_OK)




class YourViewSet(viewsets.ViewSet):

    @action(detail=False, methods=['get'], url_path='meus_avaliados_sem_avaliacao')
    def meus_avaliados_sem_avaliacao(self, request):
        try:
            user = request.user
            periodo = request.query_params.get('periodo')

            if not periodo:
                return Response({'status': 'error', 'message': 'Período não fornecido'}, status=status.HTTP_400_BAD_REQUEST)

            avaliador = Avaliador.objects.get(user=user)
            avaliados = avaliador.avaliados.filter(periodo=periodo)

            avaliados_com_avaliacao = Avaliacao.objects.filter(periodo=periodo, avaliado__in=avaliados).values_list('avaliado_id', flat=True)
            avaliados_sem_avaliacao = avaliados.exclude(id__in=avaliados_com_avaliacao)

            if avaliados_sem_avaliacao.exists():
                self.enviar_email_avaliador(avaliador, periodo, avaliados_sem_avaliacao)

            serializer = AvaliadoSerializer(avaliados_sem_avaliacao, many=True)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Avaliador.DoesNotExist:
            return Response({"error": "Avaliador não encontrado."}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

     

class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    def validate(self, attrs):
        data = super().validate(attrs)
        refresh = self.get_token(self.user)
        
        data['refresh'] = str(refresh)
        data['access'] = str(refresh.access_token)
        data['primeiro_acesso'] = self.user.primeiro_acesso  # Adicione o campo personalizado aqui
        data['groups'] = list(self.user.groups.values_list('name', flat=True))  # Adiciona a lista de grupos do usuário

        return data

class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer

class HistoricoAlteracaoViewSet(viewsets.ModelViewSet):
    queryset = HistoricoAlteracao.objects.all()
    serializer_class = HistoricoAlteracaoSerializer

#########------------------------CONVERTER GESTOR-----------------------------###############
class GestorViewSet(viewsets.ModelViewSet):
    queryset = Gestor.objects.all()
    serializer_class = GestorSerializer
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        if 'image' in serializer.validated_data:
            image_url = request.build_absolute_uri(instance.image.url)
            return Response({'image_url': image_url, **serializer.data})
        return Response(serializer.data)    
    
    @action(detail=True, methods=['post'], url_path='transformar_em_gestor')
    def transformar_em_gestor(self, request, pk=None):
        colaborador = get_object_or_404(Colaborador, pk=pk)

        # Transformar o colaborador em avaliado
        gestor = Gestor(
            colaborador_ptr=colaborador,
            empresa=colaborador.empresa,
            filial=colaborador.filial,
            setor=colaborador.setor,
            area=colaborador.area,
            cargo=colaborador.cargo,
            ambiente=colaborador.ambiente,
            tipocontrato=colaborador.tipocontrato,
            nome=colaborador.nome,
            data_admissao=colaborador.data_admissao,
            situacao=colaborador.situacao,
            genero=colaborador.genero,
            estado_civil=colaborador.estado_civil,
            data_nascimento=colaborador.data_nascimento,
            data_troca_setor=colaborador.data_troca_setor,
            data_troca_cargo=colaborador.data_troca_cargo,
            data_demissao=colaborador.data_demissao,
            create_at=colaborador.create_at,
            image=colaborador.image,
            email=colaborador.email
        )
        gestor.save()

        serializer = self.get_serializer(gestor)
        return Response(serializer.data, status=status.HTTP_201_CREATED)
    @action(detail=True, methods=['get'])
    def get_gestor(self, request, pk=None):
        gestor = self.get_object()
        serializer = self.get_serializer(gestor)
        return Response(serializer.data)
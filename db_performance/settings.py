from datetime import timedelta
from pathlib import Path
import os
from celery.schedules import crontab
from dotenv import load_dotenv



# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent
#BASE_DIR = Path(__file__).resolve().parent.parent #Usado no local env
DEFAULT_CHARSET = 'utf-8'

# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/5.0/howto/deployment/checklist/

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = 'django-insecure-duqfuj4z2nqmikw@@_cffl4&)c-$qo)t#^cg(!=(c6%-p)1)tu'
#Simple JWT SECRET_KEY
SECRET_KEY_JWT = 'lkshdgkhjgfçhsdçgjkhskjdfghlshjgçlfs'

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = True

ALLOWED_HOSTS = ['managerdb.com.br', 'www.managerdb.com.br', '127.0.0.1', 'localhost', '45.6.118.52', '.ngrok-free.dev', '.ngrok-free.app', '.ngrok.io']
CORS_ORIGIN_ALLOW_ALL = True
CORS_ALLOW_CREDENTIALS = True

#AUTH_USER_MODEL = 'management.CustomUser'
# Application definition


load_dotenv(dotenv_path=BASE_DIR / '.env')

# ── Credenciais WhatsApp Cloud API (Meta) ───────────────────────────────────
# Conformidade Legal — leitura de PDFs pelo Claude no Microsoft Foundry (conformidadeLegal/ia.py).
CONFORMIDADE_IA_FOUNDRY_RESOURCE = os.environ.get('CONFORMIDADE_IA_FOUNDRY_RESOURCE', '')
CONFORMIDADE_IA_FOUNDRY_KEY = os.environ.get('CONFORMIDADE_IA_FOUNDRY_KEY', '')
CONFORMIDADE_IA_MODELO = os.environ.get('CONFORMIDADE_IA_MODELO', 'claude-opus-5-5')
CONFORMIDADE_IA_PERFIL_EMPRESA = os.environ.get('CONFORMIDADE_IA_PERFIL_EMPRESA', '')
# Diário Oficial da União pelo INLABS (cadastro gratuito em inlabs.in.gov.br) — conformidadeLegal/monitor.py.
CONFORMIDADE_INLABS_EMAIL = os.environ.get('CONFORMIDADE_INLABS_EMAIL', '')
CONFORMIDADE_INLABS_SENHA = os.environ.get('CONFORMIDADE_INLABS_SENHA', '')

WHATSAPP_ACCESS_TOKEN = os.environ.get('WHATSAPP_ACCESS_TOKEN')
WHATSAPP_PHONE_NUMBER_ID = os.environ.get('WHATSAPP_PHONE_NUMBER_ID')
WHATSAPP_VERIFY_TOKEN = os.environ.get('WHATSAPP_VERIFY_TOKEN')
WHATSAPP_APP_SECRET = os.environ.get('WHATSAPP_APP_SECRET')
WHATSAPP_API_VERSION = os.environ.get('WHATSAPP_API_VERSION', 'v21.0')
# Id da WABA (conta comercial), não do número. É o que responde por
# /message_templates — sem ele a tela de templates fica vazia.
WHATSAPP_BUSINESS_ACCOUNT_ID = os.environ.get('WHATSAPP_BUSINESS_ACCOUNT_ID')
# Template aprovado usado para avisar o cliente do andamento de uma tarefa do
# Kanban fora da janela de 24h. Espera dois parâmetros no corpo:
# {{1}} = título da tarefa, {{2}} = situação atual.
WHATSAPP_TEMPLATE_ANDAMENTO_TAREFA = os.environ.get('WHATSAPP_TEMPLATE_ANDAMENTO_TAREFA')
WHATSAPP_TEMPLATE_IDIOMA = os.environ.get('WHATSAPP_TEMPLATE_IDIOMA', 'pt_BR')
# ─────────────────────────────────────────────────────────────────────────

#VARIAVEIS DE AMBIENTE DA OPENAI

#AZURE_OPENAI_KEY = os.environ.get('AZURE_OPENAI_KEY')  #for local env
#OPENAI_API_KEY = os.environ.get('OPENAI_API_KEY')
#AZURE_OPENAI_ENDPOINT = os.environ.get('AZURE_OPENAI_ENDPOINT')
#AZURE_OPENAI_DEPLOYMENT = os.environ.get('AZURE_OPENAI_DEPLOYMENT')
#AZURE_OPENAI_API_VERSION = os.environ.get('AZURE_OPENAI_API_VERSION')
# Verifique se as variáveis existem antes de usar
#if not AZURE_OPENAI_KEY or not AZURE_OPENAI_ENDPOINT or not AZURE_OPENAI_DEPLOYMENT or not AZURE_OPENAI_API_VERSION: #for local env 
#if not OPENAI_API_KEY or not AZURE_OPENAI_ENDPOINT or not AZURE_OPENAI_DEPLOYMENT or not AZURE_OPENAI_API_VERSION:   
    #raise ValueError("Variáveis de ambiente do Azure OpenAI não configuradas.")

CELERY_RESULT_BACKEND = 'django-db'

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django_extensions',
    'rolepermissions',
    'autenticacoes',
    "rest_framework",
    "corsheaders",
    'simple_history',
    'django_filters',
    'avaliacoes.management',
    'rest_framework_simplejwt',
    'django_celery_beat',
    'django_celery_results',
    'notifications',
    'avaliacoes.datacalc',
    'bisGerenciais.dashboardOperacoes.cal',
    'bisGerenciais.dashboardOperacoes.home',
    'bisGerenciais.dashboardOperacoes.britagem',
    'bisGerenciais.dashboardOperacoes.rebritagem',
    'bisGerenciais.dashboardOperacoes.calcario',
    'bisGerenciais.dashboardOperacoes.fertilizante',
    'bisGerenciais.dashboardOperacoes.argamassa',
    'unidb',
    'baseOrcamentaria.orcamento',
    'baseOrcamentaria.realizado',
    'baseOrcamentaria.dre',
    'baseOrcamentaria.grupoitens',
    'baseOrcamentaria.custoproducao',
    'baseOrcamentaria.curva',
    'baseOrcamentaria.ppr',
    'controleQualidade.ensaio',
    'controleQualidade.calculosEnsaio',
    'controleQualidade.plano',
    'controleQualidade.ordem',
    'controleQualidade.amostra',
    'controleQualidade.analise',
    'controleQualidade.visitaTecnica',
    'controleQualidade.boletimSemanal',
    'horasExtras.registros',
    'kanban',
    'apuracaoCustos',
    'gestaoDocumentos',
    'reservas',
    'despesas',
    'comissoes',
    'catalogos',
    'whatsapp',
    'emprestimos',
    'recrutamento',
    'pesquisas',
    'cockpitFinanceiro',
    'pedidosVenda',
    'sipat',
    'comercialAgro',
    'aprendizes',
    'uniformes',
    'aniversariantes',
    'galpoes',
    'combustivel',
    'conformidadeLegal',
    'vistorias',
    'push',
    'inicio',
    'biProducao',
    'expedicaoFilial',
    'manutencaoOS',
    'manutencaoPesada',
    'posCompra',
    'ativosTI',
    'gestaoAcessos',
    'financas',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

CORS_ALLOWED_ORIGINS = [
    "https://managerdb.com.br",
]

ROOT_URLCONF = 'db_performance.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'db_performance.wsgi.application'


# Database
# https://docs.djangoproject.com/en/5.0/ref/settings/#databases
#autenticações
DATABASES = {
#    'sga': {
#         'ENGINE': 'mssql',
#         'NAME': 'DB',
#         'USER': 'DBCONSULTA',
#         'PASSWORD': 'DB@@2023**',
#         'HOST': '45.6.118.50',
#         'PORT': '',
#         'OPTIONS': {
#             'driver': 'ODBC Driver 17 for SQL Server',
#         }
#     },

    'default':{
        'ENGINE': 'django.db.backends.mysql',
        'NAME': 'db_manager',
        'USER':'grupodb',
        'PASSWORD': '!@#123qweQWE',
        #'HOST': '45.6.118.52', #for local env
        'HOST': 'localhost',
        'PORT': '3306',
        'OPTIONS': {
            'charset': 'utf8mb4',  # para MySQL
        },
    }

    #Dev Enviroment
    # 'default':{
    #     'ENGINE': 'django.db.backends.mysql',
    #     'NAME': 'db_performance',
    #     'USER':'root',
    #     'PASSWORD': '!@#123qweQWE',
    #     'HOST': 'localhost',
    #     'PORT': '3306',
    #     'OPTIONS': {
    #         'charset': 'utf8mb4',  # para MySQL
    #     },
    # }
}


# Password validation
# https://docs.djangoproject.com/en/5.0/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
# https://docs.djangoproject.com/en/5.0/topics/i18n/

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'America/Sao_Paulo'

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/5.0/howto/static-files/



# Default primary key field type
# https://docs.djangoproject.com/en/5.0/ref/settings/#default-auto-field

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=300),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=1),
    "BLACKLIST_AFTER_ROTATION": False,
    "SIGNING_KEY": SECRET_KEY,
    "AUTH_HEADER_TYPES": ("Bearer",),
 
}
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'rest_framework_simplejwt.authentication.JWTAuthentication',
        #'rest_framework.authentication.SessionAuthentication',
        #'rest_framework.authentication.BasicAuthentication',
    ),
    'DEFAULT_PERMISSION_CLASSES': (
       # 'rest_framework.permissions.IsAdminUser',  # Pode ser modificado para 'AllowAny' se necessário
    ),
    'DEFAULT_PARSER_CLASSES': [
        'rest_framework.parsers.JSONParser',
        'rest_framework.parsers.MultiPartParser',
        'rest_framework.parsers.FormParser',
    ],
    'DEFAULT_FILTER_BACKENDS': [
        'django_filters.rest_framework.DjangoFilterBackend'
    ]
    
}

MEDIA_ROOT = os.path.join(BASE_DIR,'media')
MEDIA_URL = '/media/'
STATIC_URL = '/static/'
STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')
#opara desenvolvimento
STATICFILES_DIRS = [
    os.path.join(BASE_DIR, 'static'),
]

DATA_UPLOAD_MAX_MEMORY_SIZE = 52428800  # 50MB
FILE_UPLOAD_MAX_MEMORY_SIZE = 52428800  # 50MB

FRONTEND_URL = 'https://managerdb.com.br:443'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = 'smtp.gmail.com'  # Altere isso de acordo com o seu cliente de e-mail
EMAIL_PORT = 587
EMAIL_USE_TLS = True
EMAIL_HOST_USER = 'grupodagobertobarcellos@gmail.com'  # Seu endereço de e-mail
EMAIL_HOST_PASSWORD = 'zrwehfczwugpsssp'  # Sua senha de e-mail
# Remetente padrao. Sem isso o Django usa 'webmaster@localhost', endereco invalido
# que faz o destinatario tratar a mensagem como spam mesmo o Gmail aceitando o envio.
DEFAULT_FROM_EMAIL = 'Grupo DB <grupodagobertobarcellos@gmail.com>'
SERVER_EMAIL = DEFAULT_FROM_EMAIL

# Avisos de vencimento da Gestão de Documentos (manage.py avisar_vencimentos).
# O aviso vai para quem cadastrou o documento e para o Responsável Interno casado
# pelo nome no cadastro de Colaboradores; esta lista recebe SEMPRE, e é o que
# garante que um documento sem responsável identificado não avise ninguém.
EMAILS_AVISO_DOCUMENTOS = []
# Documento sem ninguém identificado (sem `criado_por` e sem Responsável Interno
# casado) avisa os membros deste grupo, no sino e por e-mail; sem o grupo ou com
# ele vazio, os superusuários ativos.
GRUPO_AVISO_DOCUMENTOS = 'Gestão de Documentos'



# 01/12/2026: o padrão continua o LocMem (por processo), como sempre foi. O 'compartilhado'
# (Redis, banco 2 — o 0 é do Celery) serve a quem precisa enxergar entre processos: a página
# inicial calcula as carteiras de comissão no Celery e o site lê o resultado.
CACHES = {
    'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'},
    'compartilhado': {'BACKEND': 'django.core.cache.backends.redis.RedisCache',
                      'LOCATION': 'redis://localhost:6379/2', 'KEY_PREFIX': 'manager'},
}

CELERY_BROKER_URL = 'redis://localhost:6379/0'
CELERY_RESULT_BACKEND = 'redis://localhost:6379/0'
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = 'UTC'

# Tarefas periódicas definidas em código (o beat da VM roda sem agendador de banco).
CELERY_BEAT_SCHEDULE = {
    # BI Produção: a view dbCALCARIO (estoque calculado do calcário) leva ~80 s; recalcula de hora
    # em hora das 06h às 20h de Brasília para a aba Estoque abrir sem esperar (cache de 2 h).
    'bi-producao-estoque-calc': {
        'task': 'biProducao.tasks.calcular_estoque_calc',
        'schedule': crontab(hour='9-23', minute=5),
    },
    # Conformidade Legal: coleta dos diários oficiais e triagem por IA — 07:30 e 13:30 de
    # Brasília (o CELERY_TIMEZONE é UTC). A 2ª passada pega a 2ª edição e as extras.
    'conformidade-monitorar-diarios': {
        'task': 'conformidadeLegal.tasks.monitorar_diarios',
        'schedule': crontab(hour='10,16', minute=30),
    },
    # Conformidade Legal: e-mail de avisos — 07:15 de Brasília, dias úteis. Se é todo dia ou
    # semanal, e para quem, fica na tela (Painel → Avisos e e-mails).
    'conformidade-enviar-avisos': {
        'task': 'conformidadeLegal.tasks.enviar_avisos',
        'schedule': crontab(hour=10, minute=15, day_of_week='mon-fri'),
    },
    # Push no celular: tarefas do Kanban que vencem hoje / venceram ontem — 07:30 de Brasília.
    'push-kanban-prazos': {
        'task': 'push.tasks.kanban_prazos_do_dia',
        'schedule': crontab(hour=10, minute=30),
    },
    # Push — Pessoas: avaliações pendentes, segunda 08:00 de Brasília.
    'push-avaliacoes-pendentes': {
        'task': 'push.avisos_pessoas.avaliacoes_pendentes_semanal',
        'schedule': crontab(hour=11, minute=0, day_of_week='mon'),
    },
    # Push — Suprimentos (só avisa o que ENTROU no estado; EstadoAviso guarda o resto).
    'push-estoque-abaixo-minimo': {
        'task': 'push.avisos_suprimentos.estoque_abaixo_minimo',
        'schedule': crontab(hour=10, minute=0),
    },
    'push-insumos-criticos': {
        'task': 'push.avisos_suprimentos.insumos_criticos',
        'schedule': crontab(hour=10, minute=5),
    },
    'push-compras-atrasadas': {
        'task': 'push.avisos_suprimentos.compras_atrasadas',
        'schedule': crontab(hour=10, minute=10, day_of_week='mon-fri'),
    },
    # Push — Qualidade: um push por rompimento de hoje (e fim da cura), 07:20 e 13:20 de Brasília.
    'push-qualidade-rompimentos': {
        'task': 'push.avisos_qualidade.rompimentos_do_dia',
        'schedule': crontab(hour='10,16', minute=20),
    },
    # Push — UniDB: turmas que começam amanhã, 17:00 de Brasília.
    'push-unidb-turmas-amanha': {
        'task': 'push.avisos_unidb.turmas_de_amanha',
        'schedule': crontab(hour=20, minute=0),
    },
    # Push — Comercial: resumo do vendedor 18:00, BI 18:30 (dias úteis); inativos segunda 08:00.
    'push-resumo-vendedores': {
        'task': 'push.avisos_comercial.resumo_diario_vendedores',
        'schedule': crontab(hour=21, minute=0, day_of_week='mon-fri'),
    },
    'push-bi-fechamento': {
        'task': 'push.avisos_comercial.bi_fechamento_dia',
        'schedule': crontab(hour=21, minute=30, day_of_week='mon-fri'),
    },
    # Comercial Agro: cotação confirmada pelo vendedor ↔ pedido lançado no SGA (vincula sozinho e avisa),
    # a cada 10 min das 07h às 19h de Brasília, segunda a sábado.
    'agro-vincular-pedidos': {
        'task': 'comercialAgro.tasks.vincular_pedidos',
        'schedule': crontab(minute='*/10', hour='10-22', day_of_week='mon-sat'),
    },
    'push-inativos-semanal': {
        'task': 'push.avisos_comercial.inativos_semanal',
        'schedule': crontab(hour=11, minute=0, day_of_week='mon'),
    },
}

# Push no celular (FCM): conta de serviço do projeto Firebase. Sem o arquivo, o envio
# vira no-op com log (push/servico.py). privado/ está fora do git.
FIREBASE_CREDENCIAIS = os.environ.get('FIREBASE_CREDENCIAIS', str(BASE_DIR / 'privado' / 'firebase-conta-servico.json'))

CSRF_TRUSTED_ORIGINS = ["https://managerdb.com.br"]

CORS_ALLOW_HEADERS = [
    'accept',
    'accept-encoding',
    'authorization',
    'content-type',
    'dnt',
    'origin',
    'user-agent',
    'x-csrftoken',
    'x-requested-with',
]



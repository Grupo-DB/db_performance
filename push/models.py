from django.contrib.auth.models import User
from django.db import models


class DispositivoPush(models.Model):
    """
    Um aparelho com o app instalado e logado. O token é do Firebase (FCM) nos dois
    sistemas: no iPhone o plugin @capacitor-firebase/messaging já devolve o token
    FCM, não o do APNs, e por isso o envio é um caminho só.

    O token é único e não o par (usuário, token): o mesmo celular trocando de login
    passa a ser do usuário novo, senão o anterior continuaria recebendo os avisos.
    """
    ANDROID, IOS, WEB = 'android', 'ios', 'web'
    PLATAFORMAS = [(ANDROID, 'Android'), (IOS, 'iOS'), (WEB, 'Web')]

    usuario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='dispositivos_push')
    token = models.CharField(max_length=255, unique=True)
    plataforma = models.CharField(max_length=10, choices=PLATAFORMAS)
    app_versao = models.CharField(max_length=20, blank=True, default='')
    criado_em = models.DateTimeField(auto_now_add=True)
    visto_em = models.DateTimeField(auto_now=True, help_text='Último registro do app (a cada abertura).')
    ultimo_envio = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'dispositivo'
        indexes = [models.Index(fields=['usuario'])]

    def __str__(self):
        return f'{self.usuario} · {self.plataforma} · …{self.token[-8:]}'


class EstadoAviso(models.Model):
    """
    Memória dos avisos "ao entrar no estado" (30/11/2026, Suprimentos): cada linha é algo que
    JÁ foi avisado e continua no estado (item abaixo do mínimo, insumo crítico, compra atrasada).
    A rotina diária compara o que está no estado hoje com estas linhas: o que é novo vira push e
    ganha linha; o que saiu do estado perde a linha — e volta a avisar se entrar de novo.

    Banco e não cache: sem CACHES configurado o Django usa memória por processo, e o Celery
    (prefork) roda cada execução num processo qualquer — o aviso repetiria todo dia.
    """
    chave = models.CharField(max_length=120, unique=True, help_text='"<grupo>:<id>", ex. sup:min:12345')
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'estado de aviso'
        verbose_name_plural = 'estados de aviso'

    def __str__(self):
        return self.chave

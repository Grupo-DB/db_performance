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

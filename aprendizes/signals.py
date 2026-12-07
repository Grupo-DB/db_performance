"""Liga o cadastro de colaboradores ao acompanhamento da experiência (ver sincronia.py)."""
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from avaliacoes.management.models import Colaborador

from .sincronia import ao_salvar_colaborador


@receiver(pre_save, sender=Colaborador, dispatch_uid='aprendizes_colaborador_antes')
def guardar_estado_anterior(sender, instance, raw=False, **kwargs):
    if raw or not instance.pk:
        instance._experiencia_antes = None
        return
    antes = Colaborador.objects.filter(pk=instance.pk).values('situacao', 'data_admissao', 'tipocontrato').first()
    instance._experiencia_antes = antes


@receiver(post_save, sender=Colaborador, dispatch_uid='aprendizes_colaborador_depois')
def sincronizar_experiencia(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    ao_salvar_colaborador(instance, None if created else getattr(instance, '_experiencia_antes', None))

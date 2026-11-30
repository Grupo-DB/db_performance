"""Receivers da UniDB. O em_lote usa bulk_create e chama avisos_unidb.avisar_matriculas direto."""
from django.db.models.signals import post_save

from unidb.models import ConviteAvaliacaoTreinamento, Matricula

from . import avisos_unidb


def _matricula(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        avisos_unidb.avisar_matriculas([instance])


def _convite(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        avisos_unidb.avisar_convite(instance)


post_save.connect(_matricula, sender=Matricula, dispatch_uid='push-unidb-matricula')
post_save.connect(_convite, sender=ConviteAvaliacaoTreinamento, dispatch_uid='push-unidb-convite')

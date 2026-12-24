from django.core.management.base import BaseCommand

from gestaoAcessos.rotina import rodar


class Command(BaseCommand):
    help = 'Rotina diária da Gestão de Acessos (prazos, vencimentos, revisões, contas sem uso, LGPD).'

    def handle(self, *args, **opts):
        self.stdout.write(str(rodar()))

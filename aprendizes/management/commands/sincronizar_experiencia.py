"""Põe no acompanhamento da experiência quem já estava cadastrado antes da ligação automática.

    manage.py sincronizar_experiencia            # só lista
    manage.py sincronizar_experiencia --aplicar  # grava

Colaborador ativo, admitido há menos de 90 dias, contrato com experiência e sem
acompanhamento: cria (ou liga ao acompanhamento solto de mesmo nome). Inativo com
experiência em andamento: marca as etapas pendentes como "Desligado". Colaborador ativo
com contrato Jovem Aprendiz fora do programa: inclui no Programa Jovem Aprendiz.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from avaliacoes.management.models import Colaborador
from aprendizes.models import Acompanhamento
from aprendizes.sincronia import garantir_acompanhamento, garantir_participante, marcar_desligado


class Command(BaseCommand):
    help = 'Sincroniza o cadastro de colaboradores com o acompanhamento do período de experiência.'

    def add_arguments(self, parser):
        parser.add_argument('--aplicar', action='store_true', help='Grava (sem isto só lista).')

    def handle(self, *args, **op):
        contagem = {'criado': [], 'ligado': [], 'desligado': [], 'jovem': []}
        with transaction.atomic():
            for c in Colaborador.objects.filter(situacao=True).select_related('setor', 'cargo'):
                a, como = garantir_acompanhamento(c)
                if como in contagem:
                    contagem[como].append(f'[{c.id}] {c.nome} — admissão {a.data_admissao:%d/%m/%Y}')
            # Programa Jovem Aprendiz: contrato de aprendiz ativo e fora do programa.
            for c in Colaborador.objects.filter(situacao=True, tipocontrato__icontains='aprendiz').select_related('setor', 'cargo'):
                p, como = garantir_participante(c)
                if como in ('criado', 'ligado', 'reativado'):
                    contagem['jovem'].append(f'[{c.id}] {c.nome} ({como})')
            inativos = Colaborador.objects.filter(
                situacao=False, acompanhamentos_experiencia__situacao__in=[Acompanhamento.EM_ANDAMENTO, Acompanhamento.AFASTADO],
            ).distinct()
            for c in inativos:
                if marcar_desligado(c):
                    contagem['desligado'].append(f'[{c.id}] {c.nome}')
            for titulo, chave in (('Acompanhamentos criados', 'criado'), ('Ligados a acompanhamento existente', 'ligado'),
                                  ('Marcados como desligados', 'desligado'),
                                  ('Incluídos no Programa Jovem Aprendiz', 'jovem')):
                self.stdout.write(f'\n{titulo} ({len(contagem[chave])}):')
                for linha in contagem[chave]:
                    self.stdout.write(f'  {linha}')
            if not op['aplicar']:
                transaction.set_rollback(True)
                self.stdout.write(self.style.WARNING('\nNada gravado. Rode com --aplicar para gravar.'))
                return
        self.stdout.write(self.style.SUCCESS('\nGravado.'))

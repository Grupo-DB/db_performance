"""Junta as linhas repetidas em outro idioma de um catálogo de peças já importado (04/12/2026).

    venv/bin/python manage.py juntar_idiomas_pecas 2            # só mostra o que faria
    venv/bin/python manage.py juntar_idiomas_pecas 2 --aplicar  # junta de verdade

Os catálogos importados depois desta data já são juntados na importação (pecas_oficina.juntar_idiomas).
"""
from django.core.management.base import BaseCommand, CommandError

from catalogos.models import CatalogoPecas
from catalogos.pecas_oficina import juntar_idiomas_catalogo


class Command(BaseCommand):
    help = 'Junta as peças repetidas em português/inglês de um catálogo de peças.'

    def add_arguments(self, parser):
        parser.add_argument('catalogo', type=int, help='id do CatalogoPecas')
        parser.add_argument('--aplicar', action='store_true', help='Grava; sem isso só mostra o que faria.')

    def handle(self, catalogo, aplicar, **opts):
        try:
            cat = CatalogoPecas.objects.get(pk=catalogo)
        except CatalogoPecas.DoesNotExist:
            raise CommandError(f'Catálogo {catalogo} não existe.')
        r = juntar_idiomas_catalogo(cat, aplicar=aplicar)
        self.stdout.write(f'{cat.nome}: {r["conjuntos_juntados"]} de {r["conjuntos"]} conjuntos com tabela traduzida; '
                          f'{r["linhas_removidas"]} linhas {"removidas" if aplicar else "seriam removidas"}; '
                          f'{r["referencias_movidas"]} referências de solicitação/kit movidas.')
        for e in r['exemplos']:
            self.stdout.write(f'  {e}')
        if not aplicar:
            self.stdout.write('Nada gravado. Rode de novo com --aplicar para juntar.')

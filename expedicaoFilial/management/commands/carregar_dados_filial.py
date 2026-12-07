"""
Carrega os cadastros da filial a partir de dados/dados_iniciais_mpa.json (tirado
das planilhas PEDIDOS_TESTE_automatizado e PEDIDOS OK em 02/12/2026):
produtos com os códigos da MPA e da UP ATM, peso, palete e saldo inicial,
motoristas, formas de entrega, fretes por cidade, observações de entrega e os
parâmetros do munck e do mínimo/máximo.

Sem ``--substituir`` só cria o que falta (não mexe no que a filial já ajustou).
A equipe de vendedores (aba Matriz) sai do SGA: quem teve pedido na filial nos
últimos 6 meses.
"""
import json
from decimal import Decimal
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction

from expedicaoFilial import erp_filial, regras, sincronizacao
from expedicaoFilial.models import (AvisoReajuste, ConfigFilial, FormaEntrega, FreteCidade, InfoEntregaCliente,
                                   Motorista, PrecoTabela, ProdutoFilial, Reajuste)

ARQUIVO = Path(__file__).resolve().parents[2] / 'dados' / 'dados_iniciais_mpa.json'


def _dec(v):
    return Decimal(str(v or 0))


class Command(BaseCommand):
    help = 'Carrega produtos, motoristas, formas, fretes e configuração da filial a partir das planilhas.'

    def add_arguments(self, parser):
        parser.add_argument('--filial', type=int, default=1)
        parser.add_argument('--arquivo', default=str(ARQUIVO))
        parser.add_argument('--substituir', action='store_true', help='Sobrescreve o que já existe.')
        parser.add_argument('--sem-sga', action='store_true', help='Não consulta o SGA (equipe de vendedores).')

    @transaction.atomic
    def handle(self, *args, **op):
        filial, sub = op['filial'], op['substituir']
        dados = json.loads(Path(op['arquivo']).read_text(encoding='utf-8'))
        cfg = dados['config']
        config, criada = ConfigFilial.objects.get_or_create(filial=filial)
        if criada or sub or not config.regras_frete_munck:
            config.nome = cfg.get('nome') or config.nome
            config.data_saldo_inicial = cfg.get('data_saldo_inicial') or config.data_saldo_inicial
            for campo in ('munck_paletes_max', 'munck_peso_max_kg', 'cobertura_min_dias', 'cobertura_max_dias'):
                if cfg.get(campo) is not None:
                    setattr(config, campo, _dec(cfg[campo]))
            for campo in ('dias_uteis_semana', 'semanas_regular', 'semanas_ocasional'):
                if cfg.get(campo) is not None:
                    setattr(config, campo, int(cfg[campo]))
            config.regras_frete_munck = cfg.get('regras_frete_munck', '')
            config.regras_frete_ze = cfg.get('regras_frete_ze', '')
        if not op['sem_sga'] and (sub or not config.repcods_equipe):
            try:
                config.repcods_equipe = sorted(erp_filial.repcods_recentes(filial))
            except Exception as exc:  # SGA fora não impede o resto
                self.stderr.write(f'Equipe de vendedores não carregada (SGA): {exc}')
        config.save()

        n = {'produtos': 0, 'motoristas': 0, 'formas': 0, 'fretes': 0, 'infos': 0}
        for i, nome in enumerate(dados['motoristas']):
            _, c = Motorista.objects.get_or_create(filial=filial, nome=nome, defaults={'ordem': i})
            n['motoristas'] += int(c)
        for i, f in enumerate(dados['formas']):
            obj, c = FormaEntrega.objects.get_or_create(filial=filial, nome=f['nome'], defaults={
                'agenda_munck': f['agenda_munck'], 'retira': f['retira'], 'ordem': i})
            if sub and not c:
                obj.agenda_munck, obj.retira = f['agenda_munck'], f['retira']
                obj.save()
            n['formas'] += int(c)
        for p in dados['produtos']:
            valores = {'codigos': p['codigos'], 'peso_kg': _dec(p['peso_kg']), 'un_palete': _dec(p['un_palete']),
                       'saldo_inicial': _dec(p['saldo_inicial']), 'ordem': p['ordem']}
            obj, c = ProdutoFilial.objects.get_or_create(filial=filial, nome=p['nome'], defaults=valores)
            if sub and not c:
                for k, v in valores.items():
                    setattr(obj, k, v)
                obj.save()
            n['produtos'] += int(c)
        for f in dados['fretes']:
            valores = {'pedagio_munck': _dec(f['pedagio_munck']), 'retorno_munck': _dec(f['retorno_munck']),
                       'frete_ze': _dec(f['frete_ze'])}
            obj, c = FreteCidade.objects.get_or_create(filial=filial, municipio=f['municipio'], defaults=valores)
            if sub and not c:
                for k, v in valores.items():
                    setattr(obj, k, v)
                obj.save()
            n['fretes'] += int(c)
        for info in dados['info_entregas']:
            _, c = InfoEntregaCliente.objects.get_or_create(
                filial=filial, cliente=info['cliente'].upper(), observacao=info['observacao'],
                defaults={'cidade': info['cidade']})
            n['infos'] += int(c)
        # Aba TABELA: só na primeira vez (depois quem mantém os preços é a tela).
        if not PrecoTabela.objects.filter(filial=filial).exists():
            for p in dados.get('precos', []):
                PrecoTabela.objects.create(
                    filial=filial, linha=p['linha'], produto=p['produto'], embalagem=p['embalagem'],
                    unidade=p['unidade'], frete=p['frete'], ordem=p['ordem'],
                    **{k: (_dec(p[k]) if p[k] is not None else None) for k in ('preco_gc', 'preco_mc', 'preco_revenda')})
                n['precos'] = n.get('precos', 0) + 1
        # Aba AVISO REAJUSTE: vira a primeira rodada, se ainda não há nenhuma.
        rj = dados.get('reajuste')
        if rj and not Reajuste.objects.filter(filial=filial).exists():
            reajuste = Reajuste.objects.create(filial=filial, nome=rj['nome'])
            for a in rj['avisos']:
                nome, cod = regras.separar_cliente_codigo(a['texto'])
                AvisoReajuste.objects.create(reajuste=reajuste, cliente=nome[:120], cliente_cod=cod,
                                             tabela=a['tabela'].upper()[:60], observacao=a['observacao'][:255],
                                             avisado=a['avisado'])
            n['avisos'] = len(rj['avisos'])
        religados = sincronizacao.remapear_itens(filial)
        self.stdout.write(self.style.SUCCESS(
            f"Filial {filial}: criados {n} | equipe {config.repcods_equipe} | itens religados {religados}"))

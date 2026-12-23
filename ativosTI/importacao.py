"""Importação da planilha "Acessos.xlsx".

O navegador lê as abas e manda só as colunas abaixo — senhas não saem do computador de
quem importa. Reimportar atualiza (chave: código do dispositivo, nº de série da impressora,
MAC/IP da câmera, conta + vaga da licença); nada é apagado.
"""
import re
import unicodedata
from datetime import date

from django.db import transaction

from avaliacoes.management.models import Colaborador

from .models import Ativo, AtribuicaoLicenca, ContaLicenca, HistoricoResponsavel, Manutencao
from .regras import recalcular_preventiva

CAMPOS_ATIVO = {f.name for f in Ativo._meta.fields} - {'id', 'criado_em', 'alterado_em', 'alterado_por', 'colaborador',
                                                       'ultima_preventiva', 'proxima_preventiva'}


def _txt(v, n=None):
    s = '' if v is None else str(v).strip()
    if s.endswith('.0') and s[:-2].isdigit():
        s = s[:-2]
    return s[:n] if n else s


def _int(v):
    try:
        return int(float(str(v).replace(',', '.'))) if v not in (None, '') else None
    except ValueError:
        return None


def _data(v):
    if not v:
        return None
    s = str(v)[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        m = re.match(r'(\d{2})/(\d{2})/(\d{4})', s)
        return date(int(m[3]), int(m[2]), int(m[1])) if m else None


def chave_nome(s):
    s = unicodedata.normalize('NFKD', s or '').encode('ascii', 'ignore').decode().lower()
    return ' '.join(re.sub(r'[^a-z ]', ' ', s).split())


def _colaboradores():
    """nome normalizado → id, só quando o nome é único entre os ativos (homônimo não liga)."""
    vistos = {}
    for cid, nome in Colaborador.objects.filter(situacao=True).values_list('id', 'nome'):
        k = chave_nome(nome)
        vistos[k] = None if k in vistos else cid
    return vistos


def _ligar_colaborador(nome, mapa):
    k = chave_nome(nome)
    if not k:
        return None
    if mapa.get(k):
        return mapa[k]
    # "Eliane Lopes" × "ELIANE LOPES DA SILVA": primeiro + último nome, se der um só.
    partes = k.split()
    if len(partes) >= 2:
        achados = [cid for nome_c, cid in mapa.items() if cid and nome_c.split()[:1] == partes[:1] and partes[-1] in nome_c.split()]
        if len(achados) == 1:
            return achados[0]
    return None


def _salvar(obj, dados, user):
    for campo, valor in dados.items():
        if campo in CAMPOS_ATIVO and valor not in (None, ''):
            setattr(obj, campo, valor)
    obj.alterado_por = user
    obj.save()
    return obj


@transaction.atomic
def importar(payload: dict, user=None) -> dict:
    res = {'dispositivos': [0, 0], 'preventivas': 0, 'impressoras': [0, 0], 'cameras': [0, 0], 'licencas': [0, 0], 'ligados': 0}
    mapa = _colaboradores()

    for d in payload.get('dispositivos') or []:
        codigo = _txt(d.get('codigo'), 30)
        if not codigo:
            continue
        obj = Ativo.objects.filter(codigo=codigo).exclude(tipo__in=('IMPRESSORA', 'DVR', 'CAMERA')).first()
        novo = obj is None
        obj = obj or Ativo(codigo=codigo)
        dados = {k: (_int(v) if k in ('ram_gb', 'armazenamento_gb') else _txt(v, Ativo._meta.get_field(k).max_length))
                 for k, v in d.items() if k in CAMPOS_ATIVO and k not in ('preventiva', 'codigo')}
        _salvar(obj, dados, user)
        if 'preventiva' in d and novo:
            obj.preventiva = bool(d['preventiva'])
        if not obj.colaborador_id and obj.responsavel_nome:
            obj.colaborador_id = _ligar_colaborador(obj.responsavel_nome, mapa)
            res['ligados'] += bool(obj.colaborador_id)
        obj.save()
        antigo = _txt(d.get('antigo_responsavel'), 120)
        if antigo and not obj.historico.filter(responsavel_nome__iexact=antigo).exists():
            HistoricoResponsavel.objects.create(ativo=obj, responsavel_nome=antigo, observacao='Importado da planilha')
        res['dispositivos'][0 if novo else 1] += 1

    for p in payload.get('preventivas') or []:
        obj = Ativo.objects.filter(codigo=_txt(p.get('codigo'))).exclude(tipo__in=('IMPRESSORA', 'DVR', 'CAMERA')).first()
        data = _data(p.get('data'))
        if not obj:
            continue
        if not obj.preventiva:
            obj.preventiva = True
            obj.save(update_fields=['preventiva'])
        if data and not obj.manutencoes.filter(tipo='PREVENTIVA', data=data).exists():
            Manutencao.objects.create(ativo=obj, tipo='PREVENTIVA', data=data, proxima=_data(p.get('proxima')),
                                      descricao='Importada da planilha', criado_por=user)
            recalcular_preventiva(obj)
            res['preventivas'] += 1

    for i in payload.get('impressoras') or []:
        serie = _txt(i.get('numero_serie'), 60)
        if not serie:
            continue
        obj = Ativo.objects.filter(tipo='IMPRESSORA', numero_serie=serie).first()
        novo = obj is None
        obj = obj or Ativo(tipo='IMPRESSORA', numero_serie=serie, marca='Ricoh')
        local = _txt(i.get('local'), 100)
        dados = {k: _txt(v, Ativo._meta.get_field(k).max_length) for k, v in i.items() if k in CAMPOS_ATIVO}
        if local.lower() == 'reserva':
            dados['status'] = 'RESERVA'
        _salvar(obj, dados, user)
        res['impressoras'][0 if novo else 1] += 1

    for c in payload.get('cameras') or []:
        mac, ip = _txt(c.get('mac'), 30).lower(), _txt(c.get('ip'), 45)
        if not (mac or ip):
            continue
        tipo = 'DVR' if _txt(c.get('tipo')).upper() == 'DVR' else 'CAMERA'
        qs = Ativo.objects.filter(tipo__in=('DVR', 'CAMERA'))
        obj = (qs.filter(mac__iexact=mac).first() if mac else None) or (qs.filter(ip=ip).first() if ip else None)
        novo = obj is None
        obj = obj or Ativo(tipo=tipo)
        dados = {k: _txt(v, Ativo._meta.get_field(k).max_length) for k, v in c.items() if k in CAMPOS_ATIVO and k != 'tipo'}
        dados['mac'] = mac
        _salvar(obj, dados, user)
        res['cameras'][0 if novo else 1] += 1

    for w in payload.get('licencas') or []:
        tipo = w.get('tipo') if w.get('tipo') in dict(ContaLicenca.TIPOS) else 'OUTRO'
        conta, _ = ContaLicenca.objects.get_or_create(tipo=tipo, nome=_txt(w.get('conta'), 120) or 'Sem conta')
        if _int(w.get('vagas_conta')) and conta.vagas is None:
            conta.vagas = _int(w.get('vagas_conta'))
            conta.save(update_fields=['vagas'])
        vaga, ocupante = _txt(w.get('vaga'), 30), _txt(w.get('ocupante'), 150)
        if not ocupante:
            continue
        filtro = {'vaga': vaga} if vaga else {'ocupante': ocupante}
        obj = conta.atribuicoes.filter(**filtro).first()
        novo = obj is None
        obj = obj or AtribuicaoLicenca(conta=conta, vaga=vaga)
        obj.ocupante, obj.setor = ocupante, _txt(w.get('setor'), 80) or obj.setor
        obj.conferido = bool(w.get('conferido')) or obj.conferido
        if w.get('situacao') in ('ORIGINAL', 'IRREGULAR'):
            obj.situacao = w['situacao']
        obj.observacao = _txt(w.get('observacao'), 200) or obj.observacao
        obj.save()
        res['licencas'][0 if novo else 1] += 1
    return res

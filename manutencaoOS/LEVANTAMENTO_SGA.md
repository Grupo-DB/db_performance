# Ordens de Serviço de manutenção no SGA (levantamento 02/12/2026)

Somente leitura (SELECT) na base `DB` (SQL Server, ERP_ODBC_URL externo). Números são de 02/12/2026.

**Fonte principal de significado:** o próprio banco tem um dicionário de dados do fornecedor —
`DICIONARIO_TABELA` / `DICIONARIO_COLUNA` / `DICIONARIO_RELACAO` (26.841 colunas descritas; descrição em
`varbinary` latin-1). Busca: `SELECT DCOLNOME, DCOLDESCRICAO FROM DICIONARIO_COLUNA WHERE DCOLDTAB =
(SELECT DTABCOD FROM DICIONARIO_TABELA WHERE DTABNOME='MANUTENCAO')`. Quando escrevo "(dic.)" o significado
veio dali; "(dedução)" é inferência minha com a evidência ao lado. Script de apoio: `dic.py <TABELA...>` no scratchpad.

---

## 0. Armadilhas (ler primeiro)

1. **Data literal com hífen volta trocada.** A sessão é `Português (Brasil)` (dateformat dmy):
   `CAST('2026-02-01' AS datetime)` = **02/01/2026**. Use `'20260201'` (sem hífen) ou, melhor, parâmetro
   Python `datetime` (o pyodbc manda tipado). `'2026-01-01'` e `'2027-01-01'` só funcionam por coincidência.
2. **Data vazia = 1899-12-30** (não NULL) em MANDTREQ/MANDTPROG/MANDTABERT/MANDTENCER, EMANDATA*, MOMINICIO etc.
   Alguns campos (MANDTPRIMPROG, MANDTREQ em OS antigas) também vêm NULL. Tratar com `NULLIF(col,'18991230')`.
3. **MANDTENCER muda de sentido** conforme MANSIT (dic.): 3 = data da suspensão, 4 = encerramento, 5 = cancelamento.
   Sempre filtrar MANSIT antes de usar como "conclusão".
4. **OS não tem coluna de equipamento.** O vínculo é `EQUIPAMENTOMANUTENCAO.EMANMAN → MANUTENCAO.MANCOD`
   (1..N equipamentos/CC por OS) e as tarefas ligam em `ITEMMANUTENCAO.IMANEMAN → EQUIPAMENTOMANUTENCAO.EMANCOD`.
   `ITEMMANUTENCAO` **não tem** IMANMAN (só IMANMAN_OLD, legado pré-2019 — não usar). Em 2026: 18.404 OS com 1
   equipamento, ~6.300 com 2 a 107 (preventivas de plano por CC agrupam vários).
5. **Horas da mão de obra em HH.MM**, não decimal: `MOMHORAS = 3.30` = 3h30. Conferido: 36.222 de 36.702 linhas
   de 2026 batem com `MOMFIM−MOMINICIO` lido como HH.MM; só 72 batem como decimal. Converter:
   `FLOOR(h) + (h-FLOOR(h))*100/60`.
6. **Classes apagadas.** `MANCMAN` aponta para 24 códigos que não existem mais em CLASSEMANUTENCAO (3, 6, 7, 8, 14,
   23, 24, 28…; 11.296 OS, quase todas antigas). Usar LEFT JOIN e mostrar "(classe N)".
7. **Datas absurdas:** MANDTENCER até 2621-07-08 e 2027 em OS de 2023; OS com MANDTABERT/MOMINICIO em 28–30/12/2026
   (digitadas no futuro). `vw_CUSTO_SERVICO.DATA` chega a 2100. Limitar a `< GETDATE()` onde for "realizado".
8. **Médias de tempo enganam.** Média abertura→encerramento 2026 da Mecânica = 220 h, mas **mediana = 2,3 h**;
   p90 geral 120 h. OS esquecidas abertas por meses puxam a média. Usar mediana/percentis.
9. **Fevereiro/2026 tem limpeza em massa:** 2.360 canceladas entre 16 e 21/02 (1.450 eram de 2025, 728 de 2024;
   descrição "INVALIDA"). Não é indicador operacional.
10. **Devolução de peça:** `BAIXAESTOQUE.BESTSIT=10` é uma linha nova com custo positivo; a linha original (sit 8)
    **não** é reduzida na prática (amostras: original BESTQUANT=12 com BESTQUANTDEV=12) — apesar de o dicionário
    dizer que BESTQUANT é líquido. Custo correto = soma(sit 8) − soma(sit 10).
11. **Polimórficos:** `MOBRAMANUTENCAO (MOMTIPO, MOMREF)`, `ITEMESTOQUEMANUTENCAO (IEMTIPO, IEMREF)`,
    `RATEIOSERVICO (RSTIPO, RSREF)` — nunca unir REF sem filtrar TIPO.
12. **Filtros opcionais `(:x IS NULL OR col=:x)` matam o plano:** a lista com sit+classe+equipamento levou
    **65,9 s** assim; montando o WHERE só com os filtros presentes, **0,17 s**.
13. Textos (`MANDESC`, `IMANDESC/OBS/CAUSA/ACAO`) são `text` e terminam com `\n\r`; fazer `CAST(... AS varchar(max))` e `strip()`.

---

## 1. MANUTENCAO — cabeçalho da OS (133.239 linhas; MANCOD 2..144141)

Dicionário: "Cabeçalho das requisições e ordens de serviço de manutenção" — **a solicitação (SS) e a OS são a
mesma linha**; a SS é a OS em MANSIT=0 (Pendente) e, se veio de usuário sem permissão de manutenção, MANPENDENTE='S'.

| Coluna | Significado | Obs./exemplo |
|---|---|---|
| MANCOD | nº da OS (PK) | 144141 |
| MANEMP / MANFIL | empresa / filial | 2026: EMP 1 FIL 0 = 24.218; FIL 3 (F08 - UP ATM) = 522. FIL 0 = sem filial (não unir em FILIAL) |
| MANCC | CC geral do cabeçalho (opcional) | preenchido em 6.822 das 24.740 de 2026; CC por equipamento fica em EMANCC |
| MANCMAN | classe → CLASSEMANUTENCAO.CMANCOD | ver §3 |
| MANFUNREQ | requisitante → FUNCIONARIO.FUNCOD | |
| MANFUNRESP | responsável → FUNCIONARIO.FUNCOD | dic. diz "não confirmado", mas a tela chama "Responsável". 1 pessoa (769) responde por 12.524 OS de 2026 (supervisor/PCM — dedução) |
| MANDTREQ | data/hora da solicitação | base para "solicitadas no mês" |
| MANDTPROG | programação vigente | 1899 = sem programação |
| MANDTPRIMPROG | 1ª programação do ciclo | quase sempre NULL (240 em 2026) |
| MANDTPROGORIG | apesar do nome, = MANDTPROG atual (dic.) | |
| MANDTABERT | abertura efetiva (início) | gravada ao passar para Aberta |
| MANDTENCER | suspensão/encerramento/cancelamento conforme MANSIT | ver armadilha 3 |
| MANDATAINC | timestamp técnico de inclusão | fallback quando MANDTREQ vazio |
| MANSIT | situação (dic.) | 0 Pendente, 1 Programada, 2 Aberta, 3 Suspensa, 4 Encerrada, 5 Cancelada |
| MANPRIOR | prioridade — **domínio não documentado** | 0 = 22.797 / 1 = 173 / 2 = 1.770 em 2026. (dedução) 1 e 2 são urgências: mediana req→encer 1,5 h (1) e 1,7 h (2) contra 7,5 h (0); a prioridade 1 tem descrições "EQUIPAMENTO PARADO"/"OPERANDO COM RESTRIÇÕES"; a 2 é quase só Mecânica/Elétrica. Não há tabela de domínio — confirmar com a manutenção |
| MANDESC | descrição livre do cabeçalho | 62% vazio em 2026. Usada como **condição do equipamento**: "EQUIPAMENTO PARADO" (1.952), "OPERANDO NORMAL" (587), "OPERANDO COM RESTRIÇÕES"; nas preventivas, o texto do plano |
| MANORIGEM | OS anterior (reprogramação) | 28 em 2026; texto "REPROGRAMACAO DA O.S. N" |
| MANAUTO | S = gerada automaticamente pelo levantamento de pendências | 0 em 2026 (todas N) |
| MANPENDENTE | S = nova SS ainda não assumida | |
| MANNUMFORM | nº de formulário em papel | 6 em 2026 (sem uso) |
| MANCLI, MANIDREFEXT | sem uso (0 em 2026) | |
| MANPMAN_OLD | plano legado — **não usar**; plano vigente em MANUTENCAOPLANO | |

**Não existem** na OS: tipo de manutenção no cabeçalho, oficina, setor, mecânico, horímetro, defeito/causa/solução,
interno×terceiro. Isso está nas tabelas filhas:
- **Preventiva × corretiva** → `ITEMMANUTENCAO.IMANCATEG` (por tarefa) e/ou existência de `MANUTENCAOPLANO`.
- **Mecânicos** → `MOBRAMANUTENCAO`.
- **Horímetro/km** → `EQUIPAMENTOMANUTENCAO.EMANCHVPARADA/EMANCHVRETORNO` (chave de CENTRALHV, não a leitura; 364 de 60.820 em 2026).
- **Defeito/causa/ação** → `ITEMMANUTENCAO.IMANOBS / IMANCAUSA / IMANACAO`.
- **Terceiro** → `ITEMMANUTENCAO.IMANEXTFOR` (0 em 2026), `MOBRAMANUTENCAO.MOMFOR` (3 linhas), `PLANOMANUTENCAO.PMANEXTERNO`.

### Situação (MANSIT) — contagens

| MANSIT | nome (dic.) | total | MANDTABERT em 2026 | ativas hoje | > 30 dias | mais antiga |
|---|---|---|---|---|---|---|
| 0 | Pendente | 133 | 7 | 133 | 111 | SS de 2012 sem data |
| 1 | Programada | 268 | 0 (não abertas) | 268 | 163 | 146 com programação já vencida |
| 2 | Aberta | 992 | 970 | 992 | 783 | aberta em 18/05/2021 (OS 1381) |
| 3 | Suspensa | 90 | 22 | 90 | 90 | 20/01/2022 |
| 4 | Encerrada | 120.063 | 22.127 | – | – | – |
| 5 | Cancelada | 11.693 | 1.361 | – | – | – |

Ativas (0–3): **1.483**. Com MANDTREQ em 2026: 0=64, 1=229, 2=969, 3=22. Há um "lixo" de abertas/suspensas
de 2021–2022 que precisa ser destacado no painel (ou filtrado) — é a fila parada.

---

## 2. EQUIPAMENTOMANUTENCAO — equipamentos/CC da OS (270.671 linhas)

`EMANCOD` (PK), `EMANMAN` (OS), `EMANEQP` (EQUIPAMENTO; **0 quando a OS é só por CC** — 3.340 das 60.820 linhas de 2026),
`EMANCC` (CC copiado do cadastro), `EMANPEQP` (parte; 0 em 2026), `EMANDATAPARADA`, `EMANDATAPREVRETORNO`,
`EMANDATARETORNO`, `EMANCHVPARADA/RETORNO` (ids de CENTRALHV).
**Parada do equipamento na OS praticamente não é usada:** EMANDATAPARADA preenchida em 9 linhas de 2026,
retorno em 8. Não dá para medir disponibilidade por aqui.

## 3. CLASSEMANUTENCAO (classe = "oficina/especialidade")

| CMANCOD | nome | OS total | solicitadas 2026 | ativas |
|---|---|---|---|---|
| 1 | INDUSTRIAL MECANICA | 73.757 | 11.482 | 654 |
| 2 | INDUSTRIAL ELETRICA | 23.946 | 5.030 | 321 |
| 4 | AUTOMOTIVA | 17.777 | 5.414 | 128 |
| 5 | INDUSTRIAL LUBRIFICACAO | 2.968 | 1.028 | 49 |
| 16 | LIMPEZA E ORGANIZACAO OFICINA | 244 | 105 | 5 |
| 17 | TORNEARIA MECANICA | 2.985 | 549 | 48 |
| 21 | MANUTENÇÃO PATRIMONIAL | 1.399 | 945 | 179 |
| 29 | INVESTIMENTOS | 485 | 83 | 26 |
| 32 | INDUSTRIAL ELETRICA / PREDIAL | 178 | 48 | 10 |
| 33 | COMUNICACAO VISUAL | 91 | 15 | 5 |
| 34 | TECNOLOGIA DA INFORMACAO | 66 | 35 | 17 |
| 35 | ABASTECIMENTO | 6 | 6 | 0 |

Não há tabela de oficina/setor executante separada: a classe faz esse papel (dedução: os nomes são especialidades).

## 4. ITEMMANUTENCAO — tarefas da OS (320.360 linhas)

Liga em `IMANEMAN → EQUIPAMENTOMANUTENCAO.EMANCOD`. Principais:
- `IMANCATEG` (dic.): **P preventiva, C corretiva, R corretiva planejada/programada, E preditiva**. 2026 (OS não canceladas,
  categorias distintas por OS): só C = 16.043 OS; só P = 7.165 (6.025 com plano); mistas ~100; R = 26; E = 16.
  É o melhor critério preventiva×corretiva. Corretiva com plano = 2 OS (consistente).
- `IMANTIPO` (dic. não fecha o domínio): 0 = serviço livre (nome digitado: "TROCA DE CORREIA EM V"), 1 = item de
  checklist vindo do plano (IMANPCL preenchido em 15.780; 38.719 de 38.806 com IMANPMAN), 2 e 4 raros (dedução pelos dados).
- `IMANNOME` (título da tarefa), `IMANOBS` = **relato/defeito** (preenchido em 9.151 de 67.067 itens de 2026),
  `IMANCAUSA` = causa (6.893), `IMANACAO` = ação tomada (12.753), `IMANDESC` (33.986, texto do plano nas preventivas).
  Exemplo real (OS 144112): nome "TROCA DE CORREIA EM V", obs "DESGASTE", causa "DESGASTE", ação "TROCADO 01 CORREIA VB58GTOPGBR".
- `IMANOK` S = tarefa feita (checklist). `IMANPMAN` plano de origem; `IMANIPMAN` item do plano.
- `IMANHORAS/IMANHORASPROG`: quase sem uso (44 e 5 itens). `IMANFUNRESP`: 20 itens. `IMANVALOR` é aferição, não R$.
- `IMANEXTFOR/EXTFUN/EXTSAIDA/EXTRETORNO/EXTDOC`: serviço externo por tarefa — **0 em 2026**.
- `IMANREMANMAN/REMANDATA`: tarefa remanejada para outra OS (10 em 2026).
- Medições de checklist: `MEDICAOMANUTENCAO.MMEDIMAN → IMANCOD`.

## 5. MOBRAMANUTENCAO — mão de obra / apontamento de horas (291.142 linhas)

`MOMTIPO`: 0 item de plano, 1 item da OS (MOMREF=IMANCOD), 2 plano, **3 OS (MOMREF=MANCOD)** (dic.). Na prática:
tipo 3 = 242.421 linhas, tipo 1 = 48.721; tipos 0/2 inexistentes. `MOMFUN` (FUNCIONARIO), `MOMFUNC` (FUNCAO: MECANICO,
AJUDANTE…), `MOMFOR` (fornecedor externo — 25 linhas no total), `MOMINICIO/MOMFIM` (real), `MOMINICIOPROG/MOMFIMPROG`,
`MOMHORAS`, `MOMEXTRAS`, `MOMHORASPROG` (todos HH.MM), `MOMINTERVALO`, `MOMOBS`.
2026: os mecânicos mais apontados têm ~1.800–1.930 h no ano (jan–nov), o que confirma que o apontamento é feito
com disciplina e serve para horas por mecânico/OS/classe.

## 6. Peças, serviços e custo por OS

| Fonte | Liga por | 2026 (OS solicitadas em 2026) |
|---|---|---|
| `BAIXAESTOQUE` (requisição/baixa de almoxarifado) | `BESTMAN = MANCOD`; item `BESTESTQ → ESTOQUE.ESTQCOD/ESTQNOME`; `BESTIEM → ITEMESTOQUEMANUTENCAO` | sit 8 (atendida) 35.357 linhas, **R$ 10,46 mi**, 8.095 OS; sit 10 (devolvida) R$ 1,02 mi; sit 9 cancelada; sit 3 pendente. BESTEQP bate com equipamento da OS em 98,6% |
| `ITEMESTOQUEMANUTENCAO` | `IEMTIPO=1, IEMREF=IMANCOD` | peças **previstas** (do plano). Só 1.688 linhas no total — pouco usado |
| `RATEIOSERVICO` (rateio de NF de serviço/RPA/OC/requisição) | `RSMAN` | **0 linhas** ligadas a OS de 2026 (669 no histórico) |
| `ITEMNOTAFISCALENTRADA.INFEMAN`, `ITEMPROCESSOCOMPRA.IPCOMAN`, `ITEMPENDENCIACOMPRA.IPCOMMAN` | MANCOD | 20 / 25 / 20 linhas em 2026 (uso forte só em 2023) |
| `vw_CUSTO_SERVICO` (view do SGA) | **por equipamento** (`EQUIPAMENTO_CODIGO`), não por OS | 2026: 10.264 linhas, R$ 26,2 mi em serviços; R$ 2,94 mi com equipamento |

**Conclusão:** custo por OS confiável = **peças** (BAIXAESTOQUE 8 − 10) + **horas** de MOBRAMANUTENCAO (sem
valor/hora no SGA — custo de mão de obra teria que vir de fora). Serviço de terceiro só fecha por **equipamento/mês**
(vw_CUSTO_SERVICO ou RATEIOSERVICO.RSEQP), não por OS. R$ 1,12 mi de peças em 2026 estão em OS sem equipamento
(BESTEQP=0, apropriadas a CC de fábrica — FCM III, Fábrica de Cal etc.).

## 7. Cadastros auxiliares

- `EQUIPAMENTO`: EQPCOD, EQPNOME ("FCM1-MI-01 - MOINHO IMPACTO ROTOR DUPLO" — o prefixo antes de " - " é a TAG:
  área-tipo-número), EQPTEQP → TIPOEQUIPAMENTO(TEQPCOD, TEQPNOME), EQPSUBTEQP → SUBTIPOEQUIPAMENTO, EQPCC → CENTROCUSTO
  (CCNOMECOMP dá o caminho: "04 - OPERACOES, 05 - FABRICAS, 02 - MOAGEM DE CALCARIO, FCM I, …"), EQPINATIVO ('S' inativo),
  EQPPROPTERC (P/T), EQPPLACA (vazio nos industriais), EQPFIL/EQPEMP. 1.082 equipamentos, 986 ativos, 24 de terceiros.
  Áreas pelo prefixo (ativos): VEC 165 (móveis), FCB1 151, ARG1 112, FCC1 91, FCM3 85, FCB2 70, FCM1 63, FER1 57, FCD1 33,
  FCM2 26, MNT 25, REB1 24, BRI1 20, FAC1 19, ARG2 16, FAC2 13. Tipos mais comuns: correia transportadora 147,
  rosca 131, silo 57, elevador de canecas 47.
- `PARTEEQUIPAMENTO` (árvore de partes): não usada nas OS de 2026.
- `FUNCIONARIO` (FUNCOD, FUNNOME, FUNFUNC → FUNCAO.FUNCCOD/FUNCNOME). Mesmo cadastro para requisitante, responsável e mecânico.
- `CENTROCUSTO` (CCCOD, CCNOME, CCNOMECOMP, CCCCPAI).
- `FILIAL`: 1 F07 - CD MPA, 2 DB-POA (C), 3 F08 - UP ATM, 4 FILIAL ATM (C), 5 F09 - CD MFL, 6 FILIAL PALHOCA (C).
- Prioridade, defeito/sintoma, causa padronizada, oficina: **não existem tabelas** (texto livre).
- `HISTORICOPROGMANUTENCAO`: reprogramações (só 57 linhas — pouco usado). `USOFERRAMENTA.UFERMAN`: ferramentas emprestadas para a OS.

## 8. Preventivas

- `PLANOMANUTENCAO` (415 planos; 133 ativos): PMANTPER 0 indeterm., 1 horas, 2 km, 3 dias (dic.); PMANTIPO 0 avulso,
  1 CC global, 2 CC individualizado; PMANCMAN classe copiada para a OS; PMANOSAUTO (só 1 plano com S).
  Ativos: 111 por dias, 21 por horas.
- **A OS guarda o plano em `MANUTENCAOPLANO (MPMANMAN, MPMANPMAN)`** (N planos por OS) e cada tarefa em
  `ITEMMANUTENCAO.IMANPMAN/IMANIPMAN`. 2026: 6.822 OS com plano (5.786 encerradas, 754 canceladas, 215 programadas, 60 abertas).
- `LIMITEMANUTENCAO`: limite previsto congelado (hora/km/data) quando a OS nasce do levantamento — só 249 linhas.
- `MANUTENCAOPENDENTE`: **foto** de um "levantamento de pendências" rodado na tela do SGA (MPENCOD = rodada; última 2587,
  com leituras até 07/10/2026 → está velha, só se atualiza quando alguém roda o levantamento). MPENVENCIDA S/N,
  MPENRESTHRKM (saldo; negativo = atraso em h/km), MPENPROXDATA (vencimento por dias), MPENULTMAN (última OS encerrada),
  MPENSIT 0 sem OS ativa / 1 há OS programada / 2 há OS aberta ou suspensa (não é MANSIT).
  Na última rodada, 401 de 674 pendências por dias estão "vencidas", muitas com prox. data em 2021–2024 em planos
  "ativos" que não geram OS há anos (ex.: plano 122, última OS 6200) — cadastro de plano desatualizado, não atraso real.
- **Como medir atraso** (sugestão): (a) OS programadas (MANSIT 1/2) com `MANDTPROG < agora` → 146 programadas e 37 abertas
  vencidas hoje; (b) OS preventivas encerradas depois de MANDTPROG (4.758 de 4.940 com programação em 2026 — mas a
  programação costuma ser 07:10 do dia, então medir em dias, não horas); (c) para hora/km, MPENRESTHRKM<0 da última rodada
  (ou recalcular como `combustivel/lubrificacao.py` já faz).

## 9. Paradas / disponibilidade

Não há SS separada nem tabela de parada ligada à OS em uso. A parada real está na **produção**: `EVENTODIARIAPROD`
(EDPRDATA1/2, EDPRHRTOT em horas decimais, EDPREVD → EVENTODIARIA.EVDNOME, EDPREQPCAUSA = equipamento causa,
EDPROPERSN<>'S' = parado). `EDPRMAN` (OS do evento) **nunca é preenchido** (0 em 2024–2026). 2026: "MANUTENCAO MECANICA
PREVENTIVA" 6.801 h, "CORRETIVA" 5.233 h, "LIMPEZA/DESCONTAMINACAO" 3.155 h, "EMBUCHAMENTO" 2.305 h. Atenção: EDPREQPCAUSA
também vem preenchido em "TURNO SEM PROGRAMACAO" (19 mil h) — filtrar pelos eventos de manutenção. Já é lido em
`bisGerenciais/dashboardOperacoes/*/views.py`. `EVENTODIARIATRANSP.EDTRMAN` (equip. móveis): 0 em 2026.
Ligação painel OS × paradas só por **equipamento + período**, não por número de OS.

## 10. Números de 2026

**Por mês** (solicitadas por MANDTREQ; encerradas/canceladas por MANDTENCER):

| mês | solicitadas | das quais preventivas (com plano) | encerradas | canceladas | peças em OS (R$, por BESTDATA) |
|---|---|---|---|---|---|
| jan | 2.032 | 585 | 2.053 | 310 | 930.839 |
| fev | 1.702 | 499 | 1.709 | 2.360 (limpeza) | 897.618 |
| mar | 2.230 | 644 | 2.015 | 200 | 1.486.664 |
| abr | 2.201 | 638 | 1.924 | 61 | 959.891 |
| mai | 2.376 | 717 | 2.083 | 102 | 1.277.735 |
| jun | 2.414 | 697 | 2.195 | 42 | 1.076.466 |
| jul | 3.385 | 779 | 3.122 | 117 | 1.065.510 |
| ago | 2.387 | 626 | 2.209 | 49 | 951.425 |
| set | 2.136 | 573 | 1.980 | 405 | 712.295 |
| out | 2.206 | 628 | 1.829 | 79 | 672.775 |
| nov | 1.560 | 408 | 1.302 | 85 | 542.042 |
| dez (1–2) | 110 | 28 | 60 | 7 | 24.227 |

Obs.: a queda de peças em set–nov pode ser só baixa ainda não ligada à OS (BESTMAN preenchido no encerramento via MANNUMFORM — dic.); conferir antes de tirar conclusão.

**Tempo de atendimento, OS encerradas em 2026** (horas):

| classe | n | mediana abertura→encer. | mediana solicitação→encer. | média abert.→encer. |
|---|---|---|---|---|
| Industrial Mecânica | 10.098 | 2,3 | 21,2 | 220 |
| Automotiva | 5.287 | 3,0 | 3,7 | 407 |
| Industrial Elétrica | 4.694 | 1,5 | 2,0 | 77 |
| Lubrificação | 915 | 3,9 | 142 | 47 |
| Patrimonial | 760 | 356 | 358 | 816 |
| Tornearia | 478 | 9,5 | 32 | 284 |
| Investimentos | 76 | 259 | 436 | 2.513 |

Geral: mediana 2,2 h, p90 120 h. Em 76 OS abertura = encerramento (lançadas depois do fato). A OS em geral é aberta no
mesmo instante da solicitação (MANDTREQ = MANDTABERT é comum) — o "tempo de espera" só existe nas programadas.

**Top equipamentos por nº de OS (2026, sem canceladas):** FCM1-MI-01/02/03 (moinhos de impacto, ~790 cada),
FCB1-ER-01 ensacadeira 704, FCM2-MI-01..04 (~560), FCB1-MB-03 547, REB1-RC-02 546, VEC-CS-02 comboio 519,
BRI1-BM-01 458, VEC-EH-01 escavadeira 442. (Muitas são preventivas diárias.)

**Top por custo de peças (2026):** VEC-PF-06 perfuratriz R$ 509 mil; FCM1-MG-01 225 mil; FCB1-MB-03 224 mil;
FCM3-MG-03 222 mil; BRI1-BM-01 213 mil; moinhos de grelhas FCM1/FCM3 ~205–210 mil cada; escavadeiras PC-240 168–202 mil.
Serviço de terceiros por equipamento (vw_CUSTO_SERVICO): VEC-PF-05 perfuratriz locada 259 mil, VEC-PF-06 154 mil,
BRI1-BM-01 149 mil, FCB1-MB-02 142 mil.

**OS paradas há mais tempo:** abertas desde 2021 (OS 1381, FCM1-CT-13; 13313 rosca FCB1-RT-38), suspensas desde 2022
("AGUARDANDO REFLETORES", "FABRICACAO DE PECAS"). 783 abertas e 90 suspensas com mais de 30 dias.

**O que vale no painel (sugestão):** fila ativa por situação/classe com idade (e alerta > 30 d e programação vencida);
solicitadas × encerradas por mês e por classe; preventiva × corretiva (IMANCATEG) e % preventiva; mediana/p90 do tempo
de atendimento; top equipamentos por nº de OS corretivas e por custo de peças; horas apontadas por mecânico/classe;
detalhe da OS com tarefas (defeito/causa/ação), mão de obra e peças; preventivas vencidas (com o aviso de que a foto
MANUTENCAOPENDENTE depende de alguém rodar o levantamento no SGA).

---

## 11. Queries testadas (parâmetros nomeados; datas passadas como `datetime` Python)

Arquivo executável: `queries.py` no scratchpad. Tempos medidos em 02/12/2026 pela internet (ERP_ODBC_URL externo):

| query | parâmetros do teste | linhas | tempo |
|---|---|---|---|
| lista (sem filtros extras) | ini=2026-01-01, fim=2027-01-01, limite=500 | 500 | 0,14–0,17 s |
| lista + sit/classe/eqp (WHERE montado) | sit=4, classe=1, eqp=120 | 500 | 0,17 s |
| lista com `(:x IS NULL OR …)` | idem | 500 | **65,9 s** (não usar) |
| ativas | – | 1.483 | 0,07–0,09 s |
| cab | os=144112 | 1 | 0,05 s |
| itens | os=144112 | 1 | 0,05 s |
| mao_obra | os=144112 | 1 | 0,08 s |
| pecas | os=142520 | 42 | 0,05 s |
| custo_os | os=142520 → peças R$ 12.874,96, 77,9 h | 1 | 0,04 s |
| mensal | ano 2026 | 12 | 0,39 s |
| custo_mensal | ano 2026 | 12 | 0,36 s |
| servico_eqp | 2026 até hoje | 20 | 0,39 s |
| pendentes | última rodada | 327 | 0,04 s |

Na `lista`, `{filtros}` é substituído no Python só pelos filtros presentes, p.ex.:
`AND m.MANSIT = :sit`, `AND m.MANCMAN = :classe`,
`AND m.MANCOD IN (SELECT e2.EMANMAN FROM EQUIPAMENTOMANUTENCAO e2 WHERE e2.EMANEQP = :eqp)`.
Para indicadores com mediana, trazer as durações e calcular no Python (ou `PERCENTILE_CONT … OVER (PARTITION BY …)` com `DISTINCT`, testado: 0,37 s).

### lista
```sql
SELECT TOP (:limite)
       m.MANCOD os, m.MANSIT sit,
       CASE m.MANSIT WHEN 0 THEN 'Pendente' WHEN 1 THEN 'Programada' WHEN 2 THEN 'Aberta'
                     WHEN 3 THEN 'Suspensa' WHEN 4 THEN 'Encerrada' WHEN 5 THEN 'Cancelada' END sit_nome,
       m.MANCMAN classe, c.CMANNOME classe_nome, m.MANPRIOR prioridade, m.MANFIL fil,
       NULLIF(m.MANDTREQ,  '18991230') dt_req,
       NULLIF(m.MANDTPROG, '18991230') dt_prog,
       NULLIF(m.MANDTABERT,'18991230') dt_abert,
       CASE WHEN m.MANSIT IN (3,4,5) THEN NULLIF(m.MANDTENCER,'18991230') END dt_fim,
       m.MANFUNREQ req_cod, fr.FUNNOME req_nome, m.MANFUNRESP resp_cod, fs.FUNNOME resp_nome,
       CAST(m.MANDESC AS varchar(500)) descricao,
       eq.n_eqp, eq.eqp, q.EQPNOME eqp_nome, q.EQPTEQP eqp_tipo, eq.cc,
       it.categs, it.n_itens,
       CASE WHEN EXISTS (SELECT 1 FROM MANUTENCAOPLANO p WHERE p.MPMANMAN = m.MANCOD) THEN 1 ELSE 0 END de_plano,
       DATEDIFF(MINUTE, NULLIF(m.MANDTABERT,'18991230'),
                CASE WHEN m.MANSIT = 4 THEN m.MANDTENCER ELSE GETDATE() END) / 60.0 horas_desde_abertura
FROM MANUTENCAO m
LEFT JOIN CLASSEMANUTENCAO c ON c.CMANCOD = m.MANCMAN
LEFT JOIN FUNCIONARIO fr ON fr.FUNCOD = m.MANFUNREQ
LEFT JOIN FUNCIONARIO fs ON fs.FUNCOD = m.MANFUNRESP
OUTER APPLY (SELECT COUNT(*) n_eqp, MIN(NULLIF(e.EMANEQP,0)) eqp, MIN(e.EMANCC) cc
             FROM EQUIPAMENTOMANUTENCAO e WHERE e.EMANMAN = m.MANCOD) eq
LEFT JOIN EQUIPAMENTO q ON q.EQPCOD = eq.eqp
OUTER APPLY (SELECT COUNT(*) n_itens,
                    MAX(CASE WHEN i.IMANCATEG='P' THEN 'P' ELSE '' END) + MAX(CASE WHEN i.IMANCATEG='C' THEN 'C' ELSE '' END)
                  + MAX(CASE WHEN i.IMANCATEG='R' THEN 'R' ELSE '' END) + MAX(CASE WHEN i.IMANCATEG='E' THEN 'E' ELSE '' END) categs
             FROM EQUIPAMENTOMANUTENCAO e JOIN ITEMMANUTENCAO i ON i.IMANEMAN = e.EMANCOD
             WHERE e.EMANMAN = m.MANCOD) it
WHERE m.MANDTREQ >= :ini AND m.MANDTREQ < :fim
  {filtros}
ORDER BY m.MANCOD DESC
```

### ativas
```sql
SELECT m.MANCOD os, m.MANSIT sit, m.MANCMAN classe, c.CMANNOME classe_nome,
       NULLIF(m.MANDTREQ,'18991230') dt_req, NULLIF(m.MANDTPROG,'18991230') dt_prog,
       NULLIF(m.MANDTABERT,'18991230') dt_abert,
       CASE WHEN m.MANSIT = 3 THEN m.MANDTENCER END dt_suspensa,
       DATEDIFF(DAY, COALESCE(NULLIF(m.MANDTABERT,'18991230'), NULLIF(m.MANDTREQ,'18991230'), m.MANDATAINC), GETDATE()) dias,
       CASE WHEN m.MANSIT IN (1,2) AND m.MANDTPROG > '18991230' AND m.MANDTPROG < GETDATE() THEN 1 ELSE 0 END prog_vencida,
       e.EMANEQP eqp, q.EQPNOME eqp_nome, fs.FUNNOME resp_nome, CAST(m.MANDESC AS varchar(300)) descricao
FROM MANUTENCAO m
LEFT JOIN CLASSEMANUTENCAO c ON c.CMANCOD = m.MANCMAN
OUTER APPLY (SELECT TOP 1 EMANEQP FROM EQUIPAMENTOMANUTENCAO WHERE EMANMAN = m.MANCOD ORDER BY EMANCOD) e
LEFT JOIN EQUIPAMENTO q ON q.EQPCOD = e.EMANEQP
LEFT JOIN FUNCIONARIO fs ON fs.FUNCOD = m.MANFUNRESP
WHERE m.MANSIT IN (0,1,2,3)
ORDER BY dias DESC
```

### cab
```sql
SELECT m.*, c.CMANNOME classe_nome, fr.FUNNOME req_nome, fs.FUNNOME resp_nome, cc.CCNOMECOMP cc_nome,
       CAST(m.MANDESC AS varchar(max)) descricao,
       (SELECT STRING_AGG(CAST(p.MPMANPMAN AS varchar)+' '+pm.PMANNOME, ' | ') FROM MANUTENCAOPLANO p JOIN PLANOMANUTENCAO pm ON pm.PMANCOD=p.MPMANPMAN WHERE p.MPMANMAN=m.MANCOD) planos
FROM MANUTENCAO m
LEFT JOIN CLASSEMANUTENCAO c ON c.CMANCOD = m.MANCMAN
LEFT JOIN FUNCIONARIO fr ON fr.FUNCOD = m.MANFUNREQ
LEFT JOIN FUNCIONARIO fs ON fs.FUNCOD = m.MANFUNRESP
LEFT JOIN CENTROCUSTO cc ON cc.CCCOD = m.MANCC
WHERE m.MANCOD = :os
```

### itens
```sql
SELECT e.EMANCOD, e.EMANEQP eqp, q.EQPNOME eqp_nome, e.EMANCC cc, cc.CCNOMECOMP cc_nome,
       NULLIF(e.EMANDATAPARADA,'18991230') parada, NULLIF(e.EMANDATARETORNO,'18991230') retorno,
       i.IMANCOD, i.IMANSEQ seq, i.IMANCATEG categ, i.IMANTIPO tipo, i.IMANNOME nome, i.IMANOK ok,
       i.IMANPMAN plano, i.IMANEXTFOR fornecedor_ext,
       CAST(i.IMANDESC AS varchar(max)) descricao, CAST(i.IMANOBS AS varchar(max)) obs,
       CAST(i.IMANCAUSA AS varchar(max)) causa, CAST(i.IMANACAO AS varchar(max)) acao
FROM EQUIPAMENTOMANUTENCAO e
LEFT JOIN ITEMMANUTENCAO i ON i.IMANEMAN = e.EMANCOD
LEFT JOIN EQUIPAMENTO q ON q.EQPCOD = e.EMANEQP
LEFT JOIN CENTROCUSTO cc ON cc.CCCOD = e.EMANCC
WHERE e.EMANMAN = :os
ORDER BY e.EMANCOD, i.IMANSEQ
```

### mao_obra
```sql
SELECT mo.MOMCOD, mo.MOMTIPO, mo.MOMREF, mo.MOMFUN fun, f.FUNNOME fun_nome, fc.FUNCNOME funcao, mo.MOMFOR fornecedor,
       NULLIF(mo.MOMINICIO,'18991230') inicio, NULLIF(mo.MOMFIM,'18991230') fim,
       FLOOR(mo.MOMHORAS) + (mo.MOMHORAS - FLOOR(mo.MOMHORAS)) * 100.0 / 60 horas,
       FLOOR(mo.MOMEXTRAS) + (mo.MOMEXTRAS - FLOOR(mo.MOMEXTRAS)) * 100.0 / 60 extras, mo.MOMOBS obs
FROM MOBRAMANUTENCAO mo
LEFT JOIN FUNCIONARIO f ON f.FUNCOD = mo.MOMFUN
LEFT JOIN FUNCAO fc ON fc.FUNCCOD = mo.MOMFUNC
WHERE (mo.MOMTIPO = 3 AND mo.MOMREF = :os)
   OR (mo.MOMTIPO = 1 AND mo.MOMREF IN (SELECT i.IMANCOD FROM ITEMMANUTENCAO i JOIN EQUIPAMENTOMANUTENCAO e ON e.EMANCOD = i.IMANEMAN WHERE e.EMANMAN = :os))
ORDER BY mo.MOMINICIO
```

### pecas
```sql
SELECT b.BESTCOD, b.BESTGRP requisicao, b.BESTDATA data, b.BESTSIT sit, b.BESTESTQ item, es.ESTQNOME item_nome,
       CASE WHEN b.BESTSIT = 10 THEN -b.BESTQUANT ELSE b.BESTQUANT END quant,
       b.BESTCUSTOUNIT custo_unit,
       CASE WHEN b.BESTSIT = 10 THEN -b.BESTCUSTO ELSE b.BESTCUSTO END custo,
       b.BESTEQP eqp, b.BESTCC cc
FROM BAIXAESTOQUE b
LEFT JOIN ESTOQUE es ON es.ESTQCOD = b.BESTESTQ
WHERE b.BESTMAN = :os AND b.BESTSIT IN (8, 10)
ORDER BY b.BESTDATA
```

### custo_os
```sql
SELECT :os os,
  (SELECT ISNULL(SUM(CASE WHEN BESTSIT = 10 THEN -BESTCUSTO ELSE BESTCUSTO END),0) FROM BAIXAESTOQUE WHERE BESTMAN = :os AND BESTSIT IN (8,10)) pecas,
  (SELECT ISNULL(SUM(RSVALOR),0) FROM RATEIOSERVICO WHERE RSMAN = :os AND RSTIPO IN (0,1)) servicos_terceiros,
  (SELECT ISNULL(SUM(FLOOR(MOMHORAS) + (MOMHORAS - FLOOR(MOMHORAS)) * 100.0 / 60),0) FROM MOBRAMANUTENCAO WHERE MOMTIPO = 3 AND MOMREF = :os) horas_mo
```

### mensal
```sql
WITH base AS (
  SELECT m.MANCOD, m.MANSIT, m.MANCMAN, m.MANDTREQ, m.MANDTABERT, m.MANDTENCER,
         CASE WHEN EXISTS (SELECT 1 FROM MANUTENCAOPLANO p WHERE p.MPMANMAN = m.MANCOD) THEN 1 ELSE 0 END de_plano
  FROM MANUTENCAO m
  WHERE (m.MANDTREQ >= :ini AND m.MANDTREQ < :fim) OR (m.MANDTENCER >= :ini AND m.MANDTENCER < :fim)
)
SELECT mes,
  SUM(solic) solicitadas, SUM(solic_prev) solicitadas_preventivas,
  SUM(enc) encerradas, SUM(canc) canceladas,
  AVG(h_ab_enc) media_h_abert_encer
FROM (
  SELECT FORMAT(MANDTREQ,'yyyy-MM') mes, 1 solic, de_plano solic_prev, 0 enc, 0 canc, CAST(NULL AS float) h_ab_enc
  FROM base WHERE MANDTREQ >= :ini AND MANDTREQ < :fim
  UNION ALL
  SELECT FORMAT(MANDTENCER,'yyyy-MM'), 0, 0, CASE WHEN MANSIT=4 THEN 1 ELSE 0 END, CASE WHEN MANSIT=5 THEN 1 ELSE 0 END,
         CASE WHEN MANSIT=4 AND MANDTABERT > '18991230' AND MANDTENCER >= MANDTABERT THEN DATEDIFF(MINUTE, MANDTABERT, MANDTENCER)/60.0 END
  FROM base WHERE MANDTENCER >= :ini AND MANDTENCER < :fim AND MANSIT IN (4,5)
) x GROUP BY mes ORDER BY mes
```

### custo_mensal
```sql
SELECT FORMAT(b.BESTDATA,'yyyy-MM') mes,
       SUM(CASE WHEN b.BESTSIT = 10 THEN -b.BESTCUSTO ELSE b.BESTCUSTO END) custo_pecas_os,
       COUNT(DISTINCT b.BESTMAN) os_com_peca
FROM BAIXAESTOQUE b
WHERE b.BESTMAN > 0 AND b.BESTSIT IN (8,10) AND b.BESTDATA >= :ini AND b.BESTDATA < :fim
GROUP BY FORMAT(b.BESTDATA,'yyyy-MM') ORDER BY 1
```

### servico_eqp
```sql
SELECT TOP 20 EQUIPAMENTO_CODIGO eqp, EQUIPAMENTO_NOME eqp_nome, SUM(VALOR) valor, COUNT(*) n
FROM vw_CUSTO_SERVICO
WHERE DATA >= :ini AND DATA < :fim AND EQUIPAMENTO_CODIGO > 0
GROUP BY EQUIPAMENTO_CODIGO, EQUIPAMENTO_NOME ORDER BY valor DESC
```

### pendentes
```sql
WITH u AS (SELECT p.*, ROW_NUMBER() OVER (PARTITION BY p.MPENEQP, p.MPENPMAN ORDER BY p.MPENCOD DESC) rn FROM MANUTENCAOPENDENTE p)
SELECT u.MPENCOD rodada, u.MPENPMAN plano, pm.PMANNOME plano_nome, pm.PMANTPER tper, pm.PMANPER periodo,
       u.MPENEQP eqp, q.EQPNOME eqp_nome, u.MPENULTMAN ult_os,
       NULLIF(u.MPENPROXDATA,'18991230') prox_data, u.MPENPROXHRKM prox_hrkm, u.MPENRESTHRKM resta_hrkm,
       u.MPENVENCIDA vencida, u.MPENSIT os_ativa
FROM u JOIN PLANOMANUTENCAO pm ON pm.PMANCOD = u.MPENPMAN
LEFT JOIN EQUIPAMENTO q ON q.EQPCOD = u.MPENEQP
WHERE u.rn = 1 AND pm.PMANATIVO = 'S' AND u.MPENCOD = (SELECT MAX(MPENCOD) FROM MANUTENCAOPENDENTE)
ORDER BY u.MPENVENCIDA DESC, u.MPENPROXDATA
```

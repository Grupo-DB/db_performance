-- fDemonstrativoProd do Power BI "DRE - Dagoberto Barcellos" (modelo extraído em 08/12/2026,
-- /home/jian/Documents/api/powerbi_modelos/DRE_2026-12-08.tmdl). A consulta é a MESMA do BI; mudou só:
--   * o início fixo 20210101 virou o período pedido, e o CUSTOGERENCIAL lê só os meses pedidos;
--   * o resultado sai agregado por mês x empresa/filial x produto (o BI traz uma linha por nota).
-- O custo gerencial é mensal por produto x empresa/filial e se repete em cada nota: MAX, nunca soma.
-- Não pôr nome com dois-pontos em comentário: o SQLAlchemy trata como parâmetro.
WITH 
    GRUOPO_ITENS AS (SELECT DISTINCT 
                        CCGINVESTQ,
                        CCGCCGPAI,
                        CCGGCCG
                     FROM CENTROCUSTOGERENCIAL (NOLOCK) 
                     WHERE CCGINVOPCAO > 0
                     AND CCGINVESTQ > 0
                     AND CCGGCCG IN (14,15,20,41)
     ),
    CTE_NOTA_FISCAL AS (
                SELECT
                    INFESTQ,
                    DATEPART(YEAR, NFDATA) * 100 + DATEPART(MONTH, NFDATA) AS MESANO,
                    NFEMP,
                    NFFIL,
                    CONVERT(DATE, NFDATA) AS DATANF,
                    NFCOD,

                    SUM(CASE 
                            WHEN NFNOP IN (70,80) THEN 0
                            ELSE INFQUANT * (CASE WHEN ESTQPESO = 0 THEN 1 ELSE ESTQPESO END / 1000.0)
                        END) AS QUANT,

                    SUM(CASE 
                            WHEN NFNOP IN (70,80) THEN 0
                            ELSE (INFTOTAL - INFDESC)
                        END) AS RECEITA_BRUTA,

                    SUM(INFICMSVALOR) AS ICMS,

                    SUM((INFTOTAL / NULLIF((INFTOTAL + INFDAFRETE + INFDASEGURO + INFDAOUTRAS - INFDESC),0)) * INFPISVALOR) AS PIS,
                    SUM((INFTOTAL / NULLIF((INFTOTAL + INFDAFRETE + INFDASEGURO + INFDAOUTRAS - INFDESC),0)) * INFCOFINSVALOR) AS COFINS,

                    SUM(INFDAFRETE + INFUNITFRETE) AS FRETE,

                    SUM((INFDAFRETE + INFUNITFRETE) * (CASE WHEN INFICMSVALOR > 0 THEN INFICMSALIQ / 100.0 ELSE 0 END)) AS FRETE_ICMS,
                    SUM((INFDAFRETE + INFUNITFRETE) * (CASE WHEN INFPISVALOR > 0 THEN INFPISALIQ / 100.0 ELSE 0 END)) AS FRETE_PIS,
                    SUM((INFDAFRETE + INFUNITFRETE) * (CASE WHEN INFCOFINSVALOR > 0 THEN INFCOFINSALIQ / 100.0 ELSE 0 END)) AS FRETE_COFINS
                FROM NOTAFISCAL NF WITH (NOLOCK)
                JOIN ITEMNOTAFISCAL INF WITH (NOLOCK) ON INFNFCOD = NFCOD
                JOIN ESTOQUE E WITH (NOLOCK) ON E.ESTQCOD = INFESTQ
                JOIN NATUREZAOPERACAO NOP WITH (NOLOCK) ON NOPCOD = INFNOP
                WHERE NFSIT = 1
                  AND ((NOPFLAGNF LIKE '_S______________________N%' AND NFSNF = 1) OR NFNOP IN (70,80))
                  AND NFDATA >= :desde AND NFDATA < :ate
                GROUP BY
                    INFESTQ, NFEMP, NFFIL, NFNOP,
                    CONVERT(DATE, NFDATA),
                    NFCOD,
                    DATEPART(YEAR, NFDATA) * 100 + DATEPART(MONTH, NFDATA)
            ),
      CTE_CUSTOS AS (
               SELECT
                    CG.CGMESANO,
                    CG.CGEMP,
                    CG.CGFIL,
                    CCG1.CCGGCCG,
                    CCG1.CCGCCGPAI,
                    x.CCGINVESTQ C_PROD,
                    SUM(CASE WHEN CCG1.CCGNOME LIKE '% - Vr. Cpv%'                    THEN ISNULL(CG.CGVALOR, 0) ELSE 0 END) AS CPV,
                    SUM(CASE WHEN CCG1.CCGNOME LIKE '% - Vr. Saída (Amostra/Doação)%' THEN ISNULL(CG.CGVALOR, 0) ELSE 0 END) AS DOACAO,
                    SUM(CASE WHEN CCG1.CCGNOME LIKE '% - Vr. Saída (Perda%'           THEN ISNULL(CG.CGVALOR, 0) ELSE 0 END) AS PERDA
                FROM CUSTOGERENCIAL CG (NOLOCK)
                    JOIN CENTROCUSTOGERENCIAL CCG1 (NOLOCK) ON CCG1.CCGCOD = CG.CGCCG
                    outer apply (select DISTINCT CCGINVESTQ from GRUOPO_ITENS GPI 
                                 where GPI.CCGGCCG = CCG1.CCGGCCG 
                                   AND GPI.CCGCCGPAI = CCG1.CCGCCGPAI
                                ) X
                WHERE  CG.CGAPLICACAO = 3 AND CG.CGMESANO BETWEEN :mes_ini AND :mes_fim
                    AND CG.CGTIPO      = 1
                    AND CCG1.CCGGCCG   = 14
                    AND  (CCG1.CCGNOME LIKE '% - Vr. Cpv %'
	                   OR CCG1.CCGNOME LIKE '%Vr. Saída (Amostra/Doação)%'
                       OR CCG1.CCGNOME LIKE '%Vr. Saída (Perda%'
	                   )
                group by  CG.CGMESANO, CG.CGEMP, CG.CGFIL, CCG1.CCGCCGPAI, CCG1.CCGGCCG, x.CCGINVESTQ
            ),
      CTE_CUSTOS_CMV AS (
               SELECT
                    CG.CGMESANO,
                    CG.CGEMP,
                    CG.CGFIL,
                    CCG1.CCGGCCG,
                    CCG1.CCGCCGPAI,
                    x.CCGINVESTQ C_PROD,
                    ISNULL(SUM(CGVALOR), 0) VALOR,
                    SUM(CASE WHEN CCG1.CCGNOME LIKE '% - Vr. Saída (Amostra/Doação)%' THEN ISNULL(CG.CGVALOR, 0) ELSE 0 END) AS DOACAO,
                    SUM(CASE WHEN CCG1.CCGNOME LIKE '% - Vr. Saída (Perda%'           THEN ISNULL(CG.CGVALOR, 0) ELSE 0 END) AS PERDA
                FROM CUSTOGERENCIAL CG (NOLOCK)
                    JOIN CENTROCUSTOGERENCIAL CCG1 (NOLOCK) ON CCG1.CCGCOD = CG.CGCCG
                    outer apply (select DISTINCT CCGINVESTQ from GRUOPO_ITENS GPI 
                                 where GPI.CCGGCCG = CCG1.CCGGCCG 
                                   AND GPI.CCGCCGPAI = CCG1.CCGCCGPAI
                                ) X
                WHERE  CG.CGAPLICACAO = 3 AND CG.CGMESANO BETWEEN :mes_ini AND :mes_fim
                    AND CG.CGTIPO      = 1
                    AND CCG1.CCGGCCG   IN (15,41)
                    AND (CCG1.CCGNOME   LIKE '% - Vr. Cmv %'
                    OR CCG1.CCGNOME LIKE '%Vr. Saída (Amostra/Doação)%'
                    OR CCG1.CCGNOME LIKE '% - Vr. Saída (Perda%')
                group by  CG.CGMESANO, CG.CGEMP, CG.CGFIL, CCG1.CCGCCGPAI, CCG1.CCGGCCG, x.CCGINVESTQ
            ),
      CTE_CUSTOS_ATM AS (
               SELECT
                    CG.CGMESANO,
                    CG.CGEMP,
                    CG.CGFIL,
                    CCG1.CCGGCCG,
                    CCG1.CCGCCGPAI,
                    x.CCGINVESTQ C_PROD,
                    SUM(CASE WHEN CCG1.CCGNOME LIKE '% - Vr. Cpv%'                    THEN ISNULL(CG.CGVALOR, 0) ELSE 0 END) VALOR,                                     
                    SUM(CASE WHEN CCG1.CCGNOME LIKE '% - Vr. Saída (Amostra/Doação)%' THEN ISNULL(CG.CGVALOR, 0) ELSE 0 END) DOACAO,
                    SUM(CASE WHEN CCG1.CCGNOME LIKE '% - Vr. Saída (Perda%'           THEN ISNULL(CG.CGVALOR, 0) ELSE 0 END) AS PERDA
                FROM CUSTOGERENCIAL CG (NOLOCK)
                    JOIN CENTROCUSTOGERENCIAL CCG1 (NOLOCK) ON CCG1.CCGCOD = CG.CGCCG
                    outer apply (select DISTINCT CCGINVESTQ from GRUOPO_ITENS GPI 
                                 where GPI.CCGGCCG = CCG1.CCGGCCG 
                                   AND GPI.CCGCCGPAI = CCG1.CCGCCGPAI
                                ) X
                WHERE  CG.CGAPLICACAO = 3 AND CG.CGMESANO BETWEEN :mes_ini AND :mes_fim
                    AND CG.CGTIPO     = 1
                    AND CCG1.CCGGCCG  = 20
                    AND  (CCG1.CCGNOME LIKE '% - Vr. Cpv %'
	                   OR CCG1.CCGNOME LIKE '%Vr. Saída (Amostra/Doação)%'
                       OR CCG1.CCGNOME LIKE '%Vr. Saída (Perda%'
	                   )
                group by  CG.CGMESANO, CG.CGEMP, CG.CGFIL, CCG1.CCGCCGPAI, CCG1.CCGGCCG, x.CCGINVESTQ
            )

SELECT
    Z.MESANO, Z.NFEMP, Z.NFFIL,
    MAX(EMP.EMPNOME) EMPRESA,
    MAX(CASE WHEN Z.NFFIL = 0 THEN 'MATRIZ' ELSE FIL.FILSIGLA END) FILIAL,
    Z.ESTOQUE_CODIGO, MAX(Z.Produto) PRODUTO, MAX(Z.Unid) UNIDADE, MAX(Z.Grupo) GRUPO,
    MAX(Z.LINHA_PRODUTO) LINHA_PRODUTO, MAX(Z.GRUPO_COMERCIAL) GRUPO_COMERCIAL, MAX(Z.LOCAL_PRODUCAO) LOCAL_PRODUCAO,
    SUM(Z.[Quant. (Tn)]) QUANT, SUM(Z.[Receita Bruta]) RECEITA_BRUTA,
    SUM(Z.[Vr. ICMS]) ICMS, SUM(Z.[Vr. PIS]) PIS, SUM(Z.[Vr. COFINS]) COFINS,
    MAX(Z.[Custo Total]) CUSTO_TOTAL, MAX(Z.[Doação]) DOACAO, MAX(Z.[Perda]) PERDA,
    COUNT(DISTINCT Z.NFCOD) NOTAS
FROM (
SELECT 
    GALMGALMPAI PAI,
    CASE WHEN GALMCOD = 1759 THEN 'CAL - REVENDA' ELSE GALMNOME END Grupo,
    CONVERT(VARCHAR(99), ESTQ.ESTQCOD) ESTOQUE_CODIGO,
    ESTQNOME Produto,
    ESPSIGLA Unid,

    NF.QUANT [Quant. (Tn)],
    NF.RECEITA_BRUTA [Receita Bruta],
    NF.ICMS [Vr. ICMS],
    NF.PIS [Vr. PIS],
    NF.COFINS [Vr. COFINS],
    NF.DATANF,
    NF.NFCOD,
    CASE
        WHEN GALMGALMPAI NOT IN (1739) THEN CASE 
                                        WHEN NF.NFEMP = 1 AND NF.NFFIL IN (1, 5) THEN ISNULL(C_CMV.CMV, 0) /* Filial Revenda */
                                        WHEN NF.NFEMP = 1 AND NF.NFFIL = 3 THEN ISNULL(C_ATM.VALOR, 0)
                                    ELSE 
                                        ISNULL(C.CPV, 0) + isnull(C.PERDA, 0) + isnull(C.DOACAO, 0) 
                                    END
    ELSE
        ISNULL(C_CMV.CMV, 0)
    END 'Custo Total',

    ISNULL(C.DOACAO, 0) + ISNULL(C_CMV.DOACAO,0) + ISNULL(C_ATM.DOACAO,0)  [Doação],
    ISNULL(C.PERDA, 0) + ISNULL(C_CMV.PERDA,0) + ISNULL(C_ATM.PERDA,0) [Perda],
    C_CMV.CMV,
    C_ATM.VALOR,
    C.CPV,
    ROUND(
        CASE
            WHEN GALMGALMPAI NOT IN (1739) THEN CASE 
                                                    WHEN NF.NFEMP = 1 AND NF.NFFIL IN (1, 5) THEN ISNULL(C_CMV.CMV, 0) /* Filial Revenda */
                                                    WHEN NF.NFEMP = 1 AND NF.NFFIL = 3       THEN ISNULL(C_ATM.VALOR, 0)
                                                ELSE 
                                                    ISNULL(C.CPV, 0)
                                                END
        ELSE 
            ISNULL(C_CMV.CMV, 0)
        END,2) CUSTO_CPV,
    ROUND(COALESCE(ISNULL(NF.RECEITA_BRUTA,0) / 
                   NULLIF(NF.QUANT,0),0),2) PRECO_MEDIO,
    ROUND(
        COALESCE(
            CASE
                WHEN GALMGALMPAI NOT IN (1739) THEN CASE 
                                                        WHEN NF.NFEMP = 1 AND NF.NFFIL IN (1, 5) THEN ISNULL(C_CMV.CMV, 0) /* Filial Revenda */
                                                        WHEN NF.NFEMP = 1 AND NF.NFFIL = 3       THEN ISNULL(C_ATM.VALOR, 0)
                                                    ELSE 
                                                        ISNULL(C.CPV, 0)
                                                    END
            ELSE 
                ISNULL(C_CMV.CMV, 0)
            END / 
            NULLIF(NF.QUANT,0),0.0),2) CUSTO_MEDIO,

    NF.FRETE FRETE,
    NF.FRETE_ICMS FRETE_ICMS,
    NF.FRETE_PIS FRETE_PIS,
    NF.FRETE_COFINS FRETE_COFINS,

    NF.MESANO,
    NF.NFEMP,
    NF.NFFIL,
    COALESCE(LP.EGCNOME, 'NAO INFORMADO') LINHA_PRODUTO,
    COALESCE(GC.EGCNOME, 'NAO INFORMADO') GRUPO_COMERCIAL,
    COALESCE(LO.EGCNOME, 'NAO INFORMADO') LOCAL_PRODUCAO

FROM ESTOQUE ESTQ WITH (NOLOCK)
    JOIN ESPECIE ESP WITH (NOLOCK) ON ESPCOD = ESTQESP
    JOIN GRUPOALMOXARIFADO GALM WITH (NOLOCK) ON GALMCOD = ESTQGALM

    LEFT JOIN CTE_NOTA_FISCAL NF ON NF.INFESTQ = ESTQ.ESTQCOD
    LEFT JOIN (SELECT 
                    CGMESANO, CGEMP, CGFIL, CCGCCGPAI, CCGGCCG, C_PROD,
                    SUM(CPV) CPV,
                    SUM(DOACAO) DOACAO,
                    SUM(PERDA) PERDA
               from CTE_CUSTOS
                group by CGMESANO, CGEMP, CGFIL, CCGCCGPAI, CCGGCCG, C_PROD
               ) C on C.CGMESANO = NF.MESANO AND 
                      C.CGEMP = NF.NFEMP AND 
                      C.CGFIL = NF.NFFIL AND 
                      C.C_PROD = ESTQ.ESTQCOD
    LEFT JOIN (SELECT 
                    CGMESANO, CGEMP, CGFIL, CCGCCGPAI, CCGGCCG, C_PROD,
                    sum(VALOR) CMV,
                    sum(DOACAO) DOACAO,
                    SUM(PERDA) PERDA
                from CTE_CUSTOS_CMV
                group by CGMESANO, CGEMP, CGFIL, CCGCCGPAI, CCGGCCG, C_PROD
               ) C_CMV on C_CMV.CGMESANO = NF.MESANO AND 
                          C_CMV.CGEMP = NF.NFEMP AND 
                          C_CMV.CGFIL = NF.NFFIL AND 
                          C_CMV.C_PROD = ESTQ.ESTQCOD

    LEFT JOIN (SELECT 
                    CGMESANO, CGEMP, CGFIL, CT.CCGCCGPAI, CT.CCGGCCG, CCGINVESTQ, C_PROD,
                    sum(VALOR) VALOR,
                    sum(DOACAO) DOACAO,
                    SUM(PERDA) PERDA
                from CTE_CUSTOS_ATM CT
                    JOIN GRUOPO_ITENS GPI ON GPI.CCGGCCG = CT.CCGGCCG AND GPI.CCGCCGPAI = CT.CCGCCGPAI
                group by CGMESANO, CGEMP, CGFIL, CT.CCGCCGPAI, CT.CCGGCCG, CCGINVESTQ, C_PROD
               ) C_ATM on C_ATM.CGMESANO = NF.MESANO AND 
                          C_ATM.CGEMP = NF.NFEMP AND 
                          C_ATM.CGFIL = NF.NFFIL AND 
                          C_ATM.C_PROD = ESTQ.ESTQCOD

    LEFT JOIN PESPARAMETRO P1 WITH (NOLOCK)  ON P1.PPAPLIC = 'S' AND P1.PPTPP = 724 AND P1.PPREF = ESTQ.ESTQCOD
    LEFT JOIN RH_ESTOQUE_GRUPO_COMERCIAL LP WITH (NOLOCK) ON LP.EGCCOD = P1.PPDADOINTEGER

    LEFT JOIN PESPARAMETRO P2 WITH (NOLOCK)  ON P2.PPAPLIC = 'S' AND P2.PPTPP = 577 AND P2.PPREF = ESTQ.ESTQCOD
    LEFT JOIN RH_ESTOQUE_GRUPO_COMERCIAL GC WITH (NOLOCK)  ON GC.EGCCOD = P2.PPDADOINTEGER
    LEFT JOIN PESPARAMETRO P3 WITH (NOLOCK) ON P3.PPAPLIC = 'S' AND P3.PPTPP = 727 AND P3.PPREF = ESTQ.ESTQCOD
    LEFT JOIN RH_ESTOQUE_GRUPO_COMERCIAL LO WITH (NOLOCK) ON LO.EGCCOD = P3.PPDADOINTEGER

WHERE COALESCE(NF.NFCOD,0) > 0
  AND GALMGALMPAI IN (434,1739,1946)
  AND GALMCOD NOT IN (1707,1704,1592)

) Z
LEFT JOIN EMPRESA EMP WITH (NOLOCK) ON EMP.EMPCOD = Z.NFEMP
LEFT JOIN FILIAL FIL WITH (NOLOCK) ON FIL.FILCOD = Z.NFFIL
GROUP BY Z.MESANO, Z.NFEMP, Z.NFFIL, Z.ESTOQUE_CODIGO

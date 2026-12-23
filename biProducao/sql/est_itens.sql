-- Copiado do Power BI "Dashboard Produção" (tabela dEstoque, exportada em 01/12/2026).
-- 23/12/2026: + grupo do almoxarifado (filtro Grupo na aba Estoque do Manager).
SELECT ESTQCOD Cod_Estoque, ESTQNOME Produto, ESTQPESO Peso, ESPSIGLA Especie, GALMNOME Grupo

FROM ESTOQUE
JOIN ESPECIE ON ESPCOD = ESTQESP
LEFT JOIN GRUPOALMOXARIFADO ON GALMCOD = ESTQGALM

WHERE (ESTQGALM IN (1824, 1827, 1587, 1828, 1962, 1947, 1964, 1950, 1948, 1967, 1968, 1951, 1953, 1965, 1974) OR ESTQCOD IN (2621))

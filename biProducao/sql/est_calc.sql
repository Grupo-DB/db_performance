-- Estoque calculado do calcário granel (tabela fMovEstoqueCalc do Power BI = view dbCALCARIO), por dia.
-- A view é lenta (~80 s): roda no Celery e fica em cache (ver estoque.py).
SELECT EMPRESA_FILIAL, ESTOQUE_CODIGO, FABRICA, DATA, SUM(ESTOQUE) Q
FROM dbCALCARIO
GROUP BY EMPRESA_FILIAL, ESTOQUE_CODIGO, FABRICA, DATA

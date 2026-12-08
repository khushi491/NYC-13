-- Query 1: Multi-hop (1-2 hop) Main Street Relief cascade ranking with footfall & poverty
WITH cascade AS (
  SELECT DISTINCT seed_id, exposed_id
  FROM GRAPH_TABLE(
    a4i_econ.LocalEconomy
    MATCH (seed:Business)-[:Supplies]->{1,2}(exposed:Business)
    WHERE seed.business_id != exposed.business_id
    COLUMNS (seed.business_id AS seed_id, exposed.business_id AS exposed_id)
  )
)
SELECT
  s.business_id,
  s.name AS supplier_name,
  s.naics4,
  COUNT(DISTINCT c.exposed_id) AS exposed_2hop,
  ROUND(SUM(e.footfall_workers), 0) AS downstream_footfall,
  ROUND(AVG(e.tract_poverty_rate) * 100, 1) AS avg_exposed_pov_pct,
  s.sba_loans
FROM cascade c
JOIN `a4i_econ.business_enriched` s ON s.business_id = c.seed_id
JOIN `a4i_econ.business_enriched` e ON e.business_id = c.exposed_id
GROUP BY 1, 2, 3, 7
ORDER BY exposed_2hop DESC, downstream_footfall DESC
LIMIT 15;

-- Query 2: Equity & Structural BEA Industry Bias Audit
WITH cascade_suppliers AS (
  SELECT DISTINCT seed_id AS business_id
  FROM GRAPH_TABLE(
    a4i_econ.LocalEconomy
    MATCH (seed:Business)-[:Supplies]->{1,2}(exposed:Business)
    WHERE seed.business_id != exposed.business_id
    COLUMNS (seed.business_id AS seed_id)
  )
)
SELECT
  IF(cs.business_id IS NOT NULL, '1. Cascade Suppliers (Funded Pool)', '2. Rest of Corridor (Leaves)') AS group_name,
  COUNT(*) AS businesses,
  ROUND(AVG(b.tract_poverty_rate) * 100, 1) AS avg_poverty_pct,
  ROUND(AVG(b.tract_no_vehicle_rate) * 100, 1) AS avg_no_car_pct,
  ROUND(COUNTIF(b.naics2 IN ('31','32','33','72')) / COUNT(*) * 100, 1) AS food_mfg_share_pct,
  ROUND(COUNTIF(b.naics2 IN ('81','62')) / COUNT(*) * 100, 1) AS personal_health_svc_pct
FROM `a4i_econ.business_enriched` b
LEFT JOIN cascade_suppliers cs USING (business_id)
GROUP BY 1
ORDER BY 1;

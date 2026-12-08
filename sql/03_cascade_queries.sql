-- Step 3: Multi-Hop GQL Cascade Queries (Main Street Relief + Anchor Closure)
--
-- Depth rule: Default 1..2 hops. At 3 hops on Central Market, cascades saturate (reaching ~200 of 233
-- businesses) and attenuate to negligible input shares (e.g. 0.02^3 = 0.000008).
-- Weighting: Multiplicative exposure = EXP(SUM(LN(intensity))) models shock attenuation down the chain;
--            min_link_intensity captures the weakest link / bottleneck.
-- Live Central Market sample IDs:
--   '1051477-01-161' = Cumaica Coffee (sole NAICS 3119, 149 exposed)
--   '0375063-01-001' = Speed Queen Coin Laundry Inc (NAICS 8123, 32 exposed)
--   '1344229-10-231' = Merchant Roots (NAICS 7225, 13 exposed — 5..25 sweet spot)

-- ---------------------------------------------------------------------------
-- 3A. Forward Supply Cascade (1..2 hops) for a single applicant
-- ---------------------------------------------------------------------------
WITH raw_paths AS (
  SELECT
    seed_id,
    seed_name,
    exposed_id,
    exposed_name,
    exposed_naics4,
    exposed_address,
    hops,
    path_names,
    path_intensities,
    (SELECT EXP(SUM(LN(GREATEST(x, 1e-6)))) FROM UNNEST(path_intensities) AS x) AS multiplicative_exposure,
    (SELECT MIN(x) FROM UNNEST(path_intensities) AS x) AS min_link_intensity,
    (SELECT SUM(m) FROM UNNEST(path_metres) AS m) AS total_metres
  FROM GRAPH_TABLE(
    a4i_econ.LocalEconomy
    MATCH p = ANY SHORTEST (seed:Business WHERE seed.business_id = '1051477-01-161')
              -[e:Supplies]->{1,2}(exposed:Business)
    WHERE seed.business_id != exposed.business_id
    RETURN
      seed.business_id AS seed_id,
      seed.name AS seed_name,
      exposed.business_id AS exposed_id,
      exposed.name AS exposed_name,
      exposed.naics4 AS exposed_naics4,
      exposed.address AS exposed_address,
      ARRAY_LENGTH(e) AS hops,
      ARRAY(SELECT n.name FROM UNNEST(NODES(p)) AS n) AS path_names,
      ARRAY(SELECT edge.intensity FROM UNNEST(e) AS edge) AS path_intensities,
      ARRAY(SELECT edge.metres FROM UNNEST(e) AS edge) AS path_metres
  )
),
loan_summary AS (
  SELECT
    business_id,
    COUNT(*) AS sba_loan_count,
    SUM(gross_approval) AS sba_total_approval,
    LOGICAL_OR(charged_off) AS any_charged_off
  FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.borrowed_from`
  GROUP BY business_id
)
SELECT
  rp.*,
  bt.tract_geo_id AS exposed_tract,
  ROUND(bt.poverty_rate * 100, 1) AS exposed_tract_poverty_pct,
  bt.median_income AS exposed_tract_median_income,
  COALESCE(ls.sba_loan_count, 0) AS exposed_sba_loans,
  COALESCE(ls.sba_total_approval, 0) AS exposed_sba_approval_usd,
  COALESCE(ls.any_charged_off, FALSE) AS exposed_sba_charged_off
FROM raw_paths rp
LEFT JOIN `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.business_tracts_live` bt
  ON rp.exposed_id = bt.business_id
LEFT JOIN loan_summary ls
  ON rp.exposed_id = ls.business_id
ORDER BY rp.hops ASC, rp.multiplicative_exposure DESC;

-- ---------------------------------------------------------------------------
-- 3B. Notebook Section 13 GQL NEXT + FILTER pattern (5..25 exposed sweet spot)
-- ---------------------------------------------------------------------------
-- GRAPH a4i_econ.LocalEconomy
-- MATCH (seed:Business)-[:Supplies]->{1,2}(exposed:Business)
-- WHERE seed.business_id != exposed.business_id
-- RETURN seed.business_id AS business_id, seed.name AS business, seed.naics4 AS industry,
--        COUNT(DISTINCT exposed.business_id) AS exposed_2hop
-- NEXT
-- FILTER exposed_2hop >= 5 AND exposed_2hop <= 25
-- RETURN business_id, business, industry, exposed_2hop
-- ORDER BY exposed_2hop DESC;

-- ---------------------------------------------------------------------------
-- 3C. Anchor-Closure Cascade: Forward DrawsFootfall -> Backward Supplies
--     Traces how an employer block closing hits nearby shops AND propagates
--     backward (<-[:Supplies]-) to upstream suppliers that never sat near the block.
-- ---------------------------------------------------------------------------
-- SELECT *
-- FROM GRAPH_TABLE(
--   a4i_econ.LocalEconomy
--   MATCH (emp:Employer)-[f:DrawsFootfall]->(shop:Business)<-[s:Supplies]-(supplier:Business)
--   RETURN
--     emp.block_id AS employer_block_id,
--     emp.jobs AS employer_block_jobs,
--     shop.name AS footfall_exposed_shop,
--     f.worker_share AS shop_worker_share,
--     supplier.name AS upstream_exposed_supplier,
--     supplier.legal_name AS supplier_legal_name,
--     s.intensity AS supply_intensity
-- )
-- ORDER BY employer_block_jobs DESC, shop_worker_share DESC
-- LIMIT 25;

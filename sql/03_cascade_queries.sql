-- Step 3: Multi-Hop GQL Cascade Query (Main Street Relief Track)
--
-- Depth rule: Default 1..2 hops. At 3 hops on Central Market, cascades saturate (reaching ~200 of 230
-- businesses) and attenuate to negligible input shares (e.g. 0.02^3 = 0.000008).
-- Weighting: Multiplicative exposure = EXP(SUM(LN(intensity))) models shock attenuation down the chain;
--            min_link_intensity captures the weakest link / bottleneck.
-- Replace '136' (Merchant Roots) with any business_id (e.g., '24' Cumaica Coffee, '16' Sour Flour).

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
    MATCH p = ANY SHORTEST (seed:Business WHERE seed.business_id = '136')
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
LEFT JOIN `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.business_tracts` bt
  ON rp.exposed_id = bt.business_id
LEFT JOIN loan_summary ls
  ON rp.exposed_id = ls.business_id
ORDER BY rp.hops ASC, rp.multiplicative_exposure DESC;

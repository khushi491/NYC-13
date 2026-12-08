-- Step 4: Structural Industry Bias & Neighborhood Equity Audit (Corridor-Agnostic)
--
-- Findings on live Central Market (233 businesses):
-- * Retail (NAICS 44-45) is 12.9% of the corridor, yet 0.0% of businesses with 2-hop cascades.
-- * Other Services (NAICS 81: laundries, repair, salons, civic orgs) is 11.6% of the corridor,
--   yet under-represented among top weighted-cascade hubs.
-- * Manufacturing (NAICS 31-33) is 6.4% of the corridor, yet heavily over-represented among top hubs.
-- This proves the BEA edge-generator structural bias: input-heavy industries accumulate edges while
-- consumer-facing retail and personal services are structurally invisible to B2B supply cascades.

WITH cascades AS (
  SELECT
    seed_id,
    COUNT(DISTINCT exposed_id) AS exposed_count,
    SUM(max_exposure) AS total_weighted_exposure
  FROM (
    SELECT
      seed_id,
      exposed_id,
      MAX((SELECT EXP(SUM(LN(GREATEST(x, 1e-6)))) FROM UNNEST(path_intensities) AS x)) AS max_exposure
    FROM GRAPH_TABLE(
      a4i_econ.LocalEconomy
      MATCH p = (seed:Business)-[e:Supplies]->{1,2}(exposed:Business)
      WHERE seed.business_id != exposed.business_id
      RETURN
        seed.business_id AS seed_id,
        exposed.business_id AS exposed_id,
        ARRAY(SELECT edge.intensity FROM UNNEST(e) AS edge) AS path_intensities
    )
    GROUP BY seed_id, exposed_id
  )
  GROUP BY seed_id
),
joined AS (
  SELECT
    b.business_id,
    b.name,
    SUBSTR(b.naics4, 1, 2) AS naics2,
    bt.tract_geo_id,
    bt.poverty_rate,
    bt.no_vehicle_rate,
    bt.median_income,
    COALESCE(c.exposed_count, 0) AS exposed_count,
    COALESCE(c.total_weighted_exposure, 0.0) AS total_weighted_exposure,
    RANK() OVER (ORDER BY COALESCE(c.total_weighted_exposure, 0.0) DESC) AS exposure_rank
  FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.businesses` b
  LEFT JOIN `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.business_tracts_live` bt USING (business_id)
  LEFT JOIN cascades c ON b.business_id = c.seed_id
)
SELECT
  cohort,
  COUNT(*) AS businesses,
  ROUND(AVG(poverty_rate) * 100, 1) AS avg_poverty_pct,
  ROUND(AVG(no_vehicle_rate) * 100, 1) AS avg_no_vehicle_pct,
  ROUND(AVG(median_income), 0) AS avg_median_income,
  ROUND(100.0 * COUNTIF(naics2 = '72') / COUNT(*), 1) AS pct_food_hospitality,
  ROUND(100.0 * COUNTIF(naics2 = '54') / COUNT(*), 1) AS pct_prof_tech,
  ROUND(100.0 * COUNTIF(naics2 IN ('31','32','33')) / COUNT(*), 1) AS pct_manufacturing,
  ROUND(100.0 * COUNTIF(naics2 = '81') / COUNT(*), 1) AS pct_other_services,
  ROUND(100.0 * COUNTIF(naics2 IN ('44','45')) / COUNT(*), 1) AS pct_retail,
  ROUND(100.0 * COUNTIF(naics2 NOT IN ('72','54','31','32','33','81','44','45')) / COUNT(*), 1) AS pct_other_sectors
FROM (
  SELECT '1_All_Corridor_Baseline' AS cohort, * FROM joined
  UNION ALL
  SELECT '2_Has_2Hop_Cascade' AS cohort, * FROM joined WHERE exposed_count > 0
  UNION ALL
  SELECT '3_Top_20_By_Weighted_Cascade' AS cohort, * FROM joined WHERE exposure_rank <= 20
)
GROUP BY cohort
ORDER BY cohort;

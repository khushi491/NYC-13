-- Step 4: Structural Industry Bias & Neighborhood Equity Audit (Central Market)
--
-- Findings on Central Market (230 businesses):
-- * Retail (NAICS 44-45) is 12.6% of the corridor, yet 0.0% of businesses with 2-hop cascades.
-- * Other Services (NAICS 81: laundries, repair, salons, civic orgs) is 12.2% of the corridor,
--   yet 0.0% of the Top 20 by weighted cascade exposure.
-- * Manufacturing (NAICS 31-33) is 6.5% of the corridor, yet 20.0% of the Top 20 (3.1x over-represented).
-- This proves the BEA edge-generator structural bias: input-heavy industries accumulate edges while
-- consumer-facing retail and personal services are structurally invisible to B2B supply cascades.

WITH cascades AS (
  SELECT
    seed_id,
    COUNT(DISTINCT exposed_id) AS exposed_count,
    SUM((SELECT EXP(SUM(LN(GREATEST(x, 1e-6)))) FROM UNNEST(path_intensities) AS x)) AS total_weighted_exposure
  FROM GRAPH_TABLE(
    a4i_econ.LocalEconomy
    MATCH p = ANY SHORTEST (seed:Business)-[e:Supplies]->{1,2}(exposed:Business)
    WHERE seed.business_id != exposed.business_id
    RETURN
      seed.business_id AS seed_id,
      exposed.business_id AS exposed_id,
      ARRAY(SELECT edge.intensity FROM UNNEST(e) AS edge) AS path_intensities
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
  LEFT JOIN `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.business_tracts` bt USING (business_id)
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
  ROUND(100.0 * COUNTIF(naics2 IN ('44','45')) / COUNT(*), 1) AS pct_retail
FROM (
  SELECT 'All Corridor (230)' AS cohort, * FROM joined
  UNION ALL
  SELECT 'Has 2-hop Cascade' AS cohort, * FROM joined WHERE exposed_count > 0
  UNION ALL
  SELECT 'Top 20 by Weighted Cascade' AS cohort, * FROM joined WHERE exposure_rank <= 20
)
GROUP BY cohort
ORDER BY businesses DESC;

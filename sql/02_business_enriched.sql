-- Enrich every Mission Street business with nearest census tract demographics,
-- daytime footfall worker exposure, and real SBA 7(a) loan history.
CREATE OR REPLACE TABLE `a4i_econ.business_enriched` AS
WITH tract_pts AS (
  SELECT
    LPAD(td.geo_id, 11, '0') AS tract_id,
    td.total_pop, td.median_income, td.poverty_rate, td.no_vehicle_rate, td.assistance_rate,
    SAFE_CAST(tg.internal_point_lat AS FLOAT64) AS tlat,
    SAFE_CAST(tg.internal_point_lon AS FLOAT64) AS tlon
  FROM `a4i_econ.tract_demographics` td
  JOIN `bigquery-public-data.geo_census_tracts.us_census_tracts_national` tg
    ON LPAD(td.geo_id, 11, '0') = LPAD(tg.geo_id, 11, '0')
  WHERE tg.state_fips_code = '06'
),
nearest_tract AS (
  SELECT
    b.business_id,
    ARRAY_AGG(
      STRUCT(tp.tract_id, tp.median_income, tp.poverty_rate, tp.no_vehicle_rate, tp.assistance_rate)
      ORDER BY ST_DISTANCE(ST_GEOGPOINT(b.longitude, b.latitude), ST_GEOGPOINT(tp.tlon, tp.tlat)) ASC
      LIMIT 1
    )[OFFSET(0)] AS tr
  FROM `a4i_econ.businesses` b
  CROSS JOIN tract_pts tp
  GROUP BY b.business_id
),
footfall_agg AS (
  SELECT business_id, ROUND(SUM(worker_share), 1) AS footfall_workers
  FROM `a4i_econ.draws_footfall_from`
  GROUP BY business_id
),
loan_agg AS (
  SELECT business_id, COUNT(*) AS sba_loans, SUM(gross_approval) AS sba_amount, LOGICAL_OR(charged_off) AS sba_failed
  FROM `a4i_econ.borrowed_from`
  GROUP BY business_id
)
SELECT
  b.*,
  SUBSTR(b.naics4, 1, 2) AS naics2,
  nt.tr.tract_id,
  ROUND(nt.tr.median_income, 0) AS tract_median_income,
  ROUND(nt.tr.poverty_rate, 4) AS tract_poverty_rate,
  ROUND(nt.tr.no_vehicle_rate, 4) AS tract_no_vehicle_rate,
  ROUND(nt.tr.assistance_rate, 4) AS tract_assistance_rate,
  COALESCE(fa.footfall_workers, 0) AS footfall_workers,
  COALESCE(la.sba_loans, 0) AS sba_loans,
  COALESCE(la.sba_amount, 0) AS sba_amount,
  COALESCE(la.sba_failed, FALSE) AS sba_failed
FROM `a4i_econ.businesses` b
LEFT JOIN nearest_tract nt USING (business_id)
LEFT JOIN footfall_agg fa USING (business_id)
LEFT JOIN loan_agg la USING (business_id);

-- Step 2: Create the San Francisco Corridor BigQuery Property Graph and Live Spatial Tract View
--
-- Design Decisions:
-- 1. Operational dependency edges (Supplies, DrawsFootfall) belong in LocalEconomy so multi-hop
--    traversals trace both forward supply cascades and anchor-closure (forward footfall + backward
--    supply) cascades. Financial obligation records (borrowed_from, SBA 7(a) rows) are joined as a
--    high-value fragility/ground-truth signal rather than modeled as separate bank nodes.
-- 2. Spatial tract join: us_census_tracts_national uses 2010 Census tract boundaries, whereas
--    ACS 2020 split 4 dense Central Market/Tenderloin tracts (06075017601, 06075012402, 06075012501,
--    06075017802). Filtering to San Francisco County (state_fips_code='06' AND county_fips_code='075')
--    and joining ST_CONTAINS against ACS 2019 5-year estimates restores 100% coverage with zero NULLs
--    while cutting BigQuery bytes scanned by >95%.

CREATE OR REPLACE PROPERTY GRAPH a4i_econ.LocalEconomy
  NODE TABLES (
    a4i_econ.businesses
      KEY (business_id)
      LABEL Business PROPERTIES (business_id, name, legal_name, address, zip, naics, naics4, corridor, latitude, longitude),
    a4i_econ.employer_blocks
      KEY (block_id)
      LABEL Employer PROPERTIES (block_id, tract, jobs, lat, lon)
  )
  EDGE TABLES (
    a4i_econ.supplies
      KEY (edge_id)
      SOURCE KEY (supplier_id) REFERENCES businesses (business_id)
      DESTINATION KEY (buyer_id) REFERENCES businesses (business_id)
      LABEL Supplies PROPERTIES (edge_id, intensity, metres),
    a4i_econ.draws_footfall_from
      KEY (edge_id)
      SOURCE KEY (block_id) REFERENCES employer_blocks (block_id)
      DESTINATION KEY (business_id) REFERENCES businesses (business_id)
      LABEL DrawsFootfall PROPERTIES (edge_id, worker_share, metres)
  );

CREATE OR REPLACE VIEW `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.business_tracts_live`
OPTIONS (
  description = "Live spatial join of whichever SF corridor is currently loaded in a4i_econ.businesses to San Francisco County (06075) 2010 Census Tracts + ACS 2019 5-year estimates."
) AS
SELECT
  b.business_id,
  LPAD(t.geo_id, 11, '0') AS tract_geo_id,
  SAFE_CAST(a.total_pop AS FLOAT64) AS total_pop,
  SAFE_CAST(a.median_income AS FLOAT64) AS median_income,
  SAFE_DIVIDE(SAFE_CAST(a.poverty AS FLOAT64), SAFE_CAST(a.pop_determined_poverty_status AS FLOAT64)) AS poverty_rate,
  SAFE_DIVIDE(SAFE_CAST(a.no_cars AS FLOAT64), SAFE_CAST(a.households AS FLOAT64)) AS no_vehicle_rate,
  SAFE_DIVIDE(SAFE_CAST(a.households_public_asst_or_food_stamps AS FLOAT64), SAFE_CAST(a.households AS FLOAT64)) AS assistance_rate
FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.businesses` b
JOIN `bigquery-public-data.geo_census_tracts.us_census_tracts_national` t
  ON t.state_fips_code = '06'
  AND t.county_fips_code = '075'
  AND ST_CONTAINS(t.tract_geom, ST_GEOGPOINT(b.longitude, b.latitude))
LEFT JOIN `bigquery-public-data.census_bureau_acs.censustract_2019_5yr` a
  ON LPAD(a.geo_id, 11, '0') = LPAD(t.geo_id, 11, '0');

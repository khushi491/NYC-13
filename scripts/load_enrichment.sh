#!/usr/bin/env bash
#
# A4I 2026 - Challenge 3 (NYC-13 Enrichment)
# Loads the two NYC-13 enrichment datasets into BigQuery (dataset: a4i_econ):
#
#   1. sf_cbp_benchmarks        — US Census CBP 2023 SF County NAICS employment & payroll
#   2. business_ages            — SF Registered Business Locations dba_start_date /
#                                 location_start_date & business age risk tiers
#   3. corridor_industry_churn  — Historical street-level industry closure rates &
#                                 lifespans from dba_end_date / location_end_date
#
# Also creates a ready-to-query BigQuery view `a4i_econ.businesses_enriched` that
# joins `a4i_econ.businesses` with longest-prefix CBP jobs/payroll estimates,
# business age, and corridor industry churn — with zero property-name conflicts
# against `employer_blocks.jobs` when used in `CREATE PROPERTY GRAPH`.
#
# Run from the repo root in Cloud Shell AFTER `bash scripts/load.sh <corridor>`
# (or after running notebooks/c3_01_load_explore.ipynb):
#
#     bash scripts/load_enrichment.sh
#
# Safe to run repeatedly (--replace on every table, CREATE OR REPLACE VIEW).

set -euo pipefail

DATASET="a4i_econ"
LOCATION="US"

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
info() { printf '  %s\n' "$*"; }
fail() { printf '\n\033[1mERROR:\033[0m %s\n\n' "$*" >&2; exit 1; }

command -v bq     >/dev/null 2>&1 || fail "'bq' not found. Run this in Cloud Shell."
command -v gcloud >/dev/null 2>&1 || fail "'gcloud' not found. Run this in Cloud Shell."

PROJECT_ID="$(gcloud config get-value project 2>/dev/null || true)"
[[ -n "${PROJECT_ID}" && "${PROJECT_ID}" != "(unset)" ]] \
  || fail "No project set. Run: gcloud config set project YOUR_PROJECT_ID"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="${SCRIPT_DIR}/../data"

for f in sf_cbp_naics.csv sf_business_ages.csv sf_corridor_industry_churn.csv; do
  [[ -f "${DATA_DIR}/${f}" ]] || fail "Missing ${DATA_DIR}/${f}. Run fetch_cbp.py / fetch_sf_lifecycle.py first."
done

bold "NYC-13 Enrichment — loading into ${PROJECT_ID}.${DATASET} (${LOCATION})"
echo

# Ensure dataset exists
if ! bq --project_id="${PROJECT_ID}" show --dataset --format=none "${PROJECT_ID}:${DATASET}" >/dev/null 2>&1; then
  bq --project_id="${PROJECT_ID}" --location="${LOCATION}" mk --dataset "${PROJECT_ID}:${DATASET}"
fi

bold "1/3  Loading sf_cbp_benchmarks (Census CBP 2023, SF County)"
bq --project_id="${PROJECT_ID}" --location="${LOCATION}" load \
   --source_format=CSV --skip_leading_rows=1 --replace \
   "${DATASET}.sf_cbp_benchmarks" \
   "${DATA_DIR}/sf_cbp_naics.csv" \
   "naics:STRING,naics_digits:INT64,naics_label:STRING,establishments:INT64,total_employment:INT64,annual_payroll_usd:INT64,avg_employees_per_estab:FLOAT64,avg_annual_payroll_per_estab_usd:INT64,avg_wage_per_employee_usd:INT64,cbp_year:INT64,county_fips:STRING"
info "loaded sf_cbp_benchmarks"

bold "2/3  Loading business_ages & corridor_industry_churn (SF Registry PDDL)"
bq --project_id="${PROJECT_ID}" --location="${LOCATION}" load \
   --source_format=CSV --skip_leading_rows=1 --replace \
   "${DATASET}.business_ages" \
   "${DATA_DIR}/sf_business_ages.csv" \
   "business_id:STRING,corridor:STRING,naics4:STRING,dba_start_date:STRING,location_start_date:STRING,business_age_years:FLOAT64,location_age_years:FLOAT64,age_risk_tier:STRING"
info "loaded business_ages"

bq --project_id="${PROJECT_ID}" --location="${LOCATION}" load \
   --source_format=CSV --skip_leading_rows=1 --replace \
   "${DATASET}.corridor_industry_churn" \
   "${DATA_DIR}/sf_corridor_industry_churn.csv" \
   "corridor:STRING,naics4:STRING,active_locations:INT64,closed_locations_total:INT64,closed_last_3y:INT64,closed_last_5y:INT64,historical_churn_rate:FLOAT64,recent_3y_closure_rate:FLOAT64,median_closed_lifespan_years:FLOAT64,median_active_age_years:FLOAT64,pct_active_under_3y:FLOAT64,reference_date:STRING"
info "loaded corridor_industry_churn"

bold "3/3  Creating businesses_enriched view (longest-prefix CBP + age + corridor churn)"
if bq --project_id="${PROJECT_ID}" show --format=none "${PROJECT_ID}:${DATASET}.businesses" >/dev/null 2>&1; then
  bq --project_id="${PROJECT_ID}" --location="${LOCATION}" query --use_legacy_sql=false "
CREATE OR REPLACE VIEW \`${PROJECT_ID}.${DATASET}.businesses_enriched\` AS
WITH cbp_match AS (
  SELECT
    b.business_id,
    COALESCE(c6.avg_employees_per_estab, c5.avg_employees_per_estab, c4.avg_employees_per_estab, c3.avg_employees_per_estab, c2.avg_employees_per_estab) AS est_employees_naics_avg,
    COALESCE(c6.avg_annual_payroll_per_estab_usd, c5.avg_annual_payroll_per_estab_usd, c4.avg_annual_payroll_per_estab_usd, c3.avg_annual_payroll_per_estab_usd, c2.avg_annual_payroll_per_estab_usd) AS est_annual_payroll_usd_naics_avg,
    COALESCE(c6.avg_wage_per_employee_usd, c5.avg_wage_per_employee_usd, c4.avg_wage_per_employee_usd, c3.avg_wage_per_employee_usd, c2.avg_wage_per_employee_usd) AS est_avg_wage_usd,
    CASE
      WHEN c6.naics IS NOT NULL THEN 'naics6'
      WHEN c5.naics IS NOT NULL THEN 'naics5'
      WHEN c4.naics IS NOT NULL THEN 'naics4'
      WHEN c3.naics IS NOT NULL THEN 'naics3'
      WHEN c2.naics IS NOT NULL THEN 'naics2'
      ELSE 'unmatched'
    END AS cbp_match_level,
    COALESCE(c6.naics_label, c5.naics_label, c4.naics_label, c3.naics_label, c2.naics_label) AS cbp_industry_label,
    CASE
      WHEN COALESCE(c6.naics, c5.naics, c4.naics, c3.naics, c2.naics) IS NOT NULL
        THEN 'census_cbp_2023_sf_naics_avg'
      ELSE 'unavailable'
    END AS jobs_source
  FROM \`${PROJECT_ID}.${DATASET}.businesses\` b
  LEFT JOIN \`${PROJECT_ID}.${DATASET}.sf_cbp_benchmarks\` c6 ON c6.naics = SUBSTR(b.naics, 1, 6) AND LENGTH(b.naics) >= 6
  LEFT JOIN \`${PROJECT_ID}.${DATASET}.sf_cbp_benchmarks\` c5 ON c5.naics = SUBSTR(b.naics, 1, 5) AND LENGTH(b.naics) >= 5
  LEFT JOIN \`${PROJECT_ID}.${DATASET}.sf_cbp_benchmarks\` c4 ON c4.naics = b.naics4
  LEFT JOIN \`${PROJECT_ID}.${DATASET}.sf_cbp_benchmarks\` c3 ON c3.naics = SUBSTR(b.naics, 1, 3)
  LEFT JOIN \`${PROJECT_ID}.${DATASET}.sf_cbp_benchmarks\` c2 ON c2.naics = SUBSTR(b.naics, 1, 2)
)
SELECT
  b.*,
  a.dba_start_date,
  a.location_start_date,
  a.business_age_years,
  a.location_age_years,
  a.age_risk_tier,
  m.est_employees_naics_avg,
  m.est_annual_payroll_usd_naics_avg,
  m.est_avg_wage_usd,
  m.cbp_match_level,
  m.cbp_industry_label,
  m.jobs_source,
  ch.closed_locations_total AS corridor_naics4_closed_total,
  ch.closed_last_3y AS corridor_naics4_closed_3y,
  ch.historical_churn_rate AS corridor_naics4_churn_rate,
  ch.recent_3y_closure_rate AS corridor_naics4_recent_3y_closure_rate,
  ch.median_closed_lifespan_years AS corridor_naics4_median_closed_lifespan_years
FROM \`${PROJECT_ID}.${DATASET}.businesses\` b
LEFT JOIN \`${PROJECT_ID}.${DATASET}.business_ages\` a
  ON a.business_id = b.business_id
LEFT JOIN cbp_match m
  ON m.business_id = b.business_id
LEFT JOIN \`${PROJECT_ID}.${DATASET}.corridor_industry_churn\` ch
  ON LOWER(ch.corridor) = LOWER(b.corridor) AND ch.naics4 = b.naics4
"
  info "created view ${PROJECT_ID}.${DATASET}.businesses_enriched"
else
  info "businesses table not found yet — run 'bash scripts/load.sh central-market' then re-run this script to build businesses_enriched view."
fi

echo
bold "Done! Your enrichment tables are ready in ${PROJECT_ID}.${DATASET}."

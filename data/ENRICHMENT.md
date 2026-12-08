# NYC-13 Data Enrichment — Value, Provenance & Limitations

This document explains the **two public-domain datasets** added by Team NYC-13 on top of the Challenge 3 starter pack, **why** they matter for a city grant officer facing a scarce budget and a tight deadline, how they wire into BigQuery and our GQL property graph, and **what they honestly can and cannot prove**.

---

## Executive Summary: What Value Are We Adding?

The starter dataset lets an agent answer *"how many businesses are downstream of this closure?"* That is a great starting point, but a city economic-development officer signing a \$50,000 relief memo immediately runs into **two blind spots**:

| Starter-Pack Blind Spot | What a Grant Officer Asks | Dataset We Added | Concrete Value Unlocked |
|---|---|---|---|
| **1. No employment or payroll scale** *(every business counts as "1 node")* | *"Don't just say 5 businesses are exposed—how many **jobs** and how much **payroll** does this grant actually protect?"* | **US Census County Business Patterns (CBP 2023)** — San Francisco County (`06/075`) | Translates every GQL cascade from business counts into **SF-grounded estimated jobs and annual payroll at risk** (e.g., *"estimated ~64 jobs & \$3.8M annual payroll at risk"*), with **100% coverage** across all 10 SF corridors and explicit provenance (`jobs_source`). |
| **2. No business fragility or street-level failure velocity** *(centrality mistakes entrenched hubs for fragile businesses)* | *"Why are we funding a well-connected hub instead of a young, fragile keystone—and is this industry already hemorrhaging storefronts on this exact block?"* | **SF Registered Business Locations Lifecycle Dates** (`dba_start_date`, `location_start_date`, `dba_end_date`, `location_end_date`) | Computes each active storefront's **business age & risk tier** AND pulls **historically closed locations on the exact same corridor** to measure per-industry closure rates, 3-year closure velocity, and median lifespan at closure. |

Together, these two datasets turn a **centrality calculator** into a **defensible risk-weighted grant advisor**:
- **Impact side (CBP):** *How big is the economic shock downstream (jobs + payroll)?*
- **Fragility side (SF Lifecycle & Churn):** *How vulnerable is the applicant—and its downstream neighbors—to actually closing right now?*

---

## Dataset 1: US Census County Business Patterns (CBP 2023)

- **File in repo:** [`data/sf_cbp_naics.csv`](sf_cbp_naics.csv) (**1,251 rows** across 2- through 6-digit NAICS codes for San Francisco County)
- **Generator script:** [`scripts/fetch_cbp.py`](../scripts/fetch_cbp.py) (downloads directly from `https://www2.census.gov/programs-surveys/cbp/datasets/2023/cbp23co.zip` — no API key required)
- **BigQuery table:** `a4i_econ.sf_cbp_benchmarks`
- **Source & License:** U.S. Census Bureau, County Business Patterns (2023 vintage, FIPS `06075` San Francisco County). **U.S. Government work — Public Domain (17 U.S.C. § 105).** Commercial use and derivatives permitted with no restrictions.

### What It Provides (and Unit Safety)
Per-business employment is not published anywhere in U.S. public records. Rather than guessing, CBP gives real San Francisco County totals by NAICS industry:
- `establishments` (`est`) — total establishments in San Francisco County
- `total_employment` (`emp`) — mid-March paid employees in San Francisco County
- `annual_payroll_usd` — total annual payroll converted from Census's raw `$1,000s` (`ap * 1000`) into plain USD
- `avg_employees_per_estab` = `emp / est`
- `avg_annual_payroll_per_estab_usd` = `(ap * 1000) / est`
- `avg_wage_per_employee_usd` = `(ap * 1000) / emp`

### Real San Francisco Examples from `data/sf_cbp_naics.csv` (CBP 2023)

| NAICS4 | Industry | SF Estabs | Avg Employees / Shop | Avg Annual Payroll / Shop | Avg Wage / Worker |
|---|---|---:|---:|---:|---:|
| `7225` | Restaurants & Other Eating Places | 3,232 | **14.15** | **\$530,673** | \$37,510 |
| `7224` | Drinking Places (Alcoholic Beverages) | 388 | **13.82** | **\$430,977** | \$31,192 |
| `4451` | Grocery Stores | 411 | **17.56** | **\$708,319** | \$40,332 |
| `3118` | Bakeries & Tortilla Manufacturing | 79 | **10.78** | **\$436,266** | \$40,452 |
| `4244` | Grocery & Related Product Wholesalers | 148 | **14.79** | **\$1,354,791** | \$91,598 |
| `8121` | Personal Care Services | 601 | **5.12** | **\$202,682** | \$39,549 |
| `7111` | Performing Arts Companies | 94 | **22.09** | **\$1,599,415** | \$72,421 |

### Join Logic & Graph Safety
- **Longest-prefix NAICS fallback (`6 → 5 → 4 → 3 → 2` digits):** Matches **100.0% (1,872 / 1,872)** of privacy-filtered businesses across all 10 pre-built SF corridors (and **100.0% / 234 of 234** on Central Market, totaling an estimated **~5,397 jobs** and **~\$581.4M annual payroll**).
- **No BigQuery Graph property collision:** Columns on `businesses` / `businesses_enriched` are named `est_employees_naics_avg` (`FLOAT64`) and `est_annual_payroll_usd_naics_avg` (`INT64`)—deliberately **not** `jobs`—so declaring a Property Graph alongside `employer_blocks.jobs` (`INT64`) never hits BigQuery Graph's global property type conflict error.
- **Explicit provenance:** Every business carries `cbp_match_level` (`naics6`..`naics2`) and `jobs_source` (`census_cbp_2023_sf_naics_avg`) so the Grant Memo clearly distinguishes SF industry averages from applicant-reported or SBA-reported headcounts.

---

## Dataset 2: SF Registered Business Locations — Business Age & Street-Level Industry Churn

- **Files in repo:**
  - [`data/sf_business_ages.csv`](sf_business_ages.csv) (**1,872 active businesses** across all 10 snapshot SF corridors, keyed by `business_id` = `ttxid`)
  - [`data/sf_corridor_industry_churn.csv`](sf_corridor_industry_churn.csv) (**765 corridor × NAICS4 industry churn profiles** built from both active and historically closed registrations)
- **Generator script:** [`scripts/fetch_sf_lifecycle.py`](../scripts/fetch_sf_lifecycle.py)
- **BigQuery tables:** `a4i_econ.business_ages` & `a4i_econ.corridor_industry_churn` (also merged directly onto `businesses` in the notebook and surfaced via `a4i_econ.businesses_enriched`)
- **Source & License:** City and County of San Francisco Open Data, Registered Business Locations (`https://data.sf.gov/resource/g8m3-pdis.json`). **Open Data Commons Public Domain Dedication and License (PDDL)** — commercial use, modification, and redistribution explicitly permitted.

### What It Provides
The starter notebook queries `WHERE location_end_date IS NULL` and discards the registration dates. By keeping `dba_start_date` and `location_start_date` on active businesses—and pulling historical closures where `dba_end_date IS NOT NULL OR location_end_date IS NOT NULL` on the exact same commercial corridor—we gain two real fragility signals:

1. **Per-Business Age & Vulnerability (`business_ages`):**
   - `dba_start_date`, `location_start_date`, `business_age_years`, `location_age_years`
   - `age_risk_tier`: `under_2y_high_fragility` (< 2 yrs), `2_to_5y_elevated_risk` (2–5 yrs), `5_to_10y_established` (5–10 yrs), `10y_plus_anchor` (10+ yrs)
   - *Across all 10 SF corridors:* **242** active storefronts are under 2 years old (`under_2y_high_fragility`), **380** are 2–5 years old, **397** are 5–10 years old, and **853** are 10+ year anchors. On **Central Market**, **32** active businesses are under 2 years old and **37** are 2–5 years old (out of 234).

2. **Street-Level Historical Industry Churn (`corridor_industry_churn`):**
   - `active_locations`, `closed_locations_total`, `closed_last_3y`, `closed_last_5y`
   - `historical_churn_rate` = `closed_locations_total / (active_locations + closed_locations_total)`
   - `recent_3y_closure_rate` = `closed_last_3y / (active_locations + closed_last_3y)`
   - `median_closed_lifespan_years` — how long closed shops in that exact industry on that exact street lasted before closing
   - `median_active_age_years` & `pct_active_under_3y`

### Real Central Market Findings (Why This Changes Grant Decisions)
Look at how starkly different industries behave on **Central Market** alone:

| NAICS4 | Industry | Active | Closed Total | Closed (Last 3y) | 3-Year Closure Rate | Median Lifespan When Closed | Median Active Age |
|---|---|---:|---:|---:|---:|---:|---:|
| `7225` | Restaurants & Eating Places | 37 | 37 | **11** | **22.9%** | **1.65 yrs** | 5.61 yrs |
| `7224` | Drinking Places (Bars) | 7 | 6 | **4** | **36.4%** | 8.63 yrs | 9.52 yrs |
| `8133` | Social Advocacy Orgs | 5 | 5 | **3** | **37.5%** | 7.08 yrs | 2.93 yrs |
| `7111` | Performing Arts Companies | 20 | 6 | 2 | **9.1%** | 6.42 yrs | **15.29 yrs** |
| `6242` | Community Food & Housing | 21 | 7 | 1 | **4.5%** | 5.26 yrs | **16.17 yrs** |

**The decision insight:** Closed Central Market restaurants had a **median lifespan of just 1.65 years**, and **37.8% of currently active restaurants are under 3 years old**. Meanwhile, Performing Arts organizations on the same corridor have a **15.29-year median active age** and only a 9.1% 3-year closure rate. A centrality-only model treats both nodes equally; our enriched graph shows which nodes sit in a high-mortality window on that specific street.

---

## How to Load Into BigQuery

### Path A — Colab Enterprise Notebook (Live Pull)
Run [`notebooks/c3_01_load_explore.ipynb`](../notebooks/c3_01_load_explore.ipynb). Section 4 now preserves `dba_start_date`, `location_start_date`, `business_age_years`, `location_age_years`, and `age_risk_tier` directly on `businesses`; **Section 10b** joins Census CBP benchmarks and pulls historical corridor closures; and Section 11 uploads `sf_cbp_benchmarks` and `corridor_industry_churn` alongside the original 6 tables.

### Path B — Headless Cloud Shell Fallback
After running `bash scripts/load.sh central-market`, run:
```bash
bash scripts/load_enrichment.sh
```
This loads `sf_cbp_benchmarks`, `business_ages`, and `corridor_industry_churn` from the pinned CSVs in `data/` and creates the ready-to-query view **`a4i_econ.businesses_enriched`**.

---

## Example BigQuery GQL Query Using the Enriched Data

Estimate **downstream jobs & annual payroll at risk** alongside **applicant age and street-level industry churn** in a single multi-hop GQL traversal:

```sql
GRAPH a4i_econ.LocalEconomy
MATCH (seed:Business)-[:Supplies]->{1,2}(exposed:Business)
RETURN
  seed.business_id AS applicant_id,
  seed.name AS applicant_name,
  seed.naics4 AS industry,
  seed.business_age_years AS applicant_age_yrs,
  seed.corridor_naics4_recent_3y_closure_rate AS street_3y_churn_rate,
  COUNT(DISTINCT exposed.business_id) AS downstream_businesses,
  ROUND(SUM(DISTINCT exposed.est_employees_naics_avg), 1) AS est_downstream_jobs_at_risk,
  SUM(DISTINCT exposed.est_annual_payroll_usd_naics_avg) AS est_downstream_payroll_usd_at_risk
NEXT
FILTER downstream_businesses >= 4 AND applicant_age_yrs <= 5.0
RETURN
  applicant_name, industry, applicant_age_yrs, street_3y_churn_rate,
  downstream_businesses, est_downstream_jobs_at_risk, est_downstream_payroll_usd_at_risk
ORDER BY est_downstream_payroll_usd_at_risk DESC
```

*(Note: For exact deduplication when summing properties across multi-hop paths that reach the same downstream node via multiple routes, aggregate unique `(seed, exposed)` pairs first using `NEXT` before summing `est_employees_naics_avg` and `est_annual_payroll_usd_naics_avg`.)*

---

## Honest Limitations (For Judges & the Grant Memo)

Every Grant Memo produced by our agent explicitly surfaces these four caveats:

1. **CBP numbers are San Francisco industry averages, not exact store headcounts.** A 4-seat espresso counter and a 40-seat restaurant share NAICS `7225` (SF average: 14.15 employees, \$530.7k annual payroll). Our agent labels these as *"estimated jobs/payroll (SF NAICS average)"* and overrides them whenever an applicant reports actual headcount or an SBA record exists.
2. **CBP 2023 has a publication lag and uses NAICS 2017/2022 sector fallbacks.** Three multi-code sectors (`31-33`, `44-45`, `48-49`) alias their 2-digit parent for fallback matching (`cbp_match_level = 'naics2'`), which is coarser than a 4- or 6-digit match.
3. **`dba_end_date` / `location_end_date` measures administrative closure, not necessarily bankruptcy.** A business can close a location because it relocated, rebranded, or sold to a new owner. We treat street-level churn as a **corridor instability prior**, never as sole proof of financial insolvency.
4. **Privacy filter trade-off remains.** Active `business_ages` applies the same corporate-suffix and non-residential filters as the starter notebook so no sole-proprietor names or apartment addresses appear in the demo graph, while `corridor_industry_churn` publishes only aggregate corridor × industry counts.

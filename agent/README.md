# San Francisco Main Street Relief Grant Advisor

An ADK agent for **Challenge 3—Community Economic Resilience & Micro-Grants (Main Street Relief + Anchor Closure Risk)** focused on San Francisco commercial corridors (default: **Central Market**, 233 live registered businesses).

## Architecture

- **ADK Agent (`main_street_advisor/agent.py`)**: Powered by Gemini (`gemini-4-neon` on Vertex AI `global` endpoint, configurable via `MODEL_NAME`).
- **BigQuery Property Graph (`a4i_econ.LocalEconomy`)**: Genuine multi-hop GQL traversals for BOTH:
  - Forward supply cascades (`MATCH p = (seed:Business)-[e:Supplies]->{1,2}(exposed:Business)`) with deterministic strongest-shortest-path multiplicative & weakest-link weighting, AND
  - Anchor-closure footfall + backward supply cascades (`MATCH (emp:Employer)-[f:DrawsFootfall]->(shop:Business)<-[s:Supplies]-(supplier:Business)`).
- **Google-Managed MCP Server (`main_street_advisor/bq_mcp.py`)**: Consumes Google Cloud's managed BigQuery MCP server (`https://bigquery.googleapis.com/mcp`) via ADK's `McpToolset` and dynamic ADC `header_provider` token refresh — invoked directly during Grant Memo generation to verify raw SBA 7(a) loan & charge-off records (`a4i_econ.borrowed_from`).
- **6 Custom Python Tools (`main_street_advisor/tools.py`)**:
  1. `get_sample_applicant_queue` — Dynamically assembles 10 real applicants from the active corridor spanning irreplaceable local suppliers, corporate/conglomerate hub traps, SBA-loaned firms, Notebook §13 sweet-spot suppliers (5–35 exposed), and BEA-invisible essential retail.
  2. `search_corridor_businesses` — Resolves business names, corporate `legal_name`s, addresses, and NAICS codes with peer counts, tract demographics, and SBA loan flags.
  3. `trace_supply_cascade` — Deterministic multi-hop GQL traversal returning exact 1-hop and 2-hop paths (`A -> B -> C`), multiplicative & weakest-link intensities, duplicate-registration hygiene checks (Notebook §11), sole-supplier substitutability caveats, and downstream SBA loans.
  4. `trace_anchor_footfall_cascade` — Two-direction GQL traversal (`DrawsFootfall` forward → `<-[:Supplies]-` backward) showing how major employer-block closures hurt nearby shops and propagate backward to upstream suppliers.
  5. `evaluate_applicant_queue` — Queue-wide multi-hop GQL evaluation with anti-hub screening on **both DBA `name` and corporate `legal_name`** (catching tech firms, national chains, and conglomerate-owned venues like AEG Live LLC / Compass Group USA Inc), strict overlap de-duplication, full-budget allocation with an explicit BEA-blindspot equity carve-out, runner-up contrast, counterfactual 0.5x/2.0x sensitivity checks, and corridor-wide unapplied SBA-borrower detection.
  6. `run_corridor_equity_audit` — Compares recommended grantees vs. the active corridor's full baseline on tract need and a 100%-summing industry composition table, explicitly quantifying BEA retail structural bias (12.9% of Central Market vs. 0.0% of 2-hop cascades).

## Key Data & Rigor Fixes

1. **Graph & duplicate-registration validation (`sql/01_validate_data.sql`)**: Verified 0 duplicate element keys, 0 orphan edges, 0 self-loops, 0 unmatched census tracts, and documented 10 duplicate business-name groups (13 extra registry rows, Notebook §11).
2. **Census-tract vintage fix (`sql/02_create_property_graph.sql`)**: `us_census_tracts_national` uses 2010 tract boundaries, whereas ACS 2020 split 4 dense Central Market/Tenderloin tracts. Spatial joining (`ST_CONTAINS`) scoped to SF County (`state_fips_code='06' AND county_fips_code='075'`) against ACS 2019 5-year estimates restores **100% coverage** in `a4i_econ.business_tracts_live`.
3. **Depth rule & deterministic weighting**: Defaults to `{1,2}` hops because `{1,3}` saturates dense corridors with negligible attenuated input shares, and selects the strongest shortest path per `(seed, exposed)` pair deterministically.

## Run Locally (`adk web`)

```bash
cd agent
.venv/bin/adk web --port 8080 .
```

Then open `http://localhost:8080` and try:
> *"We have $50,000 in emergency Main Street micro-grant funds and 10 applicants on my desk. Evaluate today's sample applicant queue, verify raw SBA records via BigQuery MCP, show the actual 1-hop and 2-hop supply paths for our top recommendations, explain which hubs we should NOT fund, run the corridor equity audit, and draft the Friday Grant Memo."*

## Live Shareable Deployment (Cloud Run)

- **Live Web UI URL**: https://main-street-relief-advisor-510970773296.us-central1.run.app (select `main_street_advisor` in the top-left dropdown; configured with `--min-instances=1` to avoid demo cold starts).
- **Corridor-agnostic**: Automatically adapts to whichever SF corridor is currently loaded in `a4i_econ` (Central Market, North Beach, Chinatown, Mission Street, etc.) via `a4i_econ.LocalEconomy` and the live view `a4i_econ.business_tracts_live`.

## Deploy to Cloud Run

```bash
bash agent/deploy.sh
```

# Central Market Main Street Relief Grant Advisor

An ADK agent for **Challenge 3—Community Economic Resilience & Micro-Grants (Main Street Relief Track)** focused on San Francisco's **Central Market** commercial corridor (230 real businesses).

## Architecture

- **ADK Agent (`main_street_advisor/agent.py`)**: Powered by Gemini (`gemini-2.5-flash` on Vertex AI, configurable via `MODEL_NAME`).
- **BigQuery Property Graph (`a4i_econ.LocalEconomy`)**: Genuine multi-hop GQL traversals (`GRAPH_TABLE(... MATCH p = ANY SHORTEST (seed:Business)-[e:Supplies]->{1,2}(exposed:Business) ...)`) with multiplicative & weakest-link path weighting.
- **Google-Managed MCP Server (`main_street_advisor/bq_mcp.py`)**: Consumes Google Cloud's managed BigQuery MCP server (`https://bigquery.googleapis.com/mcp`) via ADK's `McpToolset` and dynamic ADC `header_provider` token refresh.
- **5 Custom Python Tools (`main_street_advisor/tools.py`)**:
  1. `get_sample_applicant_queue` — 10 real Central Market applicants spanning irreplaceable suppliers, corporate hub traps, SBA-loaned firms, and BEA-invisible essential retail.
  2. `search_corridor_businesses` — Resolves business names, addresses, and NAICS codes with peer counts, tract demographics, and SBA loan flags.
  3. `trace_supply_cascade` — Multi-hop GQL traversal returning exact paths (`A -> B -> C`), per-hop intensities, supplier irreplaceability, downstream SBA loans, and upstream/footfall exposure.
  4. `evaluate_applicant_queue` — Queue-wide multi-hop GQL evaluation with anti-hub screening (rejects Waymo LLC, Wpengine, national parking chains), cascade-overlap de-duplication, counterfactual survival-lift modeling with 0.5x/2.0x sensitivity checks, and unapplied SBA-dependency detection.
  5. `run_corridor_equity_audit` — Compares recommended grantees vs. Central Market's 230-business baseline on industry mix and census-tract need, explicitly quantifying BEA retail structural bias (12.6% of corridor vs. 0.0% of 2-hop cascades).

## Key Data & Rigor Fixes

1. **Graph validation (`sql/01_validate_data.sql`)**: Verified 0 duplicate element keys, 0 orphan edges, and 0 self-loops across `businesses` (230), `employer_blocks` (122), `supplies` (994), and `draws_footfall_from` (1,016).
2. **Census-tract vintage fix (`sql/02_create_property_graph.sql`)**: `us_census_tracts_national` uses 2010 tract boundaries, whereas 2020 ACS split 4 dense Central Market/Tenderloin tracts (`06075017601`, `06075012402`, `06075012501`, `06075017802`). Spatial joining (`ST_CONTAINS`) against ACS 2019 5-year estimates restores **230/230 (100%)** demographic coverage in `a4i_econ.business_tracts`.
3. **Depth rule**: Defaults to `{1,2}` hops because `{1,3}` saturates Central Market (~200/230 nodes) with negligible attenuated input shares.

## Run Locally (`adk web`)

```bash
cd agent
.venv/bin/adk web --port 8080 .
```

Then open `http://localhost:8080` and try:
> *"We have $50,000 for Central Market Main Street relief. Evaluate today's applicant queue, run the equity audit, and write the Friday Grant Memo."*

## Live Shareable Deployment (Cloud Run)

- **Live Web UI URL**: https://main-street-relief-advisor-510970773296.us-central1.run.app (select `main_street_advisor` in the top-left dropdown; configured with `--min-instances=1` to avoid demo cold starts).
- **Corridor-agnostic**: Automatically adapts to whichever SF corridor is currently loaded in `a4i_econ` (Central Market, North Beach, Chinatown, Mission Street, etc.) via `a4i_econ.LocalEconomy` and the live view `a4i_econ.business_tracts_live`.

## Deploy to Cloud Run

```bash
bash agent/deploy.sh
```

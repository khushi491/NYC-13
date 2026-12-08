# San Francisco Main Street Relief Grant Advisor — Tech Stack & Deployment Guide

An executive Grant Officer Decision Workbench and Google ADK agent for **Challenge 3—Community Economic Resilience & Micro-Grants (Main Street Relief + Anchor Closure Risk)**.

> For the full problem-solving narrative, live Mission Street results, and design rationale, see [../SOLUTION.md](../SOLUTION.md).

---

## 1. Architecture & Technology Stack

| Layer | Technology | Purpose |
|---|---|---|
| **Web UI** | Single-Page Executive App (`static/index.html`) | Printable 7-section **Friday Grant Memo**, interactive applicant queue, budget & counterfactual sensitivity controls, focused 1-hop/2-hop SVG traversal graph, 100%-summing equity audit bars/table, dark/light theme, and live Gemini 4 Neon ADK chat drawer. |
| **API & Agent Host** | **FastAPI** + **Uvicorn** (`server.py`) | Serves the UI (`/`), structured evaluation/graph endpoints (`/api/corridor`, `/api/search`, `/api/evaluate`), and stateful live ADK chat (`/api/chat`) in a single container. |
| **Agent Framework** | **Google ADK** (`google-adk>=1.0.0`) | Orchestrates `LlmAgent`, `Runner`, `InMemorySessionService`, 6 custom Python tools, and Google-managed BigQuery MCP (`McpToolset`). |
| **Reasoning Model** | **Gemini 4 Neon** (`gemini-4-neon`) | Runs on **Vertex AI `global` endpoint** (`GOOGLE_GENAI_USE_VERTEXAI=TRUE`, `GOOGLE_CLOUD_LOCATION=global`) to weigh competing grants, call GQL & MCP tools, and draft defensible Grant Memos. |
| **Graph Engine** | **BigQuery Property Graphs (GQL)** | `a4i_econ.LocalEconomy` over `businesses` + `employer_blocks` nodes and `supplies` + `draws_footfall_from` edges, executing multi-hop forward supply (`-[e:Supplies]->{1,2}`) and two-direction anchor-closure (`-[:DrawsFootfall]-> <-[:Supplies]-`) traversals under an Enterprise-edition reservation (`a4i-graph`). |
| **Managed MCP Server** | **Google-Managed BigQuery MCP** (`https://bigquery.googleapis.com/mcp`) | Consumed via `McpToolset` + `StreamableHTTPConnectionParams` with dynamic OAuth2 ADC `header_provider` refresh (`main_street_advisor/bq_mcp.py`). Actively invoked during Grant Memo runs to verify raw SBA 7(a) FOIA records (`a4i_econ.borrowed_from`). |
| **Hosting** | **Google Cloud Run** (`us-central1`) | Containerized via `Dockerfile` (`python:3.12-slim`), configured with `--min-instances=1` (zero demo cold starts) and `--memory=1Gi`. |

### Custom Domain Tools (`main_street_advisor/tools.py`)
1. `get_sample_applicant_queue` — Dynamically builds a 10-applicant queue from whichever SF corridor is loaded in `a4i_econ`, deduplicated by `legal_name`, spanning high-cascade locals, corporate hub traps, SBA-loaned businesses, Notebook §13 sweet-spot suppliers, and BEA-invisible leaf retail.
2. `search_corridor_businesses` — Searches active corridor businesses by DBA `name`, corporate `legal_name`, address, or NAICS prefix.
3. `trace_supply_cascade` — Deterministic 1–2 hop GQL traversal returning exact paths (`A -> B -> C`), multiplicative & weakest-link intensities, duplicate-registration checks (Notebook §11), sole-supplier outside-corridor substitutability caveats, and downstream SBA loans.
4. `trace_anchor_footfall_cascade` — Two-direction GQL traversal (`Employer -[:DrawsFootfall]-> Shop <-[:Supplies]- Supplier`) exposing how major workplace closures propagate backward to upstream suppliers.
5. `evaluate_applicant_queue` — Queue-wide GQL evaluation combining anti-hub screening on **both `name` and `legal_name`** (blocking `Primo` / `Ds Waters Of America Inc`, `Propark Mobility` / `Propark America West LLC`, `Aeg Live LLC`, `Compass Group Usa Inc`, etc.), strict marginal overlap diversification, an explicit `$10,000` BEA-blindspot equity carve-out, runner-up contrast, 0.5×/2.0× counterfactual sensitivity, and unapplied corridor SBA-borrower detection.
6. `run_corridor_equity_audit` — Compares `All Corridor Baseline` vs. `Graph-Visible 2-Hop` vs. `Recommended Grantees` on tract poverty, no-vehicle rate, median income, and a **100%-summing** sector mix table.

---

## 2. Prerequisites & Data Pipeline Setup (Fresh GCP Project)

### A. Set Your Project & Enable Required APIs
```bash
export GOOGLE_CLOUD_PROJECT=$(gcloud config get-value project)

gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  aiplatform.googleapis.com \
  bigquery.googleapis.com \
  bigqueryreservation.googleapis.com \
  --project="${GOOGLE_CLOUD_PROJECT}"
```

### B. Load a San Francisco Corridor into BigQuery
The active deployment targets **Mission Street** (`174` businesses, `20` census tracts, `8` SBA loans, `35` two-hop suppliers), and the agent adapts automatically to any loaded SF corridor.

**Option 1 — Headless snapshot loader (recommended for speed):**
```bash
bash scripts/load.sh mission-street
# Other supported snapshots: central-market, chinatown, market-castro, north-beach, 24th-st, ...
```
`load.sh` automatically creates the required **BigQuery Enterprise-edition reservation (`a4i-graph`, 0 baseline slots, autoscaling to 50)** and assigns it to the project (required for `GRAPH_TABLE` / GQL queries).

**Option 2 — Interactive Colab Enterprise Notebook:**
Open `notebooks/c3_01_load_explore.ipynb`, set `CORRIDOR = "Mission Street"`, and run all cells top to bottom.

### C. Validate Tables & Create the Property Graph + Live Spatial Tract View
Run the checked-in SQL pipeline (in BigQuery Console or via `bq query`):

```bash
# 1. Create Property Graph a4i_econ.LocalEconomy + SF-scoped spatial tract view business_tracts_live
bq query --use_legacy_sql=false < sql/02_create_property_graph.sql

# 2. Verify 0 duplicate element keys, 0 orphan edges, 0 self-loops, 0 unmatched census tracts
bq query --use_legacy_sql=false < sql/01_validate_data.sql

# 3. Optional standalone GQL cascade & equity bias audits
bq query --use_legacy_sql=false < sql/03_cascade_queries.sql
bq query --use_legacy_sql=false < sql/04_equity_bias_audit.sql
```

> **Why `business_tracts_live`?** `bigquery-public-data.geo_census_tracts.us_census_tracts_national` uses 2010 tract boundaries, whereas 2020 ACS split several dense SF tracts. Spatial joining (`ST_CONTAINS`) scoped to SF County (`state_fips_code='06' AND county_fips_code='075'`) with `LPAD(geo_id, 11, '0')` against `censustract_2019_5yr` restores **100% demographic coverage (0 NULLs)**.

---

## 3. Environment Configuration

Copy `.env.example` to `main_street_advisor/.env` for local runs:

| Variable | Value | Notes |
|---|---|---|
| `GOOGLE_GENAI_USE_VERTEXAI` | `TRUE` | Routes ADK / `google-genai` calls through Vertex AI |
| `GOOGLE_CLOUD_PROJECT` | `qwiklabs-gcp-00-e1b96ca01f80` | GCP project hosting BigQuery & Vertex AI |
| `GOOGLE_CLOUD_LOCATION` | `global` | **Required for `gemini-4-neon`** (`us-central1` returns `404` for Gemini 4 models; Cloud Run service region remains `us-central1`) |
| `BQ_DATASET` | `a4i_econ` | Dataset containing `LocalEconomy` and corridor tables |
| `MODEL_NAME` | `gemini-4-neon` | Default Vertex AI Gemini model ID |
| `ENABLE_BIGQUERY_MCP` | `true` | Enables Google-managed BigQuery MCP (`bq_mcp_*`) |

---

## 4. Run & Test Locally

```bash
cd agent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Start the Executive Grant Officer Web UI + FastAPI/ADK server
.venv/bin/uvicorn server:app --host 0.0.0.0 --port 8080 --reload
```

Open `http://localhost:8080`:
- The dashboard loads the active corridor automatically, evaluates the 10-applicant queue, renders the **7-section printable Friday Grant Memo**, displays the interactive **1-hop / 2-hop SVG cascade graph**, and provides the **Ask Gemini 4 Neon Advisor** chat drawer.
- Click **Print / Export PDF** to print a clean meeting memo (`@media print` hides sidebar/drawer chrome).

### CLI Smoke Test (ADK Runner + BigQuery MCP)
```bash
cd agent
.venv/bin/python test_agent.py
```

*(Developer `adk web` interface remains available locally via `.venv/bin/adk web --port 8080 .`.)*

---

## 5. Deploy to Google Cloud Run

### One-Command Deploy
```bash
bash agent/deploy.sh
```

Under the hood, `deploy.sh` builds `agent/Dockerfile` via Cloud Build (excluding `.venv`, `.env`, and `test_agent.py` via `.gcloudignore`) and deploys to Cloud Run:

```bash
gcloud run deploy main-street-relief-advisor \
  --source ./agent \
  --project qwiklabs-gcp-00-e1b96ca01f80 \
  --region us-central1 \
  --min-instances 1 \
  --memory 1Gi \
  --allow-unauthenticated \
  --set-env-vars "GOOGLE_GENAI_USE_VERTEXAI=TRUE,GOOGLE_CLOUD_PROJECT=qwiklabs-gcp-00-e1b96ca01f80,GOOGLE_CLOUD_LOCATION=global,BQ_DATASET=a4i_econ,MODEL_NAME=gemini-4-neon,ENABLE_BIGQUERY_MCP=true"
```

### IAM & Service Account Requirements
The Cloud Run runtime service account authenticates via **Application Default Credentials (ADC)** for:
1. **BigQuery** (`roles/bigquery.jobUser` + `roles/bigquery.dataViewer` on `a4i_econ`, plus access to the `a4i-graph` Enterprise reservation).
2. **Vertex AI** (`roles/aiplatform.user` for `gemini-4-neon` on the `global` endpoint).
3. **Google-Managed BigQuery MCP** (`https://bigquery.googleapis.com/mcp`, authenticated using short-lived OAuth2 Bearer tokens refreshed from ADC with `X-Goog-User-Project`).

---

## 6. API Endpoints & Post-Deploy Verification

| Endpoint | Method | Description |
|---|---|---|
| `/` | `GET` | Executive Grant Officer Web UI (`static/index.html`) |
| `/api/health` | `GET` | Returns active `model`, `vertex_location`, `dataset`, `mcp_enabled` |
| `/api/corridor` | `GET` | Returns active corridor metadata and dynamic 10-applicant queue |
| `/api/search?q=...` | `GET` | Searches active corridor businesses to add custom applicants |
| `/api/evaluate` | `POST` | Runs full GQL cascade evaluation, grantee traces, equity audit, and anchor-closure traversal |
| `/api/chat` | `POST` | Stateful live ADK chat (`gemini-4-neon` + GQL tools + `bq_mcp_*`) returning tool-call traces + reply |

### Live Smoke Checks
```bash
# 1. Health & model verification
curl -sS https://main-street-relief-advisor-510970773296.us-central1.run.app/api/health

# 2. Active corridor & sample queue
curl -sS https://main-street-relief-advisor-510970773296.us-central1.run.app/api/corridor

# 3. Live Gemini 4 Neon + BigQuery MCP chat verification
curl -sS -X POST https://main-street-relief-advisor-510970773296.us-central1.run.app/api/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "Verify raw SBA 7(a) loans in a4i_econ.borrowed_from via BigQuery MCP."}'
```

### Switching Corridors Without Redeploying
Because `server.py`, `tools.py`, and `a4i_econ.business_tracts_live` read the active corridor dynamically from BigQuery, you can switch corridors at any time with zero Cloud Run redeployment:
```bash
bash scripts/load.sh <corridor-slug>
bq query --use_legacy_sql=false < sql/02_create_property_graph.sql
```
Refresh the browser at the Cloud Run URL and the entire UI, SVG cascade graph, equity audit, and Gemini 4 Neon advisor immediately switch to the newly loaded corridor.

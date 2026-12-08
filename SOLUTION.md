# Main Street Relief Grant Advisor — Challenge 3 Solution Overview

**Agents for Impact 2026 · Challenge 3: Community Economic Resilience & Micro-Grants**  
**Live Deployment:** https://main-street-relief-advisor-510970773296.us-central1.run.app  
**Primary Track:** Main Street Relief *(+ Bonus Anchor-Closure Footfall Risk)*  
**Active Corridor:** **Mission Street, San Francisco** *(174 real businesses · 20 census tracts · 8 SBA 7(a) loans · 35 two-hop suppliers)*

---

## 1. How We Tackled the Problem Statement

A city economic-development officer has **$50,000 in emergency micro-grant funds** and competing small-business applications on their desk. Ranking applicants by individual distress—or naively funding the highest-centrality node in a supply graph—produces defensible-looking lists that miss how a neighborhood economy actually holds itself up.

We built an **Executive Grant Officer Decision Workbench** powered by **Google ADK**, **Gemini 4 Neon**, **BigQuery Property Graphs (GQL)**, and **Google’s Managed BigQuery MCP Server** that turns a corridor and a budget into a **printable, meeting-ready Friday Grant Memo**.

### Key Design Decisions & Why We Made Them

| Challenge Question | Our Design Decision | Why It Matters |
|---|---|---|
| **Which corridor?** | **Mission Street, San Francisco** (174 businesses, 50 industries, 35 two-hop suppliers, **20 census tracts**) — while keeping the codebase 100% corridor-agnostic. | Mission Street spans the widest tract diversity (20 tracts, poverty ranging from 3.3% to 12.9%+) and exposes the sharpest BEA retail visibility bias (**24.7%** of corridor storefronts vs. **0.0%** of 2-hop supply cascades). |
| **How deep to traverse?** | **Default `{1,2}` hops** with deterministic strongest-shortest-path selection (`QUALIFY ROW_NUMBER() OVER (PARTITION BY seed_id, exposed_id ORDER BY hops ASC, multiplicative_exposure DESC)`). | At 3 hops on dense SF corridors, cascades saturate and attenuate to negligible shares (`~0.02³`). Deterministic 1–2 hop selection also eliminates `ANY SHORTEST` tie jitter across runs. |
| **How to avoid being a naive centrality calculator?** | **Anti-Hub Screening on BOTH DBA `name` AND corporate `legal_name`** (+ capital-intensive corporate NAICS4 codes). | On Mission Street, **`Primo` (`Ds Waters Of America Inc`, NAICS 3121, 57 exposed)** and **`Propark Mobility` (`Propark America West LLC`, NAICS 8129, 33 exposed)** are top graph hubs—yet a $10k micro-grant changes a billion-dollar corporation's survival odds by ~0%. Checking `legal_name` also catches conglomerate-owned venues (e.g., `Aeg Live LLC`, `Compass Group Usa Inc`). |
| **How to split $50,000 without double-paying?** | **Strict Marginal Overlap Diversification**: candidates with ≥60% Jaccard overlap or `0` newly covered downstream businesses are bypassed in favor of orthogonal independent suppliers. | Prevents burning 70% of the budget protecting the exact same downstream buyers twice, maximizing unique corridor protection (**98 unique downstream businesses** protected on Mission Street). |
| **How to handle BEA structural bias?** | **Dedicated $10,000 Equity Carve-Out** + 100%-summing Corridor Equity Audit (`Baseline` vs. `Graph-Visible 2-Hop` vs. `Recommended Grantees`). | BEA B2B tables cannot "see" consumer-facing retail (24.7% of Mission Street, 0.0% of 2-hop cascades). Reserving $10k for high-need leaf retail (`El Corazon Gallery Inc`, 12.9% poverty tract) shifts funded tract poverty to **8.3%** vs. the **6.9%** corridor average. |
| **How to treat footfall vs. supply edges?** | Separate edge semantics: `Supplies` drives forward B2B cascade scoring; `DrawsFootfall` drives leaf-retail equity triage AND a dedicated two-direction **Anchor-Closure GQL traversal** (`Employer -[:DrawsFootfall]-> Shop <-[:Supplies]- Supplier`). | A supplier may be substituted within weeks; a lost weekday lunch crowd hits immediately and propagates **backward** along `<-[:Supplies]-` to upstream suppliers that never sat near the office block. |
| **How to handle data quality & Notebook §11 traps?** | (1) Pre-graph uniqueness/orphan/self-loop validation (`sql/01_validate_data.sql`), (2) spatial join fix (`business_tracts_live`, 174/174 = 100% matched via `LPAD` + `ST_CONTAINS` on SF County 2010 tracts + ACS 2019), (3) duplicate-registration disclosure, and (4) sole-in-corridor substitutability caveat. | Caught duplicate Mission Street registrations (`Be Nice LLC` / `Mothership` / `Mothership Bar` sharing `3152 Mission St` and the same `$250k` SBA loan; `Sfwash` / `Sfwash.Com` at `3377 Mission St`) so cascade counts and SBA totals aren't silently inflated. |
| **What does a grant actually change?** | **Explicit Counterfactual Assumption + Sensitivity**: Base `+18 pp` 12-month survival lift per `$10k` (capped at `+50 pp`; 5% rate for corporate hubs), paired with interactive **0.5× Half-Lift (`+9 pp`)** and **2.0× Double-Lift (`+36 pp`)** controls. | No public dataset measures grant survival elasticity or rent arrears; stating the assumption explicitly and showing how the budget split shifts under half/double lift gives the officer an honest decision framework. |
| **Why a Custom Web UI instead of raw `adk web`?** | Shipped an **Executive Grant Officer Web UI** (`agent/server.py` + `agent/static/index.html`) with printable Friday Grant Memo CSS, a focused 1-hop/2-hop SVG traversal graph, and a live Gemini 4 Neon ADK chat drawer. | Our user is an internal SF OEWD grant officer preparing for a Friday meeting—not an AI developer debugging a raw chat log. A structured queue + focused single-cascade visual graph + print-to-PDF memo beats a chat transcript. |

---

## 2. Live Mission Street Results (Measured from BigQuery)

### Recommended $50,000 Allocation (0% Unallocated · 98 Unique Downstream Businesses Protected)

| Grantee (DBA / Legal Entity) | Street Address | NAICS | Track | Newly Covered | Tract Poverty | Grant (USD) |
|---|---|---|---:|---:|---:|---:|
| **Apex Barbershop Sf LLC** | 4802 Mission St | 8121 | Supply Cascade | 61 new | 4.3% | **$20,000** (40%) |
| **Esm Motors** *(Esm Motors Corp.)* | 3146 Mission St | 8111 | Supply Cascade | 33 new | 3.6% | **$12,000** (24%) |
| **Basanova Inc** | Mission St | 5415 | Supply Cascade | 4 new | 4.3% | **$8,000** (16%) |
| **El Corazon Gallery Inc** | Mission St | 4400 | Equity Carve-Out | Leaf (0 B2B) | 12.9% | **$10,000** (20%) |
| **Total** | | | | **98 unique** | **8.3% avg** | **$50,000 (100%)** |

- **Rejected Corporate Hubs**: `Primo` (`Ds Waters Of America Inc`, NAICS 3121, 57 exposed) & `Propark Mobility` (`Propark America West LLC`, NAICS 8129, 33 exposed).
- **SBA 7(a) Ground Truth (Verified Live via Google-Managed BigQuery MCP)**: 8 raw FOIA rows across 6 `business_id`s → deduplicated to **4 distinct legal entities** and **6 unique loans** totaling **$4,067,600** (`0` charge-offs). Unapplied SBA borrowers flagged: `Casa Lucaz #3` (`$3.37M`), `Orion Custom Framing` (`$250k`), and `Komaaj` (`$200k`).
- **Equity Audit Verdict**: Retail (NAICS 44–45) is **24.7%** of Mission Street (`174` businesses) but **0.0%** of businesses with a 2-hop supply cascade (`75` visible). Including the `$10,000` Equity Carve-Out restores **25.0%** retail representation in the funded portfolio and targets tracts with **8.3% average poverty** vs. the **6.9%** corridor baseline.

### Honest Data Provenance (Real vs. Modeled)
- **Measured / Real**: SF Registered Business Locations (PDDL), SBA 7(a) loan & charge-off history (FOIA), and ACS census-tract demographics (BigQuery public datasets).
- **Modeled**: Supply edges (BEA national I-O direct requirements allocated to co-located industry pairs) and footfall worker shares (Census LEHD workplace block job counts divided across nearby shops).
- **Unavailable in Public Data**: Per-business employment counts (we report *businesses exposed*, never invented job counts) and private commercial lease/rent arrears.

---

## 3. Architecture & Technology Stack

```mermaid
flowchart LR
    UI["Executive Grant Officer Web UI\n(HTML/CSS/SVG · Print-to-PDF · Chat Drawer)"]
    API["FastAPI + ADK Runner\n(Cloud Run · min-instances=1)"]
    LLM["Gemini 4 Neon\n(Vertex AI · global endpoint)"]
    MCP["Google-Managed BigQuery MCP\n(https://bigquery.googleapis.com/mcp)"]
    TOOLS["6 Custom Python Domain Tools\n(GQL Cascades · Anti-Hub · Overlap · Equity)"]
    BQ["BigQuery Property Graph\n(a4i_econ.LocalEconomy · Enterprise Reservation)"]

    UI -- "/api/corridor, /api/evaluate, /api/chat" --> API
    API --> LLM
    API --> TOOLS
    LLM --> TOOLS
    LLM -- "McpToolset + ADC Bearer Refresh" --> MCP
    TOOLS -- "GRAPH_TABLE GQL" --> BQ
    MCP -- "Read-Only SQL (SBA FOIA Verification)" --> BQ
```

### Core Technologies Used
- **Agent Framework**: **Google ADK** (`google-adk>=1.0.0`, `LlmAgent`, `Runner`, `InMemorySessionService`, `McpToolset`).
- **Reasoning Model**: **Gemini 4 Neon** (`gemini-4-neon` via Vertex AI `global` endpoint, `GOOGLE_GENAI_USE_VERTEXAI=TRUE`).
- **Required Differentiator**: **BigQuery Property Graphs + GQL** (`a4i_econ.LocalEconomy`, running on an Enterprise-edition autoscaling reservation `a4i-graph`, 0 baseline / 50 max slots):
  - Forward multi-hop supply traversal: `MATCH p = (seed:Business)-[e:Supplies]->{1,2}(exposed:Business)`
  - Two-direction anchor-closure traversal: `MATCH (emp:Employer)-[f:DrawsFootfall]->(shop:Business)<-[s:Supplies]-(supplier:Business)`
- **Managed MCP Server**: **Google Cloud BigQuery MCP** (`https://bigquery.googleapis.com/mcp`) consumed via ADK `StreamableHTTPConnectionParams` with dynamic OAuth2 ADC refresh (`agent/main_street_advisor/bq_mcp.py`).
- **Custom Domain Tools** (`agent/main_street_advisor/tools.py`):
  1. `get_sample_applicant_queue`
  2. `search_corridor_businesses`
  3. `trace_supply_cascade`
  4. `trace_anchor_footfall_cascade`
  5. `evaluate_applicant_queue`
  6. `run_corridor_equity_audit`
- **Web UI & API**: **FastAPI** + **Uvicorn** (`agent/server.py`) serving a zero-build single-page **Executive Grant Officer Dashboard** (`agent/static/index.html`) with interactive SVG cascade graphs, sensitivity controls, dark/light mode, `@media print` Friday Grant Memo PDF export, and a live Gemini 4 Neon ADK chat drawer with tool-call trace badges.
- **Deployment**: **Google Cloud Run** (`us-central1`, containerized via `agent/Dockerfile`, `--min-instances=1` to eliminate demo cold starts, `--memory=1Gi`).

---

## 4. Repository Structure

```text
├── SOLUTION.md                        # End-to-end problem approach, results, & architecture (this file)
├── sql/
│   ├── 01_validate_data.sql           # Key uniqueness, orphan edges, self-loops, duplicates, tract coverage
│   ├── 02_create_property_graph.sql   # CREATE PROPERTY GRAPH LocalEconomy + business_tracts_live view
│   ├── 03_cascade_queries.sql         # Forward supply GQL, Notebook §13 NEXT/FILTER, Anchor-Closure GQL
│   └── 04_equity_bias_audit.sql       # Corridor baseline vs. 2-hop visible vs. Top 20 equity/sector audit
├── agent/
│   ├── README.md                      # Detailed deployment, local dev, & API reference
│   ├── server.py                      # FastAPI server hosting UI endpoints + live ADK Runner (/api/chat)
│   ├── static/index.html              # Executive Grant Officer Web UI & printable Friday Grant Memo
│   ├── main_street_advisor/
│   │   ├── agent.py                   # ADK LlmAgent (gemini-4-neon) + system instructions
│   │   ├── tools.py                   # 6 GQL & grant-judgment domain tools
│   │   └── bq_mcp.py                  # Google-managed BigQuery MCP toolset with ADC token refresh
│   ├── test_agent.py                  # End-to-end CLI smoke test for ADK Runner + MCP + Grant Memo
│   ├── Dockerfile                     # Python 3.12 container running Uvicorn + FastAPI/ADK
│   ├── deploy.sh                      # One-command Cloud Run deployment script
│   └── requirements.txt               # Python dependencies
├── scripts/load.sh                    # Headless corridor snapshot loader + Enterprise reservation setup
└── notebooks/c3_01_load_explore.ipynb # Interactive Colab Enterprise data pipeline & exploration notebook
```

---

## 5. Quick Deployment & Verification Guide

See [agent/README.md](agent/README.md) for the complete step-by-step deployment runbook. At a glance:

```bash
# 1. Load Mission Street into BigQuery (creates Enterprise reservation `a4i-graph` + tables)
bash scripts/load.sh mission-street

# 2. Validate tables & create Property Graph + spatial tract view
bq query --use_legacy_sql=false < sql/02_create_property_graph.sql
bq query --use_legacy_sql=false < sql/01_validate_data.sql

# 3. Deploy to Google Cloud Run (min-instances=1, gemini-4-neon on global endpoint)
bash agent/deploy.sh

# 4. Verify live endpoints
curl -sS https://main-street-relief-advisor-510970773296.us-central1.run.app/api/health
curl -sS https://main-street-relief-advisor-510970773296.us-central1.run.app/api/corridor
```

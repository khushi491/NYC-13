# NYC-13 Main Street Relief Grant Advisor — Test Suite Guide

This guide describes how to run and interpret the automated validation test suite for the **Main Street Relief Grant Advisor** agent application.

---

## 1. Overview of the Test Suite

The test suite is located at [`agent/validate_agent.py`](agent/validate_agent.py). It provides comprehensive test coverage across every layer of the agent application:

| Test Group | Scope / Layer | Tests |
|---|---|:---:|
| `TestProjectStructureAndConfig` | File existence, Dockerfile env/entrypoint, `.env.example`, and SQL schema alignment (`02_create_property_graph.sql`) | 3 |
| `TestAgentDefinitionAndSystemInstruction` | ADK `root_agent` metadata, `ENABLE_BIGQUERY_MCP` toggling, `FunctionTool` schema declarations, and system prompt non-negotiable rules + Grant Memo sections | 4 |
| `TestBigQueryMcpIntegration` | Google-managed BigQuery MCP connection params (`McpToolset`), read-only tool filtering, dynamic ADC token generation, caching, and expiry refresh | 2 |
| `TestPureHelpersAndGrantLeverage` | Name normalization, DBA/NAICS anti-hub screening, hidden corporate parent screening (`legal_name`), active corridor metadata, and duplicate hygiene | 7 |
| `TestSearchCorridorBusinesses` | Query parameterization, limit clamping (`[1, 30]`), and grant leverage classification | 1 |
| `TestTraceSupplyCascade` | Deterministic depth-2 vs. depth-3 `ANY SHORTEST` GQL queries, downstream duplicate registration deduplication, sole-supplier caveats, SBA loan surfacing, and leaf-node warnings | 3 |
| `TestTraceAnchorFootfallCascade` | Two-direction GQL traversal (`DrawsFootfall` forward → `<-[:Supplies]-` backward), query clamping, and independent-first upstream supplier ranking | 1 |
| `TestEvaluateApplicantQueue` | Full 100% budget allocation, anti-hub exclusion, pairwise Jaccard cascade overlap warnings, high-overlap skipping, $10k BEA-blindspot equity carve-out, zero new exposure skipping, proof that footfall does not alter B2B supply-cascade scores, and counterfactual sensitivity | 5 |
| `TestRunCorridorEquityAudit` | 3-cohort comparison, 100%-summing industry composition across 6 sectors, and BEA retail structural bias quantification | 1 |
| `TestGetSampleApplicantQueue` | Dynamic 10-applicant balanced queue selection across 5 archetypes, legal_name entity deduplication, while keeping a 3rd SBA borrower unapplied | 2 |
| `TestServerEndpoints` | FastAPI Grant Officer UI server endpoints (`/`, `/api/health`, `/api/corridor`, `/api/search`, `/api/evaluate`, `/api/chat`), static HTML delivery, and error handling | 6 |
| `TestAdkRunnerEndToEnd` | Multi-turn ADK `Runner` + `InMemorySessionService` execution with a scripted LLM driving real tool calling to generate a complete 7-section Grant Memo | 1 |
| `TestLiveCloudValidation` *(Optional with `--live`)* | Live execution of all 6 tools, BigQuery datasets, and ADC OAuth2 token refresh | 1 |
| **Total** | | **37 tests** (36 offline + 1 live) |

---

## 2. Prerequisites

- **Python**: Version 3.10, 3.11, or 3.12 (Python 3.12 recommended).
- **Package Manager**: [`uv`](https://docs.astral.sh/uv/) (recommended for speed) or standard `python3 -m venv` + `pip`.
- **Google Cloud SDK** *(optional, only for `--live` mode)*: `gcloud auth application-default login`.

---

## 3. Environment Setup

### Option A: Using `uv` (Recommended)

From the project root:

```bash
# Create virtual environment in agent directory
uv venv agent/.venv --python 3.12

# Install agent dependencies
uv pip install --python agent/.venv/bin/python -r agent/requirements.txt
```

### Option B: Using standard `venv` and `pip`

```bash
# Create virtual environment
python3 -m venv agent/.venv

# Activate environment
source agent/.venv/bin/activate

# Install dependencies
pip install -r agent/requirements.txt
```

---

## 4. Running the Tests

### 4.1. Standard Offline Test Suite (Fast, No GCP Credentials Required)

Runs all 28 unit, integration, and ADK Runner tests using mocked deterministic BigQuery responses and a scripted LLM stub:

```bash
# From repository root
agent/.venv/bin/python agent/validate_agent.py -v

# Or from inside the agent/ directory
cd agent
.venv/bin/python validate_agent.py -v
```

Expected output:
```text
test_env_example_and_dockerfile_configuration (__main__.TestProjectStructureAndConfig...) ... ok
test_property_graph_sql_matches_agent_expectations (__main__.TestProjectStructureAndConfig...) ... ok
test_required_files_exist (__main__.TestProjectStructureAndConfig...) ... ok
test_custom_tools_wrap_cleanly_in_adk_function_tool (__main__.TestAgentDefinitionAndSystemInstruction...) ... ok
test_root_agent_exports_and_metadata (__main__.TestAgentDefinitionAndSystemInstruction...) ... ok
test_system_instruction_contains_required_rules_and_memo_sections (__main__.TestAgentDefinitionAndSystemInstruction...) ... ok
test_tools_registration_with_and_without_mcp (__main__.TestAgentDefinitionAndSystemInstruction...) ... ok
test_create_bigquery_mcp_toolset_settings (__main__.TestBigQueryMcpIntegration...) ... ok
test_get_adc_headers_fetches_caches_and_refreshes_token (__main__.TestBigQueryMcpIntegration...) ... ok
test_active_corridor_meta_normal_and_empty_fallback (__main__.TestPureHelpersAndGrantLeverage...) ... ok
test_assess_grant_leverage_dba_corporate_patterns (__main__.TestPureHelpersAndGrantLeverage...) ... ok
test_assess_grant_leverage_enterprise_naics4 (__main__.TestPureHelpersAndGrantLeverage...) ... ok
test_assess_grant_leverage_hidden_legal_name_parent (__main__.TestPureHelpersAndGrantLeverage...) ... ok
test_assess_grant_leverage_independent_main_street (__main__.TestPureHelpersAndGrantLeverage...) ... ok
test_corridor_duplicate_summary (__main__.TestPureHelpersAndGrantLeverage...) ... ok
test_norm_biz_name (__main__.TestPureHelpersAndGrantLeverage...) ... ok
test_search_clamps_limit_uses_params_and_tags_leverage (__main__.TestSearchCorridorBusinesses...) ... ok
test_depth2_dedup_sole_supplier_caveat_and_downstream_sba (__main__.TestTraceSupplyCascade...) ... ok
test_depth3_uses_any_shortest_and_leaf_triggers_warning (__main__.TestTraceSupplyCascade...) ... ok
test_missing_business_id_returns_error (__main__.TestTraceSupplyCascade...) ... ok
test_anchor_cascade_two_direction_gql_and_independent_ranking (__main__.TestTraceAnchorFootfallCascade...) ... ok
test_empty_and_not_found_business_ids (__main__.TestEvaluateApplicantQueue...) ... ok
test_footfall_does_not_affect_supply_cascade_score (__main__.TestEvaluateApplicantQueue...) ... ok
test_full_budget_allocation_overlap_skip_antihub_and_carveout (__main__.TestEvaluateApplicantQueue...) ... ok
test_no_carveout_and_budget_lift_clamping (__main__.TestEvaluateApplicantQueue...) ... ok
test_equity_audit_cohorts_and_structural_bias_verdict (__main__.TestRunCorridorEquityAudit...) ... ok
test_sample_queue_deduplicates_same_legal_name (__main__.TestGetSampleApplicantQueue...) ... ok
test_sample_queue_selects_10_diverse_applicants (__main__.TestGetSampleApplicantQueue...) ... ok
test_server_chat_endpoint (__main__.TestServerEndpoints...) ... ok
test_server_corridor_queue (__main__.TestServerEndpoints...) ... ok
test_server_evaluate_endpoint_success_and_error (__main__.TestServerEndpoints...) ... ok
test_server_health_metadata (__main__.TestServerEndpoints...) ... ok
test_server_index_serves_html (__main__.TestServerEndpoints...) ... ok
test_server_search_endpoint (__main__.TestServerEndpoints...) ... ok
test_runner_executes_tools_and_returns_7_section_memo (__main__.TestAdkRunnerEndToEnd...) ... ok

----------------------------------------------------------------------
Ran 36 tests in 0.060s

OK
```

### 4.2. Running a Specific Test Class or Method

You can target specific test classes or individual methods via standard `unittest` syntax:

```bash
# Run only portfolio evaluation tests
agent/.venv/bin/python -m unittest agent/validate_agent.py -k TestEvaluateApplicantQueue -v

# Run only the end-to-end ADK Runner loop test
agent/.venv/bin/python -m unittest agent/validate_agent.py -k TestAdkRunnerEndToEnd -v

# Run anti-hub screening tests
agent/.venv/bin/python -m unittest agent/validate_agent.py -k assess_grant_leverage -v
```

### 4.3. Live Cloud Validation (`--live`)

When connected to Google Cloud with valid Application Default Credentials and deployed BigQuery tables (`a4i_econ`):

```bash
# 1. Authenticate ADC if not already authenticated on this machine
gcloud auth application-default login

# 2. Run suite including live GCP BigQuery + Vertex AI tests
agent/.venv/bin/python agent/validate_agent.py --live -v
```

> **Note**: If ADC credentials are not configured on the host machine, `TestLiveCloudValidation` will cleanly report `skipped` with the exact authentication steps rather than failing, allowing the 28 offline tests to complete normally:
> ```text
> setUpClass (__main__.TestLiveCloudValidation) ... skipped "Google Cloud Application Default Credentials (ADC) not found... To run live cloud validation, authenticate first using: 'gcloud auth application-default login' or set GOOGLE_APPLICATION_CREDENTIALS."
> Ran 28 tests in 2.981s
> OK (skipped=1)
> ```

### 4.4. End-to-End Live Agent Smoke Test (`test_agent.py`)

To run the live interactive agent smoke test with Vertex AI and Google Cloud:

```bash
cd agent
.venv/bin/python test_agent.py
```

This runs a full simulated grant officer session:
1. Queries the sample applicant queue
2. Traverses 1-hop and 2-hop GQL paths
3. Verifies SBA 7(a) records via BigQuery MCP
4. Rejects corporate/conglomerate hubs
5. Performs the corridor equity audit
6. Outputs the complete Friday Grant Memo

---

## 5. Non-Negotiable Scoring & Policy Rules Validated

The test suite programmatically enforces key domain constraints:

1. **Anti-Hub Screening**: Screen both DBA `name` and corporate `legal_name` (e.g., catching `Waymo` as well as storefronts owned by `Aeg Live LLC` or `Compass Group Usa Inc`).
2. **Deterministic Weighting**: Enforce strongest-shortest-path selection for 1-hop and 2-hop GQL paths.
3. **Strict Overlap Diversification**: High Jaccard overlap (>60%) between applicants triggers marginal de-duplication and skips redundant candidates in favor of orthogonal suppliers.
4. **Footfall Independence**: Assert that `allocated_footfall_workers` does **NOT** alter B2B supply-cascade scores (it is reserved for leaf-retail triage and anchor-closure risk).
5. **Full Budget Allocation**: Ensure $50,000 is 100% allocated with 0 unallocated dollars, including an explicit $10,000 equity carve-out for high-need BEA-invisible retail.
6. **Sector Mix Sums to 100%**: The corridor equity audit must calculate 6 sector percentages that sum to 100% and explicitly contrast retail baseline (12.9%) vs. graph visibility (0.0%).
7. **Grant Memo Completeness**: Ensure all 7 required sections are generated in the final response.

---

## 6. Continuous Integration (CI) Example

To run this test suite in a GitHub Actions workflow:

```yaml
name: Agent Validation Suite

on:
  push:
    branches: [ main ]
  pull_request:
    branches: [ main ]

jobs:
  validate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      
      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"
          
      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip
          pip install -r agent/requirements.txt
          
      - name: Run offline validation suite
        run: |
          python agent/validate_agent.py -v
```

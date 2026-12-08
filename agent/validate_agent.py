#!/usr/bin/env python3
"""Comprehensive validation test suite for the NYC-13 Main Street Relief Grant Advisor.

Validates every layer of the ADK agent application:
  1. Project structure, deployment config, and SQL/GQL schema alignment
  2. ADK LlmAgent configuration, tool schemas, and system instruction guardrails
  3. Google-managed BigQuery MCP toolset configuration & ADC header refresh
  4. Pure domain helpers (name normalization, anti-hub legal_name/DBA/NAICS screening)
  5. All 6 custom Python BigQuery/GQL tools (with realistic mocked BigQuery responses)
  6. End-to-end ADK Runner + InMemorySessionService multi-turn tool-calling execution
  7. FastAPI Executive Grant Officer server & REST API endpoints (/api/health, /api/corridor, /api/search, /api/evaluate, /api/chat)
  8. Optional live Google Cloud validation (--live) against BigQuery, MCP, and Vertex AI

Usage:
  Offline / unit + integration validation (no GCP credentials required):
    .venv/bin/python validate_agent.py
    .venv/bin/python validate_agent.py -v

  Live cloud validation (requires GCP ADC + deployed BigQuery dataset/graph):
    .venv/bin/python validate_agent.py --live -v
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import math
import os
import sys
import unittest
from pathlib import Path
from typing import Any, AsyncGenerator
from unittest.mock import MagicMock, patch

# Ensure `main_street_advisor` is importable regardless of current working directory
AGENT_DIR = Path(__file__).resolve().parent
REPO_ROOT = AGENT_DIR.parent
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from google.adk.agents import LlmAgent  # noqa: E402
from google.adk.models.base_llm import BaseLlm  # noqa: E402
from google.adk.models.llm_response import LlmResponse  # noqa: E402
from google.adk.runners import Runner  # noqa: E402
from google.adk.sessions import InMemorySessionService  # noqa: E402
from google.adk.tools.function_tool import FunctionTool  # noqa: E402
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset  # noqa: E402
from google.genai import types  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import main_street_advisor  # noqa: E402
from main_street_advisor import agent as agent_module  # noqa: E402
from main_street_advisor import bq_mcp, tools  # noqa: E402
import server  # noqa: E402


# ---------------------------------------------------------------------------
# Mock BigQuery infrastructure
# ---------------------------------------------------------------------------


class _FakeQueryJob:
    def __init__(self, rows: list[dict[str, Any]]):
        self._rows = rows

    def result(self) -> list[dict[str, Any]]:
        return self._rows


class _RoutingBigQueryClient:
    """Deterministic fake BigQuery client that records SQL/params and routes results."""

    def __init__(self, router):
        self._router = router
        self.calls: list[tuple[str, Any]] = []

    def query(self, sql: str, job_config: Any = None) -> _FakeQueryJob:
        self.calls.append((sql, job_config))
        rows = self._router(sql, job_config)
        return _FakeQueryJob(rows)


def _extract_query_params(job_config: Any) -> dict[str, Any]:
    """Extract BigQuery ScalarQueryParameter / ArrayQueryParameter values into a dict."""
    if job_config is None:
        return {}
    params: dict[str, Any] = {}
    for p in getattr(job_config, "query_parameters", None) or []:
        if hasattr(p, "value"):
            params[p.name] = p.value
        elif hasattr(p, "values"):
            params[p.name] = list(p.values)
    return params


# ---------------------------------------------------------------------------
# 1. Project Structure, Config & SQL/GQL Schema Alignment
# ---------------------------------------------------------------------------


class TestProjectStructureAndConfig(unittest.TestCase):
    """Verify required files, deployment config, and SQL/GQL contract alignment."""

    def test_required_files_exist(self) -> None:
        required_paths = [
            AGENT_DIR / "requirements.txt",
            AGENT_DIR / "Dockerfile",
            AGENT_DIR / ".env.example",
            AGENT_DIR / "deploy.sh",
            AGENT_DIR / "test_agent.py",
            AGENT_DIR / "server.py",
            AGENT_DIR / "static" / "index.html",
            AGENT_DIR / "main_street_advisor" / "__init__.py",
            AGENT_DIR / "main_street_advisor" / "agent.py",
            AGENT_DIR / "main_street_advisor" / "bq_mcp.py",
            AGENT_DIR / "main_street_advisor" / "tools.py",
            REPO_ROOT / "sql" / "01_validate_data.sql",
            REPO_ROOT / "sql" / "02_create_property_graph.sql",
            REPO_ROOT / "sql" / "03_cascade_queries.sql",
            REPO_ROOT / "sql" / "04_equity_bias_audit.sql",
        ]
        for path in required_paths:
            self.assertTrue(path.exists(), f"Missing required file: {path}")

    def test_property_graph_sql_matches_agent_expectations(self) -> None:
        sql_text = (REPO_ROOT / "sql" / "02_create_property_graph.sql").read_text(
            encoding="utf-8"
        )
        for expected_token in [
            "CREATE OR REPLACE PROPERTY GRAPH a4i_econ.LocalEconomy",
            "LABEL Business",
            "LABEL Employer",
            "LABEL Supplies",
            "LABEL DrawsFootfall",
            "business_tracts_live",
            "ST_CONTAINS",
        ]:
            self.assertIn(expected_token, sql_text)

    def test_env_example_and_dockerfile_configuration(self) -> None:
        env_text = (AGENT_DIR / ".env.example").read_text(encoding="utf-8")
        docker_text = (AGENT_DIR / "Dockerfile").read_text(encoding="utf-8")

        # Parse key-value definitions from .env.example
        env_vars: dict[str, str] = {}
        for line in env_text.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env_vars[k.strip()] = v.strip()

        required_keys = [
            "GOOGLE_GENAI_USE_VERTEXAI",
            "GOOGLE_CLOUD_LOCATION",
            "BQ_DATASET",
            "MODEL_NAME",
            "ENABLE_BIGQUERY_MCP",
        ]
        for key in required_keys:
            self.assertIn(key, env_vars, f"Missing {key} in .env.example")
            self.assertTrue(env_vars[key], f"{key} has empty value in .env.example")
            self.assertIn(f"ENV {key}=", docker_text, f"Missing ENV {key} in Dockerfile")

        self.assertIn("uvicorn server:app", docker_text)
        self.assertIn("COPY server.py", docker_text)
        self.assertIn("COPY static", docker_text)


# ---------------------------------------------------------------------------
# 2. ADK Agent Definition, Tool Schemas & System Instruction Guardrails
# ---------------------------------------------------------------------------


class TestAgentDefinitionAndSystemInstruction(unittest.TestCase):
    """Validate ADK root_agent wiring, tool schemas, and prompt guardrails."""

    EXPECTED_CUSTOM_TOOLS = {
        "get_sample_applicant_queue",
        "search_corridor_businesses",
        "trace_supply_cascade",
        "trace_anchor_footfall_cascade",
        "evaluate_applicant_queue",
        "run_corridor_equity_audit",
    }

    def test_root_agent_exports_and_metadata(self) -> None:
        self.assertIs(main_street_advisor.root_agent, agent_module.root_agent)
        self.assertIsInstance(agent_module.root_agent, LlmAgent)
        self.assertEqual(agent_module.root_agent.name, "main_street_advisor")
        self.assertTrue(agent_module.root_agent.description)

    def test_tools_registration_with_and_without_mcp(self) -> None:
        orig_flag = os.environ.get("ENABLE_BIGQUERY_MCP")
        try:
            os.environ["ENABLE_BIGQUERY_MCP"] = "true"
            importlib.reload(agent_module)
            fn_names = {
                t.__name__ for t in agent_module.root_agent.tools if callable(t)
            }
            mcp_tools = [
                t for t in agent_module.root_agent.tools if isinstance(t, McpToolset)
            ]
            self.assertEqual(fn_names, self.EXPECTED_CUSTOM_TOOLS)
            self.assertEqual(len(mcp_tools), 1)

            os.environ["ENABLE_BIGQUERY_MCP"] = "false"
            importlib.reload(agent_module)
            fn_names_no_mcp = {
                t.__name__ for t in agent_module.root_agent.tools if callable(t)
            }
            mcp_tools_disabled = [
                t for t in agent_module.root_agent.tools if isinstance(t, McpToolset)
            ]
            self.assertEqual(fn_names_no_mcp, self.EXPECTED_CUSTOM_TOOLS)
            self.assertEqual(len(mcp_tools_disabled), 0)
        finally:
            if orig_flag is None:
                os.environ.pop("ENABLE_BIGQUERY_MCP", None)
            else:
                os.environ["ENABLE_BIGQUERY_MCP"] = orig_flag
            importlib.reload(agent_module)

    def test_custom_tools_wrap_cleanly_in_adk_function_tool(self) -> None:
        for fn in [
            tools.get_sample_applicant_queue,
            tools.search_corridor_businesses,
            tools.trace_supply_cascade,
            tools.trace_anchor_footfall_cascade,
            tools.evaluate_applicant_queue,
            tools.run_corridor_equity_audit,
        ]:
            self.assertTrue(inspect.getdoc(fn), f"{fn.__name__} missing docstring")
            ft = FunctionTool(fn)
            decl = ft._get_declaration()
            self.assertIsNotNone(decl, f"ADK declaration failed for {fn.__name__}")
            self.assertEqual(decl.name, fn.__name__)

    def test_system_instruction_contains_required_rules_and_memo_sections(self) -> None:
        inst = agent_module.SYSTEM_INSTRUCTION
        required_phrases = [
            # All 6 custom tools + BigQuery MCP
            "get_sample_applicant_queue",
            "search_corridor_businesses",
            "evaluate_applicant_queue",
            "trace_supply_cascade",
            "trace_anchor_footfall_cascade",
            "run_corridor_equity_audit",
            "bq_mcp_execute_sql",
            # Non-negotiable judgment guardrails
            "legal_name",
            "allocated_footfall_workers",
            "Notebook §11",
            "BEA",
            "100% of the budget",
            # All 7 required Grant Memo sections
            "Recommended Allocation",
            "Cascade Protected (Named)",
            "Actual Graph Traversal Shown",
            "Why These & Not the Runner-Up",
            "Counterfactual Assumption & Sensitivity",
            "Honest Evidence, Limitations & Unapplied Dependencies",
            "Neighborhood Demographics & Equity Audit",
        ]
        for phrase in required_phrases:
            self.assertIn(phrase, inst, f"SYSTEM_INSTRUCTION missing: {phrase}")


# ---------------------------------------------------------------------------
# 3. Google-Managed BigQuery MCP Integration
# ---------------------------------------------------------------------------


class TestBigQueryMcpIntegration(unittest.TestCase):
    """Validate BigQuery MCP toolset setup and dynamic ADC token refresh."""

    def test_create_bigquery_mcp_toolset_settings(self) -> None:
        toolset = bq_mcp.create_bigquery_mcp_toolset()
        self.assertIsInstance(toolset, McpToolset)
        self.assertEqual(toolset._connection_params.url, "https://bigquery.googleapis.com/mcp")
        self.assertEqual(toolset._connection_params.timeout, 30.0)
        self.assertEqual(toolset.tool_name_prefix, "bq_mcp_")
        self.assertEqual(
            set(toolset.tool_filter),
            {"list_dataset_ids", "list_table_ids", "get_table_info", "execute_sql"},
        )
        self.assertIs(toolset._header_provider, bq_mcp._get_adc_headers)

    def test_get_adc_headers_fetches_caches_and_refreshes_token(self) -> None:
        fake_creds = MagicMock()
        fake_creds.valid = False
        fake_creds.expired = True
        fake_creds.token = "tok-initial"

        def _refresh(_req: Any) -> None:
            fake_creds.valid = True
            fake_creds.expired = False
            fake_creds.token = "tok-refreshed"

        fake_creds.refresh.side_effect = _refresh

        with patch.object(bq_mcp, "_CREDENTIALS", None), patch.object(
            bq_mcp.google.auth, "default", return_value=(fake_creds, "proj-1")
        ) as mock_default, patch.dict(
            os.environ, {"GOOGLE_CLOUD_PROJECT": "test-gcp-project"}
        ):
            headers1 = bq_mcp._get_adc_headers()
            self.assertEqual(headers1["Authorization"], "Bearer tok-refreshed")
            self.assertEqual(headers1["X-Goog-User-Project"], "test-gcp-project")
            mock_default.assert_called_once()
            self.assertEqual(fake_creds.refresh.call_count, 1)

            # Second call with valid token should reuse cached credentials without refresh
            headers2 = bq_mcp._get_adc_headers()
            self.assertEqual(headers2["Authorization"], "Bearer tok-refreshed")
            self.assertEqual(mock_default.call_count, 1)
            self.assertEqual(fake_creds.refresh.call_count, 1)

            # Simulate expiry -> must trigger refresh
            fake_creds.expired = True
            headers3 = bq_mcp._get_adc_headers()
            self.assertEqual(headers3["Authorization"], "Bearer tok-refreshed")
            self.assertEqual(fake_creds.refresh.call_count, 2)


# ---------------------------------------------------------------------------
# 4. Pure Helpers & Anti-Hub Grant Leverage Screening
# ---------------------------------------------------------------------------


class TestPureHelpersAndGrantLeverage(unittest.TestCase):
    """Validate normalization, anti-hub screening, and metadata helpers."""

    def test_norm_biz_name(self) -> None:
        self.assertEqual(tools._norm_biz_name("Mo'z Cafe, Inc.!"), "moz cafe inc")
        self.assertEqual(tools._norm_biz_name("  Soma Park Inn  "), "soma park inn")
        self.assertEqual(tools._norm_biz_name(""), "")
        self.assertEqual(tools._norm_biz_name(None), "")  # type: ignore[arg-type]

    def test_assess_grant_leverage_dba_corporate_patterns(self) -> None:
        for name in [
            "Waymo LLC",
            "Starbucks Coffee #123",
            "Impark Garage",
            "WeWork Market",
            "DS Waters",
            "Primo Water",
        ]:
            res = tools._assess_grant_leverage(name, "7225", "")
            self.assertEqual(res["eligibility_tier"], "enterprise_or_chain_hub", name)
            self.assertEqual(res["grant_leverage_multiplier"], 0.05)
            self.assertIn("ANTI-HUB WARNING", res["flag"])

    def test_assess_grant_leverage_hidden_legal_name_parent(self) -> None:
        warfield = tools._assess_grant_leverage("The Warfield Theater", "7111", "Aeg Live LLC")
        self.assertEqual(warfield["eligibility_tier"], "enterprise_or_chain_hub")
        self.assertIn("Aeg Live LLC", warfield["flag"])
        self.assertIn("corporate/chain parent", warfield["flag"])

        canteen = tools._assess_grant_leverage("Canteen", "7223", "Compass Group Usa Inc")
        self.assertEqual(canteen["eligibility_tier"], "enterprise_or_chain_hub")
        self.assertIn("Compass Group Usa Inc", canteen["flag"])

    def test_assess_grant_leverage_enterprise_naics4(self) -> None:
        for code in ["5182", "3361", "3342", "5112", "3254"]:
            res = tools._assess_grant_leverage("Local Quiet Labs", code, "Local Quiet Labs Inc")
            self.assertEqual(res["eligibility_tier"], "enterprise_or_chain_hub", code)
            self.assertIn(f"NAICS {code}", res["flag"])

    def test_assess_grant_leverage_independent_main_street(self) -> None:
        res = tools._assess_grant_leverage("Bayside Roasters", "3119", "Bayside Roasters LLC")
        self.assertEqual(res["eligibility_tier"], "independent_main_street")
        self.assertEqual(res["grant_leverage_multiplier"], 1.0)
        self.assertIn("Eligible independent/local Main Street", res["flag"])

    def test_active_corridor_meta_normal_and_empty_fallback(self) -> None:
        normal_client = _RoutingBigQueryClient(
            lambda _sql, _cfg: [
                {"corridor": "Central Market", "total_businesses": 233, "avg_poverty_pct": 22.4}
            ]
        )
        with patch.object(tools, "_client", return_value=normal_client):
            meta = tools._active_corridor_meta()
            self.assertEqual(meta["corridor"], "Central Market")
            self.assertEqual(meta["total_businesses"], 233)
            self.assertEqual(meta["avg_poverty_pct"], 22.4)

        empty_client = _RoutingBigQueryClient(lambda _sql, _cfg: [])
        with patch.object(tools, "_client", return_value=empty_client):
            meta_empty = tools._active_corridor_meta()
            self.assertEqual(meta_empty["corridor"], "San Francisco Corridor")
            self.assertEqual(meta_empty["total_businesses"], 0)
            self.assertEqual(meta_empty["avg_poverty_pct"], 15.0)

    def test_corridor_duplicate_summary(self) -> None:
        dup_client = _RoutingBigQueryClient(
            lambda _sql, _cfg: [
                {"grp_key": "soma park inn", "sample_name": "Soma Park Inn", "registration_count": 3, "match_type": "same_name"},
                {"grp_key": "mint cafe", "sample_name": "Mint Cafe", "registration_count": 2, "match_type": "same_name"},
                {"grp_key": "spi llc|101 6th st", "sample_name": "Soma Park Hotel / Soma Park Inn", "registration_count": 2, "match_type": "same_legal_and_address"},
            ]
        )
        with patch.object(tools, "_client", return_value=dup_client):
            summary = tools._corridor_duplicate_summary()
            self.assertEqual(summary["duplicate_name_groups"], 2)
            self.assertEqual(summary["extra_duplicate_rows"], 3)
            self.assertEqual(summary["duplicate_legal_entity_groups"], 1)
            self.assertEqual(summary["extra_legal_entity_rows"], 1)
            self.assertIn("Soma Park Inn (3 registrations)", summary["examples"])
            self.assertIn("Notebook §11", summary["note"])

        clean_client = _RoutingBigQueryClient(lambda _sql, _cfg: [])
        with patch.object(tools, "_client", return_value=clean_client):
            clean = tools._corridor_duplicate_summary()
            self.assertEqual(clean["duplicate_name_groups"], 0)
            self.assertEqual(clean["extra_duplicate_rows"], 0)
            self.assertEqual(clean["duplicate_legal_entity_groups"], 0)
            self.assertEqual(clean["extra_legal_entity_rows"], 0)
            self.assertIn("0 duplicate", clean["note"])


# ---------------------------------------------------------------------------
# 5. Tool 1: search_corridor_businesses
# ---------------------------------------------------------------------------


class TestSearchCorridorBusinesses(unittest.TestCase):
    """Validate search_corridor_businesses filtering, clamping, and leverage tagging."""

    def test_search_clamps_limit_uses_params_and_tags_leverage(self) -> None:
        def router(sql: str, _cfg: Any) -> list[dict[str, Any]]:
            if "ANY_VALUE(b.corridor)" in sql:
                return [{"corridor": "Central Market", "total_businesses": 233, "avg_poverty_pct": 22.0}]
            return [
                {
                    "business_id": "B001",
                    "name": "Bayside Roasters",
                    "legal_name": "Bayside Roasters LLC",
                    "address": "101 6th St",
                    "naics4": "3119",
                    "corridor_peers_in_naics4": 1,
                    "direct_supply_buyers": 14,
                    "tract_geo_id": "06075017601",
                    "tract_poverty_pct": 28.5,
                    "tract_median_income": 48000,
                    "tract_no_vehicle_pct": 64.2,
                    "sba_loan_count": 1,
                    "sba_total_approval_usd": 150000.0,
                    "sba_any_charged_off": False,
                },
                {
                    "business_id": "B002",
                    "name": "The Warfield Theater",
                    "legal_name": "Aeg Live LLC",
                    "address": "982 Market St",
                    "naics4": "7111",
                    "corridor_peers_in_naics4": 4,
                    "direct_supply_buyers": 12,
                    "tract_geo_id": "06075017601",
                    "tract_poverty_pct": 28.5,
                    "tract_median_income": 48000,
                    "tract_no_vehicle_pct": 64.2,
                    "sba_loan_count": 0,
                    "sba_total_approval_usd": 0.0,
                    "sba_any_charged_off": False,
                },
            ]

        client = _RoutingBigQueryClient(router)
        with patch.object(tools, "_client", return_value=client):
            res = tools.search_corridor_businesses(query="  Market  ", naics_prefix=" 71 ", limit=999)

        self.assertEqual(res["corridor"], "Central Market, San Francisco")
        self.assertEqual(res["match_count"], 2)
        self.assertEqual(res["businesses"][0]["grant_leverage"], "independent_main_street")
        self.assertEqual(res["businesses"][1]["grant_leverage"], "enterprise_or_chain_hub")

        # Verify parameterized query and limit clamping (999 -> 30)
        search_sql, search_cfg = client.calls[0]
        params = _extract_query_params(search_cfg)
        self.assertEqual(params["q"], "Market")
        self.assertEqual(params["naics"], "71")
        self.assertEqual(params["lim"], 30)
        self.assertIn("WHERE (@q = ''", search_sql)

        # Verify lower bound clamping (0 -> 1)
        with patch.object(tools, "_client", return_value=client):
            tools.search_corridor_businesses(limit=0)
        _, low_cfg = client.calls[-2]
        self.assertEqual(_extract_query_params(low_cfg)["lim"], 1)


# ---------------------------------------------------------------------------
# 6. Tool 2: trace_supply_cascade
# ---------------------------------------------------------------------------


class TestTraceSupplyCascade(unittest.TestCase):
    """Validate multi-hop GQL supply cascade traversal, dedup, SBA surfacing, and caveats."""

    @staticmethod
    def _sample_profile(peers: int = 1, name: str = "Bayside Roasters") -> dict[str, Any]:
        return {
            "business_id": "B001",
            "name": name,
            "legal_name": f"{name} LLC",
            "address": "101 6th St",
            "zip": "94103",
            "naics": "311920",
            "naics4": "3119",
            "corridor_peers_in_naics4": peers,
            "tract_geo_id": "06075017601",
            "tract_pop": 4500,
            "tract_median_income": 46000,
            "tract_poverty_pct": 28.0,
            "tract_no_vehicle_pct": 65.0,
            "tract_assistance_pct": 19.0,
            "footfall_block_links": 2,
            "allocated_footfall_workers": 120.5,
            "direct_upstream_suppliers": 3,
            "sba_loans": [],
        }

    def test_missing_business_id_returns_error(self) -> None:
        def router(sql: str, _cfg: Any) -> list[dict[str, Any]]:
            if "ANY_VALUE(b.corridor)" in sql:
                return [{"corridor": "Central Market", "total_businesses": 233, "avg_poverty_pct": 22.0}]
            return []

        client = _RoutingBigQueryClient(router)
        with patch.object(tools, "_client", return_value=client):
            res = tools.trace_supply_cascade("NON_EXISTENT")
        self.assertIn("error", res)
        self.assertIn("NON_EXISTENT", res["error"])

    def test_depth2_dedup_sole_supplier_caveat_and_downstream_sba(self) -> None:
        # Build 26 1-hop rows (including a duplicate business name) + 2 2-hop rows (1 with SBA loan)
        cascade_rows: list[dict[str, Any]] = []
        for i in range(25):
            cascade_rows.append(
                {
                    "exposed_id": f"D1_{i}",
                    "exposed_name": "Soma Park Inn" if i < 2 else f"Cafe {i}",
                    "exposed_legal_name": f"Cafe {i} LLC",
                    "exposed_naics4": "7225",
                    "exposed_address": f"{100 + i} 6th St",
                    "hops": 1,
                    "path_names": ["Bayside Roasters", "Soma Park Inn" if i < 2 else f"Cafe {i}"],
                    "path_intensities": [0.09 - i * 0.001],
                    "multiplicative_exposure": round(0.09 - i * 0.001, 6),
                    "min_link_intensity": round(0.09 - i * 0.001, 6),
                    "total_metres": 120.0 + i,
                    "exposed_tract": "06075017601",
                    "exposed_tract_poverty_pct": 25.0,
                    "exposed_tract_median_income": 50000,
                    "exposed_sba_loans": 0,
                    "exposed_sba_approval_usd": 0.0,
                    "exposed_sba_charged_off": False,
                }
            )
        # Add 2-hop paths, including an SBA-loaned business with low intensity so it tests SBA append
        cascade_rows.append(
            {
                "exposed_id": "D2_TOP",
                "exposed_name": "Larkin Event Hall",
                "exposed_legal_name": "Larkin Event Hall Inc",
                "exposed_naics4": "7113",
                "exposed_address": "500 Larkin St",
                "hops": 2,
                "path_names": ["Bayside Roasters", "Kearny Kitchen", "Larkin Event Hall"],
                "path_intensities": [0.0961, 0.0356],
                "multiplicative_exposure": 0.003421,
                "min_link_intensity": 0.0356,
                "total_metres": 310.0,
                "exposed_tract": "06075017601",
                "exposed_tract_poverty_pct": 30.0,
                "exposed_tract_median_income": 42000,
                "exposed_sba_loans": 0,
                "exposed_sba_approval_usd": 0.0,
                "exposed_sba_charged_off": False,
            }
        )
        cascade_rows.append(
            {
                "exposed_id": "D2_SBA",
                "exposed_name": "Market Street Bakery",
                "exposed_legal_name": "Market Street Bakery Inc",
                "exposed_naics4": "3118",
                "exposed_address": "1100 Market St",
                "hops": 2,
                "path_names": ["Bayside Roasters", "Cafe 5", "Market Street Bakery"],
                "path_intensities": [0.05, 0.01],
                "multiplicative_exposure": 0.0005,
                "min_link_intensity": 0.01,
                "total_metres": 400.0,
                "exposed_tract": "06075017601",
                "exposed_tract_poverty_pct": 32.0,
                "exposed_tract_median_income": 39000,
                "exposed_sba_loans": 1,
                "exposed_sba_approval_usd": 225000.0,
                "exposed_sba_charged_off": True,
            }
        )

        def router(sql: str, _cfg: Any) -> list[dict[str, Any]]:
            if "ANY_VALUE(b.corridor)" in sql:
                return [{"corridor": "Central Market", "total_businesses": 233, "avg_poverty_pct": 22.0}]
            if "GRAPH_TABLE(" in sql:
                return cascade_rows
            return [self._sample_profile(peers=1)]

        client = _RoutingBigQueryClient(router)
        with patch.object(tools, "_client", return_value=client):
            res = tools.trace_supply_cascade("B001", max_hops=2, top_paths_limit=10)

        # Verify depth-2 deterministic GQL query
        gql_sql = client.calls[2][0]
        self.assertIn("MATCH p = (seed:Business WHERE seed.business_id = @bid)", gql_sql)
        self.assertIn("-[e:Supplies]->{1,2}(exposed:Business)", gql_sql)
        self.assertIn("QUALIFY ROW_NUMBER()", gql_sql)

        summary = res["gql_traversal_summary"]
        self.assertEqual(summary["max_hops"], 2)
        self.assertEqual(summary["total_exposed_registrations"], 27)
        self.assertEqual(summary["unique_exposed_business_names"], 26)  # Soma Park Inn deduped
        self.assertIn("Soma Park Inn (2 registrations)", summary["duplicate_downstream_registrations"])
        self.assertEqual(summary["exposed_1hop"], 25)
        self.assertEqual(summary["exposed_2hop"], 2)
        self.assertEqual(summary["downstream_sba_loan_businesses"], 1)
        self.assertTrue(summary["downstream_sba_details"][0]["sba_any_charged_off"])

        # Top 1-hop paths should deduplicate Soma Park Inn
        top1_names = [p["exposed_name"] for p in res["top_1hop_paths"]]
        self.assertEqual(top1_names.count("Soma Park Inn"), 1)
        self.assertEqual(len(res["top_1hop_paths"]), 5)

        # Sole-in-corridor caveat triggered (peers==1 and len(hop_1)==25)
        self.assertIsNotNone(res["supplier_irreplaceability"]["sole_supplier_caveat"])
        self.assertAlmostEqual(res["supplier_irreplaceability"]["irreplaceability_factor"], 1.0)
        self.assertIsNone(res["leaf_warning"])

    def test_depth3_uses_any_shortest_and_leaf_triggers_warning(self) -> None:
        def router(sql: str, _cfg: Any) -> list[dict[str, Any]]:
            if "ANY_VALUE(b.corridor)" in sql:
                return [{"corridor": "Central Market", "total_businesses": 233, "avg_poverty_pct": 22.0}]
            if "GRAPH_TABLE(" in sql:
                return []  # Leaf node: 0 downstream supply edges
            return [self._sample_profile(peers=4, name="Corner Barber Shop")]

        client = _RoutingBigQueryClient(router)
        with patch.object(tools, "_client", return_value=client):
            res = tools.trace_supply_cascade("B_LEAF", max_hops=3)

        gql_sql = client.calls[2][0]
        self.assertIn("MATCH p = ANY SHORTEST", gql_sql)
        self.assertIn("-[e:Supplies]->{1,3}(exposed:Business)", gql_sql)
        self.assertIsNotNone(res["leaf_warning"])
        self.assertIn("LEAF NODE", res["leaf_warning"])
        self.assertAlmostEqual(
            res["supplier_irreplaceability"]["irreplaceability_factor"],
            round(1.0 / math.sqrt(4), 3),
        )
        self.assertIsNone(res["supplier_irreplaceability"]["sole_supplier_caveat"])

    def test_irreplaceability_floor_and_charged_off_alert_in_trace_supply_cascade(self) -> None:
        def router(sql: str, _cfg: Any) -> list[dict[str, Any]]:
            if "ANY_VALUE(b.corridor)" in sql:
                return [{"corridor": "Central Market", "total_businesses": 233, "avg_poverty_pct": 22.0}]
            if "GRAPH_TABLE(" in sql:
                return []
            prof = self._sample_profile(peers=25, name="Large Category Restaurant")
            prof["sba_loans"] = [
                {
                    "bank_name": "Default Bank",
                    "gross_approval": 150000.0,
                    "approval_date": "2020-04-15",
                    "loan_status": "CHG OFF",
                    "charged_off": True,
                }
            ]
            return [prof]

        client = _RoutingBigQueryClient(router)
        with patch.object(tools, "_client", return_value=client):
            res = tools.trace_supply_cascade("B_RESTAURANT", max_hops=2)

        # 1. Irreplaceability floor: 1 / sqrt(25) = 0.20, clamped to floor 0.35
        self.assertEqual(res["supplier_irreplaceability"]["irreplaceability_factor"], 0.35)

        # 2. Charged-off SBA loan triggers underwriting risk flag and 0 active loans
        applicant = res["applicant"]
        self.assertEqual(applicant["sba_active_loans"], 0)
        self.assertTrue(applicant["sba_any_charged_off"])
        self.assertIsNotNone(applicant["underwriting_risk_flag"])
        self.assertIn("SOLVENCY / DEFAULT RISK ALERT", applicant["underwriting_risk_flag"])


# ---------------------------------------------------------------------------
# 7. Tool 3: trace_anchor_footfall_cascade
# ---------------------------------------------------------------------------


class TestTraceAnchorFootfallCascade(unittest.TestCase):
    """Validate two-direction GQL anchor-closure traversal (forward footfall -> backward supply)."""

    def test_anchor_cascade_two_direction_gql_and_independent_ranking(self) -> None:
        def router(sql: str, _cfg: Any) -> list[dict[str, Any]]:
            if "ANY_VALUE(b.corridor)" in sql:
                return [{"corridor": "Central Market", "total_businesses": 233, "avg_poverty_pct": 22.0}]
            if "<-[s:Supplies]-" in sql:
                return [
                    {
                        "block_id": "BLK_900",
                        "block_jobs": 2400,
                        "shop_name": "Sixth St Cafe",
                        "worker_share": 185.0,
                        "supplier_id": "SUP_CORP",
                        "supplier_name": "Starbucks Roastery",
                        "supplier_legal_name": "Starbucks Corp",
                        "supplier_naics4": "3119",
                        "supply_intensity": 0.12,
                    },
                    {
                        "block_id": "BLK_900",
                        "block_jobs": 2400,
                        "shop_name": "Sixth St Cafe",
                        "worker_share": 185.0,
                        "supplier_id": "SUP_IND",
                        "supplier_name": "Bayside Roasters",
                        "supplier_legal_name": "Bayside Roasters LLC",
                        "supplier_naics4": "3119",
                        "supply_intensity": 0.085,
                    },
                ]
            return [
                {
                    "block_id": "BLK_900",
                    "tract": "06075017601",
                    "block_jobs": 2400,
                    "exposed_shops": 18,
                    "total_allocated_workers": 2400.0,
                    "top_exposed_shops": [
                        {
                            "shop_id": "S1",
                            "shop_name": "Sixth St Cafe",
                            "shop_naics4": "7225",
                            "worker_share": 185.0,
                            "sba_loans": 1,
                            "sba_usd": 120000.0,
                        }
                    ],
                }
            ]

        client = _RoutingBigQueryClient(router)
        with patch.object(tools, "_client", return_value=client):
            res = tools.trace_anchor_footfall_cascade(top_blocks=50, max_paths_per_block=1)

        # Clamping checks: top_blocks -> 10, max_paths_per_block -> 3
        self.assertEqual(_extract_query_params(client.calls[1][1])["top_n"], 10)
        self.assertEqual(_extract_query_params(client.calls[2][1])["lim"], 30)

        # Both GQL directions present
        self.assertIn("MATCH (emp:Employer)-[f:DrawsFootfall]->(shop:Business)", client.calls[1][0])
        self.assertIn(
            "MATCH (emp:Employer)-[f:DrawsFootfall]->(shop:Business)<-[s:Supplies]-(supplier:Business)",
            client.calls[2][0],
        )

        # Independent supplier must rank above enterprise hub despite lower intensity
        upstream = res["upstream_suppliers_exposed_to_anchor_closure"]
        self.assertEqual(upstream[0]["supplier_name"], "Bayside Roasters")
        self.assertEqual(upstream[0]["eligibility_tier"], "independent_main_street")
        self.assertEqual(upstream[1]["supplier_name"], "Starbucks Roastery")
        self.assertEqual(upstream[1]["eligibility_tier"], "enterprise_or_chain_hub")

        # Only independent suppliers appear in sample_anchor_closure_paths
        self.assertEqual(len(res["sample_anchor_closure_paths"]), 1)
        self.assertIn("Bayside Roasters", res["sample_anchor_closure_paths"][0]["path"])
        self.assertIn("--[DrawsFootfall:", res["sample_anchor_closure_paths"][0]["path"])
        self.assertIn("<--[Supplies:", res["sample_anchor_closure_paths"][0]["path"])


# ---------------------------------------------------------------------------
# 8. Tool 4: evaluate_applicant_queue
# ---------------------------------------------------------------------------


class TestEvaluateApplicantQueue(unittest.TestCase):
    """Validate portfolio allocation, overlap de-duplication, anti-hubs, equity carve-out, and scoring rules."""

    def _build_queue_rows(self, footfall_override_for_a1: float = 0.0) -> list[dict[str, Any]]:
        """Construct a rich 8-applicant dataset testing every branch of evaluate_applicant_queue."""
        rows: list[dict[str, Any]] = []

        def add_cascade(
            bid: str,
            name: str,
            legal_name: str,
            naics4: str,
            peers: int,
            pov: float,
            no_veh: float,
            footfall: float,
            sba_loans: int,
            sba_usd: float,
            exposed_ids: list[tuple[str, str, int, float, int, float]],
        ) -> None:
            if not exposed_ids:
                rows.append(
                    {
                        "business_id": bid,
                        "name": name,
                        "legal_name": legal_name,
                        "address": f"10 {name} St",
                        "naics4": naics4,
                        "corridor_peers_in_naics4": peers,
                        "tract_geo_id": "06075017601",
                        "tract_median_income": 45000,
                        "tract_poverty_pct": pov,
                        "tract_no_vehicle_pct": no_veh,
                        "tract_assistance_pct": 18.0,
                        "allocated_footfall_workers": footfall,
                        "applicant_sba_loans": sba_loans,
                        "applicant_sba_usd": sba_usd,
                        "applicant_sba_charged_off": False,
                        "exposed_id": None,
                        "exposed_name": None,
                        "hops": None,
                        "path_names": None,
                        "multiplicative_exposure": None,
                        "exposed_sba_loans": 0,
                        "exposed_sba_usd": 0.0,
                    }
                )
                return
            for eid, ename, hops, w, esba, eusd in exposed_ids:
                rows.append(
                    {
                        "business_id": bid,
                        "name": name,
                        "legal_name": legal_name,
                        "address": f"10 {name} St",
                        "naics4": naics4,
                        "corridor_peers_in_naics4": peers,
                        "tract_geo_id": "06075017601",
                        "tract_median_income": 45000,
                        "tract_poverty_pct": pov,
                        "tract_no_vehicle_pct": no_veh,
                        "tract_assistance_pct": 18.0,
                        "allocated_footfall_workers": footfall,
                        "applicant_sba_loans": sba_loans,
                        "applicant_sba_usd": sba_usd,
                        "applicant_sba_charged_off": False,
                        "exposed_id": eid,
                        "exposed_name": ename,
                        "hops": hops,
                        "path_names": [name, ename] if hops == 1 else [name, "Mid", ename],
                        "multiplicative_exposure": w,
                        "exposed_sba_loans": esba,
                        "exposed_sba_usd": eusd,
                    }
                )

        # Shared downstream set (10 businesses)
        shared_10 = [(f"E{i}", f"Buyer {i}", 1, 0.08, 0, 0.0) for i in range(10)]
        # A1: Top independent anchor
        add_cascade(
            "A1", "Anchor Foods", "Anchor Foods LLC", "3119", 1, 28.0, 62.0,
            footfall_override_for_a1, 0, 0.0,
            shared_10 + [("E_SBA", "Downstream SBA Diner", 2, 0.50, 1, 180000.0)],
        )
        # A2: High-overlap independent supplier (shares 10/11 = >83% Jaccard with A1, only 1 new buyer
        # with high weight so it wins marginal_score over A4 and explicitly triggers the skip guard)
        add_cascade(
            "A2", "Overlapping Provisions", "Overlapping Provisions LLC", "4244", 1, 27.0, 60.0,
            0.0, 0, 0.0,
            shared_10 + [("E_NEW1", "High-Weight New Buyer", 1, 0.35, 0, 0.0)],
        )
        # A3: Orthogonal mid-tier supplier (completely disjoint downstream buyers)
        ortho_6 = [(f"O{i}", f"Ortho Buyer {i}", 1, 0.07, 0, 0.0) for i in range(6)]
        add_cascade(
            "A3", "Mission Printworks", "Mission Printworks Inc", "3231", 2, 24.0, 55.0,
            0.0, 1, 95000.0, ortho_6,
        )
        # A4: Second orthogonal supplier
        ortho_4 = [(f"P{i}", f"Stage Buyer {i}", 1, 0.05, 0, 0.0) for i in range(4)]
        add_cascade(
            "A4", "Civic Linen Supply", "Civic Linen Supply Co", "8123", 2, 23.0, 50.0,
            0.0, 0, 0.0, ortho_4,
        )
        # A5: Unfunded smaller independent runner-up
        add_cascade(
            "A5", "Small Courier", "Small Courier LLC", "4922", 3, 18.0, 40.0,
            0.0, 0, 0.0, [("R1", "Office 1", 1, 0.02, 0, 0.0)],
        )
        # H1: Enterprise DBA tech hub (huge cascade, must be rejected)
        add_cascade(
            "H1", "Waymo", "Waymo LLC", "5182", 1, 20.0, 50.0,
            0.0, 0, 0.0, [(f"W{i}", f"Tech Buyer {i}", 1, 0.15, 0, 0.0) for i in range(20)],
        )
        # H2: Hidden conglomerate legal_name hub (must be rejected)
        add_cascade(
            "H2", "The Warfield Theater", "Aeg Live LLC", "7111", 1, 30.0, 68.0,
            0.0, 0, 0.0, [(f"T{i}", f"Venue Buyer {i}", 1, 0.12, 0, 0.0) for i in range(15)],
        )
        # L1 & L2: BEA-invisible leaf retail applicants (L1 has higher poverty -> wins carve-out)
        add_cascade("L1", "Tenderloin Bodega", "Tenderloin Bodega LLC", "4451", 5, 34.5, 78.0, 420.0, 0, 0.0, [])
        add_cascade("L2", "Market Bookshop", "Market Bookshop Inc", "4512", 4, 19.0, 45.0, 210.0, 0, 0.0, [])
        return rows

    def _make_client(self, queue_rows: list[dict[str, Any]]) -> _RoutingBigQueryClient:
        def router(sql: str, _cfg: Any) -> list[dict[str, Any]]:
            if "ANY_VALUE(b.corridor)" in sql:
                return [{"corridor": "Central Market", "total_businesses": 233, "avg_poverty_pct": 22.0}]
            if "HAVING COUNT(*) > 1" in sql:
                return [
                    {
                        "grp_key": "soma park inn",
                        "sample_name": "Soma Park Inn",
                        "registration_count": 2,
                        "match_type": "same_name",
                    }
                ]
            if "NOT IN UNNEST(@bids)" in sql:
                return [
                    {
                        "business_id": "SBA_UNAPPLIED",
                        "name": "Mo'z Cafe Inc",
                        "legal_name": "Mo'z Cafe Inc",
                        "address": "36 5th St",
                        "naics4": "7225",
                        "sba_loans": 1,
                        "sba_total_approval_usd": 175000.0,
                        "any_charged_off": False,
                        "footfall_blocks": 4,
                        "footfall_workers": 510.0,
                    }
                ]
            return queue_rows

        return _RoutingBigQueryClient(router)

    def test_empty_and_not_found_business_ids(self) -> None:
        res_empty = tools.evaluate_applicant_queue([])
        self.assertIn("error", res_empty)

        empty_client = _RoutingBigQueryClient(lambda _sql, _cfg: [])
        with patch.object(tools, "_client", return_value=empty_client):
            res_missing = tools.evaluate_applicant_queue(["NO_SUCH_ID"])
        self.assertIn("error", res_missing)

    def test_full_budget_allocation_overlap_skip_antihub_and_carveout(self) -> None:
        bids = ["A1", "A2", "A3", "A4", "A5", "H1", "H2", "L1", "L2"]
        client = self._make_client(self._build_queue_rows())
        with patch.object(tools, "_client", return_value=client):
            res = tools.evaluate_applicant_queue(bids, total_budget=50000.0, reserve_equity_carveout=True)

        # 1. Exact 100% budget allocation
        self.assertEqual(res["total_budget_usd"], 50000.0)
        self.assertEqual(res["total_allocated_usd"], 50000.0)
        self.assertEqual(res["unallocated_budget_usd"], 0.0)

        # 2. Both enterprise hubs rejected (DBA + hidden legal_name)
        rejected_ids = {h["business_id"] for h in res["rejected_enterprise_hubs"]}
        self.assertEqual(rejected_ids, {"H1", "H2"})

        # 3. High-overlap A2 skipped in favor of orthogonal A3 & A4
        portfolio_ids = [p["business_id"] for p in res["recommended_portfolio"]]
        self.assertIn("A1", portfolio_ids)
        self.assertIn("A3", portfolio_ids)
        self.assertIn("A4", portfolio_ids)
        self.assertNotIn("A2", portfolio_ids)
        self.assertIn("L1", portfolio_ids)  # Highest-poverty leaf wins $10k equity carve-out

        skipped_ids = {s["business_id"] for s in res["skipped_high_overlap_applicants"]}
        self.assertIn("A2", skipped_ids)

        # Verify carve-out entry
        carveout = next(p for p in res["recommended_portfolio"] if p["business_id"] == "L1")
        self.assertEqual(carveout["allocation_track"], "equity_carveout_bea_blindspot")
        self.assertEqual(carveout["recommended_grant_usd"], 10000.0)

        # 4. Pairwise overlap warning detected between A1 and A2
        self.assertTrue(
            any(
                {w["applicant_a"], w["applicant_b"]} == {"Anchor Foods", "Overlapping Provisions"}
                and w["jaccard_overlap_pct"] >= 60.0
                for w in res["cascade_overlap_warnings"]
            )
        )

        # 5. Unapplied SBA dependencies (both supply-linked and corridor-wide footfall)
        self.assertEqual(len(res["unapplied_sba_supply_dependencies"]), 1)
        self.assertEqual(res["unapplied_sba_supply_dependencies"][0]["business_id"], "E_SBA")
        self.assertEqual(len(res["unapplied_corridor_sba_businesses"]), 1)
        self.assertEqual(res["unapplied_corridor_sba_businesses"][0]["name"], "Mo'z Cafe Inc")

        # 6. Counterfactual sensitivity & duplicate hygiene present
        self.assertIn("half_lift_scenario", res["counterfactual_sensitivity"])
        self.assertIn("double_lift_scenario", res["counterfactual_sensitivity"])
        self.assertEqual(res["registry_duplicate_hygiene"]["duplicate_name_groups"], 1)
        self.assertEqual(res["registry_duplicate_hygiene"]["duplicate_legal_entity_groups"], 0)

    def test_zero_new_exposure_candidate_skipped_when_new_exposure_exists(self) -> None:
        """Verify candidate with 0 new downstream exposure is skipped if another candidate adds >0."""
        # A1 covers Buyer 0..9 (10 buyers).
        # Z1 covers Buyer 0..2 (subset of A1, 0 new exposed, high need/multiplier).
        # A3 covers Ortho Buyer 0..5 (6 new exposed).
        # Once A1 is funded, Z1 should be skipped because has_any_new_candidate is True and Z1 provides 0 new exposed.
        rows: list[dict[str, Any]] = []
        shared = [(f"E{i}", f"Buyer {i}", 1, 0.08, 0, 0.0) for i in range(10)]
        for eid, ename, hops, w, esba, eusd in shared:
            rows.append({
                "business_id": "A1", "name": "Anchor Foods", "legal_name": "Anchor Foods LLC",
                "address": "10 A St", "naics4": "3119", "corridor_peers_in_naics4": 1,
                "tract_geo_id": "06075017601", "tract_median_income": 45000, "tract_poverty_pct": 28.0,
                "tract_no_vehicle_pct": 60.0, "tract_assistance_pct": 18.0, "allocated_footfall_workers": 0.0,
                "applicant_sba_loans": 0, "applicant_sba_usd": 0.0, "applicant_sba_charged_off": False,
                "exposed_id": eid, "exposed_name": ename, "hops": hops, "path_names": ["Anchor Foods", ename],
                "multiplicative_exposure": w, "exposed_sba_loans": esba, "exposed_sba_usd": eusd,
            })
        # Z1 has 3 buyers, all in A1's set
        for eid, ename, hops, w, esba, eusd in shared[:3]:
            rows.append({
                "business_id": "Z1", "name": "Subset Provisions", "legal_name": "Subset Provisions LLC",
                "address": "20 Z St", "naics4": "4244", "corridor_peers_in_naics4": 1,
                "tract_geo_id": "06075017601", "tract_median_income": 45000, "tract_poverty_pct": 28.0,
                "tract_no_vehicle_pct": 60.0, "tract_assistance_pct": 18.0, "allocated_footfall_workers": 0.0,
                "applicant_sba_loans": 0, "applicant_sba_usd": 0.0, "applicant_sba_charged_off": False,
                "exposed_id": eid, "exposed_name": ename, "hops": hops, "path_names": ["Subset Provisions", ename],
                "multiplicative_exposure": w * 1.5, "exposed_sba_loans": esba, "exposed_sba_usd": eusd,
            })
        # A3 has 4 orthogonal buyers
        for i in range(4):
            rows.append({
                "business_id": "A3", "name": "Mission Printworks", "legal_name": "Mission Printworks Inc",
                "address": "30 M St", "naics4": "3231", "corridor_peers_in_naics4": 2,
                "tract_geo_id": "06075017601", "tract_median_income": 45000, "tract_poverty_pct": 24.0,
                "tract_no_vehicle_pct": 55.0, "tract_assistance_pct": 18.0, "allocated_footfall_workers": 0.0,
                "applicant_sba_loans": 1, "applicant_sba_usd": 95000.0, "applicant_sba_charged_off": False,
                "exposed_id": f"O{i}", "exposed_name": f"Ortho Buyer {i}", "hops": 1, "path_names": ["Mission Printworks", f"Ortho Buyer {i}"],
                "multiplicative_exposure": 0.07, "exposed_sba_loans": 0, "exposed_sba_usd": 0.0,
            })

        client = self._make_client(rows)
        with patch.object(tools, "_client", return_value=client):
            res = tools.evaluate_applicant_queue(["A1", "Z1", "A3"], total_budget=35000.0, reserve_equity_carveout=False)

        portfolio_ids = [p["business_id"] for p in res["recommended_portfolio"]]
        self.assertIn("A1", portfolio_ids)
        self.assertIn("A3", portfolio_ids)
        self.assertNotIn("Z1", portfolio_ids)  # Z1 skipped because new_cnt == 0 while A3 had new_cnt > 0

    def test_footfall_does_not_affect_supply_cascade_score(self) -> None:
        """Non-negotiable Rule #4: allocated_footfall_workers must NEVER change B2B cascade score."""
        bids = ["A1", "A3"]
        client_zero = self._make_client(self._build_queue_rows(footfall_override_for_a1=0.0))
        client_huge = self._make_client(self._build_queue_rows(footfall_override_for_a1=99999.0))

        with patch.object(tools, "_client", return_value=client_zero):
            res_zero = tools.evaluate_applicant_queue(bids, total_budget=50000.0)
        with patch.object(tools, "_client", return_value=client_huge):
            res_huge = tools.evaluate_applicant_queue(bids, total_budget=50000.0)

        score_zero = next(a for a in res_zero["all_applicants_ranked"] if a["business_id"] == "A1")[
            "expected_cascade_protected_per_10k"
        ]
        score_huge = next(a for a in res_huge["all_applicants_ranked"] if a["business_id"] == "A1")[
            "expected_cascade_protected_per_10k"
        ]
        self.assertEqual(score_zero, score_huge)

    def test_no_carveout_and_budget_lift_clamping(self) -> None:
        bids = ["A1", "A3", "L1"]
        client = self._make_client(self._build_queue_rows())
        with patch.object(tools, "_client", return_value=client):
            res_no_carve = tools.evaluate_applicant_queue(
                bids,
                total_budget=1000.0,  # Below $5k floor -> clamped to 5000.0
                assume_survival_lift_per_10k=0.99,  # Above 0.50 cap -> clamped to 0.50
                reserve_equity_carveout=False,
            )
        self.assertEqual(res_no_carve["total_budget_usd"], 5000.0)
        self.assertEqual(res_no_carve["total_allocated_usd"], 0.0)  # remaining_budget < 8000 floor

        with patch.object(tools, "_client", return_value=client):
            res_20k = tools.evaluate_applicant_queue(
                bids,
                total_budget=20000.0,  # < 30k -> no carve-out even if True
                reserve_equity_carveout=True,
            )
        self.assertEqual(res_20k["total_allocated_usd"], 20000.0)
        self.assertTrue(
            all(p["allocation_track"] == "supply_cascade_protection" for p in res_20k["recommended_portfolio"])
        )

    def test_sba_active_vs_charged_off_underwriting_flag(self) -> None:
        """Test active performing SBA loan gets fragility bonus while charged-off gets risk alert."""
        rows: list[dict[str, Any]] = [
            {
                "business_id": "PERF", "name": "Performing Bakery", "legal_name": "Performing Bakery LLC",
                "address": "100 Main St", "naics4": "3118", "corridor_peers_in_naics4": 2,
                "tract_geo_id": "06075017601", "tract_median_income": 45000, "tract_poverty_pct": 22.0,
                "tract_no_vehicle_pct": 60.0, "tract_assistance_pct": 18.0, "allocated_footfall_workers": 0.0,
                "applicant_sba_loans": 1, "applicant_sba_active_loans": 1, "applicant_sba_usd": 100000.0,
                "applicant_sba_charged_off": False,
                "exposed_id": "E1", "exposed_name": "Coffee Shop", "hops": 1, "path_names": ["Performing Bakery", "Coffee Shop"],
                "multiplicative_exposure": 0.10, "exposed_sba_loans": 0, "exposed_sba_active_loans": 0, "exposed_sba_usd": 0.0,
            },
            {
                "business_id": "CHGOFF", "name": "Defaulted Bakery", "legal_name": "Defaulted Bakery LLC",
                "address": "200 Main St", "naics4": "3118", "corridor_peers_in_naics4": 2,
                "tract_geo_id": "06075017601", "tract_median_income": 45000, "tract_poverty_pct": 22.0,
                "tract_no_vehicle_pct": 60.0, "tract_assistance_pct": 18.0, "allocated_footfall_workers": 0.0,
                "applicant_sba_loans": 1, "applicant_sba_active_loans": 0, "applicant_sba_usd": 100000.0,
                "applicant_sba_charged_off": True,
                "exposed_id": "E2", "exposed_name": "Tea House", "hops": 1, "path_names": ["Defaulted Bakery", "Tea House"],
                "multiplicative_exposure": 0.10, "exposed_sba_loans": 0, "exposed_sba_active_loans": 0, "exposed_sba_usd": 0.0,
            },
        ]
        client = self._make_client(rows)
        with patch.object(tools, "_client", return_value=client):
            res = tools.evaluate_applicant_queue(["PERF", "CHGOFF"], total_budget=30000.0, reserve_equity_carveout=False)

        perf = next(a for a in res["all_applicants_ranked"] if a["business_id"] == "PERF")
        chgoff = next(a for a in res["all_applicants_ranked"] if a["business_id"] == "CHGOFF")

        # Performing gets +15% SBA fragility bonus; no underwriting alert
        self.assertEqual(perf["sba_fragility_multiplier"], 1.15)
        self.assertIsNone(perf["underwriting_risk_flag"])

        # Charged-off gets 1.0 (no fragility bonus) and triggers underwriting risk alert
        self.assertEqual(chgoff["sba_fragility_multiplier"], 1.0)
        self.assertIsNotNone(chgoff["underwriting_risk_flag"])
        self.assertIn("SOLVENCY / DEFAULT RISK ALERT", chgoff["underwriting_risk_flag"])

    def test_irreplaceability_floor_in_evaluate_applicant_queue(self) -> None:
        """Test that broad NAICS categories with 25+ peers receive the 0.35 irreplaceability floor."""
        rows: list[dict[str, Any]] = [
            {
                "business_id": "REST1", "name": "Busy Diner", "legal_name": "Busy Diner LLC",
                "address": "50 6th St", "naics4": "7225", "corridor_peers_in_naics4": 36,
                "tract_geo_id": "06075017601", "tract_median_income": 45000, "tract_poverty_pct": 22.0,
                "tract_no_vehicle_pct": 60.0, "tract_assistance_pct": 18.0, "allocated_footfall_workers": 0.0,
                "applicant_sba_loans": 0, "applicant_sba_usd": 0.0, "applicant_sba_charged_off": False,
                "exposed_id": "E1", "exposed_name": "Buyer 1", "hops": 1, "path_names": ["Busy Diner", "Buyer 1"],
                "multiplicative_exposure": 0.15, "exposed_sba_loans": 0, "exposed_sba_usd": 0.0,
            }
        ]
        client = self._make_client(rows)
        with patch.object(tools, "_client", return_value=client):
            res = tools.evaluate_applicant_queue(["REST1"], total_budget=20000.0, reserve_equity_carveout=False)

        cand = res["all_applicants_ranked"][0]
        # 1 / sqrt(36) = 0.167 < 0.35 floor
        self.assertEqual(cand["irreplaceability_factor"], 0.35)

    def test_overlap_skip_deadlock_avoidance_when_no_better_alternative(self) -> None:
        """When candidates overlap >60% and have <=3 new buyers, but no better alternative exists, do not deadlock."""
        shared = [(f"E{i}", f"Buyer {i}", 1, 0.08, 0, 0.0) for i in range(10)]
        rows: list[dict[str, Any]] = []
        for eid, ename, hops, w, esba, eusd in shared:
            rows.append({
                "business_id": "A1", "name": "Anchor 1", "legal_name": "Anchor 1 LLC",
                "address": "100 A St", "naics4": "3119", "corridor_peers_in_naics4": 1,
                "tract_geo_id": "06075017601", "tract_median_income": 45000, "tract_poverty_pct": 25.0,
                "tract_no_vehicle_pct": 60.0, "tract_assistance_pct": 18.0, "allocated_footfall_workers": 0.0,
                "applicant_sba_loans": 0, "applicant_sba_usd": 0.0, "applicant_sba_charged_off": False,
                "exposed_id": eid, "exposed_name": ename, "hops": hops, "path_names": ["Anchor 1", ename],
                "multiplicative_exposure": w, "exposed_sba_loans": esba, "exposed_sba_usd": eusd,
            })
        # A2 shares all 10 buyers with A1 and adds only 1 new buyer
        for eid, ename, hops, w, esba, eusd in shared + [("NEW_1", "New Buyer 1", 1, 0.10, 0, 0.0)]:
            rows.append({
                "business_id": "A2", "name": "Overlapping 2", "legal_name": "Overlapping 2 LLC",
                "address": "200 B St", "naics4": "3119", "corridor_peers_in_naics4": 1,
                "tract_geo_id": "06075017601", "tract_median_income": 45000, "tract_poverty_pct": 25.0,
                "tract_no_vehicle_pct": 60.0, "tract_assistance_pct": 18.0, "allocated_footfall_workers": 0.0,
                "applicant_sba_loans": 0, "applicant_sba_usd": 0.0, "applicant_sba_charged_off": False,
                "exposed_id": eid, "exposed_name": ename, "hops": hops, "path_names": ["Overlapping 2", ename],
                "multiplicative_exposure": w, "exposed_sba_loans": esba, "exposed_sba_usd": eusd,
            })

        client = self._make_client(rows)
        with patch.object(tools, "_client", return_value=client):
            res = tools.evaluate_applicant_queue(["A1", "A2"], total_budget=35000.0, reserve_equity_carveout=False)

        # Because A2 is the only remaining candidate (no better alternative available), it should NOT be skipped
        portfolio_ids = [p["business_id"] for p in res["recommended_portfolio"]]
        self.assertIn("A1", portfolio_ids)
        self.assertIn("A2", portfolio_ids)
        self.assertEqual(len(res["skipped_high_overlap_applicants"]), 0)

    def test_grant_concentration_cap_and_dust_distribution(self) -> None:
        """Verify no single grant exceeds $25,000, and residual funds respect the cap."""
        rows: list[dict[str, Any]] = [
            {
                "business_id": "A1", "name": "Anchor Firm", "legal_name": "Anchor Firm LLC",
                "address": "100 A St", "naics4": "3119", "corridor_peers_in_naics4": 1,
                "tract_geo_id": "06075017601", "tract_median_income": 45000, "tract_poverty_pct": 25.0,
                "tract_no_vehicle_pct": 60.0, "tract_assistance_pct": 18.0, "allocated_footfall_workers": 0.0,
                "applicant_sba_loans": 0, "applicant_sba_usd": 0.0, "applicant_sba_charged_off": False,
                "exposed_id": f"E{i}", "exposed_name": f"Buyer {i}", "hops": 1, "path_names": ["Anchor Firm", f"Buyer {i}"],
                "multiplicative_exposure": 0.05, "exposed_sba_loans": 0, "exposed_sba_usd": 0.0,
            }
            for i in range(12)
        ] + [
            {
                "business_id": "A2", "name": "Second Firm", "legal_name": "Second Firm LLC",
                "address": "200 B St", "naics4": "3231", "corridor_peers_in_naics4": 2,
                "tract_geo_id": "06075017601", "tract_median_income": 45000, "tract_poverty_pct": 24.0,
                "tract_no_vehicle_pct": 60.0, "tract_assistance_pct": 18.0, "allocated_footfall_workers": 0.0,
                "applicant_sba_loans": 0, "applicant_sba_usd": 0.0, "applicant_sba_charged_off": False,
                "exposed_id": f"S{i}", "exposed_name": f"Second Buyer {i}", "hops": 1, "path_names": ["Second Firm", f"Second Buyer {i}"],
                "multiplicative_exposure": 0.04, "exposed_sba_loans": 0, "exposed_sba_usd": 0.0,
            }
            for i in range(8)
        ]
        client = self._make_client(rows)
        with patch.object(tools, "_client", return_value=client):
            res = tools.evaluate_applicant_queue(["A1", "A2"], total_budget=45000.0, reserve_equity_carveout=False)

        # Tier 1 = 20k, Tier 2 = 15k. Residual = 10k.
        # A1 headroom is 25k - 20k = 5k -> A1 capped at 25k.
        # Remaining residual = 5k. A2 headroom is 25k - 15k = 10k -> A2 gets 5k -> 20k.
        # Neither exceeds $25,000.
        for p in res["recommended_portfolio"]:
            self.assertLessEqual(p["recommended_grant_usd"], 25000.0)
        self.assertEqual(res["total_allocated_usd"], 45000.0)

    def test_scaled_equity_carveout_for_larger_budgets(self) -> None:
        """For large budgets (e.g. $100k), up to 20% is reserved for leaf retail (2 slots at $10k each)."""
        rows = self._build_queue_rows()
        # Add third leaf applicant
        rows.append({
            "business_id": "L3", "name": "Corner Newsstand", "legal_name": "Corner Newsstand LLC",
            "address": "15 6th St", "naics4": "4512", "corridor_peers_in_naics4": 3,
            "tract_geo_id": "06075017601", "tract_median_income": 45000, "tract_poverty_pct": 29.0,
            "tract_no_vehicle_pct": 65.0, "tract_assistance_pct": 18.0, "allocated_footfall_workers": 180.0,
            "applicant_sba_loans": 0, "applicant_sba_usd": 0.0, "applicant_sba_charged_off": False,
            "exposed_id": None, "exposed_name": None, "hops": None, "path_names": None,
            "multiplicative_exposure": None, "exposed_sba_loans": 0, "exposed_sba_usd": 0.0,
        })
        bids = ["A1", "A3", "A4", "A5", "L1", "L2", "L3"]
        client = self._make_client(rows)
        with patch.object(tools, "_client", return_value=client):
            res = tools.evaluate_applicant_queue(bids, total_budget=100000.0, reserve_equity_carveout=True)

        carveouts = [p for p in res["recommended_portfolio"] if p["allocation_track"] == "equity_carveout_bea_blindspot"]
        # $100,000 * 0.20 = $20,000 -> 2 slots of $10,000
        self.assertEqual(len(carveouts), 2)
        self.assertEqual(sum(c["recommended_grant_usd"] for c in carveouts), 20000.0)


# ---------------------------------------------------------------------------
# 9. Tool 5: run_corridor_equity_audit
# ---------------------------------------------------------------------------


class TestRunCorridorEquityAudit(unittest.TestCase):
    """Validate 3-cohort equity audit and 100%-summing industry composition."""

    def test_equity_audit_cohorts_and_structural_bias_verdict(self) -> None:
        cohorts = [
            {
                "cohort": "1_All_Corridor_Baseline",
                "business_count": 233,
                "avg_poverty_pct": 22.1,
                "avg_no_vehicle_pct": 61.5,
                "avg_assistance_pct": 14.2,
                "avg_median_income_usd": 68000.0,
                "pct_food_hospitality": 24.5,
                "pct_manufacturing": 4.3,
                "pct_prof_services": 18.0,
                "pct_other_services": 12.0,
                "pct_retail": 12.9,
                "pct_other_sectors": 28.3,
            },
            {
                "cohort": "2_Graph_Visible_2Hop_Cascade",
                "business_count": 86,
                "avg_poverty_pct": 21.8,
                "avg_no_vehicle_pct": 60.0,
                "avg_assistance_pct": 13.9,
                "avg_median_income_usd": 70000.0,
                "pct_food_hospitality": 31.4,
                "pct_manufacturing": 9.3,
                "pct_prof_services": 25.6,
                "pct_other_services": 7.0,
                "pct_retail": 0.0,
                "pct_other_sectors": 26.7,
            },
            {
                "cohort": "3_Recommended_Grantees",
                "business_count": 4,
                "avg_poverty_pct": 27.9,
                "avg_no_vehicle_pct": 66.2,
                "avg_assistance_pct": 17.8,
                "avg_median_income_usd": 47000.0,
                "pct_food_hospitality": 0.0,
                "pct_manufacturing": 50.0,
                "pct_prof_services": 0.0,
                "pct_other_services": 25.0,
                "pct_retail": 25.0,
                "pct_other_sectors": 0.0,
            },
        ]

        def router(sql: str, _cfg: Any) -> list[dict[str, Any]]:
            if "ANY_VALUE(b.corridor)" in sql:
                return [{"corridor": "Central Market", "total_businesses": 233, "avg_poverty_pct": 22.1}]
            return cohorts

        client = _RoutingBigQueryClient(router)
        with patch.object(tools, "_client", return_value=client):
            res = tools.run_corridor_equity_audit(["A1", "A3", "A4", "L1"])

        self.assertEqual(len(res["cohort_comparison"]), 3)
        for row in res["cohort_comparison"]:
            sector_sum = (
                row["pct_food_hospitality"]
                + row["pct_manufacturing"]
                + row["pct_prof_services"]
                + row["pct_other_services"]
                + row["pct_retail"]
                + row["pct_other_sectors"]
            )
            self.assertAlmostEqual(sector_sum, 100.0, delta=0.3)

        self.assertIn("12.9%", res["structural_bias_finding"])
        self.assertIn("0.0%", res["structural_bias_finding"])
        self.assertIn("ST_CONTAINS", res["tract_data_validation_note"])


# ---------------------------------------------------------------------------
# 10. Tool 6: get_sample_applicant_queue
# ---------------------------------------------------------------------------


class TestGetSampleApplicantQueue(unittest.TestCase):
    """Validate dynamic 10-applicant queue assembly across all 5 required archetypes."""

    def test_sample_queue_selects_10_diverse_applicants(self) -> None:
        all_rows = [
            # Top independent high-cascade
            {"business_id": "I1", "name": "Bayside Roasters", "legal_name": "BR LLC", "address": "1 Main", "naics4": "3119", "exposed_2hop": 60, "weighted_exp": 2.8, "has_sba": False, "tract_poverty_pct": 26.0},
            {"business_id": "I2", "name": "Civic Linen", "legal_name": "CL LLC", "address": "2 Main", "naics4": "8123", "exposed_2hop": 55, "weighted_exp": 2.4, "has_sba": False, "tract_poverty_pct": 25.0},
            # Enterprise hubs (diverse NAICS4)
            {"business_id": "H1", "name": "Waymo", "legal_name": "Waymo LLC", "address": "3 Main", "naics4": "5182", "exposed_2hop": 90, "weighted_exp": 4.0, "has_sba": False, "tract_poverty_pct": 20.0},
            {"business_id": "H2", "name": "The Warfield", "legal_name": "Aeg Live LLC", "address": "4 Main", "naics4": "7111", "exposed_2hop": 70, "weighted_exp": 3.5, "has_sba": False, "tract_poverty_pct": 29.0},
            # 3 SBA-loaned firms (only 2 should be added, leaving 3rd unapplied!)
            {"business_id": "S1", "name": "SBA Bakery", "legal_name": "SB Inc", "address": "5 Main", "naics4": "3118", "exposed_2hop": 12, "weighted_exp": 0.9, "has_sba": True, "tract_poverty_pct": 27.0},
            {"business_id": "S2", "name": "SBA Print", "legal_name": "SP Inc", "address": "6 Main", "naics4": "3231", "exposed_2hop": 10, "weighted_exp": 0.8, "has_sba": True, "tract_poverty_pct": 24.0},
            {"business_id": "S3", "name": "Mo'z Cafe Inc", "legal_name": "Mo'z Cafe Inc", "address": "7 Main", "naics4": "7225", "exposed_2hop": 0, "weighted_exp": 0.0, "has_sba": True, "tract_poverty_pct": 28.0},
            # Mid-tier sweet spot (5..35 exposed, diverse NAICS2)
            {"business_id": "M1", "name": "Mid Design", "legal_name": "MD LLC", "address": "8 Main", "naics4": "5414", "exposed_2hop": 18, "weighted_exp": 0.7, "has_sba": False, "tract_poverty_pct": 22.0},
            {"business_id": "M2", "name": "Mid Courier", "legal_name": "MC LLC", "address": "9 Main", "naics4": "4922", "exposed_2hop": 15, "weighted_exp": 0.6, "has_sba": False, "tract_poverty_pct": 21.0},
            # High-poverty leaf retail/service
            {"business_id": "L1", "name": "Corner Bodega", "legal_name": "CB LLC", "address": "10 Main", "naics4": "4451", "exposed_2hop": 0, "weighted_exp": 0.0, "has_sba": False, "tract_poverty_pct": 35.0},
            {"business_id": "L2", "name": "Neighborhood Barber", "legal_name": "NB LLC", "address": "11 Main", "naics4": "8121", "exposed_2hop": 0, "weighted_exp": 0.0, "has_sba": False, "tract_poverty_pct": 31.0},
        ]

        def router(sql: str, _cfg: Any) -> list[dict[str, Any]]:
            if "ANY_VALUE(b.corridor)" in sql:
                return [{"corridor": "Central Market", "total_businesses": 233, "avg_poverty_pct": 22.0}]
            return all_rows

        client = _RoutingBigQueryClient(router)
        with patch.object(tools, "_client", return_value=client):
            res = tools.get_sample_applicant_queue()

        ids = res["applicant_business_ids"]
        self.assertEqual(len(ids), 10)
        self.assertEqual(len(set(ids)), 10)  # All unique
        self.assertIn("I1", ids)
        self.assertIn("H1", ids)
        self.assertIn("H2", ids)
        self.assertIn("S1", ids)
        self.assertIn("S2", ids)
        self.assertNotIn("S3", ids)  # 3rd SBA firm deliberately left unapplied
        self.assertIn("M1", ids)
        self.assertIn("M2", ids)
        self.assertIn("L1", ids)
        self.assertIn("L2", ids)
        self.assertEqual(res["total_budget_usd"], 50000.0)

    def test_sample_queue_deduplicates_same_legal_name(self) -> None:
        """Verify get_sample_applicant_queue filters duplicate legal_name across applicants."""
        rows = [
            {"business_id": "B1", "name": "Coffee Roasters A", "legal_name": "Apex Holdings LLC", "address": "1 A St", "naics4": "3119", "exposed_2hop": 40, "weighted_exp": 2.5, "has_sba": False, "tract_poverty_pct": 25.0},
            {"business_id": "B2", "name": "Coffee Roasters B", "legal_name": "Apex Holdings LLC", "address": "2 B St", "naics4": "3119", "exposed_2hop": 35, "weighted_exp": 2.2, "has_sba": False, "tract_poverty_pct": 25.0},
            {"business_id": "B3", "name": "Independent Bakery", "legal_name": "Indie Bake Inc", "address": "3 C St", "naics4": "3118", "exposed_2hop": 30, "weighted_exp": 2.0, "has_sba": False, "tract_poverty_pct": 25.0},
        ]
        client = _RoutingBigQueryClient(
            lambda sql, _cfg: [{"corridor": "Central Market", "total_businesses": 200, "avg_poverty_pct": 20.0}]
            if "ANY_VALUE(b.corridor)" in sql
            else rows
        )
        with patch.object(tools, "_client", return_value=client):
            res = tools.get_sample_applicant_queue()
        ids = res["applicant_business_ids"]
        self.assertIn("B1", ids)
        self.assertNotIn("B2", ids)  # Duplicate legal_name "Apex Holdings LLC" filtered out
        self.assertIn("B3", ids)


# ---------------------------------------------------------------------------
# 11. End-to-End ADK Runner + Multi-Turn Tool Calling Validation
# ---------------------------------------------------------------------------


class _ScriptedAdkLlm(BaseLlm):
    """Deterministic BaseLlm stub that drives ADK Runner through real tool invocations."""

    model: str = "scripted-validator-llm"
    step: int = 0

    @classmethod
    def supported_models(cls) -> list[str]:
        return ["scripted-validator-llm"]

    async def generate_content_async(
        self, llm_request: Any, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.step += 1
        if self.step == 1:
            part = types.Part.from_function_call(
                name="get_sample_applicant_queue", args={}
            )
            yield LlmResponse(content=types.Content(role="model", parts=[part]))
        elif self.step == 2:
            part = types.Part.from_function_call(
                name="evaluate_applicant_queue",
                args={"business_ids": ["A1", "A3", "H1", "L1"], "total_budget": 50000.0},
            )
            yield LlmResponse(content=types.Content(role="model", parts=[part]))
        elif self.step == 3:
            part = types.Part.from_function_call(
                name="run_corridor_equity_audit",
                args={"recommended_business_ids": ["A1", "A3", "L1"]},
            )
            yield LlmResponse(content=types.Content(role="model", parts=[part]))
        else:
            memo = (
                "## 1. Recommended Allocation\n"
                "- Anchor Foods ($25,000), Mission Printworks ($15,000), Tenderloin Bodega ($10,000) = $50,000\n"
                "## 2. Cascade Protected (Named)\n"
                "- Protects Buyer 0..9 and Ortho Buyer 0..5.\n"
                "## 3. Actual Graph Traversal Shown\n"
                "- Anchor Foods --(0.0800)--> Buyer 0 --(0.0400)--> Downstream SBA Diner\n"
                "## 4. Why These & Not the Runner-Up (and Rejected Hubs)\n"
                "- Rejected Waymo (Waymo LLC) because micro-grant leverage is ~0%.\n"
                "## 5. Counterfactual Assumption & Sensitivity\n"
                "- +18 pp survival lift per $10k; 0.5x vs 2.0x sensitivity checked.\n"
                "## 6. Honest Evidence, Limitations & Unapplied Dependencies\n"
                "- Real SF registry & SBA 7(a) vs modeled BEA supply edges; Mo'z Cafe Inc unapplied.\n"
                "## 7. Neighborhood Demographics & Equity Audit\n"
                "- Retail is 12.9% of corridor vs 0.0% of 2-hop cascades; carve-out mitigates BEA bias.\n"
            )
            yield LlmResponse(
                content=types.Content(role="model", parts=[types.Part(text=memo)])
            )


class TestAdkRunnerEndToEnd(unittest.TestCase):
    """Run the real ADK Runner loop end-to-end with scripted LLM + mocked BigQuery."""

    def test_runner_executes_tools_and_returns_7_section_memo(self) -> None:
        queue_fixture = TestEvaluateApplicantQueue()
        client = queue_fixture._make_client(queue_fixture._build_queue_rows())

        # Extend router so get_sample_applicant_queue and equity audit also return valid rows
        base_router = client._router

        def combined_router(sql: str, cfg: Any) -> list[dict[str, Any]]:
            if "1_All_Corridor_Baseline" in sql:
                return [
                    {
                        "cohort": "1_All_Corridor_Baseline",
                        "business_count": 233,
                        "avg_poverty_pct": 22.1,
                        "avg_no_vehicle_pct": 61.5,
                        "avg_assistance_pct": 14.2,
                        "avg_median_income_usd": 68000.0,
                        "pct_food_hospitality": 24.5,
                        "pct_manufacturing": 4.3,
                        "pct_prof_services": 18.0,
                        "pct_other_services": 12.0,
                        "pct_retail": 12.9,
                        "pct_other_sectors": 28.3,
                    },
                    {
                        "cohort": "2_Graph_Visible_2Hop_Cascade",
                        "business_count": 86,
                        "avg_poverty_pct": 21.8,
                        "avg_no_vehicle_pct": 60.0,
                        "avg_assistance_pct": 13.9,
                        "avg_median_income_usd": 70000.0,
                        "pct_food_hospitality": 31.4,
                        "pct_manufacturing": 9.3,
                        "pct_prof_services": 25.6,
                        "pct_other_services": 7.0,
                        "pct_retail": 0.0,
                        "pct_other_sectors": 26.7,
                    },
                    {
                        "cohort": "3_Recommended_Grantees",
                        "business_count": 3,
                        "avg_poverty_pct": 28.8,
                        "avg_no_vehicle_pct": 65.0,
                        "avg_assistance_pct": 18.0,
                        "avg_median_income_usd": 45000.0,
                        "pct_food_hospitality": 0.0,
                        "pct_manufacturing": 66.7,
                        "pct_prof_services": 0.0,
                        "pct_other_services": 0.0,
                        "pct_retail": 33.3,
                        "pct_other_sectors": 0.0,
                    },
                ]
            if "WITH best_paths AS" in sql:
                return [
                    {"business_id": "A1", "name": "Anchor Foods", "legal_name": "Anchor Foods LLC", "address": "10 A", "naics4": "3119", "exposed_2hop": 11, "weighted_exp": 1.2, "has_sba": False, "tract_poverty_pct": 28.0},
                    {"business_id": "A3", "name": "Mission Printworks", "legal_name": "MP Inc", "address": "10 B", "naics4": "3231", "exposed_2hop": 6, "weighted_exp": 0.7, "has_sba": True, "tract_poverty_pct": 24.0},
                    {"business_id": "H1", "name": "Waymo", "legal_name": "Waymo LLC", "address": "10 C", "naics4": "5182", "exposed_2hop": 20, "weighted_exp": 3.0, "has_sba": False, "tract_poverty_pct": 20.0},
                    {"business_id": "L1", "name": "Tenderloin Bodega", "legal_name": "TB LLC", "address": "10 D", "naics4": "4451", "exposed_2hop": 0, "weighted_exp": 0.0, "has_sba": False, "tract_poverty_pct": 34.5},
                ]
            return base_router(sql, cfg)

        routing_client = _RoutingBigQueryClient(combined_router)

        test_agent = LlmAgent(
            name="main_street_advisor",
            model=_ScriptedAdkLlm(),
            instruction=agent_module.SYSTEM_INSTRUCTION,
            tools=[
                tools.get_sample_applicant_queue,
                tools.search_corridor_businesses,
                tools.trace_supply_cascade,
                tools.trace_anchor_footfall_cascade,
                tools.evaluate_applicant_queue,
                tools.run_corridor_equity_audit,
            ],
        )

        async def _run() -> tuple[list[str], list[str], str]:
            session_service = InMemorySessionService()
            session = await session_service.create_session(
                app_name="main_street_advisor", user_id="validator"
            )
            runner = Runner(
                agent=test_agent,
                app_name="main_street_advisor",
                session_service=session_service,
            )
            called_tools: list[str] = []
            tool_responses: list[str] = []
            final_text = ""

            msg = types.Content(
                role="user",
                parts=[types.Part(text="Evaluate today's $50,000 sample queue and draft the Friday Grant Memo.")],
            )
            async for event in runner.run_async(
                user_id="validator", session_id=session.id, new_message=msg
            ):
                if event.content and event.content.parts:
                    for part in event.content.parts:
                        if getattr(part, "function_call", None):
                            called_tools.append(part.function_call.name)
                        if getattr(part, "function_response", None):
                            tool_responses.append(part.function_response.name)
                        if getattr(part, "text", None) and event.is_final_response():
                            final_text += part.text
            return called_tools, tool_responses, final_text

        with patch.object(tools, "_client", return_value=routing_client):
            called, responded, memo = asyncio.run(_run())

        self.assertEqual(
            called,
            [
                "get_sample_applicant_queue",
                "evaluate_applicant_queue",
                "run_corridor_equity_audit",
            ],
        )
        self.assertEqual(responded, called)
        for section in [
            "1. Recommended Allocation",
            "2. Cascade Protected (Named)",
            "3. Actual Graph Traversal Shown",
            "4. Why These & Not the Runner-Up",
            "5. Counterfactual Assumption & Sensitivity",
            "6. Honest Evidence, Limitations & Unapplied Dependencies",
            "7. Neighborhood Demographics & Equity Audit",
        ]:
            self.assertIn(section, memo)


# ---------------------------------------------------------------------------
# 12. FastAPI Executive Grant Officer Server Endpoints Validation
# ---------------------------------------------------------------------------


class TestServerEndpoints(unittest.TestCase):
    """Validate FastAPI server.py endpoints, request validation, and UI delivery."""

    def setUp(self) -> None:
        self.client = TestClient(server.app)

    def test_server_index_serves_html(self) -> None:
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/html", resp.headers["content-type"])
        self.assertIn("Main Street Relief Grant Advisor", resp.text)
        self.assertIn("Friday Grant Memo", resp.text)

    def test_server_health_metadata(self) -> None:
        resp = self.client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["model"], agent_module.MODEL_NAME)
        self.assertIn("vertex_location", data)
        self.assertIn("project_id", data)
        self.assertIn("dataset", data)
        self.assertIsInstance(data["mcp_enabled"], bool)

    def test_server_corridor_queue(self) -> None:
        mock_queue = {
            "corridor": "Central Market, San Francisco",
            "applicant_business_ids": ["B001", "B002"],
        }
        with patch.object(server, "get_sample_applicant_queue", return_value=mock_queue):
            resp = self.client.get("/api/corridor")
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["model"], agent_module.MODEL_NAME)
            self.assertEqual(data["queue"]["corridor"], "Central Market, San Francisco")

    def test_server_search_endpoint(self) -> None:
        mock_results = {"match_count": 1, "businesses": [{"name": "Market Cafe"}]}
        with patch.object(server, "search_corridor_businesses", return_value=mock_results):
            resp = self.client.get("/api/search?q=Market&limit=10")
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["match_count"], 1)

    def test_server_evaluate_endpoint_success_and_error(self) -> None:
        mock_eval = {
            "total_budget_usd": 50000.0,
            "recommended_portfolio": [
                {"business_id": "A1", "allocation_track": "supply_cascade_protection"}
            ],
        }
        with patch.object(server, "evaluate_applicant_queue", return_value=mock_eval), \
             patch.object(server, "trace_supply_cascade", return_value={"hops": 2}), \
             patch.object(server, "run_corridor_equity_audit", return_value={"cohort_comparison": []}), \
             patch.object(server, "trace_anchor_footfall_cascade", return_value={"blocks": []}):
            resp = self.client.post(
                "/api/evaluate",
                json={"business_ids": ["A1"], "total_budget": 50000.0},
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["model"], agent_module.MODEL_NAME)
            self.assertIn("A1", data["traces"])

        # Error case: evaluate returns error dict -> HTTP 400
        with patch.object(server, "evaluate_applicant_queue", return_value={"error": "Invalid queue"}):
            resp_err = self.client.post(
                "/api/evaluate",
                json={"business_ids": ["BAD_ID"]},
            )
            self.assertEqual(resp_err.status_code, 400)
            self.assertIn("Invalid queue", resp_err.json()["detail"])

    def test_server_chat_endpoint(self) -> None:
        async def fake_run_async(*args: Any, **kwargs: Any) -> AsyncGenerator[Any, None]:
            part = types.Part(text="Memo response from Gemini 4 Neon")
            event = MagicMock()
            event.content = types.Content(role="model", parts=[part])
            event.is_final_response.return_value = True
            yield event

        with patch.object(server._RUNNER, "run_async", side_effect=fake_run_async):
            resp = self.client.post("/api/chat", json={"message": "Draft memo"})
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertIn("Memo response", data["reply"])
            self.assertTrue(data["session_id"])


# ---------------------------------------------------------------------------
# 13. Optional Live Cloud Validation (--live)
# ---------------------------------------------------------------------------


class TestLiveCloudValidation(unittest.TestCase):
    """Live integration tests against BigQuery, BigQuery MCP, and Vertex AI ADK Runner."""

    @classmethod
    def setUpClass(cls) -> None:
        try:
            import google.auth
            import google.auth.exceptions
            _, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        except google.auth.exceptions.DefaultCredentialsError as e:
            raise unittest.SkipTest(
                f"Google Cloud Application Default Credentials (ADC) not found: {e}. "
                "To run live cloud validation, authenticate first using: "
                "'gcloud auth application-default login' or set GOOGLE_APPLICATION_CREDENTIALS."
            )
        except Exception as e:
            raise unittest.SkipTest(f"Google Cloud authentication failed: {e}")

    def test_live_all_six_tools_and_mcp_headers(self) -> None:
        try:
            headers = bq_mcp._get_adc_headers()
        except Exception as e:
            self.skipTest(f"Unable to obtain ADC headers for BigQuery MCP: {e}")

        self.assertTrue(headers["Authorization"].startswith("Bearer "))

        try:
            queue = tools.get_sample_applicant_queue()
        except Exception as e:
            self.skipTest(f"Live BigQuery connection or dataset unavailable: {e}")

        self.assertGreaterEqual(len(queue["applicant_business_ids"]), 1)

        search = tools.search_corridor_businesses(limit=5)
        self.assertGreaterEqual(search["match_count"], 1)

        eval_res = tools.evaluate_applicant_queue(
            queue["applicant_business_ids"], total_budget=50000.0
        )
        self.assertEqual(eval_res["total_allocated_usd"], 50000.0)
        self.assertEqual(eval_res["unallocated_budget_usd"], 0.0)
        self.assertGreaterEqual(len(eval_res["recommended_portfolio"]), 1)

        top_id = eval_res["recommended_portfolio"][0]["business_id"]
        cascade = tools.trace_supply_cascade(top_id, max_hops=2)
        self.assertIn("gql_traversal_summary", cascade)

        anchor = tools.trace_anchor_footfall_cascade(top_blocks=3)
        self.assertIn("top_employer_blocks", anchor)

        rec_ids = [p["business_id"] for p in eval_res["recommended_portfolio"]]
        audit = tools.run_corridor_equity_audit(rec_ids)
        self.assertEqual(len(audit["cohort_comparison"]), 3)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate the NYC-13 Main Street Relief Grant Advisor agent application."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Also run live GCP integration checks (requires ADC, BigQuery dataset, and Vertex AI).",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose test output.")
    args, remaining = parser.parse_known_args()

    loader = unittest.TestLoader()
    suite = unittest.TestSuite()

    offline_classes = [
        TestProjectStructureAndConfig,
        TestAgentDefinitionAndSystemInstruction,
        TestBigQueryMcpIntegration,
        TestPureHelpersAndGrantLeverage,
        TestSearchCorridorBusinesses,
        TestTraceSupplyCascade,
        TestTraceAnchorFootfallCascade,
        TestEvaluateApplicantQueue,
        TestRunCorridorEquityAudit,
        TestGetSampleApplicantQueue,
        TestServerEndpoints,
        TestAdkRunnerEndToEnd,
    ]
    for cls in offline_classes:
        suite.addTests(loader.loadTestsFromTestCase(cls))

    if args.live:
        suite.addTests(loader.loadTestsFromTestCase(TestLiveCloudValidation))

    runner = unittest.TextTestRunner(verbosity=2 if args.verbose else 1)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())

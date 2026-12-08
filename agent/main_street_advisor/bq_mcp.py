"""Google-managed BigQuery MCP server integration for ADK.

Connects to Google Cloud's managed BigQuery MCP endpoint
(https://bigquery.googleapis.com/mcp) using Application Default Credentials
(ADC) refreshed dynamically via ADK's `header_provider`.
"""

from __future__ import annotations

import os
from typing import Any

import google.auth
import google.auth.transport.requests

from google.adk.tools.mcp_tool.mcp_session_manager import (
    StreamableHTTPConnectionParams,
)
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset

BIGQUERY_MCP_URL = "https://bigquery.googleapis.com/mcp"
DEFAULT_PROJECT_ID = os.environ.get(
    "GOOGLE_CLOUD_PROJECT", "qwiklabs-gcp-00-e1b96ca01f80"
)

_CREDENTIALS = None


def _get_adc_headers(_readonly_context: Any = None) -> dict[str, str]:
    """Mint or refresh an OAuth2 Bearer token from ADC for BigQuery MCP."""
    global _CREDENTIALS
    if _CREDENTIALS is None:
        _CREDENTIALS, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
    if not _CREDENTIALS.valid or _CREDENTIALS.expired:
        _CREDENTIALS.refresh(google.auth.transport.requests.Request())
    project_id = os.environ.get("GOOGLE_CLOUD_PROJECT", DEFAULT_PROJECT_ID)
    return {
        "Authorization": f"Bearer {_CREDENTIALS.token}",
        "X-Goog-User-Project": project_id,
    }


def create_bigquery_mcp_toolset() -> McpToolset:
    """Create an ADK McpToolset connected to Google's managed BigQuery MCP server."""
    return McpToolset(
        connection_params=StreamableHTTPConnectionParams(
            url=BIGQUERY_MCP_URL,
            timeout=30.0,
        ),
        header_provider=_get_adc_headers,
        tool_filter=[
            "list_dataset_ids",
            "list_table_ids",
            "get_table_info",
            "execute_sql",
        ],
        tool_name_prefix="bq_mcp_",
    )

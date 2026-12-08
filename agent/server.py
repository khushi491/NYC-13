"""FastAPI server for the SF Main Street Relief Grant Officer UI + ADK Agent.

Serves:
  - GET  /                : Executive Grant Officer Dashboard & Printable Friday Grant Memo UI
  - GET  /api/health      : Runtime metadata (model, location, dataset)
  - GET  /api/corridor    : Active corridor metadata, sample 10-applicant queue, and search
  - GET  /api/search      : Search corridor businesses by name, legal_name, address, or NAICS
  - POST /api/evaluate    : Full Friday Grant Memo evaluation (GQL cascades, overlap, equity audit, anchor risk)
  - POST /api/chat        : Live ADK agent chat powered by Gemini 4 Neon + BigQuery Property Graph + BigQuery MCP
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from typing import Any
import uuid

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

load_dotenv(Path(__file__).parent / "main_street_advisor" / ".env")

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from main_street_advisor.agent import MODEL_NAME, root_agent
from main_street_advisor.tools import (
    DATASET,
    PROJECT_ID,
    evaluate_applicant_queue,
    get_sample_applicant_queue,
    run_corridor_equity_audit,
    search_corridor_businesses,
    trace_anchor_footfall_cascade,
    trace_supply_cascade,
)

APP_NAME = "main_street_advisor"
STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(
    title="SF Main Street Relief Grant Advisor",
    description="Executive Grant Officer UI & ADK Agent backed by BigQuery Property Graphs and Gemini 4 Neon.",
    version="2.0.0",
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_SESSION_SERVICE = InMemorySessionService()
_RUNNER = Runner(
    agent=root_agent,
    app_name=APP_NAME,
    session_service=_SESSION_SERVICE,
)
_CREATED_SESSIONS: set[str] = set()
_EXECUTOR = ThreadPoolExecutor(max_workers=6)


class EvaluateRequest(BaseModel):
    business_ids: list[str] = Field(default_factory=list)
    total_budget: float = Field(default=50000.0, ge=5000.0, le=500000.0)
    assume_survival_lift_per_10k: float = Field(default=0.18, ge=0.02, le=0.50)
    max_hops: int = Field(default=2, ge=2, le=3)
    reserve_equity_carveout: bool = True


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    session_id: str | None = None


@app.get("/")
async def index() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=500, detail="Frontend static/index.html not found.")
    return FileResponse(str(index_path))


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "model": MODEL_NAME,
        "vertex_location": os.environ.get("GOOGLE_CLOUD_LOCATION", "global"),
        "project_id": PROJECT_ID,
        "dataset": DATASET,
        "mcp_enabled": os.environ.get("ENABLE_BIGQUERY_MCP", "true").lower() == "true",
    }


@app.get("/api/corridor")
async def get_corridor() -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    queue = await loop.run_in_executor(_EXECUTOR, get_sample_applicant_queue)
    return {
        "model": MODEL_NAME,
        "vertex_location": os.environ.get("GOOGLE_CLOUD_LOCATION", "global"),
        "queue": queue,
    }


@app.get("/api/search")
async def search_businesses(
    q: str = Query(default="", max_length=100),
    naics: str = Query(default="", max_length=10),
    limit: int = Query(default=20, ge=1, le=30),
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        _EXECUTOR, search_corridor_businesses, q, naics, limit
    )


@app.post("/api/evaluate")
async def evaluate_queue_endpoint(req: EvaluateRequest) -> dict[str, Any]:
    loop = asyncio.get_running_loop()

    business_ids = [b.strip() for b in req.business_ids if b.strip()]
    if not business_ids:
        queue = await loop.run_in_executor(_EXECUTOR, get_sample_applicant_queue)
        business_ids = queue["applicant_business_ids"]

    evaluation = await loop.run_in_executor(
        _EXECUTOR,
        evaluate_applicant_queue,
        business_ids,
        req.total_budget,
        req.assume_survival_lift_per_10k,
        req.max_hops,
        req.reserve_equity_carveout,
    )
    if "error" in evaluation:
        raise HTTPException(status_code=400, detail=evaluation["error"])

    portfolio = evaluation.get("recommended_portfolio", [])
    cascade_grantee_ids = [
        p["business_id"]
        for p in portfolio
        if p.get("allocation_track") == "supply_cascade_protection"
    ]
    all_funded_ids = [p["business_id"] for p in portfolio]

    # Run GQL traces for every supply-cascade grantee + equity audit + anchor-closure in parallel
    trace_tasks = [
        loop.run_in_executor(_EXECUTOR, trace_supply_cascade, bid, req.max_hops, 24)
        for bid in cascade_grantee_ids
    ]
    audit_task = loop.run_in_executor(_EXECUTOR, run_corridor_equity_audit, all_funded_ids)
    anchor_task = loop.run_in_executor(_EXECUTOR, trace_anchor_footfall_cascade, 5, 10)

    results = await asyncio.gather(*trace_tasks, audit_task, anchor_task)
    traces_list = results[: len(cascade_grantee_ids)]
    equity_audit = results[len(cascade_grantee_ids)]
    anchor_cascade = results[len(cascade_grantee_ids) + 1]

    traces_by_id = {
        bid: tr for bid, tr in zip(cascade_grantee_ids, traces_list)
    }

    return {
        "model": MODEL_NAME,
        "evaluation": evaluation,
        "traces": traces_by_id,
        "equity_audit": equity_audit,
        "anchor_cascade": anchor_cascade,
    }


@app.post("/api/chat")
async def chat_with_agent(req: ChatRequest) -> dict[str, Any]:
    session_id = (req.session_id or "").strip() or str(uuid.uuid4())
    user_id = "grant_officer"

    if session_id not in _CREATED_SESSIONS:
        await _SESSION_SERVICE.create_session(
            app_name=APP_NAME,
            user_id=user_id,
            session_id=session_id,
        )
        _CREATED_SESSIONS.add(session_id)

    content = types.Content(role="user", parts=[types.Part(text=req.message)])
    tool_calls: list[dict[str, Any]] = []
    final_chunks: list[str] = []

    try:
        async for event in _RUNNER.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=content,
        ):
            if event.content and event.content.parts:
                for part in event.content.parts:
                    fc = getattr(part, "function_call", None)
                    if fc:
                        tool_calls.append(
                            {
                                "name": fc.name,
                                "args": dict(fc.args or {}),
                            }
                        )
                    txt = getattr(part, "text", None)
                    if txt and event.is_final_response():
                        final_chunks.append(txt)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Agent execution error: {exc}") from exc

    return {
        "session_id": session_id,
        "model": MODEL_NAME,
        "tool_calls": tool_calls,
        "reply": "\n".join(final_chunks).strip() or "No response generated.",
    }

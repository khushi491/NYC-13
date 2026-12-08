"""End-to-end smoke test for the Central Market Main Street Relief ADK Agent."""

from __future__ import annotations

import asyncio
from dotenv import load_dotenv

load_dotenv("main_street_advisor/.env")

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from main_street_advisor.agent import root_agent


async def main() -> None:
    session_service = InMemorySessionService()
    session = await session_service.create_session(
        app_name="main_street_advisor",
        user_id="grant_officer",
    )
    runner = Runner(
        agent=root_agent,
        app_name="main_street_advisor",
        session_service=session_service,
    )

    prompt = (
        "Tuesday 2pm: We have $50,000 in emergency Main Street micro-grant funds and "
        "10 applicants on my desk. Evaluate today's sample applicant queue for whichever "
        "corridor is currently loaded, show the actual 1-hop and 2-hop supply paths for "
        "our top recommendations, verify raw SBA 7(a) loan records via BigQuery MCP, "
        "explain which high-centrality hubs we should NOT fund, run the corridor equity "
        "audit, and draft the Friday Grant Memo."
    )
    print(f"USER: {prompt}\n" + "=" * 72)

    content = types.Content(role="user", parts=[types.Part(text=prompt)])
    async for event in runner.run_async(
        user_id="grant_officer",
        session_id=session.id,
        new_message=content,
    ):
        if event.content and event.content.parts:
            for part in event.content.parts:
                if getattr(part, "function_call", None):
                    fc = part.function_call
                    print(f"[TOOL CALL] {fc.name}({dict(fc.args or {})})")
                elif getattr(part, "text", None) and event.is_final_response():
                    print("\n" + "=" * 72 + "\nAGENT GRANT MEMO:\n" + "=" * 72)
                    print(part.text)


if __name__ == "__main__":
    asyncio.run(main())

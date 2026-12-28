"""Real stdio integration test for Module 3 T02 MCPServer (v2.4.1)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from modules.m3_tool_mcp.scripts.seed_issues import seed_issues

ROOT_DIR = Path(__file__).resolve().parent.parent


async def _exercise_mcp_stdio(db_path: Path) -> None:
    env = dict(os.environ)
    env["VIBEMEDIC_DB_PATH"] = str(db_path)
    env["VIBEMEDIC_HOST_CONFIRMED"] = "1"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "modules.m3_tool_mcp.mcp_server"],
        env=env,
        cwd=str(ROOT_DIR),
    )

    async with (
        stdio_client(params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()

        # 1) Discover all 3 primitives
        tools = {t.name for t in (await session.list_tools()).tools}
        assert tools == {"search_issues", "get_issue", "update_issue_status", "delete_issue"}

        resources = {str(r.uri) for r in (await session.list_resources()).resources}
        assert {"issue://stats", "issue://policy"}.issubset(resources)

        prompts = {p.name for p in (await session.list_prompts()).prompts}
        assert "triage_summary" in prompts

        # 2) Read resources & prompt
        stats = json.loads((await session.read_resource("issue://stats")).contents[0].text)
        assert stats["total"] == 12
        assert stats["by_priority"]["critical"] == 2

        policy = (await session.read_resource("issue://policy")).contents[0].text
        assert "open" in policy and "idempotency_key" in policy

        prompt = await session.get_prompt("triage_summary", arguments={"priority": "critical"})
        assert len(prompt.messages) >= 1
        assert "issue://stats" in prompt.messages[0].content.text

        # 3) Valid call_tool
        ok_get = await session.call_tool("get_issue", arguments={"issue_key": "VM-101"})
        assert ok_get.is_error is False
        ok_payload = json.loads(ok_get.content[0].text)
        assert ok_payload["data"]["issue_key"] == "VM-101"

        # 4) Invalid enum call_tool must return isError=True with actionable hint
        bad_upd = await session.call_tool(
            "update_issue_status",
            arguments={
                "issue_key": "VM-101",
                "new_status": "done",
                "idempotency_key": "pytest-bad-001",
            },
        )
        assert bad_upd.is_error is True
        bad_payload = json.loads(bad_upd.content[0].text)
        assert bad_payload["error_code"] == "VALIDATION_ERROR"
        assert "open, in_progress, resolved, closed" in bad_payload["hint"]


def test_mcp_server_stdio_all_primitives_and_is_error(tmp_path: Path) -> None:
    db_path = tmp_path / "m3_t02_test.db"
    assert seed_issues(db_path) == 12
    asyncio.run(_exercise_mcp_stdio(db_path))

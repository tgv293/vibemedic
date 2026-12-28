"""Real MCP stdio client demo for Module 3 T02 (spawns mcp_server.py subprocess)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m3_tool_mcp.scripts.seed_issues import seed_issues

OUTPUT_PATH = ROOT_DIR / "modules" / "m3_tool_mcp" / "outputs" / "t02_stdio_trace.json"


def _extract_tool_output(result: Any) -> dict[str, Any]:
    texts = [getattr(block, "text", "") for block in getattr(result, "content", [])]
    joined = "\n".join(t for t in texts if t)
    parsed: Any
    try:
        parsed = json.loads(joined)
    except json.JSONDecodeError:
        parsed = joined
    return {
        "isError": bool(getattr(result, "is_error", False)),
        "content": parsed,
    }


async def run_stdio_demo(db_path: Path) -> dict[str, Any]:
    env = dict(os.environ)
    env["VIBEMEDIC_DB_PATH"] = str(db_path)

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "modules.m3_tool_mcp.mcp_server"],
        env=env,
        cwd=str(ROOT_DIR),
    )

    async with (
        stdio_client(server_params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()

        tools_res = await session.list_tools()
        resources_res = await session.list_resources()
        prompts_res = await session.list_prompts()

        stats_res = await session.read_resource("issue://stats")
        policy_res = await session.read_resource("issue://policy")
        prompt_res = await session.get_prompt(
            "triage_summary", arguments={"priority": "critical"}
        )

        call_search = await session.call_tool(
            "search_issues", arguments={"priority": "critical", "limit": 5}
        )
        call_get = await session.call_tool(
            "get_issue", arguments={"issue_key": "VM-101"}
        )
        call_bad_update = await session.call_tool(
            "update_issue_status",
            arguments={
                "issue_key": "VM-101",
                "new_status": "done",
                "idempotency_key": "stdio-bad-001",
            },
        )
        call_ok_update = await session.call_tool(
            "update_issue_status",
            arguments={
                "issue_key": "VM-101",
                "new_status": "in_progress",
                "idempotency_key": "stdio-ok-001",
            },
        )

    stats_text = stats_res.contents[0].text
    policy_text = policy_res.contents[0].text
    prompt_messages = [
        {"role": m.role, "text": getattr(m.content, "text", str(m.content))}
        for m in prompt_res.messages
    ]

    return {
        "module": "m3_tool_mcp",
        "checkpoint": "T02",
        "transport": "stdio",
        "server_name": "vibemedic-issues",
        "primitives": {
            "tools": [t.name for t in tools_res.tools],
            "resources": [str(r.uri) for r in resources_res.resources],
            "prompts": [p.name for p in prompts_res.prompts],
        },
        "resources_read": {
            "issue://stats": json.loads(stats_text),
            "issue://policy": policy_text,
        },
        "prompt_fetched": {
            "name": "triage_summary",
            "arguments": {"priority": "critical"},
            "messages": prompt_messages,
        },
        "tool_calls": [
            {"tool": "search_issues", "result": _extract_tool_output(call_search)},
            {"tool": "get_issue", "result": _extract_tool_output(call_get)},
            {"tool": "update_issue_status (invalid enum)", "result": _extract_tool_output(call_bad_update)},
            {"tool": "update_issue_status (valid)", "result": _extract_tool_output(call_ok_update)},
        ],
    }


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "t02_stdio.db"
        seeded = seed_issues(db_path)
        trace = asyncio.run(run_stdio_demo(db_path))
        trace["seeded_issues"] = seeded

    OUTPUT_PATH.write_text(json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"=== T02 stdio Demo Complete -> {OUTPUT_PATH} ===")
    print("  tools:", trace["primitives"]["tools"])
    print("  resources:", trace["primitives"]["resources"])
    print("  prompts:", trace["primitives"]["prompts"])
    bad = trace["tool_calls"][2]["result"]
    ok = trace["tool_calls"][3]["result"]
    print(f"  invalid update isError={bad['isError']} hint={bad['content'].get('hint')}")
    print(f"  valid update   isError={ok['isError']} new_status={ok['content']['data']['new_status']}")


if __name__ == "__main__":
    main()

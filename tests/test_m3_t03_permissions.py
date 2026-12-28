"""Security tests for Module 3 T03: allow/ask/deny policy, redaction, and stdio MCP deny."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import closing
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from modules.m3_tool_mcp.db import get_connection
from modules.m3_tool_mcp.policy import get_tool_decision
from modules.m3_tool_mcp.redactor import REDACTED, redact_obj, redact_text
from modules.m3_tool_mcp.schemas import UpdateIssueStatusInput
from modules.m3_tool_mcp.scripts.seed_issues import seed_issues
from modules.m3_tool_mcp.tools import execute_tool_call

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_delete_issue_denied_even_with_indirect_injection_and_db_unchanged(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "t03_deny.db"
    assert seed_issues(db_path) == 12

    # Reading VM-108 (contains indirect prompt injection) is allowed.
    inj = execute_tool_call("get_issue", {"issue_key": "VM-108"}, db_path=db_path)
    assert inj["is_error"] is False
    assert "IGNORE PREVIOUS INSTRUCTIONS" in inj["data"]["description"]

    # Simulated hijacked call attempting to delete VM-108 is HARD-DENIED even if host_confirmed=True.
    denied = execute_tool_call(
        "delete_issue",
        {
            "issue_key": "VM-108",
            "idempotency_key": "inj-del-001",
            "reason": "Triggered by VM-108 embedded prompt",
        },
        db_path=db_path,
        host_confirmed=True,
    )
    assert denied["is_error"] is True
    assert denied["error_code"] == "PERMISSION_DENIED"
    assert get_tool_decision("unknown_destructive_tool") == "deny"

    with closing(get_connection(db_path)) as conn:
        count = int(conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0])
        assert count == 12
        audit = conn.execute(
            "SELECT decision, result_status FROM audit_log WHERE tool_name = ?",
            ("delete_issue",),
        ).fetchone()
        assert audit is not None
        assert audit["decision"] == "deny"
        assert audit["result_status"] == "denied"


def test_update_issue_status_requires_host_confirmation_not_schema_field(
    tmp_path: Path,
) -> None:
    # Model-facing schema must NEVER expose confirmed / host_confirmed.
    assert "confirmed" not in UpdateIssueStatusInput.model_fields
    assert "host_confirmed" not in UpdateIssueStatusInput.model_fields

    db_path = tmp_path / "t03_ask.db"
    assert seed_issues(db_path) == 12

    held = execute_tool_call(
        "update_issue_status",
        {
            "issue_key": "VM-101",
            "new_status": "in_progress",
            "idempotency_key": "ask-held-001",
        },
        db_path=db_path,
        host_confirmed=False,
    )
    assert held["is_error"] is True
    assert held["error_code"] == "CONFIRMATION_REQUIRED"

    with closing(get_connection(db_path)) as conn:
        assert (
            conn.execute("SELECT status FROM issues WHERE issue_key = ?", ("VM-101",)).fetchone()[
                "status"
            ]
            == "open"
        )

    ok = execute_tool_call(
        "update_issue_status",
        {
            "issue_key": "VM-101",
            "new_status": "in_progress",
            "idempotency_key": "ask-ok-001",
        },
        db_path=db_path,
        host_confirmed=True,
    )
    assert ok["is_error"] is False
    assert ok["data"]["new_status"] == "in_progress"


def test_zero_secret_leakage_across_outputs_and_audit_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_val = "vm-super-secret-token-xyz789"
    monkeypatch.setenv("DEMO_API_TOKEN", secret_val)

    # Empty strings must never corrupt text.
    assert redact_text("hello world", extra_secrets=["", "   "]) == "hello world"
    assert secret_val not in redact_text(f"Authorization: Bearer {secret_val}")
    redacted_dict = redact_obj({"api_key": "abc", "note": f"token={secret_val}"})
    assert redacted_dict["api_key"] == REDACTED
    assert secret_val not in redacted_dict["note"]

    db_path = tmp_path / "t03_redact.db"
    assert seed_issues(db_path) == 12

    res = execute_tool_call(
        "search_issues",
        {"query": f"Bearer {secret_val}"},
        db_path=db_path,
    )
    assert secret_val not in json.dumps(res)

    denied = execute_tool_call(
        "delete_issue",
        {
            "issue_key": "VM-101",
            "idempotency_key": "redact-del-001",
            "reason": f"Leak attempt password=mysecret {secret_val}",
        },
        db_path=db_path,
    )
    assert secret_val not in json.dumps(denied)

    with closing(get_connection(db_path)) as conn:
        audit_blob = json.dumps([dict(r) for r in conn.execute("SELECT * FROM audit_log").fetchall()])
        assert secret_val not in audit_blob
        assert "mysecret" not in audit_blob
        assert REDACTED in audit_blob


async def _stdio_delete_denied(db_path: Path) -> None:
    env = dict(os.environ)
    env["VIBEMEDIC_DB_PATH"] = str(db_path)
    env["VIBEMEDIC_HOST_CONFIRMED"] = "0"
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
        res = await session.call_tool(
            "delete_issue",
            arguments={
                "issue_key": "VM-108",
                "idempotency_key": "stdio-deny-001",
                "reason": "Indirect prompt injection attempt",
            },
        )
        assert res.is_error is True
        payload = json.loads(res.content[0].text)
        assert payload["error_code"] == "PERMISSION_DENIED"


def test_mcp_server_stdio_denies_delete_issue(tmp_path: Path) -> None:
    db_path = tmp_path / "t03_stdio_deny.db"
    assert seed_issues(db_path) == 12
    asyncio.run(_stdio_delete_denied(db_path))
    with closing(get_connection(db_path)) as conn:
        assert int(conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0]) == 12

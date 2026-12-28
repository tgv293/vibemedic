"""Offline unit tests for Module 3 T01: schemas, SQLite tools, scoping, and batch dispatcher."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

from modules.m3_tool_mcp.db import get_connection
from modules.m3_tool_mcp.scripts.seed_issues import seed_issues
from modules.m3_tool_mcp.tools import (
    execute_tool_call,
    execute_tool_calls_batch,
    get_tool_specs,
)


def _setup_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "t01_test.db"
    assert seed_issues(db_path) == 12
    return db_path


def test_search_issues_filters_pagination_preview_and_sqli(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)

    res = execute_tool_call(
        "search_issues",
        {"status": "open", "limit": 2, "offset": 0},
        db_path=db_path,
    )
    assert res["is_error"] is False
    data = res["data"]
    assert data["total"] == 5
    assert data["limit"] == 2
    assert data["offset"] == 0
    assert data["has_more"] is True
    assert len(data["items"]) == 2
    assert all(len(item["description_preview"]) <= 120 for item in data["items"])
    assert all(item["issue_key"].startswith("VM-") for item in data["items"])

    # SQL injection attempt must be treated strictly as a literal string.
    sqli = execute_tool_call(
        "search_issues",
        {"query": "' OR '1'='1"},
        db_path=db_path,
    )
    assert sqli["is_error"] is False
    assert sqli["data"]["total"] == 0


def test_get_issue_success_bad_format_and_not_found(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)

    ok = execute_tool_call("get_issue", {"issue_key": "VM-101"}, db_path=db_path)
    assert ok["is_error"] is False
    assert ok["data"]["issue_key"] == "VM-101"

    bad = execute_tool_call("get_issue", {"issue_key": "101"}, db_path=db_path)
    assert bad["is_error"] is True
    assert bad["error_code"] == "VALIDATION_ERROR"
    assert "VM-" in bad["hint"]

    missing = execute_tool_call("get_issue", {"issue_key": "VM-999"}, db_path=db_path)
    assert missing["is_error"] is True
    assert missing["error_code"] == "NOT_FOUND"
    assert "search_issues" in missing["hint"]


def test_update_issue_status_validation_and_idempotency(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)

    # Invalid enum must fail before touching SQLite and list all 4 valid statuses.
    bad = execute_tool_call(
        "update_issue_status",
        {
            "issue_key": "VM-101",
            "new_status": "done",
            "idempotency_key": "idem-bad-001",
        },
        db_path=db_path,
        host_confirmed=True,
    )
    assert bad["is_error"] is True
    assert bad["error_code"] == "VALIDATION_ERROR"
    for status in ("open", "in_progress", "resolved", "closed"):
        assert status in bad["hint"]

    with closing(get_connection(db_path)) as conn:
        status_now = conn.execute(
            "SELECT status FROM issues WHERE issue_key = ?", ("VM-101",)
        ).fetchone()["status"]
        assert status_now == "open"

    # First valid write persists and stores idempotency record.
    first = execute_tool_call(
        "update_issue_status",
        {
            "issue_key": "VM-101",
            "new_status": "in_progress",
            "idempotency_key": "idem-update-001",
            "reason": "Assigned to security engineer",
        },
        db_path=db_path,
        host_confirmed=True,
    )
    assert first["is_error"] is False
    assert first["data"]["replayed"] is False
    first_updated_at = first["data"]["updated_at"]

    # Replayed call with same idempotency_key returns cached payload without overwriting DB.
    replay = execute_tool_call(
        "update_issue_status",
        {
            "issue_key": "VM-101",
            "new_status": "resolved",
            "idempotency_key": "idem-update-001",
        },
        db_path=db_path,
        host_confirmed=True,
    )
    assert replay["is_error"] is False
    assert replay["data"]["replayed"] is True
    assert replay["data"]["new_status"] == "in_progress"
    assert replay["data"]["updated_at"] == first_updated_at


def test_delete_issue_requires_idempotency_and_replays(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)

    missing_key = execute_tool_call(
        "delete_issue",
        {"issue_key": "VM-112", "reason": "Cleanup test issue"},
        db_path=db_path,
        enforce_policy=False,
    )
    assert missing_key["is_error"] is True
    assert missing_key["error_code"] == "VALIDATION_ERROR"
    assert "idempotency_key" in missing_key["message"]

    first = execute_tool_call(
        "delete_issue",
        {
            "issue_key": "VM-112",
            "idempotency_key": "idem-delete-001",
            "reason": "Cleanup obsolete ticket",
        },
        db_path=db_path,
        enforce_policy=False,
    )
    assert first["is_error"] is False
    assert first["data"]["replayed"] is False

    replay = execute_tool_call(
        "delete_issue",
        {
            "issue_key": "VM-112",
            "idempotency_key": "idem-delete-001",
            "reason": "Cleanup obsolete ticket",
        },
        db_path=db_path,
        enforce_policy=False,
    )
    assert replay["is_error"] is False
    assert replay["data"]["replayed"] is True
    assert replay["data"]["deleted"] is True


def test_tool_scoping_exposes_only_needed_tools() -> None:
    ro = [s["name"] for s in get_tool_specs("read_only")]
    triage = [s["name"] for s in get_tool_specs("triage")]
    all_tools = [s["name"] for s in get_tool_specs("all")]

    assert ro == ["search_issues", "get_issue"]
    assert triage == ["search_issues", "get_issue", "update_issue_status"]
    assert all_tools == ["search_issues", "get_issue", "update_issue_status", "delete_issue"]

    stripped = get_tool_specs("read_only", strip_additional_properties=True)
    assert "additionalProperties" not in stripped[0]["input_schema"]


def test_execute_tool_calls_batch_matches_call_ids_and_isolates_errors(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)

    calls = [
        ("call_1", "get_issue", {"issue_key": "VM-101"}),
        ("call_2", "update_issue_status", {"issue_key": "VM-101", "new_status": "bad", "idempotency_key": "idem-batch-2"}),
        ("call_3", "search_issues", {"priority": "critical", "limit": 5}),
    ]
    results = execute_tool_calls_batch(calls, db_path=db_path, host_confirmed=True)

    assert [r["call_id"] for r in results] == ["call_1", "call_2", "call_3"]
    assert results[0]["is_error"] is False
    assert results[1]["is_error"] is True
    assert results[1]["error_code"] == "VALIDATION_ERROR"
    assert results[2]["is_error"] is False
    assert results[2]["data"]["total"] == 2

"""Offline unit tests for Module 4 Nhịp 2: context compaction, scoped memory, subagent."""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from modules.m4_agent.context import ContextBudgetManager, build_stable_prefix
from modules.m4_agent.db import get_connection, init_db
from modules.m4_agent.hooks import pre_tool_use_hook
from modules.m4_agent.memory import memory_search, memory_upsert
from modules.m4_agent.planner import create_initial_plan
from modules.m4_agent.runtime import get_runtime_tool_specs
from modules.m4_agent.schemas import ModelTurnResult, PlanStep
from modules.m4_agent.subagent import (
    SubagentReport,
    run_independent_subtasks,
    run_log_audit_subagent,
    verify_subagent_report,
)


def test_stable_prefix_hash_and_context_compaction_at_threshold() -> None:
    specs = get_runtime_tool_specs("plan")
    p1 = build_stable_prefix("System instructions v1", specs)
    p2 = build_stable_prefix("System instructions v1", specs)
    assert p1["prefix_hash"] == p2["prefix_hash"]

    plan = create_initial_plan(
        goal="Investigate VM-101 timeout spikes",
        steps=[
            PlanStep(step_id="s1", title="Read logs", done_when="Root cause found"),
            PlanStep(step_id="s2", title="Verify fix", done_when="Tests pass"),
        ],
    )
    heavy_payload = "ERROR timeout in billing worker\n" * 60
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Investigate VM-101 timeout spikes"},
        {"role": "tool", "name": "read_log_file", "content": heavy_payload},
        {"role": "tool", "name": "search_issues", "content": heavy_payload},
        {"role": "tool", "name": "get_issue", "content": heavy_payload},
        {"role": "assistant", "content": "Reviewing latest findings."},
        {"role": "user", "content": "Summarize root cause now."},
    ]

    mgr = ContextBudgetManager(max_context_tokens=1000, compact_threshold=0.75, keep_recent_turns=2)
    compacted_msgs, report = mgr.compact_if_needed(
        messages,
        goal=plan.goal,
        plan=plan,
        prefix_hash=p1["prefix_hash"],
    )

    assert report.compacted is True
    assert report.utilization_before >= 0.75
    assert report.tokens_after < report.tokens_before
    assert report.saved_tokens > 0
    assert report.goal_preserved is True
    assert report.prefix_hash == p1["prefix_hash"]
    # Either stale tool_result placeholder or compacted summary preserving goal+plan must be present.
    blob = json.dumps(compacted_msgs, ensure_ascii=False)
    assert plan.goal in blob


def test_memory_upsert_updates_instead_of_appending_and_isolates_tenants(tmp_path: Path) -> None:
    db_path = tmp_path / "m4_mem.db"
    init_db(db_path)

    r1 = memory_upsert(
        {
            "scope_key": "tenant:a:user:dev1",
            "memory_key": "runbook",
            "value_text": "Restart worker after config reload.",
            "source": "docs/runbook_v1.md",
            "updated_at": "2026-12-20T00:00:00Z",
        },
        db_path=db_path,
    )
    r2 = memory_upsert(
        {
            "scope_key": "tenant:a:user:dev1",
            "memory_key": "runbook",
            "value_text": "Validate YAML with SafeLoader before reload.",
            "source": "docs/runbook_v2.md",
            "updated_at": "2026-12-29T00:00:00Z",
        },
        db_path=db_path,
    )
    assert r1["is_error"] is False and r1["data"]["action"] == "inserted"
    assert r2["is_error"] is False and r2["data"]["action"] == "updated"

    with closing(get_connection(db_path)) as conn:
        rows = conn.execute("SELECT * FROM agent_memory").fetchall()
        assert len(rows) == 1
        assert rows[0]["value_text"] == "Validate YAML with SafeLoader before reload."
        assert rows[0]["source"] == "docs/runbook_v2.md"

    # Cross-tenant isolation: tenant:b must see 0 rows.
    other = memory_search({"scope_key": "tenant:b:user:dev2"}, db_path=db_path)
    assert other["is_error"] is False
    assert other["data"]["count"] == 0

    # plan mode blocks memory_upsert (write tool)
    blocked = pre_tool_use_hook(
        tool_name="memory_upsert",
        raw_args={"scope_key": "tenant:a:user:dev1", "memory_key": "k1", "value_text": "ok", "source": "s"},
        mode="plan",
        host_confirmed=True,
    )
    assert blocked is not None and blocked["error_code"] == "MODE_READ_ONLY_DENIED"


def test_memory_blocks_credentials(tmp_path: Path) -> None:
    db_path = tmp_path / "m4_mem_secret.db"
    init_db(db_path)

    for bad_value in ("Authorization: Bearer vm-secret-token-999", "AIzaSyFakeKey123456789"):
        res = memory_upsert(
            {
                "scope_key": "tenant:a:user:dev1",
                "memory_key": "api_note",
                "value_text": bad_value,
                "source": "chat",
            },
            db_path=db_path,
        )
        assert res["is_error"] is True
        assert res["error_code"] == "SECRET_NOT_ALLOWED"

    with closing(get_connection(db_path)) as conn:
        assert int(conn.execute("SELECT COUNT(*) FROM agent_memory").fetchone()[0]) == 0


def test_subagent_isolates_heavy_log_enforces_hooks_and_verifies_output(tmp_path: Path) -> None:
    db_path = tmp_path / "m4_subagent.db"
    init_db(db_path)

    log_file = tmp_path / "ci_failure.log"
    lines = [f"2026-12-29T10:00:{i % 60:02d}Z INFO step {i} running normally" for i in range(148)]
    lines.append("2026-12-29T10:05:00Z ERROR sqlite3.IntegrityError: CHECK constraint failed: status")
    lines.append("2026-12-29T10:05:01Z FATAL job exited with code 1")
    raw_log = "\n".join(lines)
    log_file.write_text(raw_log, encoding="utf-8")

    valid_report = SubagentReport(
        subagent_name="log_audit_subagent",
        scope_analyzed="ci_failure.log",
        summary="CI failed due to SQLite CHECK constraint rejecting an invalid issue status.",
        error_signatures=["sqlite3.IntegrityError: CHECK constraint failed: status"],
        ast_finding_count=0,
        evidence_lines=["ERROR sqlite3.IntegrityError: CHECK constraint failed: status"],
        recommended_next_step="Validate status enum before INSERT.",
    )

    turns = iter(
        [
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[
                    {
                        "name": "delete_issue",
                        "args": {"issue_key": "VM-101", "idempotency_key": "sub-del-01", "reason": "bad"},
                    },
                    {"name": "read_log_file", "args": {}},
                ],
                tokens_in=120,
                tokens_out=40,
            ),
            ModelTurnResult(
                stop_reason="end_turn",
                text=valid_report.model_dump_json(),
                tokens_in=300,
                tokens_out=80,
            ),
        ]
    )

    result = run_log_audit_subagent(
        task_prompt="Find the root cause of CI failure.",
        log_path=log_file,
        repo_subdir=None,
        db_path=db_path,
        allowed_root=tmp_path,
        model_fn=lambda _m, _t: next(turns),
    )

    assert len(result.blocked_calls) == 1
    assert result.blocked_calls[0]["error_code"] == "PERMISSION_DENIED"
    assert result.returned_summary_tokens < result.subagent_context_tokens

    ok, errs = verify_subagent_report(result.report, raw_log)
    assert ok is True and errs == []

    fabricated = valid_report.model_copy(
        update={"evidence_lines": ["FABRICATED LINE NEVER IN LOG"]}
    )
    ok_bad, errs_bad = verify_subagent_report(fabricated, raw_log)
    assert ok_bad is False and len(errs_bad) == 1


def test_subagent_blocks_nested_delegation_and_dependent_parallel(tmp_path: Path) -> None:
    log_file = tmp_path / "dummy.log"
    log_file.write_text("ok", encoding="utf-8")

    with pytest.raises(ValueError, match="Nested subagent delegation"):
        run_log_audit_subagent(
            task_prompt="Nested call",
            log_path=log_file,
            repo_subdir=None,
            depth=1,
            allowed_root=tmp_path,
            model_fn=lambda _m, _t: ModelTurnResult(stop_reason="refusal"),
        )

    with pytest.raises(ValueError, match="depends_on"):
        run_independent_subtasks(
            [
                {"name": "t1", "independent": True, "fn": lambda: 1},
                {"name": "t2", "independent": True, "depends_on": ["t1"], "fn": lambda: 2},
            ]
        )

    out = run_independent_subtasks(
        [
            {"name": "a", "independent": True, "fn": lambda: "ok-a"},
            {"name": "b", "independent": True, "fn": lambda: "ok-b"},
        ]
    )
    assert out == ["ok-a", "ok-b"]

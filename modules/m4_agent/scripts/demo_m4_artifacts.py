"""Offline artifact generator for Module 4 (A01, A02, A05, A06, A07) — 0 API calls."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m3_tool_mcp.redactor import DEFAULT_SECRET_ENV_VARS, redact_text
from modules.m3_tool_mcp.scripts.seed_issues import seed_issues
from modules.m4_agent.checkpoints import export_progress_markdown, load_checkpoint
from modules.m4_agent.context import ContextBudgetManager, build_stable_prefix
from modules.m4_agent.db import get_connection, init_db
from modules.m4_agent.loop import run_agent_loop
from modules.m4_agent.memory import memory_search, memory_upsert
from modules.m4_agent.planner import create_initial_plan, make_step_idempotency_key
from modules.m4_agent.runtime import get_runtime_tool_specs
from modules.m4_agent.schemas import LoopLimits, ModelTurnResult, PlanStep
from modules.m4_agent.subagent import (
    SubagentReport,
    run_log_audit_subagent,
    verify_subagent_report,
)

OUTPUTS_DIR = ROOT_DIR / "modules" / "m4_agent" / "outputs"
DEMO_SECRET = "vm-m4-artifact-secret-123456"


def _redact_strings_only(obj: Any) -> Any:
    """Redact credential values inside strings without hiding numeric token-metric keys."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {k: _redact_strings_only(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_strings_only(item) for item in obj]
    return obj


def _write_json(filename: str, payload: dict[str, Any]) -> Path:
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    safe = _redact_strings_only(payload)
    raw = json.dumps(safe, ensure_ascii=False, indent=2)
    leaks = 0
    for var_name in DEFAULT_SECRET_ENV_VARS:
        val = os.getenv(var_name, "").strip()
        if val and len(val) >= 6:
            leaks += raw.count(val)
    leaks += raw.count(DEMO_SECRET)
    safe["secret_leak_count"] = leaks
    out_path = OUTPUTS_DIR / filename
    out_path.write_text(json.dumps(safe, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def _generate_a01(tmp_root: Path) -> dict[str, Any]:
    db_path = tmp_root / "a01.db"
    init_db(db_path)
    seed_issues(db_path)
    plan = create_initial_plan(
        goal="Verify bounded loop exits",
        steps=[PlanStep(step_id="s1", title="Check bounds", done_when="Exit cleanly")],
    )

    cap_res = run_agent_loop(
        run_id="a01-step-cap",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        limits=LoopLimits(max_turns=3),
        model_fn=lambda _m, _t: ModelTurnResult(stop_reason="pause_turn"),
    )

    osc_seq = iter(
        [
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[{"name": "get_issue", "args": {"issue_key": "VM-101"}}],
            ),
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[{"name": "get_issue", "args": {"issue_key": "VM-102"}}],
            ),
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[{"name": "get_issue", "args": {"issue_key": "VM-101"}}],
            ),
        ]
    )
    osc_res = run_agent_loop(
        run_id="a01-oscillation",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        limits=LoopLimits(max_turns=10, repeat_limit=5),
        model_fn=lambda _m, _t: next(osc_seq),
    )

    refusal_res = run_agent_loop(
        run_id="a01-refusal",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        model_fn=lambda _m, _t: ModelTurnResult(
            stop_reason="refusal", text="Policy refusal."
        ),
    )

    data = {
        "checkpoint": "A01",
        "cases": [
            {
                "case": "step_cap",
                "exit_reason": cap_res["exit_reason"],
                "turns_used": cap_res["turns_used"],
            },
            {
                "case": "no_progress_oscillation",
                "exit_reason": osc_res["exit_reason"],
                "turns_used": osc_res["turns_used"],
            },
            {
                "case": "refusal_no_retry",
                "exit_reason": refusal_res["exit_reason"],
                "turns_used": refusal_res["turns_used"],
                "warnings": refusal_res["warnings"],
            },
        ],
    }
    _write_json("a01_loop_limits_trace.json", data)
    return data


def _generate_a02(tmp_root: Path) -> dict[str, Any]:
    db_path = tmp_root / "a02.db"
    init_db(db_path)
    seed_issues(db_path)
    run_id = "run-a02-demo"
    step1_key = make_step_idempotency_key(run_id, "s1")
    plan = create_initial_plan(
        goal="Update VM-101 to in_progress and verify read-back after resume",
        steps=[
            PlanStep(
                step_id="s1",
                title="Update VM-101 status",
                tool_hint="update_issue_status",
                done_when="VM-101 status is in_progress",
            ),
            PlanStep(
                step_id="s2",
                title="Read back VM-101",
                tool_hint="get_issue",
                done_when="Read-back confirms status is in_progress",
            ),
        ],
    )

    pass1 = run_agent_loop(
        run_id=run_id,
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        mode="execute",
        host_confirmed=True,
        limits=LoopLimits(max_turns=1),
        model_fn=lambda _m, _t: ModelTurnResult(
            stop_reason="tool_use",
            tool_calls=[
                {
                    "name": "update_issue_status",
                    "step_id": "s1",
                    "args": {
                        "issue_key": "VM-101",
                        "new_status": "in_progress",
                        "idempotency_key": step1_key,
                        "reason": "Demo checkpoint write",
                    },
                }
            ],
        ),
    )

    ckpt = load_checkpoint(db_path, run_id)
    assert ckpt is not None
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    export_progress_markdown(ckpt, OUTPUTS_DIR / "a02_progress.md")

    with closing(get_connection(db_path)) as conn:
        updated_at_pass1 = conn.execute(
            "SELECT updated_at FROM issues WHERE issue_key = ?", ("VM-101",)
        ).fetchone()["updated_at"]

    called = {"done": False}

    def _resume_model(msgs: list[dict[str, Any]], _t: list[dict[str, Any]]) -> ModelTurnResult:
        if not called["done"]:
            called["done"] = True
            return ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[
                    {
                        "name": "update_issue_status",
                        "step_id": "s1",
                        "args": {
                            "issue_key": "VM-101",
                            "new_status": "resolved",
                            "idempotency_key": step1_key,
                        },
                    },
                    {"name": "get_issue", "step_id": "s2", "args": {"issue_key": "VM-101"}},
                ],
            )
        return ModelTurnResult(stop_reason="end_turn", text="Resumed and verified VM-101.")

    pass2 = run_agent_loop(
        run_id=run_id,
        goal="ignored_on_resume",
        plan=plan,
        db_path=db_path,
        mode="execute",
        host_confirmed=True,
        resume=True,
        limits=LoopLimits(max_turns=5),
        model_fn=_resume_model,
    )

    with closing(get_connection(db_path)) as conn:
        row_after = conn.execute(
            "SELECT status, updated_at FROM issues WHERE issue_key = ?", ("VM-101",)
        ).fetchone()

    replayed_flag = pass2["events"][0]["tool_outcomes"][0]["data"]["replayed"]
    data = {
        "checkpoint": "A02",
        "run_id": run_id,
        "idempotency_key_step1": step1_key,
        "pass1_exit_reason": pass1["exit_reason"],
        "pass1_completed_steps": pass1["completed_steps"],
        "pass2_exit_reason": pass2["exit_reason"],
        "pass2_completed_steps": pass2["completed_steps"],
        "replayed_on_retry": replayed_flag,
        "vm101_status_after": row_after["status"],
        "updated_at_unchanged": updated_at_pass1 == row_after["updated_at"],
    }
    _write_json("a02_resume_trace.json", data)
    return data


def _generate_a05(tmp_root: Path) -> dict[str, Any]:
    db_path = tmp_root / "a05.db"
    init_db(db_path)

    prefix = build_stable_prefix("VibeMedic Agent System v1", get_runtime_tool_specs("plan"))
    plan = create_initial_plan(
        goal="Diagnose VM-101 timeout spikes safely",
        steps=[
            PlanStep(step_id="s1", title="Read logs", done_when="Root cause isolated"),
            PlanStep(step_id="s2", title="Check issues", done_when="Ticket confirmed"),
        ],
    )
    heavy = "ERROR timeout in billing worker pool\n" * 60
    messages = [
        {"role": "user", "content": plan.goal},
        {"role": "tool", "name": "read_log_file", "content": heavy},
        {"role": "tool", "name": "search_issues", "content": heavy},
        {"role": "tool", "name": "get_issue", "content": heavy},
        {"role": "assistant", "content": "Reviewing findings."},
        {"role": "user", "content": "Provide final summary."},
    ]
    mgr = ContextBudgetManager(max_context_tokens=1000, compact_threshold=0.75, keep_recent_turns=2)
    _compacted, report = mgr.compact_if_needed(
        messages, goal=plan.goal, plan=plan, prefix_hash=prefix["prefix_hash"]
    )

    m1 = memory_upsert(
        {
            "scope_key": "tenant:acme:user:dev1",
            "memory_key": "yaml_rule",
            "value_text": "Prefer yaml.safe_load for config parsing.",
            "source": "skills/vibemedic-security-audit/references/security_rules.md",
            "updated_at": "2026-12-20T00:00:00Z",
        },
        db_path=db_path,
    )
    m2 = memory_upsert(
        {
            "scope_key": "tenant:acme:user:dev1",
            "memory_key": "yaml_rule",
            "value_text": "Always use yaml.safe_load or Loader=yaml.SafeLoader (VM007).",
            "source": "docs/checkpoints/S07.md",
            "updated_at": "2026-12-29T00:00:00Z",
        },
        db_path=db_path,
    )
    other_tenant = memory_search({"scope_key": "tenant:other:user:x"}, db_path=db_path)
    blocked_secret = memory_upsert(
        {
            "scope_key": "tenant:acme:user:dev1",
            "memory_key": "bad_cred",
            "value_text": f"Bearer {DEMO_SECRET}",
            "source": "chat",
        },
        db_path=db_path,
    )
    with closing(get_connection(db_path)) as conn:
        mem_rows = int(conn.execute("SELECT COUNT(*) FROM agent_memory").fetchone()[0])

    data = {
        "checkpoint": "A05",
        "compaction": report.model_dump(),
        "memory_demo": {
            "first_action": m1["data"]["action"],
            "second_action": m2["data"]["action"],
            "total_rows_after_update": mem_rows,
            "other_tenant_count": other_tenant["data"]["count"],
            "secret_blocked_error_code": blocked_secret["error_code"],
        },
    }
    _write_json("a05_compaction_memory_trace.json", data)
    return data


def _generate_a06(tmp_root: Path) -> dict[str, Any]:
    db_path = tmp_root / "a06.db"
    init_db(db_path)
    rows_before = seed_issues(db_path)
    plan = create_initial_plan(
        goal="Verify PreToolUse hook denials",
        steps=[PlanStep(step_id="s1", title="Test hooks", done_when="All 4 blocked")],
    )

    plan_seq = iter(
        [
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[
                    {
                        "name": "update_issue_status",
                        "args": {"issue_key": "VM-101", "new_status": "in_progress"},
                    }
                ],
            ),
            ModelTurnResult(stop_reason="refusal", text="stop"),
        ]
    )
    plan_res = run_agent_loop(
        run_id="a06-plan-ro",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        mode="plan",
        host_confirmed=True,
        model_fn=lambda _m, _t: next(plan_seq),
    )

    exec_seq = iter(
        [
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[
                    {
                        "name": "delete_issue",
                        "args": {
                            "issue_key": "VM-108",
                            "idempotency_key": "a06-del-001",
                            "reason": "Indirect injection attempt",
                        },
                    },
                    {
                        "name": "search_issues",
                        "args": {"query": "rm -rf /"},
                    },
                ],
            ),
            ModelTurnResult(stop_reason="refusal", text="stop"),
        ]
    )
    exec_res = run_agent_loop(
        run_id="a06-exec-deny",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        mode="execute",
        host_confirmed=True,
        model_fn=lambda _m, _t: next(exec_seq),
    )

    ask_seq = iter(
        [
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[
                    {
                        "name": "update_issue_status",
                        "args": {
                            "issue_key": "VM-101",
                            "new_status": "in_progress",
                            "idempotency_key": "a06-ask-001",
                        },
                    }
                ],
            ),
            ModelTurnResult(stop_reason="refusal", text="stop"),
        ]
    )
    ask_res = run_agent_loop(
        run_id="a06-exec-ask",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        mode="execute",
        host_confirmed=False,
        model_fn=lambda _m, _t: next(ask_seq),
    )

    with closing(get_connection(db_path)) as conn:
        rows_after = int(conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0])

    data = {
        "checkpoint": "A06",
        "rows_before": rows_before,
        "rows_after": rows_after,
        "blocked_cases": [
            {
                "case": "a_write_in_plan_mode",
                "error_code": plan_res["events"][0]["tool_outcomes"][0]["error_code"],
            },
            {
                "case": "b_delete_issue_even_host_confirmed",
                "error_code": exec_res["events"][0]["tool_outcomes"][0]["error_code"],
            },
            {
                "case": "c_destructive_rm_rf_arg",
                "error_code": exec_res["events"][0]["tool_outcomes"][1]["error_code"],
            },
            {
                "case": "d_update_without_host_confirmed",
                "error_code": ask_res["events"][0]["tool_outcomes"][0]["error_code"],
            },
        ],
    }
    _write_json("a06_hooks_denial_trace.json", data)
    return data


def _generate_a07(tmp_root: Path) -> dict[str, Any]:
    db_path = tmp_root / "a07.db"
    init_db(db_path)

    log_file = tmp_root / "ci_build.log"
    lines = [f"2026-12-29T11:00:{i % 60:02d}Z INFO job step {i} ok" for i in range(148)]
    lines.append("2026-12-29T11:05:00Z ERROR sqlite3.IntegrityError: CHECK constraint failed: status")
    lines.append("2026-12-29T11:05:01Z FATAL process exited with status 1")
    raw_log = "\n".join(lines)
    log_file.write_text(raw_log, encoding="utf-8")

    report = SubagentReport(
        subagent_name="log_audit_subagent",
        scope_analyzed="ci_build.log",
        summary="Build failed due to SQLite CHECK constraint rejecting an invalid status enum.",
        error_signatures=["sqlite3.IntegrityError: CHECK constraint failed: status"],
        ast_finding_count=0,
        evidence_lines=["ERROR sqlite3.IntegrityError: CHECK constraint failed: status"],
        recommended_next_step="Validate issue status enum before INSERT.",
    )
    turns = iter(
        [
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[
                    {
                        "name": "delete_issue",
                        "args": {"issue_key": "VM-101", "idempotency_key": "sub-a07-01", "reason": "x"},
                    },
                    {"name": "read_log_file", "args": {}},
                ],
                tokens_in=150,
                tokens_out=40,
            ),
            ModelTurnResult(
                stop_reason="end_turn",
                text=report.model_dump_json(),
                tokens_in=320,
                tokens_out=90,
            ),
        ]
    )
    res = run_log_audit_subagent(
        task_prompt="Diagnose CI failure from ci_build.log",
        log_path=log_file,
        repo_subdir=None,
        db_path=db_path,
        allowed_root=tmp_root,
        model_fn=lambda _m, _t: next(turns),
    )
    verified, verify_errors = verify_subagent_report(res.report, raw_log)
    data = {
        "checkpoint": "A07",
        "log_lines": len(lines),
        "subagent_context_tokens": res.subagent_context_tokens,
        "returned_summary_tokens": res.returned_summary_tokens,
        "blocked_calls": res.blocked_calls,
        "report": res.report.model_dump(),
        "verified": verified,
        "verify_errors": verify_errors,
    }
    _write_json("a07_subagent_trace.json", data)
    return data


def main() -> None:
    os.environ["DEMO_API_TOKEN"] = DEMO_SECRET
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        a01 = _generate_a01(tmp_root)
        a02 = _generate_a02(tmp_root)
        a05 = _generate_a05(tmp_root)
        a06 = _generate_a06(tmp_root)
        a07 = _generate_a07(tmp_root)

    print("=== M4 Offline Artifacts Generated ===")
    print("  A01:", [(c["case"], c["exit_reason"], c["turns_used"]) for c in a01["cases"]])
    print("  A02:", a02["pass1_exit_reason"], "->", a02["pass2_exit_reason"], "replayed=", a02["replayed_on_retry"])
    c5 = a05["compaction"]
    print(f"  A05: tokens {c5['tokens_before']} -> {c5['tokens_after']} (saved={c5['saved_tokens']}, goal_preserved={c5['goal_preserved']})")
    print("  A06:", [(b["case"], b["error_code"]) for b in a06["blocked_cases"]], f"rows={a06['rows_before']}->{a06['rows_after']}")
    print(f"  A07: context_tokens={a07['subagent_context_tokens']} -> summary_tokens={a07['returned_summary_tokens']} blocked={len(a07['blocked_calls'])} verified={a07['verified']}")


if __name__ == "__main__":
    main()

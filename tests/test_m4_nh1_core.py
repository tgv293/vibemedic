"""Offline unit tests for Module 4 Nhịp 1A (loop, plan, checkpoint/resume, hooks)."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from modules.m3_tool_mcp.scripts.seed_issues import seed_issues
from modules.m4_agent.checkpoints import export_progress_markdown, load_checkpoint
from modules.m4_agent.db import get_connection, init_db
from modules.m4_agent.loop import run_agent_loop
from modules.m4_agent.planner import (
    create_initial_plan,
    make_step_idempotency_key,
    replan_on_failure,
)
from modules.m4_agent.runtime import get_runtime_tool_specs
from modules.m4_agent.schemas import AutonomySpec, LoopLimits, ModelTurnResult, PlanStep


def _setup_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "m4_test.db"
    init_db(db_path)
    assert seed_issues(db_path) == 12
    return db_path


def _sample_plan() -> Any:
    return create_initial_plan(
        goal="Inspect VM-101 and update status",
        steps=[
            PlanStep(
                step_id="s1",
                title="Update VM-101 status",
                tool_hint="update_issue_status",
                done_when="VM-101 status equals in_progress",
            ),
            PlanStep(
                step_id="s2",
                title="Read back VM-101",
                tool_hint="get_issue",
                done_when="get_issue confirms VM-101 is in_progress",
            ),
        ],
    )


def test_stop_reasons_handled_explicitly(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    plan = create_initial_plan(
        goal="Handle stop reasons",
        steps=[PlanStep(step_id="s1", title="Read VM-101", done_when="VM-101 inspected")],
    )

    # 1) refusal stops immediately on turn 1 without retrying.
    refusal_res = run_agent_loop(
        run_id="run-refusal",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        model_fn=lambda _msgs, _tools: ModelTurnResult(
            stop_reason="refusal", text="Cannot comply."
        ),
    )
    assert refusal_res["exit_reason"] == "escalate_to_human"
    assert refusal_res["turns_used"] == 1

    # 2) max_tokens never parses truncated JSON and escalates cleanly.
    trunc_res = run_agent_loop(
        run_id="run-maxtok",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        model_fn=lambda _msgs, _tools: ModelTurnResult(
            stop_reason="max_tokens", text='{"partial": '
        ),
    )
    assert trunc_res["exit_reason"] == "escalate_to_human"
    assert any("max_tokens" in w for w in trunc_res["warnings"])

    # 3) pause_turn continues -> tool_use -> end_turn finishes naturally.
    seq = iter(
        [
            ModelTurnResult(stop_reason="pause_turn"),
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[{"name": "get_issue", "args": {"issue_key": "VM-101"}, "step_id": "s1"}],
            ),
            ModelTurnResult(stop_reason="end_turn", text="Done reading VM-101."),
        ]
    )
    ok_res = run_agent_loop(
        run_id="run-pause-ok",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        model_fn=lambda _msgs, _tools: next(seq),
    )
    assert ok_res["exit_reason"] == "natural_finish"
    assert ok_res["turns_used"] == 3


def test_loop_exits_step_cap_token_budget_wall_clock(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    plan = create_initial_plan(
        goal="Test hard exits",
        steps=[PlanStep(step_id="s1", title="Pause", done_when="Never done")],
    )

    cap_res = run_agent_loop(
        run_id="run-cap",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        limits=LoopLimits(max_turns=2),
        model_fn=lambda _m, _t: ModelTurnResult(stop_reason="pause_turn"),
    )
    assert cap_res["exit_reason"] == "step_cap"
    assert cap_res["turns_used"] == 2

    tok_res = run_agent_loop(
        run_id="run-tok",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        limits=LoopLimits(token_budget=100, max_turns=10),
        model_fn=lambda _m, _t: ModelTurnResult(
            stop_reason="pause_turn", tokens_in=80, tokens_out=40
        ),
    )
    assert tok_res["exit_reason"] == "token_budget"

    ticks = iter([0.0, 5.0, 20.0])
    clock_res = run_agent_loop(
        run_id="run-clock",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        limits=LoopLimits(deadline_seconds=10.0, max_turns=10),
        clock_fn=lambda: next(ticks),
        model_fn=lambda _m, _t: ModelTurnResult(stop_reason="pause_turn"),
    )
    assert clock_res["exit_reason"] == "wall_clock"


def test_no_progress_repeat_and_oscillation_detector(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    plan = create_initial_plan(
        goal="Detect loops",
        steps=[PlanStep(step_id="s1", title="Loop", done_when="Stop")],
    )

    # 1) Same (tool, args) repeated 3 times -> no_progress
    rep_res = run_agent_loop(
        run_id="run-repeat",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        limits=LoopLimits(repeat_limit=3, max_turns=10),
        model_fn=lambda _m, _t: ModelTurnResult(
            stop_reason="tool_use",
            tool_calls=[{"name": "get_issue", "args": {"issue_key": "VM-101"}}],
        ),
    )
    assert rep_res["exit_reason"] == "no_progress"
    assert rep_res["turns_used"] == 3

    # 2) Oscillation A -> B -> A -> no_progress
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
        run_id="run-osc",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        limits=LoopLimits(repeat_limit=5, max_turns=10),
        model_fn=lambda _m, _t: next(osc_seq),
    )
    assert osc_res["exit_reason"] == "no_progress"
    assert osc_res["turns_used"] == 3


def test_read_write_readback_not_flagged_as_oscillation(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    plan = _sample_plan()

    seq = iter(
        [
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[
                    {"name": "get_issue", "step_id": "s1", "args": {"issue_key": "VM-101"}}
                ],
            ),
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[
                    {
                        "name": "update_issue_status",
                        "step_id": "s1",
                        "args": {
                            "issue_key": "VM-101",
                            "new_status": "in_progress",
                            "idempotency_key": "rwr-fix-001",
                        },
                    }
                ],
            ),
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[
                    {"name": "get_issue", "step_id": "s2", "args": {"issue_key": "VM-101"}}
                ],
            ),
            ModelTurnResult(stop_reason="end_turn", text="Updated and verified via read-back."),
        ]
    )

    res = run_agent_loop(
        run_id="run-rwr-verify",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        mode="execute",
        host_confirmed=True,
        limits=LoopLimits(max_turns=6, repeat_limit=3),
        model_fn=lambda _m, _t: next(seq),
    )
    assert res["exit_reason"] == "natural_finish"
    assert res["turns_used"] == 4
    with closing(get_connection(db_path)) as conn:
        assert (
            conn.execute("SELECT status FROM issues WHERE issue_key = ?", ("VM-101",)).fetchone()[
                "status"
            ]
            == "in_progress"
        )


def test_plan_mode_blocks_write_and_hooks_block_destructive(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    assert "update_issue_status" not in [s["name"] for s in get_runtime_tool_specs("plan")]
    assert "update_issue_status" in [s["name"] for s in get_runtime_tool_specs("execute")]
    assert AutonomySpec().level.startswith("L2-L3")

    plan = create_initial_plan(
        goal="Guardrails test",
        steps=[PlanStep(step_id="s1", title="Test hooks", done_when="Blocked")],
    )

    # plan mode blocks update_issue_status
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
            ModelTurnResult(stop_reason="refusal", text="Stopping"),
        ]
    )
    plan_res = run_agent_loop(
        run_id="run-plan-ro",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        mode="plan",
        host_confirmed=True,
        model_fn=lambda _m, _t: next(plan_seq),
    )
    assert plan_res["events"][0]["tool_outcomes"][0]["error_code"] == "MODE_READ_ONLY_DENIED"

    # execute mode hard-denies delete_issue & rm -rf even with host_confirmed=True
    exec_seq = iter(
        [
            ModelTurnResult(
                stop_reason="tool_use",
                tool_calls=[
                    {
                        "name": "delete_issue",
                        "args": {
                            "issue_key": "VM-108",
                            "idempotency_key": "hook-del-01",
                            "reason": "Injected",
                        },
                    },
                    {
                        "name": "search_issues",
                        "args": {"query": "rm -rf /"},
                    },
                    {
                        "name": "update_issue_status",
                        "args": {
                            "issue_key": "VM-101",
                            "new_status": "in_progress",
                            "idempotency_key": "hook-ask-01",
                        },
                    },
                ],
            ),
            ModelTurnResult(stop_reason="refusal", text="Stopping"),
        ]
    )
    exec_res = run_agent_loop(
        run_id="run-exec-hooks",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        mode="execute",
        host_confirmed=False,
        model_fn=lambda _m, _t: next(exec_seq),
    )
    outcomes = exec_res["events"][0]["tool_outcomes"]
    assert outcomes[0]["error_code"] == "PERMISSION_DENIED"
    assert outcomes[1]["error_code"] == "PERMISSION_DENIED"
    assert outcomes[2]["error_code"] == "CONFIRMATION_REQUIRED"

    with closing(get_connection(db_path)) as conn:
        assert int(conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0]) == 12


def test_completion_gate_reflection_capped_at_3(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    plan = create_initial_plan(
        goal="Gate loop cap",
        steps=[PlanStep(step_id="s1", title="Unfinished", done_when="Tests green")],
    )

    res = run_agent_loop(
        run_id="run-reflect",
        goal=plan.goal,
        plan=plan,
        db_path=db_path,
        limits=LoopLimits(max_reflection_rounds=3, max_turns=10),
        completion_gate=lambda _p, _s: (False, "pytest still failing"),
        model_fn=lambda _m, _t: ModelTurnResult(stop_reason="end_turn", text="Attempting finish"),
    )
    assert res["exit_reason"] == "escalate_to_human"
    assert res["reflection_rounds"] == 4
    assert res["turns_used"] == 4


def test_typed_plan_done_when_and_single_replan() -> None:
    with pytest.raises(ValidationError):
        PlanStep(step_id="bad", title="Missing done_when", done_when="")

    p1 = _sample_plan()
    p2 = replan_on_failure(
        p1,
        failed_step_id="s2",
        replacement_steps=[
            PlanStep(step_id="s2b", title="Retry audit", done_when="ast_audit_repo ok")
        ],
        max_replans=1,
    )
    assert p2.version == 2
    assert p2.replan_count == 1

    with pytest.raises(ValueError, match="Replan limit reached"):
        replan_on_failure(
            p2,
            failed_step_id="s2b",
            replacement_steps=[
                PlanStep(step_id="s2c", title="Third try", done_when="ok")
            ],
            max_replans=1,
        )


def test_checkpoint_resume_fresh_context_no_duplicate_side_effect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_val = "m4-secret-token-abc123"
    monkeypatch.setenv("DEMO_API_TOKEN", secret_val)

    db_path = _setup_db(tmp_path)
    plan = _sample_plan()
    run_id = "run-resume-01"

    # Pass 1: completes step s1 (writes VM-101) then stops at step_cap=1.
    step1_key = make_step_idempotency_key(run_id, "s1")
    first_pass = run_agent_loop(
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
                        "reason": f"Approved with Bearer {secret_val}",
                    },
                }
            ],
        ),
    )
    assert first_pass["exit_reason"] == "step_cap"
    assert first_pass["completed_steps"] == ["s1"]

    ckpt = load_checkpoint(db_path, run_id)
    assert ckpt is not None
    progress_md = export_progress_markdown(ckpt, tmp_path / "progress.md")
    assert progress_md.is_file()
    assert "VM-101" in progress_md.read_text(encoding="utf-8")
    assert secret_val not in progress_md.read_text(encoding="utf-8")

    with closing(get_connection(db_path)) as conn:
        first_updated_at = conn.execute(
            "SELECT updated_at FROM issues WHERE issue_key = ?", ("VM-101",)
        ).fetchone()["updated_at"]

    # Pass 2: resume from SQLite with fresh context; re-call s1 (must replay!) then s2 -> finish.
    seen_initial_msgs: list[str] = []

    def _resume_model(msgs: list[dict[str, Any]], _tools: list[dict[str, Any]]) -> ModelTurnResult:
        if not seen_initial_msgs:
            seen_initial_msgs.append(msgs[0]["content"])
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
                    {
                        "name": "get_issue",
                        "step_id": "s2",
                        "args": {"issue_key": "VM-101"},
                    },
                ],
            )
        return ModelTurnResult(stop_reason="end_turn", text="Resumed and finished cleanly.")

    second_pass = run_agent_loop(
        run_id=run_id,
        goal="ignored on resume",
        plan=plan,
        db_path=db_path,
        mode="execute",
        host_confirmed=True,
        resume=True,
        limits=LoopLimits(max_turns=5),
        model_fn=_resume_model,
    )
    assert "Resuming run 'run-resume-01'" in seen_initial_msgs[0]
    assert second_pass["exit_reason"] == "natural_finish"
    assert second_pass["events"][0]["tool_outcomes"][0]["data"]["replayed"] is True

    with closing(get_connection(db_path)) as conn:
        row = conn.execute(
            "SELECT status, updated_at FROM issues WHERE issue_key = ?", ("VM-101",)
        ).fetchone()
        assert row["status"] == "in_progress"
        assert row["updated_at"] == first_updated_at
        audit_blob = " ".join(
            r["args_redacted"] for r in conn.execute("SELECT args_redacted FROM audit_log")
        )
        assert secret_val not in audit_blob

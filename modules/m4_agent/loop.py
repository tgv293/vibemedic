"""Bounded autonomous agent loop (A01, A02, A04, A06, AG 02, AG 07, AG 09)."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from modules.m3_tool_mcp.policy import record_audit_log
from modules.m4_agent.checkpoints import load_checkpoint, save_checkpoint
from modules.m4_agent.context import ContextBudgetManager
from modules.m4_agent.db import init_db
from modules.m4_agent.hooks import (
    CompletionGateFn,
    post_tool_use_hook,
    pre_tool_use_hook,
    stop_hook,
)
from modules.m4_agent.planner import make_step_idempotency_key, mark_step_done
from modules.m4_agent.runtime import (
    ROOT_DIR,
    dispatch_runtime_tool,
    get_runtime_tool_specs,
)
from modules.m4_agent.schemas import (
    AgentPlan,
    ExitReason,
    LoopLimits,
    ModelTurnResult,
    RuntimeMode,
)
from modules.m4_agent.tracing import TraceCollector

ModelFn = Callable[[list[dict[str, Any]], list[dict[str, Any]]], ModelTurnResult]
ClockFn = Callable[[], float]
TRANSIENT_ERROR_CODES = frozenset({"DATABASE_ERROR", "TRANSIENT_ERROR", "TIMEOUT"})
STATE_MUTATING_TOOLS = frozenset({"update_issue_status", "memory_upsert"})


def _call_hash(tool_name: str, raw_args: dict[str, Any] | None) -> str:
    canonical = json.dumps(
        {"name": tool_name, "args": raw_args or {}},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _detect_oscillation(sig_history: list[str]) -> bool:
    """Detect A -> B -> A oscillation over the latest 3 distinct-alternating tool calls."""
    return len(sig_history) >= 3 and (
        sig_history[-1] == sig_history[-3] and sig_history[-1] != sig_history[-2]
    )


def _fresh_resume_message(checkpoint: dict[str, Any]) -> dict[str, Any]:
    plan = checkpoint["plan"]
    pending = [s["step_id"] for s in plan.get("steps", []) if s["status"] != "done"]
    return {
        "role": "user",
        "content": (
            f"Resuming run '{checkpoint['run_id']}' from checkpoint. "
            f"Goal: {checkpoint['goal']}. "
            f"Completed steps: {checkpoint['completed_steps']}. "
            f"Remaining steps: {pending}. "
            f"Next step index: {checkpoint['current_step_index']}."
        ),
    }


def run_agent_loop(
    *,
    run_id: str,
    goal: str,
    model_fn: ModelFn,
    db_path: Path | None,
    plan: AgentPlan,
    mode: RuntimeMode = "plan",
    limits: LoopLimits | None = None,
    host_confirmed: bool = False,
    completion_gate: CompletionGateFn | None = None,
    resume: bool = False,
    clock_fn: ClockFn = time.monotonic,
    allowed_root: Path = ROOT_DIR,
    tracer: TraceCollector | None = None,
    context_manager: ContextBudgetManager | None = None,
) -> dict[str, Any]:
    """Execute a bounded agent loop with checkpoint/resume, hooks, and 6 explicit exit reasons."""
    cfg = limits if limits is not None else LoopLimits()
    target_db = init_db(db_path)
    tool_specs = get_runtime_tool_specs(mode=mode)

    completed_steps: list[str] = []
    state: dict[str, Any] = {"tool_results": [], "warnings": []}
    current_step_index = 0
    tokens_used = 0
    turns_used = 0
    active_plan = plan

    if resume:
        ckpt = load_checkpoint(target_db, run_id)
        if ckpt is None:
            raise ValueError(f"No checkpoint found to resume for run_id='{run_id}'.")
        active_plan = AgentPlan.model_validate(ckpt["plan"])
        goal = ckpt["goal"]
        mode = ckpt["mode"]
        tool_specs = get_runtime_tool_specs(mode=mode)
        current_step_index = ckpt["current_step_index"]
        completed_steps = list(ckpt["completed_steps"])
        state = dict(ckpt["state"])
        tokens_used = ckpt["tokens_used"]
        turns_used = ckpt["turns_used"]
        # Fresh context: rebuild messages strictly from checkpoint summary + goal.
        messages: list[dict[str, Any]] = [_fresh_resume_message(ckpt)]
    else:
        messages = [{"role": "user", "content": f"Goal: {goal}"}]

    start_time = clock_fn()
    call_counts: dict[str, int] = {}
    call_history: list[str] = []
    reflection_rounds = 0
    exit_reason: ExitReason = "step_cap"
    final_text = ""
    turn_events: list[dict[str, Any]] = []
    compaction_reports: list[dict[str, Any]] = []

    while True:
        # Exit checks BEFORE issuing the next model turn.
        if (clock_fn() - start_time) >= cfg.deadline_seconds:
            exit_reason = "wall_clock"
            break
        if tokens_used >= cfg.token_budget:
            exit_reason = "token_budget"
            break
        if turns_used >= cfg.max_turns:
            exit_reason = "step_cap"
            break

        if context_manager is not None:
            messages, cmp_report = context_manager.compact_if_needed(
                messages,
                goal=goal,
                plan=active_plan,
            )
            if cmp_report.compacted:
                compaction_reports.append(cmp_report.model_dump())
                if tracer is not None:
                    tracer.record_span(
                        turn=turns_used,
                        event_type="compaction",
                        args=cmp_report.model_dump(),
                        tokens_in=cmp_report.tokens_before,
                        tokens_out=cmp_report.tokens_after,
                    )

        turns_used += 1
        t0 = clock_fn() if tracer is not None else 0.0
        model_res = model_fn(list(messages), tool_specs)
        llm_latency_ms = max(0, int((clock_fn() - t0) * 1000)) if tracer is not None else 0
        tokens_used += model_res.tokens_in + model_res.tokens_out
        stop_reason = model_res.stop_reason

        if tracer is not None:
            tracer.record_span(
                turn=turns_used,
                event_type="llm_turn",
                model_id=model_res.model_id,
                result_size=len(model_res.text or ""),
                latency_ms=llm_latency_ms,
                tokens_in=model_res.tokens_in,
                tokens_out=model_res.tokens_out,
                stop_reason=stop_reason,
            )

        event: dict[str, Any] = {
            "turn": turns_used,
            "model_id": model_res.model_id,
            "stop_reason": stop_reason,
            "tokens_in": model_res.tokens_in,
            "tokens_out": model_res.tokens_out,
            "tool_outcomes": [],
        }

        if model_res.text:
            final_text = model_res.text

        # Check token budget immediately after accounting model turn tokens.
        if tokens_used > cfg.token_budget:
            turn_events.append(event)
            exit_reason = "token_budget"
            break

        if stop_reason == "refusal":
            state["warnings"].append("Model returned refusal; stopped without retrying.")
            turn_events.append(event)
            exit_reason = "escalate_to_human"
            break

        if stop_reason == "max_tokens":
            state["warnings"].append(
                "Model output truncated (max_tokens); did not parse partial JSON."
            )
            turn_events.append(event)
            exit_reason = "escalate_to_human"
            break

        if stop_reason == "pause_turn":
            messages.append({"role": "user", "content": "Continue from paused server turn."})
            turn_events.append(event)
            save_checkpoint(
                target_db,
                run_id=run_id,
                goal=goal,
                mode=mode,
                status="paused",
                current_step_index=current_step_index,
                plan=active_plan,
                completed_steps=completed_steps,
                state=state,
                tokens_used=tokens_used,
                turns_used=turns_used,
            )
            continue

        if stop_reason in ("end_turn", "stop_sequence"):
            passed, feedback = stop_hook(active_plan, state, completion_gate)
            event["completion_gate"] = {"passed": passed, "feedback": feedback}
            turn_events.append(event)
            if passed:
                exit_reason = "natural_finish"
                break
            reflection_rounds += 1
            if reflection_rounds > cfg.max_reflection_rounds:
                state["warnings"].append(
                    f"Completion gate failed after {cfg.max_reflection_rounds} reflection rounds."
                )
                exit_reason = "escalate_to_human"
                break
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Completion gate failed (reflection {reflection_rounds}/"
                        f"{cfg.max_reflection_rounds}): {feedback}"
                    ),
                }
            )
            continue

        # stop_reason == "tool_use"
        hit_no_progress = False
        for tc in model_res.tool_calls:
            tool_name = str(tc.get("name", ""))
            raw_args = tc.get("args")
            args_dict: dict[str, Any] = dict(raw_args) if isinstance(raw_args, dict) else {}
            step_id = str(tc.get("step_id") or "")
            if not step_id and current_step_index < len(active_plan.steps):
                step_id = active_plan.steps[current_step_index].step_id

            # Repeat & oscillation detection (hashed before injecting step key).
            sig = _call_hash(tool_name, args_dict)
            call_counts[sig] = call_counts.get(sig, 0) + 1
            call_history.append(sig)
            if call_counts[sig] >= cfg.repeat_limit or _detect_oscillation(call_history):
                hit_no_progress = True
                event["tool_outcomes"].append(
                    {
                        "tool_name": tool_name,
                        "is_error": True,
                        "error_code": "NO_PROGRESS",
                    }
                )
                break

            # Inject deterministic step idempotency key for write tools if caller omitted one.
            if tool_name == "update_issue_status" and "idempotency_key" not in args_dict:
                args_dict["idempotency_key"] = make_step_idempotency_key(
                    run_id, step_id or f"t{turns_used}"
                )

            # 1) PreToolUse hook (deny > ask > allow + plan mode guard + destructive arg guard)
            blocked = pre_tool_use_hook(
                tool_name=tool_name,
                raw_args=args_dict,
                mode=mode,
                host_confirmed=host_confirmed,
            )
            if blocked is not None:
                record_audit_log(
                    target_db,
                    tool_name,
                    "deny" if blocked.get("error_code") in ("PERMISSION_DENIED", "MODE_READ_ONLY_DENIED") else "ask",
                    args_dict,
                    str(blocked.get("error_code", "blocked")).lower(),
                    str(blocked.get("message", "")),
                )
                outcome = post_tool_use_hook(blocked)
            else:
                # 2) Execute with bounded tool-level retries (idempotent / transient errors only)
                is_idempotent = tool_name in ("search_issues", "get_issue", "ast_audit_repo") or (
                    "idempotency_key" in args_dict
                )
                outcome = {}
                for attempt in range(cfg.max_tool_retries + 1):
                    outcome = dispatch_runtime_tool(
                        tool_name,
                        args_dict,
                        db_path=target_db,
                        host_confirmed=host_confirmed,
                        allowed_root=allowed_root,
                    )
                    outcome = post_tool_use_hook(outcome)
                    err_code = str(outcome.get("error_code", ""))
                    if not outcome.get("is_error") or not is_idempotent:
                        break
                    if err_code not in TRANSIENT_ERROR_CODES or attempt >= cfg.max_tool_retries:
                        break

            event["tool_outcomes"].append(outcome)
            state["tool_results"].append(outcome)
            messages.append({"role": "tool", "name": tool_name, "content": outcome})

            # Real state mutation (non-error, non-replayed) is genuine progress:
            # reset repeat/oscillation trackers so read-before-write -> write -> read-back passes.
            if (
                tool_name in STATE_MUTATING_TOOLS
                and not outcome.get("is_error")
                and isinstance(outcome.get("data"), dict)
                and outcome["data"].get("replayed") is not True
            ):
                call_history.clear()
                call_counts.clear()

            if tracer is not None:
                tracer.record_span(
                    turn=turns_used,
                    event_type="tool_call",
                    model_id=model_res.model_id,
                    tool_name=tool_name,
                    args=args_dict,
                    result_size=len(json.dumps(outcome, ensure_ascii=False)),
                    stop_reason=stop_reason,
                )

            # Advance plan step & persist checkpoint immediately after each step.
            if not outcome.get("is_error") and step_id:
                if step_id not in completed_steps:
                    completed_steps.append(step_id)
                if any(s.step_id == step_id for s in active_plan.steps):
                    active_plan = mark_step_done(
                        active_plan,
                        step_id,
                        evidence=f"tool={tool_name} ok",
                    )
                    current_step_index = min(current_step_index + 1, len(active_plan.steps))

            save_checkpoint(
                target_db,
                run_id=run_id,
                goal=goal,
                mode=mode,
                status="running",
                current_step_index=current_step_index,
                plan=active_plan,
                completed_steps=completed_steps,
                state=state,
                tokens_used=tokens_used,
                turns_used=turns_used,
            )

        turn_events.append(event)
        if hit_no_progress:
            exit_reason = "no_progress"
            break

    final_checkpoint = save_checkpoint(
        target_db,
        run_id=run_id,
        goal=goal,
        mode=mode,
        status=exit_reason,
        current_step_index=current_step_index,
        plan=active_plan,
        completed_steps=completed_steps,
        state=state,
        tokens_used=tokens_used,
        turns_used=turns_used,
    )

    if tracer is not None:
        tracer.record_span(
            turn=turns_used,
            event_type="run_exit",
            exit_reason=exit_reason,
        )

    result_payload: dict[str, Any] = {
        "run_id": run_id,
        "goal": goal,
        "mode": mode,
        "exit_reason": exit_reason,
        "turns_used": turns_used,
        "tokens_used": tokens_used,
        "reflection_rounds": reflection_rounds,
        "completed_steps": completed_steps,
        "plan": active_plan.model_dump(),
        "final_text": final_text,
        "warnings": state["warnings"],
        "events": turn_events,
        "checkpoint": final_checkpoint,
    }
    if context_manager is not None:
        result_payload["compaction_reports"] = compaction_reports
    if tracer is not None:
        result_payload["trace"] = tracer.export_trace()
    return result_payload

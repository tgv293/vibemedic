"""Typed planning, progress updates, bounded replanning, and step idempotency keys."""

from __future__ import annotations

import re

from modules.m4_agent.schemas import AgentPlan, PlanStep

_SAFE_KEY_CHARS_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def create_initial_plan(goal: str, steps: list[PlanStep]) -> AgentPlan:
    """Build and validate a fresh version-1 AgentPlan."""
    return AgentPlan(goal=goal, version=1, steps=list(steps), replan_count=0)


def mark_step_done(plan: AgentPlan, step_id: str, evidence: str) -> AgentPlan:
    """Return a copy of plan with step_id marked done and evidence attached."""
    found = False
    updated_steps: list[PlanStep] = []
    for step in plan.steps:
        if step.step_id == step_id:
            found = True
            updated_steps.append(step.model_copy(update={"status": "done", "evidence": evidence}))
        else:
            updated_steps.append(step)
    if not found:
        raise ValueError(f"Step '{step_id}' not found in plan.")
    return plan.model_copy(update={"steps": updated_steps})


def mark_step_failed(plan: AgentPlan, step_id: str, reason: str) -> AgentPlan:
    """Return a copy of plan with step_id marked failed and failure reason attached."""
    found = False
    updated_steps: list[PlanStep] = []
    for step in plan.steps:
        if step.step_id == step_id:
            found = True
            updated_steps.append(step.model_copy(update={"status": "failed", "evidence": reason}))
        else:
            updated_steps.append(step)
    if not found:
        raise ValueError(f"Step '{step_id}' not found in plan.")
    return plan.model_copy(update={"steps": updated_steps})


def replan_on_failure(
    plan: AgentPlan,
    failed_step_id: str,
    replacement_steps: list[PlanStep],
    *,
    max_replans: int = 1,
) -> AgentPlan:
    """Replace failed branch with replacement_steps while preserving done steps."""
    if plan.replan_count >= max_replans:
        raise ValueError(
            f"Replan limit reached ({plan.replan_count}/{max_replans}); escalate to human."
        )
    if not replacement_steps:
        raise ValueError("replacement_steps must contain at least one step.")

    done_steps: list[PlanStep] = []
    found_failed = False
    for step in plan.steps:
        if step.step_id == failed_step_id:
            found_failed = True
            break
        if step.status == "done":
            done_steps.append(step)
    if not found_failed:
        raise ValueError(f"Failed step '{failed_step_id}' not found in plan.")

    return AgentPlan(
        goal=plan.goal,
        version=plan.version + 1,
        steps=[*done_steps, *replacement_steps],
        replan_count=plan.replan_count + 1,
    )


def make_step_idempotency_key(run_id: str, step_id: str) -> str:
    """Generate a M3-compliant idempotency key (8..64 chars matching ^[a-zA-Z0-9_-]+$)."""
    raw = _SAFE_KEY_CHARS_RE.sub("-", f"{run_id}-step-{step_id}").strip("-")
    if len(raw) < 8:
        raw = raw.ljust(8, "0")
    return raw[:64]

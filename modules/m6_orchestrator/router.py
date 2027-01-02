"""Simple 1-step routing baseline for Module 6 (O01 Step 1)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from modules.m6_orchestrator.budgets import BudgetTracker

RouteName = Literal["security_only", "triage_only", "multi_subsystem", "escalate"]


class IncidentCase(BaseModel):
    """Input incident describing one or more subsystems."""

    model_config = ConfigDict(extra="forbid")

    incident_id: str = Field(..., min_length=2, max_length=64)
    title: str = Field(..., min_length=3, max_length=200)
    subsystems: list[str] = Field(..., min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)


class RoutingDecision(BaseModel):
    """Single-step routing output with explicit low-confidence escalation."""

    model_config = ConfigDict(extra="forbid")

    incident_id: str
    route: RouteName
    confidence: float
    rationale: str


def choose_route(case: IncidentCase, *, escalation_threshold: float = 0.7) -> RoutingDecision:
    """Route deterministically in 1 step; escalate when confidence < threshold."""
    if case.confidence < escalation_threshold:
        return RoutingDecision(
            incident_id=case.incident_id,
            route="escalate",
            confidence=case.confidence,
            rationale=f"Confidence {case.confidence:.2f} below {escalation_threshold:.2f} threshold.",
        )
    subs = {s.lower().strip() for s in case.subsystems}
    if len(subs) >= 2:
        return RoutingDecision(
            incident_id=case.incident_id,
            route="multi_subsystem",
            confidence=case.confidence,
            rationale=f"Multiple subsystems involved: {sorted(subs)}.",
        )
    if "security" in subs or "auth" in subs:
        return RoutingDecision(
            incident_id=case.incident_id,
            route="security_only",
            confidence=case.confidence,
            rationale="Single security/auth subsystem.",
        )
    return RoutingDecision(
        incident_id=case.incident_id,
        route="triage_only",
        confidence=case.confidence,
        rationale="Single non-security subsystem.",
    )


def run_single_step_router(
    case: IncidentCase,
    budget: BudgetTracker,
    runner_fn: Callable[[IncidentCase, RoutingDecision], dict[str, Any]],
) -> dict[str, Any]:
    """Execute the 1-step routing baseline within the shared GlobalBudget."""
    allowed, reason = budget.check_can_proceed()
    if not allowed:
        return {
            "incident_id": case.incident_id,
            "mode": "simple_router",
            "status": "partial",
            "error": f"Budget exhausted before routing: {reason}",
            "budget": budget.snapshot(),
        }

    decision = choose_route(case)
    budget.record(steps=1)
    out = runner_fn(case, decision)
    toks = int(out.get("tokens_used", 0))
    cost = float(out.get("cost_usd", 0.0))
    budget.record(steps=0, tokens=toks, cost_usd=cost)

    return {
        "incident_id": case.incident_id,
        "mode": "simple_router",
        "status": "completed",
        "route": decision.model_dump(),
        "summary": str(out.get("summary", ""))[:500],
        "tokens_used": toks,
        "budget": budget.snapshot(),
    }

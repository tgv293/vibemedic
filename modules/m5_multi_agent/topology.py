"""Topology choice and code-enforced delegation bounds for Module 5 (AG 13)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_FAN_OUT = 3
MAX_DELEGATION_DEPTH = 1
MAX_WORKER_RETRIES = 1
PARENT_AGENT_ID = "supervisor_integrator"
WORKER_IDS = frozenset({"security_auditor", "triage_analyst", "patch_verifier"})


class TopologySpec(BaseModel):
    """Written topology decision with hard limits and expected token multiple (AG 13)."""

    model_config = ConfigDict(extra="forbid")

    chosen_topology: Literal["single_agent", "supervisor", "hierarchical", "handoffs"] = "supervisor"
    integrator_id: str = Field(default=PARENT_AGENT_ID, min_length=1)
    worker_ids: list[str] = Field(
        default_factory=lambda: ["security_auditor", "triage_analyst", "patch_verifier"],
        min_length=1,
    )
    max_fan_out: int = Field(default=MAX_FAN_OUT, ge=1, le=MAX_FAN_OUT)
    max_delegation_depth: int = Field(default=MAX_DELEGATION_DEPTH, ge=1, le=MAX_DELEGATION_DEPTH)
    max_worker_retries: int = Field(default=MAX_WORKER_RETRIES, ge=0, le=MAX_WORKER_RETRIES)
    expected_token_multiple: tuple[float, float] = (2.2, 3.0)
    rationale: str = Field(
        default=(
            "Supervisor topology (1 Integrator + 3 specialist Workers) fits VibeMedic because "
            "security scanning, ticket triage parsing, and report formatting are independent tasks "
            "that benefit from isolated contexts and parallel git worktrees, while keeping one "
            "accountable integrator to reconcile outputs and run the shared test suite."
        ),
        min_length=10,
    )
    protocol_notes: str = Field(
        default=(
            "Use MCP for agent-to-tool connections (reading SQLite issues, running ast_audit.py). "
            "Use A2A-style contracts only for cross-agent delegation across independent boundaries; "
            "treat every message received from another agent as untrusted input."
        ),
        min_length=10,
    )


def validate_delegation_request(
    *,
    sender_id: str,
    target_id: str,
    depth: int,
    fan_out_count: int,
    retry_attempt: int = 0,
    spec: TopologySpec | None = None,
) -> None:
    """Enforce fan-out cap, delegation depth cap, retry cap, and no worker->parent calls."""
    cfg = spec if spec is not None else TopologySpec()

    if sender_id != cfg.integrator_id and target_id == cfg.integrator_id:
        raise ValueError(
            f"Worker '{sender_id}' cannot re-delegate back to parent '{cfg.integrator_id}'."
        )
    if target_id == sender_id:
        raise ValueError(f"Self-delegation by '{sender_id}' is forbidden.")
    if depth > cfg.max_delegation_depth:
        raise ValueError(
            f"Delegation depth {depth} exceeds MAX_DELEGATION_DEPTH={cfg.max_delegation_depth}."
        )
    if fan_out_count > cfg.max_fan_out:
        raise ValueError(
            f"Fan-out count {fan_out_count} exceeds MAX_FAN_OUT={cfg.max_fan_out}."
        )
    if retry_attempt > cfg.max_worker_retries:
        raise ValueError(
            f"Worker retry attempt {retry_attempt} exceeds MAX_WORKER_RETRIES={cfg.max_worker_retries}."
        )

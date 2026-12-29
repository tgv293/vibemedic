"""Strict Pydantic v2 schemas for Module 4 (Agent harness contracts)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

StopReason = Literal[
    "tool_use",
    "end_turn",
    "max_tokens",
    "pause_turn",
    "refusal",
    "stop_sequence",
]
ExitReason = Literal[
    "natural_finish",
    "step_cap",
    "token_budget",
    "wall_clock",
    "no_progress",
    "escalate_to_human",
]
RuntimeMode = Literal["plan", "execute"]
PlanStepStatus = Literal["pending", "in_progress", "done", "failed"]


class AutonomySpec(BaseModel):
    """Explicit autonomy declaration for AG 01."""

    model_config = ConfigDict(extra="forbid")

    level: str = Field(
        default="L2-L3 (Supervised Autonomous)",
        description="Declared autonomy tier from L0 (assist) to L4 (background).",
    )
    rationale: str = Field(
        default=(
            "VibeMedic triage/audit tasks vary in failure shape and require adaptive inspection "
            "and verification across issues and source files, where a bounded supervised agent "
            "beats a brittle fixed workflow while keeping irreversible actions human-gated."
        ),
        description="Why a bounded agent beats a fixed workflow for this task.",
    )
    human_approval_required_for: list[str] = Field(
        default_factory=lambda: ["update_issue_status"],
        description="Actions requiring explicit human/host confirmation.",
    )
    denied_actions: list[str] = Field(
        default_factory=lambda: ["delete_issue", "shell_destructive"],
        description="Actions hard-denied unconditionally in code.",
    )


class PlanStep(BaseModel):
    """Single typed plan step with a checkable done_when condition (AG 06)."""

    model_config = ConfigDict(extra="forbid")

    step_id: str = Field(..., min_length=1, max_length=32)
    title: str = Field(..., min_length=1, max_length=200)
    tool_hint: str | None = Field(default=None, max_length=64)
    done_when: str = Field(..., min_length=1, max_length=240)
    status: PlanStepStatus = "pending"
    evidence: str | None = None


class AgentPlan(BaseModel):
    """Typed plan supporting bounded single replanning on failure (AG 06)."""

    model_config = ConfigDict(extra="forbid")

    goal: str = Field(..., min_length=1, max_length=500)
    version: int = Field(default=1, ge=1)
    steps: list[PlanStep] = Field(..., min_length=1)
    replan_count: int = Field(default=0, ge=0, le=1)


class ModelTurnResult(BaseModel):
    """Normalized output contract for any LLM adapter or offline fake model."""

    model_config = ConfigDict(extra="forbid")

    stop_reason: StopReason
    text: str | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    model_id: str = Field(default="fake-offline-model", min_length=1)


class LoopLimits(BaseModel):
    """Hard execution limits for the bounded agent loop (A01, AG 02, AG 07)."""

    model_config = ConfigDict(extra="forbid")

    max_turns: int = Field(default=25, ge=1)
    max_tool_retries: int = Field(default=2, ge=0, le=5)
    repeat_limit: int = Field(default=3, ge=2)
    max_reflection_rounds: int = Field(default=3, ge=0, le=5)
    max_replans: int = Field(default=1, ge=0, le=3)
    token_budget: int = Field(default=20000, ge=1)
    deadline_seconds: float = Field(default=900.0, gt=0.0)


class AstAuditRepoInput(BaseModel):
    """Input schema wrapping M2 read-only ast_audit.scan_repository."""

    model_config = ConfigDict(extra="forbid")

    target_subdir: str = Field(
        default="modules/m2_skill_runtime/data/sample_vuln_repo",
        min_length=1,
        max_length=240,
        description="Relative subdirectory inside the allowed repository root to scan with ast_audit.",
    )

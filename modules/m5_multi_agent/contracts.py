"""Strict delegation briefs and condensed worker reports for Module 5 (M02)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from modules.m5_multi_agent.topology import MAX_WORKER_RETRIES, TopologySpec


class BudgetSpec(BaseModel):
    """Per-worker execution budget attached to every delegation brief."""

    model_config = ConfigDict(extra="forbid")

    max_turns: int = Field(..., ge=1, le=20)
    max_tokens: int = Field(..., ge=200, le=50000)
    max_seconds: int = Field(..., ge=10, le=600)
    max_retries: int = Field(default=MAX_WORKER_RETRIES, ge=0, le=MAX_WORKER_RETRIES)


class DelegationBrief(BaseModel):
    """Structured delegation contract covering all 6 mandatory sections (M02)."""

    model_config = ConfigDict(extra="forbid")

    contract_id: str = Field(..., min_length=3, max_length=64)
    worker_id: str = Field(..., min_length=3, max_length=64)
    worktree_branch: str = Field(..., min_length=3, max_length=64)
    # 1. Objective
    goal: str = Field(..., min_length=10, max_length=400)
    # 2. Scope & out-of-scope
    scope: list[str] = Field(..., min_length=1)
    out_of_scope: list[str] = Field(..., min_length=1)
    # 3. Inputs
    inputs: list[str] = Field(..., min_length=1)
    # 4. Allowed tools & permission mode
    allowed_tools: list[str] = Field(..., min_length=1)
    permission_mode: Literal["read_only", "scoped_write"]
    # 5. Output contract
    output_contract: str = Field(..., min_length=10, max_length=400)
    # 6. Stop condition & budget
    stop_condition: str = Field(..., min_length=10, max_length=300)
    budget: BudgetSpec


class WorkerReport(BaseModel):
    """Condensed, evidence-backed result returned by a worker (no raw transcript)."""

    model_config = ConfigDict(extra="forbid")

    contract_id: str = Field(..., min_length=3, max_length=64)
    worker_id: str = Field(..., min_length=3, max_length=64)
    branch: str = Field(..., min_length=3, max_length=64)
    status: Literal["completed", "failed", "blocked"]
    summary: str = Field(..., min_length=5, max_length=600)
    changed_files: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(..., min_length=1)
    tokens_used: int = Field(default=0, ge=0)


def check_scope_compliance(brief: DelegationBrief, modified_files: list[str]) -> list[str]:
    """Return any modified file paths that violate brief.scope or hit brief.out_of_scope."""
    allowed = {p.replace("\\", "/").strip() for p in brief.scope}
    forbidden = {p.replace("\\", "/").strip() for p in brief.out_of_scope}
    violations: list[str] = []
    for raw_path in modified_files:
        norm = raw_path.replace("\\", "/").strip()
        if norm in forbidden or norm not in allowed:
            violations.append(norm)
    return violations


def build_default_briefs() -> list[DelegationBrief]:
    """Build the 3 default specialist briefs for VibeMedic M5."""
    return [
        DelegationBrief(
            contract_id="m5-brief-security-01",
            worker_id="security_auditor",
            worktree_branch="wt-security",
            goal="Detect unsafe eval() and pickle.loads() calls cleanly in security_checks.py.",
            scope=["security_checks.py"],
            out_of_scope=["ticket_parser.py", "report_formatter.py", "test_shared_suite.py"],
            inputs=["security_checks.py", "test_shared_suite.py"],
            allowed_tools=["read_file", "edit_scoped_file", "ast_audit"],
            permission_mode="scoped_write",
            output_contract=(
                "WorkerReport JSON (summary <= 600 chars, changed_files, evidence lines with "
                "git diff --name-only and targeted test output)."
            ),
            stop_condition="Stop after fixing security_checks.py or exhausting 1 retry / budget.",
            budget=BudgetSpec(max_turns=4, max_tokens=2500, max_seconds=60, max_retries=1),
        ),
        DelegationBrief(
            contract_id="m5-brief-triage-02",
            worker_id="triage_analyst",
            worktree_branch="wt-triage",
            goal="Normalize ticket priority values strictly to P0/P1/P2/unknown in ticket_parser.py.",
            scope=["ticket_parser.py"],
            out_of_scope=["security_checks.py", "report_formatter.py", "test_shared_suite.py"],
            inputs=["ticket_parser.py", "test_shared_suite.py"],
            allowed_tools=["read_file", "edit_scoped_file"],
            permission_mode="scoped_write",
            output_contract=(
                "WorkerReport JSON (summary <= 600 chars, changed_files, evidence lines proving "
                "valid and invalid priority normalization)."
            ),
            stop_condition="Stop after fixing ticket_parser.py or exhausting 1 retry / budget.",
            budget=BudgetSpec(max_turns=4, max_tokens=2500, max_seconds=60, max_retries=1),
        ),
        DelegationBrief(
            contract_id="m5-brief-formatter-03",
            worker_id="patch_verifier",
            worktree_branch="wt-formatter",
            goal="Include finding count and severity header deterministically in report_formatter.py.",
            scope=["report_formatter.py"],
            out_of_scope=["security_checks.py", "ticket_parser.py", "test_shared_suite.py"],
            inputs=["report_formatter.py", "test_shared_suite.py"],
            allowed_tools=["read_file", "edit_scoped_file"],
            permission_mode="scoped_write",
            output_contract=(
                "WorkerReport JSON (summary <= 600 chars, changed_files, evidence lines showing "
                "formatted summary output)."
            ),
            stop_condition="Stop after fixing report_formatter.py or exhausting 1 retry / budget.",
            budget=BudgetSpec(max_turns=4, max_tokens=2500, max_seconds=60, max_retries=1),
        ),
    ]


def export_delegation_contracts(
    briefs: list[DelegationBrief],
    json_path: Path,
    md_path: Path,
    *,
    reports: list[WorkerReport] | None = None,
    topology: TopologySpec | None = None,
) -> dict[str, Any]:
    """Write structured delegation_contract.json and human-readable delegation_contract.md."""
    topo = topology if topology is not None else TopologySpec()
    payload: dict[str, Any] = {
        "module": "m5_multi_agent",
        "checkpoint": "M02",
        "topology": topo.model_dump(),
        "briefs": [b.model_dump() for b in briefs],
        "worker_reports": [r.model_dump() for r in (reports or [])],
    }
    json_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# Delegation Contracts — Module 5 (`M02`)",
        "",
        f"- **Topology:** `{topo.chosen_topology}` (`integrator={topo.integrator_id}`)",
        f"- **Bounds:** `MAX_FAN_OUT={topo.max_fan_out}`, `MAX_DELEGATION_DEPTH={topo.max_delegation_depth}`, `MAX_WORKER_RETRIES={topo.max_worker_retries}`",
        f"- **Expected token multiple:** `{topo.expected_token_multiple[0]}x – {topo.expected_token_multiple[1]}x`",
        "",
    ]
    for b in briefs:
        lines.extend(
            [
                f"## `{b.worker_id}` (`{b.contract_id}`, branch `{b.worktree_branch}`)",
                f"1. **Goal:** {b.goal}",
                f"2. **Scope:** `{', '.join(b.scope)}` | **Out of scope:** `{', '.join(b.out_of_scope)}`",
                f"3. **Inputs:** `{', '.join(b.inputs)}`",
                f"4. **Tools & Mode:** `{', '.join(b.allowed_tools)}` (`{b.permission_mode}`)",
                f"5. **Output Contract:** {b.output_contract}",
                f"6. **Stop Condition & Budget:** {b.stop_condition} (`max_turns={b.budget.max_turns}`, `max_tokens={b.budget.max_tokens}`, `max_seconds={b.budget.max_seconds}`, `max_retries={b.budget.max_retries}`)",
                "",
            ]
        )
    if reports:
        lines.extend(["## Returned Worker Reports", ""])
        for r in reports:
            lines.append(
                f"- **`{r.worker_id}`** (`{r.branch}`, `{r.status}`, `tokens={r.tokens_used}`): {r.summary} | evidence: `{'; '.join(r.evidence)}`"
            )
        lines.append("")

    md_path.write_text("\n".join(lines), encoding="utf-8")
    return payload

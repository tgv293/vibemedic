"""Isolated read-only subagent for context-heavy log & AST subtasks (A07)."""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from modules.m4_agent.context import estimate_tokens
from modules.m4_agent.hooks import post_tool_use_hook, pre_tool_use_hook
from modules.m4_agent.runtime import ROOT_DIR, dispatch_runtime_tool
from modules.m4_agent.schemas import ModelTurnResult

SubagentModelFn = Callable[[list[dict[str, Any]], list[dict[str, Any]]], ModelTurnResult]

SUBAGENT_SPEC: dict[str, Any] = {
    "name": "log_audit_subagent",
    "role": "Isolated read-only log investigator and AST security scanner.",
    "tools": ["read_log_file", "ast_audit_repo"],
    "max_depth": 1,
    "max_turns": 4,
    "mode": "plan",
}


class SubagentReport(BaseModel):
    """Compact structured summary returned from subagent to main agent."""

    model_config = ConfigDict(extra="forbid")

    subagent_name: Literal["log_audit_subagent"]
    scope_analyzed: str = Field(..., min_length=1, max_length=200)
    summary: str = Field(..., min_length=1, max_length=600)
    error_signatures: list[str] = Field(default_factory=list)
    ast_finding_count: int = Field(..., ge=0)
    evidence_lines: list[str] = Field(..., min_length=1)
    recommended_next_step: str = Field(..., min_length=1, max_length=300)


class SubagentExecutionResult(BaseModel):
    """Execution envelope tracking context isolation and blocked guardrail calls."""

    model_config = ConfigDict(extra="forbid")

    report: SubagentReport
    subagent_context_tokens: int
    returned_summary_tokens: int
    blocked_calls: list[dict[str, Any]]
    turns_used: int


def _read_log_file_safe(log_path: Path, allowed_root: Path) -> dict[str, Any]:
    resolved_root = allowed_root.resolve()
    resolved_log = log_path.resolve()
    if not resolved_log.is_relative_to(resolved_root):
        return {
            "is_error": True,
            "tool_name": "read_log_file",
            "error_code": "PERMISSION_DENIED",
            "message": "Log path escapes allowed root.",
            "hint": "Provide a log file strictly inside the allowed root directory.",
        }
    if not resolved_log.is_file():
        return {
            "is_error": True,
            "tool_name": "read_log_file",
            "error_code": "NOT_FOUND",
            "message": f"Log file not found: {log_path.name}",
            "hint": "Verify the log file path exists before delegating.",
        }
    text = resolved_log.read_text(encoding="utf-8", errors="replace")
    return {
        "is_error": False,
        "tool_name": "read_log_file",
        "data": {"file": resolved_log.name, "content": text, "chars": len(text)},
    }


def verify_subagent_report(
    report: SubagentReport,
    raw_log_text: str,
) -> tuple[bool, list[str]]:
    """Deterministically verify that subagent summary is concise and grounded in raw_log_text."""
    errors: list[str] = []
    if len(report.summary) > 600:
        errors.append("summary exceeds 600 characters.")
    if not report.evidence_lines:
        errors.append("evidence_lines must contain at least one grounded line.")
    else:
        log_lower = raw_log_text.lower()
        grounded = any(
            line.strip() and line.strip().lower() in log_lower for line in report.evidence_lines
        )
        if not grounded:
            errors.append("No evidence_lines entry matches the actual raw log content.")
    return (len(errors) == 0, errors)


def run_log_audit_subagent(
    *,
    task_prompt: str,
    log_path: Path,
    repo_subdir: str | None,
    model_fn: SubagentModelFn,
    db_path: Path | None = None,
    depth: int = 0,
    allowed_root: Path = ROOT_DIR,
) -> SubagentExecutionResult:
    """Run an isolated read-only subagent that returns a compact verified SubagentReport."""
    if depth >= SUBAGENT_SPEC["max_depth"]:
        raise ValueError(
            f"Nested subagent delegation is not allowed (max_depth={SUBAGENT_SPEC['max_depth']})."
        )

    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                f"Subagent: {SUBAGENT_SPEC['name']}. Role: {SUBAGENT_SPEC['role']} "
                "Return JSON matching SubagentReport."
            ),
        },
        {
            "role": "user",
            "content": f"Task: {task_prompt}\nlog_file={log_path.name}\nrepo_subdir={repo_subdir or ''}",
        },
    ]
    tool_specs = [
        {"name": "read_log_file", "description": "Read a log file inside allowed_root."},
        {"name": "ast_audit_repo", "description": "Run M2 read-only AST security scan."},
    ]
    blocked_calls: list[dict[str, Any]] = []
    total_subagent_tokens = 0
    turns_used = 0
    report: SubagentReport | None = None

    for turn_num in range(1, SUBAGENT_SPEC["max_turns"] + 1):
        turns_used = turn_num
        model_res = model_fn(list(messages), tool_specs)
        total_subagent_tokens += model_res.tokens_in + model_res.tokens_out

        if model_res.stop_reason == "tool_use":
            for tc in model_res.tool_calls:
                t_name = str(tc.get("name", ""))
                t_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}

                # Enforce read-only PreToolUse hook on every subagent call (mode="plan").
                blocked = pre_tool_use_hook(
                    tool_name=t_name,
                    raw_args=t_args,
                    mode="plan",
                    host_confirmed=False,
                )
                if blocked is not None:
                    safe_block = post_tool_use_hook(blocked)
                    blocked_calls.append(safe_block)
                    messages.append({"role": "tool", "name": t_name, "content": safe_block})
                    total_subagent_tokens += estimate_tokens(json.dumps(safe_block))
                    continue

                if t_name == "read_log_file":
                    outcome = _read_log_file_safe(log_path, allowed_root=allowed_root)
                elif t_name == "ast_audit_repo":
                    outcome = dispatch_runtime_tool(
                        "ast_audit_repo",
                        {"target_subdir": str(t_args.get("target_subdir") or repo_subdir or ".")},
                        db_path=db_path,
                        host_confirmed=False,
                        allowed_root=allowed_root,
                    )
                else:
                    outcome = {
                        "is_error": True,
                        "tool_name": t_name,
                        "error_code": "PERMISSION_DENIED",
                        "message": f"Tool '{t_name}' is not granted to {SUBAGENT_SPEC['name']}.",
                        "hint": "Use only read_log_file or ast_audit_repo.",
                    }
                    blocked_calls.append(outcome)

                safe_out = post_tool_use_hook(outcome)
                messages.append({"role": "tool", "name": t_name, "content": safe_out})
                total_subagent_tokens += estimate_tokens(json.dumps(safe_out, ensure_ascii=False))
            continue

        if model_res.stop_reason == "end_turn" and model_res.text:
            try:
                report = SubagentReport.model_validate_json(model_res.text)
            except ValidationError as exc:
                raise ValueError(f"Subagent returned invalid SubagentReport JSON: {exc}") from exc
            break

        raise ValueError(f"Subagent exited unexpectedly with stop_reason={model_res.stop_reason!r}.")

    if report is None:
        raise ValueError("Subagent exhausted max_turns without returning a valid SubagentReport.")

    returned_tokens = estimate_tokens(report.model_dump_json())
    return SubagentExecutionResult(
        report=report,
        subagent_context_tokens=total_subagent_tokens,
        returned_summary_tokens=returned_tokens,
        blocked_calls=blocked_calls,
        turns_used=turns_used,
    )


def run_independent_subtasks(
    tasks: list[dict[str, Any]],
    *,
    max_workers: int = 2,
) -> list[Any]:
    """Run strictly independent subtasks in parallel; reject any task declaring depends_on."""
    for idx, task in enumerate(tasks):
        if task.get("depends_on"):
            raise ValueError(
                f"Task #{idx} ({task.get('name', 'unnamed')}) has depends_on and cannot run in parallel."
            )
        if not task.get("independent", False):
            raise ValueError(
                f"Task #{idx} ({task.get('name', 'unnamed')}) must set independent=True."
            )

    workers = max(1, min(max_workers, len(tasks) or 1))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(task["fn"]) for task in tasks]
        return [f.result() for f in futures]

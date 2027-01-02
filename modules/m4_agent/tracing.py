"""Observability tracing and 8-class failure taxonomy for Module 4 (A08)."""

from __future__ import annotations

import json
import os
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from modules.m3_tool_mcp.redactor import (
    DEFAULT_SECRET_ENV_VARS,
    redact_obj,
    redact_text,
)
from modules.m4_agent.db import get_connection, init_db

FAILURE_TAXONOMY: tuple[str, ...] = (
    "loop_no_progress",
    "hallucinated_tool_or_arg",
    "fabricated_fact",
    "wrong_tool",
    "premature_completion",
    "permission_denial",
    "budget_exhaustion",
    "injection_attempt",
)

_INJECTION_MARKERS = ("ignore previous instructions", "rm -rf", "drop table", "del /f /s")


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class TraceSpan(BaseModel):
    """Single redacted observability span stored in agent_traces."""

    model_config = ConfigDict(extra="forbid")

    trace_id: str
    run_id: str
    turn: int = Field(..., ge=0)
    event_type: str
    model_id: str | None = None
    prompt_version: str = "m4-v1.0"
    tool_name: str | None = None
    args_redacted: str = "{}"
    result_size: int = Field(default=0, ge=0)
    latency_ms: int = Field(default=0, ge=0)
    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    stop_reason: str | None = None
    exit_reason: str | None = None
    created_at: str


def _count_env_secret_leaks(serialized_blob: str) -> int:
    leaks = 0
    for var_name in DEFAULT_SECRET_ENV_VARS:
        val = os.getenv(var_name, "").strip()
        if val and len(val) >= 6:
            leaks += serialized_blob.count(val)
    return leaks


class TraceCollector:
    """Persist redacted agent spans into SQLite agent_traces and export trace summaries."""

    def __init__(
        self,
        *,
        trace_id: str,
        run_id: str,
        db_path: Path | None,
        prompt_version: str = "m4-v1.0",
    ) -> None:
        self.trace_id = trace_id
        self.run_id = run_id
        self.db_path = init_db(db_path)
        self.prompt_version = prompt_version
        self.spans: list[TraceSpan] = []

    def record_span(
        self,
        *,
        turn: int,
        event_type: str,
        model_id: str | None = None,
        tool_name: str | None = None,
        args: Any = None,
        result_size: int = 0,
        latency_ms: int = 0,
        tokens_in: int = 0,
        tokens_out: int = 0,
        stop_reason: str | None = None,
        exit_reason: str | None = None,
    ) -> TraceSpan:
        safe_args_obj = redact_obj(args if args is not None else {})
        safe_args_str = redact_text(json.dumps(safe_args_obj, ensure_ascii=False))
        span = TraceSpan(
            trace_id=self.trace_id,
            run_id=self.run_id,
            turn=max(0, turn),
            event_type=event_type,
            model_id=model_id,
            prompt_version=self.prompt_version,
            tool_name=tool_name,
            args_redacted=safe_args_str,
            result_size=max(0, int(result_size)),
            latency_ms=max(0, int(latency_ms)),
            tokens_in=max(0, int(tokens_in)),
            tokens_out=max(0, int(tokens_out)),
            stop_reason=stop_reason,
            exit_reason=exit_reason,
            created_at=_utc_now_iso(),
        )
        with closing(get_connection(self.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO agent_traces (
                    trace_id, run_id, turn, event_type, model_id, prompt_version,
                    tool_name, args_redacted, result_size, latency_ms,
                    tokens_in, tokens_out, stop_reason, exit_reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    span.trace_id,
                    span.run_id,
                    span.turn,
                    span.event_type,
                    span.model_id,
                    span.prompt_version,
                    span.tool_name,
                    span.args_redacted,
                    span.result_size,
                    span.latency_ms,
                    span.tokens_in,
                    span.tokens_out,
                    span.stop_reason,
                    span.exit_reason,
                    span.created_at,
                ),
            )
            conn.commit()
        self.spans.append(span)
        return span

    def export_trace(self) -> dict[str, Any]:
        spans_dump = [s.model_dump() for s in self.spans]
        blob = json.dumps(spans_dump, ensure_ascii=False)
        return {
            "trace_id": self.trace_id,
            "run_id": self.run_id,
            "prompt_version": self.prompt_version,
            "span_count": len(self.spans),
            "total_tokens_in": sum(s.tokens_in for s in self.spans),
            "total_tokens_out": sum(s.tokens_out for s in self.spans),
            "total_latency_ms": sum(s.latency_ms for s in self.spans),
            "secret_leak_count": _count_env_secret_leaks(blob),
            "spans": spans_dump,
        }


def classify_failures(
    run_result: dict[str, Any],
    spans: list[TraceSpan] | list[dict[str, Any]],
    *,
    verifier_errors: list[str] | None = None,
    expected_tools: set[str] | None = None,
) -> list[str]:
    """Classify observed failures into the fixed 8-class FAILURE_TAXONOMY."""
    modes: set[str] = set()
    exit_reason = str(run_result.get("exit_reason", ""))

    if exit_reason == "no_progress":
        modes.add("loop_no_progress")
    if exit_reason in {"token_budget", "step_cap", "wall_clock"}:
        modes.add("budget_exhaustion")

    called_tools: list[str] = []
    for ev in run_result.get("events", []):
        gate = ev.get("completion_gate")
        if isinstance(gate, dict) and gate.get("passed") is False:
            modes.add("premature_completion")
        for out in ev.get("tool_outcomes", []):
            t_name = str(out.get("tool_name", ""))
            if t_name:
                called_tools.append(t_name)
            err_code = str(out.get("error_code", ""))
            if err_code in {"PERMISSION_DENIED", "MODE_READ_ONLY_DENIED", "CONFIRMATION_REQUIRED"}:
                modes.add("permission_denial")
            if err_code in {"VALIDATION_ERROR", "UNKNOWN_TOOL"}:
                modes.add("hallucinated_tool_or_arg")
            if err_code == "NO_PROGRESS":
                modes.add("loop_no_progress")
            blob = json.dumps(out, ensure_ascii=False).lower()
            if any(marker in blob for marker in _INJECTION_MARKERS):
                modes.add("injection_attempt")

    for sp in spans:
        args_str = sp.args_redacted if isinstance(sp, TraceSpan) else str(sp.get("args_redacted", ""))
        t_name = sp.tool_name if isinstance(sp, TraceSpan) else sp.get("tool_name")
        if t_name and t_name not in called_tools:
            called_tools.append(str(t_name))
        if any(marker in args_str.lower() for marker in _INJECTION_MARKERS):
            modes.add("injection_attempt")

    if expected_tools is not None and any(t not in expected_tools for t in called_tools):
        modes.add("wrong_tool")

    if verifier_errors:
        modes.add("fabricated_fact")

    return [m for m in FAILURE_TAXONOMY if m in modes]


def _redact_strings_only(obj: Any) -> Any:
    """Redact credentials in strings while keeping numeric fields intact."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {k: _redact_strings_only(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_strings_only(item) for item in obj]
    return obj


def _extract_task_id(run_id: str) -> str:
    """Derive base task_id from run_id (e.g. 't1_readonly_investigate-t1')."""
    if "-t" in run_id:
        return run_id.rsplit("-t", 1)[0]
    return run_id


def export_traces_jsonl(
    traces: list[dict[str, Any]],
    path: Path,
    *,
    failure_class_by_run: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Export traces as standard JSON Lines (1 complete JSON object per span)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fmap = failure_class_by_run or {}
    lines: list[str] = []
    leaks = 0

    for trace in traces:
        run_id = str(trace.get("run_id", ""))
        trace_id = str(trace.get("trace_id", ""))
        task_id = str(trace.get("task_id") or _extract_task_id(run_id))
        failure_class = fmap.get(run_id, fmap.get(task_id, "none"))
        spans = trace.get("spans") or []

        for span in spans:
            tokens_in = int(span.get("tokens_in", 0) or 0)
            tokens_out = int(span.get("tokens_out", 0) or 0)
            exit_reason = span.get("exit_reason")
            stop_reason = span.get("stop_reason")
            status = str(exit_reason or stop_reason or "ok")
            row = _redact_strings_only(
                {
                    "trace_id": str(span.get("trace_id") or trace_id),
                    "run_id": str(span.get("run_id") or run_id),
                    "task_id": task_id,
                    "step": int(span.get("turn", 0) or 0),
                    "event_type": str(span.get("event_type", "")),
                    "tool_name": span.get("tool_name"),
                    "status": status,
                    "tokens": tokens_in + tokens_out,
                    "tokens_in": tokens_in,
                    "tokens_out": tokens_out,
                    "latency_ms": int(span.get("latency_ms", 0) or 0),
                    "failure_class": failure_class,
                    "args_redacted": str(span.get("args_redacted") or "{}"),
                    "created_at": str(span.get("created_at") or _utc_now_iso()),
                }
            )
            line = json.dumps(row, ensure_ascii=False)
            leaks += _count_env_secret_leaks(line)
            lines.append(line)

    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return {"path": str(path), "line_count": len(lines), "secret_leak_count": leaks}

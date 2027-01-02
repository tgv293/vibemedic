"""Bounded fan-out Orchestrator-Workers runner with graceful degradation (O01, AG 11)."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from modules.m3_tool_mcp.redactor import redact_obj
from modules.m6_orchestrator.budgets import BudgetTracker
from modules.m6_orchestrator.resilience import (
    CircuitBreaker,
    call_with_resilience,
)
from modules.m6_orchestrator.router import IncidentCase

WorkerFn = Callable[[IncidentCase, int], dict[str, Any]]
RunStatus = Literal["completed", "partial", "failed"]


class WorkerTask(BaseModel):
    """Subtask assigned to a specialist worker inside bounded fan-out."""

    model_config = ConfigDict(extra="forbid")

    worker_id: str = Field(..., min_length=2, max_length=64)
    role: str = Field(..., min_length=2, max_length=120)
    max_retries: int = Field(default=2, ge=0, le=3)


class CompactWorkerResult(BaseModel):
    """Compact summary returned by a worker (<= 500 chars, evidence required on success)."""

    model_config = ConfigDict(extra="forbid")

    worker_id: str
    status: Literal["ok", "failed", "timeout", "budget_exhausted"]
    summary: str = Field(default="", max_length=500)
    evidence: list[str] = Field(default_factory=list)
    error: str | None = None
    tokens_used: int = Field(default=0, ge=0)
    steps_used: int = Field(default=0, ge=0)
    retries_used: int = Field(default=0, ge=0)


class OrchestratorRunner:
    """Coordinate specialist workers with concurrency cap, timeout, step cap, and fallback."""

    def __init__(self, *, max_workers: int = 3) -> None:
        self.max_workers = max(1, max_workers)

    def _run_one_worker(
        self,
        task: WorkerTask,
        worker_fn: WorkerFn,
        case: IncidentCase,
        budget: BudgetTracker,
        circuit_breaker: CircuitBreaker | None,
    ) -> CompactWorkerResult:
        # Enforce per-worker step cap via a bounded inner wrapper.
        step_cap = budget.budget.per_worker_step_cap
        local_steps = {"count": 0}

        def _bounded_call(attempt: int) -> dict[str, Any]:
            local_steps["count"] += 1
            if local_steps["count"] > step_cap:
                raise RuntimeError(
                    f"Worker '{task.worker_id}' exceeded per_worker_step_cap={step_cap}."
                )
            return worker_fn(case, attempt)

        raw, meta = call_with_resilience(
            _bounded_call,
            budget=budget,
            circuit_breaker=circuit_breaker,
            max_retries=task.max_retries,
        )
        if not meta["ok"] or raw is None:
            err_cls = str(meta.get("error_class", "failed"))
            status: Literal["failed", "budget_exhausted"] = (
                "budget_exhausted" if err_cls == "budget_exhausted" else "failed"
            )
            return CompactWorkerResult(
                worker_id=task.worker_id,
                status=status,
                error=str(meta.get("message", "Worker failed")),
                steps_used=local_steps["count"],
                retries_used=int(meta.get("retries_used", 0)),
            )

        safe = redact_obj(raw)
        toks = int(raw.get("tokens_used", 0))
        cost = float(raw.get("cost_usd", 0.0))
        budget.record(steps=0, tokens=toks, cost_usd=cost)
        summary = str(safe.get("summary", ""))[:500]
        evidence = [str(e) for e in (safe.get("evidence") or [])]

        return CompactWorkerResult(
            worker_id=task.worker_id,
            status="ok",
            summary=summary,
            evidence=evidence,
            tokens_used=toks,
            steps_used=local_steps["count"],
            retries_used=int(meta.get("retries_used", 0)),
        )

    def run(
        self,
        *,
        case: IncidentCase,
        workers: list[tuple[WorkerTask, WorkerFn]],
        budget: BudgetTracker,
        circuit_breakers: dict[str, CircuitBreaker] | None = None,
    ) -> dict[str, Any]:
        """Run workers concurrently under concurrency cap and per-worker timeout."""
        capped_workers = workers[: min(self.max_workers, budget.budget.max_concurrency)]
        concurrency = min(len(capped_workers) or 1, budget.budget.max_concurrency)
        cbs = circuit_breakers or {}
        results: list[CompactWorkerResult] = []

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = [
                (
                    task,
                    pool.submit(
                        self._run_one_worker,
                        task,
                        fn,
                        case,
                        budget,
                        cbs.get(task.worker_id),
                    ),
                )
                for task, fn in capped_workers
            ]
            for task, fut in futures:
                try:
                    results.append(fut.result(timeout=budget.budget.per_worker_timeout_sec))
                except FuturesTimeoutError:
                    results.append(
                        CompactWorkerResult(
                            worker_id=task.worker_id,
                            status="timeout",
                            error=(
                                f"Worker '{task.worker_id}' exceeded "
                                f"per_worker_timeout_sec={budget.budget.per_worker_timeout_sec}."
                            ),
                        )
                    )

        succeeded = [r for r in results if r.status == "ok"]
        failed = [r for r in results if r.status != "ok"]

        status: RunStatus
        if succeeded and not failed:
            status = "completed"
        elif succeeded and failed:
            status = "partial"
        else:
            status = "failed"

        synthesis_parts = [f"[worker: {r.worker_id}] {r.summary}" for r in succeeded]
        for r in failed:
            synthesis_parts.append(f"[worker: {r.worker_id}] FAILED ({r.status}): {r.error}")

        return {
            "incident_id": case.incident_id,
            "mode": "orchestrator_workers",
            "status": status,
            "succeeded_workers": [r.worker_id for r in succeeded],
            "failed_workers": [{"worker_id": r.worker_id, "status": r.status, "error": r.error} for r in failed],
            "synthesis": "\n".join(synthesis_parts),
            "worker_results": [r.model_dump() for r in results],
            "total_tokens": sum(r.tokens_used for r in results),
            "budget": budget.snapshot(),
        }

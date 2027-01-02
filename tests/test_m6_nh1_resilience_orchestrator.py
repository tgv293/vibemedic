"""Offline tests for Module 6 Phase 1 (budgets, resilience, router, orchestrator)."""

from __future__ import annotations

import time
from pathlib import Path

from pydantic import BaseModel, ValidationError

from modules.m6_orchestrator.budgets import BudgetTracker, GlobalBudget
from modules.m6_orchestrator.orchestrator import OrchestratorRunner, WorkerTask
from modules.m6_orchestrator.resilience import (
    CircuitBreaker,
    IdempotentLedger,
    PermanentServiceError,
    TransientServiceError,
    call_with_resilience,
    classify_error,
    compute_backoff_seconds,
)
from modules.m6_orchestrator.router import (
    IncidentCase,
    choose_route,
    run_single_step_router,
)


def test_global_budget_all_5_dimensions_and_retry_ratio() -> None:
    now = [0.0]
    tracker = BudgetTracker(
        GlobalBudget(
            max_wall_clock_sec=10.0,
            max_total_steps=5,
            max_total_tokens=100,
            max_cost_usd=0.05,
            max_concurrency=3,
            max_retry_ratio=0.20,
        ),
        clock_fn=lambda: now[0],
    )
    assert tracker.check_can_proceed() == (True, None)
    assert tracker.max_allowed_retries() == 1

    tracker.record(steps=1, tokens=20, cost_usd=0.01, is_retry=True)
    ok_retry, reason_retry = tracker.check_can_proceed(is_retry=True)
    assert ok_retry is False and "retry_ratio" in (reason_retry or "")

    tracker.record(steps=0, tokens=90)
    ok_tok, reason_tok = tracker.check_can_proceed()
    assert ok_tok is False and "tokens" in (reason_tok or "")

    now[0] = 11.0
    ok_time, reason_time = tracker.check_can_proceed()
    assert ok_time is False and "wall_clock" in (reason_time or "")

    # Verify remaining 2 dimensions explicitly: max_total_steps & max_cost_usd
    t_steps = BudgetTracker(GlobalBudget(max_total_steps=2))
    t_steps.record(steps=2)
    ok_step, reason_step = t_steps.check_can_proceed()
    assert ok_step is False and "steps" in (reason_step or "")

    t_cost = BudgetTracker(GlobalBudget(max_cost_usd=0.05))
    t_cost.record(steps=0, cost_usd=0.06)
    ok_cost, reason_cost = t_cost.check_can_proceed()
    assert ok_cost is False and "cost" in (reason_cost or "")


def test_classify_backoff_and_permanent_fail_fast() -> None:
    class _Dummy(BaseModel):
        x: int

    schema_err: Exception | None = None
    try:
        _Dummy.model_validate({"x": "bad"})
    except ValidationError as exc:
        schema_err = exc

    assert classify_error(TimeoutError("t")) == "transient"
    assert classify_error(TransientServiceError("429", status_code=429)) == "transient"
    assert classify_error(TransientServiceError("503", status_code=503)) == "transient"
    assert classify_error(PermanentServiceError("400", status_code=400)) == "permanent"
    assert classify_error(PermanentServiceError("401", status_code=401)) == "permanent"
    assert classify_error(PermanentServiceError("403", status_code=403)) == "permanent"
    assert schema_err is not None and classify_error(schema_err) == "permanent"

    delay = compute_backoff_seconds(0, base_delay=0.1, retry_after=0.75, jitter_fn=lambda _a, _b: 0.0)
    assert delay == 0.75

    tracker = BudgetTracker(GlobalBudget(max_total_steps=20))
    for perm_exc in (
        PermanentServiceError("bad", status_code=400),
        PermanentServiceError("unauth", status_code=401),
        PermanentServiceError("forbidden", status_code=403),
        schema_err,
    ):
        assert perm_exc is not None
        _, meta = call_with_resilience(
            lambda _a, _e=perm_exc: (_ for _ in ()).throw(_e),
            budget=tracker,
            max_retries=2,
            sleep_fn=lambda _s: None,
        )
        assert meta["ok"] is False
        assert meta["retries_used"] == 0
        assert meta["error_class"] == "permanent"


def test_circuit_breaker_and_idempotent_ledger(tmp_path: Path) -> None:
    now = [0.0]
    cb = CircuitBreaker(failure_threshold=2, cooldown_seconds=5.0, clock_fn=lambda: now[0])
    assert cb.state == "closed" and cb.allow_request() is True
    cb.record_failure()
    assert cb.state == "closed"
    cb.record_failure()
    assert cb.state == "open" and cb.allow_request() is False

    now[0] = 6.0
    assert cb.allow_request() is True and cb.state == "half_open"
    # Failed probe in half_open must re-open immediately
    cb.record_failure()
    assert cb.state == "open" and cb.allow_request() is False

    now[0] = 12.0
    assert cb.allow_request() is True and cb.state == "half_open"
    cb.record_success()
    assert cb.state == "closed"

    ledger = IdempotentLedger(tmp_path / "idem.db")
    first = ledger.write_once(idempotency_key="k-001", worker_id="w1", payload={"ok": True})
    second = ledger.write_once(idempotency_key="k-001", worker_id="w1", payload={"ok": False})
    assert first["replayed"] is False
    assert second["replayed"] is True
    assert ledger.count() == 1


def test_router_and_orchestrator_graceful_degradation() -> None:
    low_conf = IncidentCase(incident_id="i1", title="Unclear", subsystems=["db"], confidence=0.5)
    assert choose_route(low_conf).route == "escalate"

    case = IncidentCase(incident_id="i2", title="Multi", subsystems=["auth", "billing"])
    b_router = BudgetTracker(GlobalBudget())
    r_out = run_single_step_router(
        case,
        b_router,
        lambda _c, _d: {"summary": "routed", "tokens_used": 100},
    )
    assert r_out["status"] == "completed" and r_out["route"]["route"] == "multi_subsystem"

    b_orch = BudgetTracker(
        GlobalBudget(max_concurrency=2, per_worker_timeout_sec=0.25, per_worker_step_cap=2)
    )
    orch = OrchestratorRunner(max_workers=3)
    out = orch.run(
        case=case,
        workers=[
            (
                WorkerTask(worker_id="auth_w", role="auth"),
                lambda _c, _a: {"summary": "auth ok", "evidence": ["auth.log:1"], "tokens_used": 50},
            ),
            (
                WorkerTask(worker_id="slow_w", role="billing", max_retries=0),
                lambda _c, _a: (time.sleep(0.6), {"summary": "late"})[1],
            ),
        ],
        budget=b_orch,
    )
    assert out["status"] == "partial"
    assert out["succeeded_workers"] == ["auth_w"]
    assert out["failed_workers"][0]["worker_id"] == "slow_w"
    assert "slow_w" in out["synthesis"]

    # Enforce per_worker_step_cap explicitly
    b_cap = BudgetTracker(GlobalBudget(max_concurrency=1, per_worker_step_cap=1))
    cap_out = orch.run(
        case=case,
        workers=[
            (
                WorkerTask(worker_id="retry_w", role="auth", max_retries=2),
                lambda _c, _a: (_ for _ in ()).throw(TransientServiceError("503", status_code=503)),
            )
        ],
        budget=b_cap,
    )
    assert cap_out["status"] == "failed"
    assert cap_out["worker_results"][0]["steps_used"] <= 2

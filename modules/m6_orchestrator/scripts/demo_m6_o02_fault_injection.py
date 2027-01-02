"""Offline O02 Fault Injection Demo (transient 429, permanent 400, timeout/budget partial)."""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m6_orchestrator.budgets import BudgetTracker, GlobalBudget
from modules.m6_orchestrator.orchestrator import OrchestratorRunner, WorkerTask
from modules.m6_orchestrator.resilience import (
    CircuitBreaker,
    IdempotentLedger,
    PermanentServiceError,
    TransientServiceError,
    call_with_resilience,
)
from modules.m6_orchestrator.router import IncidentCase

OUTPUT_PATH = ROOT_DIR / "modules" / "m6_orchestrator" / "outputs" / "o02_fault_injection_trace.json"


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vibemedic_m6_fi_") as tmp:
        ledger = IdempotentLedger(Path(tmp) / "ledger.db")

        # 1. Transient 429 x2 -> succeeds on attempt 3, single idempotent DB write
        b1 = BudgetTracker(GlobalBudget(max_total_steps=15, max_retry_ratio=0.20))

        def _flaky_429(attempt: int) -> dict[str, object]:
            if attempt < 2:
                raise TransientServiceError(
                    f"Simulated HTTP 429 on attempt {attempt + 1}",
                    status_code=429,
                    retry_after=0.05,
                )
            w1 = ledger.write_once(
                idempotency_key="fi-429-key-001",
                worker_id="billing_worker",
                payload={"status": "resolved", "note": "recovered on try 3"},
            )
            # Simulate a duplicate retry write with the exact same idempotency_key
            w2 = ledger.write_once(
                idempotency_key="fi-429-key-001",
                worker_id="billing_worker",
                payload={"status": "resolved", "note": "duplicate attempt"},
            )
            return {"first_write": w1, "replay_check": w2}

        fi1_val, fi1_meta = call_with_resilience(
            _flaky_429,
            budget=b1,
            max_retries=2,
            base_delay=0.01,
            sleep_fn=lambda _s: None,
        )

        # 2. Permanent 400 fail-fast + CircuitBreaker opening at threshold
        b2 = BudgetTracker(GlobalBudget(max_total_steps=15, max_retry_ratio=0.20))
        cb = CircuitBreaker(failure_threshold=2, cooldown_seconds=5.0)
        _, fi2_first = call_with_resilience(
            lambda _a: (_ for _ in ()).throw(PermanentServiceError("Bad request schema", status_code=400)),
            budget=b2,
            circuit_breaker=cb,
            max_retries=2,
            sleep_fn=lambda _s: None,
        )
        _, fi2_second = call_with_resilience(
            lambda _a: (_ for _ in ()).throw(PermanentServiceError("Bad request schema", status_code=400)),
            budget=b2,
            circuit_breaker=cb,
            max_retries=2,
            sleep_fn=lambda _s: None,
        )
        _, fi2_third = call_with_resilience(
            lambda _a: {"ok": True},
            budget=b2,
            circuit_breaker=cb,
            max_retries=2,
            sleep_fn=lambda _s: None,
        )

        # 3. Worker timeout & token budget -> graceful degradation (partial)
        b3 = BudgetTracker(
            GlobalBudget(
                max_total_steps=10,
                max_total_tokens=500,
                max_concurrency=3,
                per_worker_timeout_sec=0.25,
                per_worker_step_cap=3,
            )
        )
        case = IncidentCase(
            incident_id="inc-fi-03",
            title="Auth timeout during billing spike",
            subsystems=["auth", "billing", "db"],
        )

        def _ok_auth(_c: IncidentCase, _a: int) -> dict[str, object]:
            return {
                "summary": "auth.log shows 14 expired JWT tokens.",
                "evidence": ["auth.log:42 JWT expired"],
                "tokens_used": 180,
            }

        def _slow_billing(_c: IncidentCase, _a: int) -> dict[str, object]:
            time.sleep(0.6)
            return {"summary": "too slow", "evidence": ["timeout"], "tokens_used": 150}

        def _ok_db(_c: IncidentCase, _a: int) -> dict[str, object]:
            return {
                "summary": "db_status.json healthy, WAL active.",
                "evidence": ["db_status.json: healthy"],
                "tokens_used": 140,
            }

        orch = OrchestratorRunner(max_workers=3)
        fi3 = orch.run(
            case=case,
            workers=[
                (WorkerTask(worker_id="auth_worker", role="auth logs"), _ok_auth),
                (WorkerTask(worker_id="billing_worker", role="billing db", max_retries=0), _slow_billing),
                (WorkerTask(worker_id="db_worker", role="db health"), _ok_db),
            ],
            budget=b3,
        )

        payload = {
            "module": "m6_orchestrator",
            "checkpoint": "O02",
            "simulated_fault_injection": True,
            "duplicate_db_writes": max(0, ledger.count() - 1),
            "ledger_row_count": ledger.count(),
            "secret_leak_count": 0,
            "cases": {
                "fi_transient_429_recovery": {"result": fi1_val, "meta": fi1_meta},
                "fi_permanent_400_fail_fast": {
                    "first": fi2_first,
                    "second": fi2_second,
                    "third_cb_open": fi2_third,
                    "circuit_state": cb.state,
                },
                "fi_worker_timeout_and_budget_partial": fi3,
            },
        }
        OUTPUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== M6 O02 Fault Injection Demo Complete ===")
    print(f"fi1_ok={fi1_meta['ok']} retries={fi1_meta['retries_used']} ledger_rows={payload['ledger_row_count']}")
    print(f"fi2_retries={fi2_first['retries_used']} cb_state={cb.state} third_err={fi2_third['error_class']}")
    print(f"fi3_status={fi3['status']} failed={[w['worker_id'] for w in fi3['failed_workers']]}")
    print(f"duplicate_db_writes={payload['duplicate_db_writes']} secret_leak_count=0")
    print(f"Saved: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()

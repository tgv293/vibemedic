"""Error classification, retry/backoff+jitter, circuit breaker, and idempotent ledger (O02)."""

from __future__ import annotations

import json
import random
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from modules.m6_orchestrator.budgets import BudgetTracker

ErrorClass = Literal["transient", "permanent"]
CircuitState = Literal["closed", "open", "half_open"]


class TransientServiceError(RuntimeError):
    """Simulated or real transient error (e.g. HTTP 429, 503, timeout)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 503,
        retry_after: float | None = None,
    ) -> None:
        self.status_code = status_code
        self.retry_after = retry_after
        super().__init__(message)


class PermanentServiceError(RuntimeError):
    """Simulated or real permanent error (e.g. HTTP 400, 401, 403)."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        self.status_code = status_code
        super().__init__(message)


def classify_error(exc: Exception) -> ErrorClass:
    """Classify an exception strictly as 'transient' (retryable) or 'permanent' (fail fast)."""
    if isinstance(exc, (TimeoutError, ConnectionError, TransientServiceError)):
        return "transient"
    if isinstance(exc, (ValidationError, PermanentServiceError, ValueError, KeyError)):
        return "permanent"
    code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if code in (429, 500, 502, 503, 504, 529):
        return "transient"
    if code in (400, 401, 403, 404, 422):
        return "permanent"
    return "permanent"


def compute_backoff_seconds(
    attempt: int,
    *,
    base_delay: float = 0.2,
    max_delay: float = 2.0,
    retry_after: float | None = None,
    jitter_fn: Callable[[float, float], float] = random.uniform,
) -> float:
    """Compute exponential backoff with jitter, honoring retry_after when provided."""
    exp = min(max_delay, base_delay * (2**attempt))
    jitter = jitter_fn(0.0, exp * 0.25)
    delay = exp + jitter
    if retry_after is not None and retry_after > 0:
        return max(delay, retry_after)
    return delay


class CircuitBreaker:
    """Three-state circuit breaker: closed -> open -> half_open -> closed."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        cooldown_seconds: float = 5.0,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = max(1, failure_threshold)
        self.cooldown_seconds = max(0.0, cooldown_seconds)
        self._clock_fn = clock_fn
        self.state: CircuitState = "closed"
        self.consecutive_failures = 0
        self.opened_at: float | None = None

    def allow_request(self) -> bool:
        if self.state == "closed":
            return True
        if self.state == "open":
            if (
                self.opened_at is not None
                and (self._clock_fn() - self.opened_at) >= self.cooldown_seconds
            ):
                self.state = "half_open"
                return True
            return False
        # half_open allows a single probe call
        return True

    def record_success(self) -> None:
        self.consecutive_failures = 0
        self.opened_at = None
        self.state = "closed"

    def record_failure(self) -> None:
        self.consecutive_failures += 1
        if self.state == "half_open" or self.consecutive_failures >= self.failure_threshold:
            self.state = "open"
            self.opened_at = self._clock_fn()


class IdempotentLedger:
    """SQLite ledger preventing duplicate side-effect writes across retries (tempfile-safe)."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS side_effects (
                    idempotency_key TEXT PRIMARY KEY,
                    worker_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def write_once(
        self,
        *,
        idempotency_key: str,
        worker_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT payload_json, created_at FROM side_effects WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if row is not None:
                return {
                    "replayed": True,
                    "idempotency_key": idempotency_key,
                    "worker_id": worker_id,
                    "payload": json.loads(row[0]),
                    "created_at": row[1],
                }
            ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.execute(
                """
                INSERT INTO side_effects (idempotency_key, worker_id, payload_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (idempotency_key, worker_id, json.dumps(payload, ensure_ascii=False), ts),
            )
            conn.commit()
            return {
                "replayed": False,
                "idempotency_key": idempotency_key,
                "worker_id": worker_id,
                "payload": payload,
                "created_at": ts,
            }

    def count(self) -> int:
        with closing(sqlite3.connect(self.db_path)) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM side_effects").fetchone()[0])


def call_with_resilience[T](
    fn: Callable[[int], T],
    *,
    budget: BudgetTracker,
    circuit_breaker: CircuitBreaker | None = None,
    max_retries: int = 2,
    base_delay: float = 0.05,
    max_delay: float = 0.5,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[T | None, dict[str, Any]]:
    """Invoke fn(attempt) with error classification, retry/backoff+jitter, budget, and CB."""
    attempts_log: list[dict[str, Any]] = []

    if circuit_breaker is not None and not circuit_breaker.allow_request():
        return None, {
            "ok": False,
            "error_class": "circuit_open",
            "retries_used": 0,
            "attempts": attempts_log,
            "message": f"CircuitBreaker is {circuit_breaker.state}; call skipped.",
        }

    for attempt in range(max_retries + 1):
        is_retry = attempt > 0
        allowed, reason = budget.check_can_proceed(is_retry=is_retry)
        if not allowed:
            return None, {
                "ok": False,
                "error_class": "budget_exhausted",
                "retries_used": max(0, attempt - 1),
                "attempts": attempts_log,
                "message": f"Budget exhausted: {reason}",
            }

        try:
            budget.record(steps=1, is_retry=is_retry)
            value = fn(attempt)
            if circuit_breaker is not None:
                circuit_breaker.record_success()
            attempts_log.append({"attempt": attempt + 1, "status": "ok"})
            return value, {
                "ok": True,
                "error_class": None,
                "retries_used": attempt,
                "attempts": attempts_log,
            }
        except Exception as exc:  # noqa: BLE001 - intentional boundary classifier
            err_cls = classify_error(exc)
            if circuit_breaker is not None:
                circuit_breaker.record_failure()
            retry_after = getattr(exc, "retry_after", None)
            delay = 0.0
            if err_cls == "transient" and attempt < max_retries:
                delay = compute_backoff_seconds(
                    attempt,
                    base_delay=base_delay,
                    max_delay=max_delay,
                    retry_after=retry_after,
                )
            attempts_log.append(
                {
                    "attempt": attempt + 1,
                    "status": "error",
                    "error_class": err_cls,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                    "retry_after": retry_after,
                    "backoff_sec": round(delay, 4),
                }
            )
            if err_cls == "permanent" or attempt >= max_retries:
                return None, {
                    "ok": False,
                    "error_class": err_cls,
                    "retries_used": attempt,
                    "attempts": attempts_log,
                    "message": str(exc),
                }
            sleep_fn(delay)

    raise RuntimeError("Unreachable resilience loop state.")

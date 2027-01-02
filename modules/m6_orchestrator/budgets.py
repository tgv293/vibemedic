"""Global 5-dimension budgets and thread-safe BudgetTracker for Module 6 (O02, AG 11)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class GlobalBudget(BaseModel):
    """Shared global budget across all workers covering all 5 required dimensions (O02, AG 11)."""

    model_config = ConfigDict(extra="forbid")

    max_wall_clock_sec: float = Field(default=60.0, gt=0.0)
    max_total_steps: int = Field(default=20, ge=1)
    max_total_tokens: int = Field(default=12000, ge=1)
    max_cost_usd: float = Field(default=0.10, gt=0.0)
    max_concurrency: int = Field(default=3, ge=1, le=8)
    max_retry_ratio: float = Field(default=0.20, ge=0.0, le=0.50)
    per_worker_timeout_sec: float = Field(default=10.0, gt=0.0)
    per_worker_step_cap: int = Field(default=4, ge=1)


class BudgetExhaustedError(RuntimeError):
    """Raised when a global budget dimension is exhausted."""

    def __init__(self, dimension: str, detail: str) -> None:
        self.dimension = dimension
        super().__init__(f"Budget exhausted ({dimension}): {detail}")


class BudgetTracker:
    """Thread-safe shared tracker enforcing all 5 GlobalBudget dimensions and retry ratio."""

    def __init__(
        self,
        budget: GlobalBudget,
        *,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.budget = budget
        self._clock_fn = clock_fn
        self._start_time = clock_fn()
        self._lock = threading.Lock()
        self.steps_used = 0
        self.tokens_used = 0
        self.cost_usd = 0.0
        self.retries_used = 0

    def elapsed_sec(self) -> float:
        return max(0.0, self._clock_fn() - self._start_time)

    def max_allowed_retries(self) -> int:
        # Retry budget <= max_retry_ratio of max_total_steps (at least 1 when ratio > 0 and steps >= 5).
        return int(self.budget.max_total_steps * self.budget.max_retry_ratio)

    def check_can_proceed(self, *, is_retry: bool = False) -> tuple[bool, str | None]:
        with self._lock:
            elapsed = self.elapsed_sec()
            if elapsed >= self.budget.max_wall_clock_sec:
                return False, f"wall_clock ({elapsed:.2f}s >= {self.budget.max_wall_clock_sec:.2f}s)"
            if self.steps_used >= self.budget.max_total_steps:
                return False, f"steps ({self.steps_used} >= {self.budget.max_total_steps})"
            if self.tokens_used >= self.budget.max_total_tokens:
                return False, f"tokens ({self.tokens_used} >= {self.budget.max_total_tokens})"
            if self.cost_usd >= self.budget.max_cost_usd:
                return False, f"cost (${self.cost_usd:.4f} >= ${self.budget.max_cost_usd:.4f})"
            if is_retry and self.retries_used >= self.max_allowed_retries():
                return (
                    False,
                    f"retry_ratio ({self.retries_used} >= {self.max_allowed_retries()})",
                )
            return True, None

    def record(
        self,
        *,
        steps: int = 1,
        tokens: int = 0,
        cost_usd: float = 0.0,
        is_retry: bool = False,
    ) -> None:
        with self._lock:
            self.steps_used += max(0, steps)
            self.tokens_used += max(0, tokens)
            self.cost_usd += max(0.0, cost_usd)
            if is_retry:
                self.retries_used += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "elapsed_sec": round(self.elapsed_sec(), 4),
                "steps_used": self.steps_used,
                "tokens_used": self.tokens_used,
                "cost_usd": round(self.cost_usd, 6),
                "retries_used": self.retries_used,
                "max_allowed_retries": self.max_allowed_retries(),
                "limits": self.budget.model_dump(),
            }

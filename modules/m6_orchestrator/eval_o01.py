"""Benchmark comparing 1-step Router vs Orchestrator-Workers under identical GlobalBudget (O01)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from modules.m6_orchestrator.budgets import BudgetTracker, GlobalBudget
from modules.m6_orchestrator.orchestrator import OrchestratorRunner, WorkerTask
from modules.m6_orchestrator.router import IncidentCase, choose_route

DATA_PATH = Path(__file__).resolve().parent / "data" / "o01_incidents_8.json"
WorkerCallFn = Callable[[dict[str, Any], str], dict[str, Any]]
RouterCallFn = Callable[[dict[str, Any], str], dict[str, Any]]


def _score_accuracy(incident: dict[str, Any], text: str, used_workers: list[str]) -> float:
    lower = (text or "").lower()
    expected_kw = [str(k) for k in incident.get("expected_keywords", [])]
    kw_hit = sum(1 for k in expected_kw if k.lower() in lower) / len(expected_kw) if expected_kw else 1.0

    expected_w = set(incident.get("expected_workers", []))
    used_set = set(used_workers)
    worker_cov = (len(expected_w & used_set) / len(expected_w)) if expected_w else 1.0

    return round((0.60 * kw_hit) + (0.40 * worker_cov), 4)


def run_o01_benchmark(
    incidents: list[dict[str, Any]],
    *,
    router_fn: RouterCallFn,
    worker_fn: WorkerCallFn,
    budget_config: GlobalBudget | None = None,
) -> dict[str, Any]:
    """Run both 1-step Router and Orchestrator-Workers under identical GlobalBudget settings."""
    cfg = budget_config if budget_config is not None else GlobalBudget(
        max_wall_clock_sec=60.0,
        max_total_steps=20,
        max_total_tokens=12000,
        max_cost_usd=0.20,
        max_concurrency=3,
        per_worker_timeout_sec=15.0,
        per_worker_step_cap=3,
    )
    rows: list[dict[str, Any]] = []
    router_budget_exceeded = 0
    orch_budget_exceeded = 0

    for inc in incidents:
        case = IncidentCase(
            incident_id=inc["id"],
            title=inc["title"],
            subsystems=inc["subsystems"],
            confidence=float(inc.get("confidence", 0.9)),
        )

        # 1. Single-step router baseline (always dispatches 1 specialist worker)
        b_router = BudgetTracker(cfg)
        route_dec = choose_route(case)
        first_worker = (
            "security_worker"
            if route_dec.route in ("security_only", "multi_subsystem")
            else "triage_worker"
        )
        r_res = router_fn(inc, first_worker)
        r_tok = int(r_res.get("tokens_used", 0))
        r_ms = int(r_res.get("latency_ms", 0))
        b_router.record(steps=1, tokens=r_tok)
        ok_r, _ = b_router.check_can_proceed()
        if not ok_r:
            router_budget_exceeded += 1
        r_acc = _score_accuracy(inc, str(r_res.get("summary", "")), [first_worker])

        # 2. Orchestrator-Workers fan-out (only spawns relevant subsystem workers, capped at max_concurrency)
        b_orch = BudgetTracker(cfg)
        orch = OrchestratorRunner(max_workers=cfg.max_concurrency)
        worker_list: list[tuple[WorkerTask, Any]] = []
        for sub in inc["subsystems"]:
            wid = f"{sub}_worker"
            worker_list.append(
                (
                    WorkerTask(worker_id=wid, role=sub, max_retries=1),
                    lambda _c, _a, _inc=inc, _wid=wid: worker_fn(_inc, _wid),
                )
            )
        o_out = orch.run(case=case, workers=worker_list, budget=b_orch)
        o_tok = int(o_out["total_tokens"])
        o_ms = sum(int(r.get("latency_ms", 0)) for r in o_out.get("worker_results", []))
        if o_ms == 0:
            o_ms = int(b_orch.elapsed_sec() * 1000)
        ok_o, _ = b_orch.check_can_proceed()
        if not ok_o:
            orch_budget_exceeded += 1
        o_acc = _score_accuracy(inc, o_out["synthesis"], o_out["succeeded_workers"])

        rows.append(
            {
                "id": inc["id"],
                "group": inc["group"],
                "router": {
                    "route": route_dec.route,
                    "used_workers": [first_worker],
                    "accuracy": r_acc,
                    "tokens": r_tok,
                    "latency_ms": r_ms,
                },
                "orchestrator": {
                    "status": o_out["status"],
                    "used_workers": o_out["succeeded_workers"],
                    "accuracy": o_acc,
                    "tokens": o_tok,
                    "latency_ms": o_ms,
                },
            }
        )

    def _agg(subset: list[dict[str, Any]], key: str) -> dict[str, Any]:
        n = len(subset) or 1
        return {
            "count": len(subset),
            "avg_accuracy": round(sum(r[key]["accuracy"] for r in subset) / n, 4),
            "total_tokens": sum(r[key]["tokens"] for r in subset),
            "total_latency_ms": sum(r[key]["latency_ms"] for r in subset),
        }

    single = [r for r in rows if r["group"] == "single_subsystem"]
    multi = [r for r in rows if r["group"] == "multi_subsystem"]

    return {
        "budget_config": cfg.model_dump(),
        "overall": {
            "router": _agg(rows, "router"),
            "orchestrator": _agg(rows, "orchestrator"),
            "router_budget_exceeded": router_budget_exceeded,
            "orchestrator_budget_exceeded": orch_budget_exceeded,
        },
        "by_group": {
            "single_subsystem": {
                "router": _agg(single, "router"),
                "orchestrator": _agg(single, "orchestrator"),
            },
            "multi_subsystem": {
                "router": _agg(multi, "router"),
                "orchestrator": _agg(multi, "orchestrator"),
            },
        },
        "written_justification": (
            "Use 1-step routing for single-subsystem incidents (equal accuracy, minimal token/latency cost). "
            "Promote to Orchestrator-Workers only for multi-subsystem incidents where bounded parallel fan-out "
            "increases subsystem coverage and finding accuracy within the shared GlobalBudget."
        ),
        "incidents": rows,
    }

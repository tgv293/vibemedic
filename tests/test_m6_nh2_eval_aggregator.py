"""Offline tests for Module 6 Phase 2 (O01 benchmark, O03 aggregator/evaluator, AG 12 calibration)."""

from __future__ import annotations

import json

from modules.m6_orchestrator.aggregator import synthesize_worker_outputs
from modules.m6_orchestrator.calibration import DATA_PATH as CAL_PATH
from modules.m6_orchestrator.calibration import run_evaluator_calibration
from modules.m6_orchestrator.eval_o01 import DATA_PATH as O01_PATH
from modules.m6_orchestrator.eval_o01 import run_o01_benchmark
from modules.m6_orchestrator.evaluator import (
    evaluate_draft,
    run_evaluator_optimizer_loop,
)


def test_eval_o01_compares_router_vs_orchestrator_by_group() -> None:
    incidents = json.loads(O01_PATH.read_text(encoding="utf-8"))
    assert len(incidents) == 8

    res = run_o01_benchmark(
        incidents,
        router_fn=lambda inc, wid: {
            "summary": inc["worker_facts"].get(wid, ""),
            "tokens_used": 100,
            "latency_ms": 50,
        },
        worker_fn=lambda inc, wid: {
            "summary": inc["worker_facts"].get(wid, ""),
            "evidence": [f"{wid}: ok"],
            "tokens_used": 110,
            "latency_ms": 60,
        },
    )
    assert res["by_group"]["single_subsystem"]["count"] == 4 if "count" in res["by_group"]["single_subsystem"] else res["by_group"]["single_subsystem"]["router"]["count"] == 4
    assert res["by_group"]["multi_subsystem"]["orchestrator"]["avg_accuracy"] > res["by_group"]["multi_subsystem"]["router"]["avg_accuracy"]


def test_aggregator_and_evaluator_enforce_citations_faithfulness_and_partial() -> None:
    agg = synthesize_worker_outputs(
        "inc-1",
        [
            {"worker_id": "security_worker", "status": "ok", "summary": "Found VM001 eval()."},
        ],
        failed_workers=[{"worker_id": "patch_worker", "status": "timeout", "error": "timed out"}],
    )
    assert agg["status"] == "partial"
    assert "[worker: security_worker]" in agg["text"]
    assert "patch_worker" in agg["text"]

    passed = evaluate_draft(
        agg["text"],
        worker_summaries={"security_worker": "Found VM001 eval()."},
        failed_workers=["patch_worker"],
    )
    assert passed.verdict == "pass"

    missing_partial = evaluate_draft(
        "- [worker: security_worker] Found VM001 eval().",
        worker_summaries={"security_worker": "Found VM001 eval()."},
        failed_workers=["patch_worker"],
    )
    assert missing_partial.verdict == "revise"
    assert any("patch_worker" in c for c in missing_partial.critiques)

    hallucinated = evaluate_draft(
        "- [worker: security_worker] Found VM001 and fabricated VM009.",
        worker_summaries={"security_worker": "Found VM001 eval()."},
    )
    assert hallucinated.verdict == "revise"
    assert hallucinated.faithfulness_no_hallucination == 0.0


def test_evaluator_optimizer_ships_best_draft_not_last() -> None:
    # Early stop at revisions_used == 0 when draft_v0 already passes
    res_zero = run_evaluator_optimizer_loop(
        initial_draft="- [worker: security_worker] Found VM001 eval().",
        worker_summaries={"security_worker": "Found VM001 eval()."},
        failed_workers=[],
        max_revisions=2,
        reviser_fn=lambda _p, _c, _r: "should not run",
    )
    assert res_zero["best_version"] == "draft_v0"
    assert res_zero["revisions_used"] == 0
    assert res_zero["best_score"]["verdict"] == "pass"

    # draft_v0 scores < 0.85 (missing citation), draft_v1 hits 1.0, draft_v2 would drop to 0.0 (fake citation)
    # Even if forced to run another revision, best_draft MUST be draft_v1.
    drafts = {
        1: "- [worker: security_worker] Found VM001 eval() (partial: missing patch_worker).",
        2: "- [worker: fake_worker] Hallucinated VM999.",
    }
    res = run_evaluator_optimizer_loop(
        initial_draft="- Found VM001 eval().",
        worker_summaries={"security_worker": "Found VM001 eval()."},
        failed_workers=["patch_worker"],
        max_revisions=2,
        reviser_fn=lambda _prev, _crit, rnd: drafts[rnd],
    )
    # Stop early on pass at draft_v1; verify never exceeds max_revisions
    assert res["best_version"] == "draft_v1"
    assert res["revisions_used"] <= 2

    # Explicitly force non-passing v1 (0.80) -> worse v2 (0.20) to prove best != last
    non_pass_drafts = {
        1: (
            "- [worker: security_worker] Found VM001 eval().\n"
            "- Uncited bullet 1.\n"
            "- Uncited bullet 2."
        ),
        2: "- [worker: ghost_worker] Hallucinated VM009.",
    }
    res_best = run_evaluator_optimizer_loop(
        initial_draft="- Found VM001 eval().",
        worker_summaries={"security_worker": "Found VM001 eval()."},
        failed_workers=[],
        max_revisions=2,
        reviser_fn=lambda _prev, _crit, rnd: non_pass_drafts[rnd],
    )
    assert res_best["best_version"] == "draft_v1"
    assert res_best["history"][1]["score"]["weighted_score"] > res_best["history"][2]["score"]["weighted_score"]
    assert res_best["best_draft"] == non_pass_drafts[1]


def test_calibration_40_samples_meets_agreement_and_kappa() -> None:
    report = run_evaluator_calibration(CAL_PATH)
    assert report["sample_count"] == 40
    assert report["agreement"] >= 0.85
    assert report["cohens_kappa"] >= 0.70


def test_m6_verify_ui_health_and_api_data_offline() -> None:
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    from modules.m6_orchestrator.scripts.verify_ui import Handler

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
            assert r.status == 200
            assert json.loads(r.read().decode("utf-8")) == {"status": "ok"}
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/data", timeout=5) as r:
            assert r.status == 200
            payload = json.loads(r.read().decode("utf-8"))
            assert len(payload["dod_g6"]) == 6
            assert payload["root_db"]["issues"] == 12
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

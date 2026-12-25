"""Holdout evaluation & Effort Sweep script for Checkpoint P02.

Runs the exact same 12 fixed holdout tickets across 3 configurations:
  - Run A: triage_v1_zeroshot (thinking_budget=0)
  - Run B: triage_v2_fewshot  (thinking_budget=0)
  - Run C: triage_v2_fewshot  (thinking_budget=1024)

Uses a dedicated temporary SQLite DB inside outputs/p02/ so P01's 5 rows in
vibemedic.db remain completely untouched.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m1_bug_triage.api_server import create_server
from modules.m1_bug_triage.client_llm import TriageValidationError, create_gemini_client
from modules.m1_bug_triage.pipeline import run_ticket_pipeline

MODULE_DIR = Path(__file__).resolve().parent.parent
HOLDOUT_PATH = MODULE_DIR / "data" / "p02_holdout_12.json"
OUTPUT_DIR = MODULE_DIR / "outputs" / "p02"


@dataclass(frozen=True)
class EvalRunConfig:
    run_id: str
    template_id: str
    template_version: str
    thinking_level: str | None


RUN_CONFIGS: tuple[EvalRunConfig, ...] = (
    EvalRunConfig("run_a_v1_zeroshot_default", "triage_v1_zeroshot", "1.0.0", None),
    EvalRunConfig("run_b_v2_fewshot_default", "triage_v2_fewshot", "2.0.0", None),
    EvalRunConfig("run_c_v2_fewshot_low", "triage_v2_fewshot", "2.0.0", "LOW"),
)

# Stay safely under Gemini free-tier 15 RPM limit (60s / 13 ~ 4.6s spacing).
REQUEST_SPACING_SECONDS = 4.6


def compute_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Deterministically compute all 9 P02 metrics plus thoughts_tokens."""
    total = len(results)
    if total == 0:
        return {}

    schema_valid = sum(1 for r in results if r["schema_valid"])
    prio_ok = sum(1 for r in results if r["priority_ok"])
    team_ok = sum(1 for r in results if r["team_ok"])
    repro_ok = sum(1 for r in results if r["repro_nullability_ok"])
    status_ok = sum(1 for r in results if r["extraction_status_ok"])
    exact_ok = sum(1 for r in results if r["exact_match"])
    abstained = sum(
        1
        for r in results
        if r["prediction"] is not None
        and r["prediction"]["extraction_status"] != "extracted"
    )
    latencies = [r["latency_ms"] for r in results if r["latency_ms"] is not None]
    total_tokens = sum(r["total_tokens"] or 0 for r in results)
    thoughts_tokens = sum(r["thoughts_tokens"] or 0 for r in results)
    has_thoughts_meta = any(r["thoughts_tokens"] is not None for r in results)

    return {
        "n": total,
        "schema_valid_rate": round(schema_valid / total * 100, 1),
        "priority_acc": round(prio_ok / total * 100, 1),
        "team_acc": round(team_ok / total * 100, 1),
        "repro_nullability_acc": round(repro_ok / total * 100, 1),
        "extraction_status_acc": round(status_ok / total * 100, 1),
        "exact_match_rate": round(exact_ok / total * 100, 1),
        "abstention_rate": round(abstained / total * 100, 1),
        "avg_latency_ms": round(sum(latencies) / len(latencies)) if latencies else 0,
        "total_tokens": total_tokens,
        "thoughts_tokens": thoughts_tokens if has_thoughts_meta else None,
        "counts": {
            "schema_valid": schema_valid,
            "priority_ok": prio_ok,
            "team_ok": team_ok,
            "repro_nullability_ok": repro_ok,
            "extraction_status_ok": status_ok,
            "exact_match": exact_ok,
            "abstained": abstained,
        },
    }


def score_item(item: dict[str, Any], pred: dict[str, Any] | None) -> dict[str, bool]:
    """Score one holdout item against its pre-assigned ground truth."""
    gt = item["ground_truth"]
    if pred is None:
        return {
            "schema_valid": False,
            "priority_ok": False,
            "team_ok": False,
            "repro_nullability_ok": False,
            "extraction_status_ok": False,
            "exact_match": False,
        }

    prio_ok = pred["priority"] == gt["priority"]
    team_ok = pred["team"] == gt["team"]
    repro_is_null = pred["repro_steps"] is None
    repro_ok = repro_is_null == gt["repro_steps_is_null"]
    status_ok = pred["extraction_status"] == gt["extraction_status"]
    return {
        "schema_valid": True,
        "priority_ok": prio_ok,
        "team_ok": team_ok,
        "repro_nullability_ok": repro_ok,
        "extraction_status_ok": status_ok,
        "exact_match": prio_ok and team_ok and repro_ok and status_ok,
    }


def run_config(
    cfg: EvalRunConfig,
    holdout_items: list[dict[str, Any]],
    client: Any,
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / f"{cfg.run_id}.db"
        server = create_server(host="127.0.0.1", port=0, db_path=db_path)
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            print(f"\n=== Running {cfg.run_id} ({cfg.template_id}, thinking_level={cfg.thinking_level}) ===")
            for idx, item in enumerate(holdout_items):
                if idx > 0:
                    time.sleep(REQUEST_SPACING_SECONDS)
                try:
                    res = run_ticket_pipeline(
                        item["text"],
                        api_base_url=base_url,
                        db_path=db_path,
                        template_id=cfg.template_id,
                        template_version=cfg.template_version,
                        client=client,
                        thinking_level=cfg.thinking_level,
                    )
                    pred = res.ticket
                    scores = score_item(item, pred)
                    entry = {
                        "id": item["id"],
                        "tag": item["tag"],
                        "ground_truth": item["ground_truth"],
                        "prediction": {
                            "title": pred["title"],
                            "priority": pred["priority"],
                            "team": pred["team"],
                            "repro_steps": pred["repro_steps"],
                            "evidence_quote": pred["evidence_quote"],
                            "extraction_status": pred["extraction_status"],
                        },
                        "api_status_code": res.api_status_code,
                        "retries": res.retries,
                        "latency_ms": res.latency_ms,
                        "total_tokens": res.total_tokens,
                        "thoughts_tokens": res.thoughts_tokens,
                        "prompt_sha256": res.prompt_sha256,
                        "error": None,
                        **scores,
                    }
                    mark = "EXACT" if scores["exact_match"] else "MISS "
                    print(
                        f"  [{mark}] {item['id']} prio={pred['priority']}({item['ground_truth']['priority']}) "
                        f"team={pred['team']}({item['ground_truth']['team']}) "
                        f"repro_null={pred['repro_steps'] is None}({item['ground_truth']['repro_steps_is_null']}) "
                        f"status={pred['extraction_status']}({item['ground_truth']['extraction_status']}) "
                        f"lat={res.latency_ms}ms tok={res.total_tokens} thk={res.thoughts_tokens}"
                    )
                except (TriageValidationError, RuntimeError) as exc:
                    scores = score_item(item, None)
                    entry = {
                        "id": item["id"],
                        "tag": item["tag"],
                        "ground_truth": item["ground_truth"],
                        "prediction": None,
                        "api_status_code": None,
                        "retries": getattr(exc, "retries", None),
                        "latency_ms": None,
                        "total_tokens": None,
                        "thoughts_tokens": None,
                        "prompt_sha256": None,
                        "error": str(exc)[:500],
                        **scores,
                    }
                    print(f"  [ERROR] {item['id']}: {entry['error']}")
                results.append(entry)
        finally:
            server.shutdown()
            server.server_close()

    metrics = compute_metrics(results)
    return {
        "run_id": cfg.run_id,
        "template_id": cfg.template_id,
        "template_version": cfg.template_version,
        "thinking_level": cfg.thinking_level,
        "metrics": metrics,
        "items": results,
    }


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    holdout_items = json.loads(HOLDOUT_PATH.read_text(encoding="utf-8"))
    client = create_gemini_client()

    all_summaries: list[dict[str, Any]] = []
    for idx, cfg in enumerate(RUN_CONFIGS):
        if idx > 0:
            time.sleep(REQUEST_SPACING_SECONDS)
        run_payload = run_config(cfg, holdout_items, client)
        out_file = OUTPUT_DIR / f"{cfg.run_id}.json"
        out_file.write_text(
            json.dumps(run_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        all_summaries.append(
            {
                "run_id": cfg.run_id,
                "template_id": cfg.template_id,
                "thinking_level": cfg.thinking_level,
                "metrics": run_payload["metrics"],
            }
        )

    summary_file = OUTPUT_DIR / "summary.json"
    summary_file.write_text(
        json.dumps(all_summaries, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n=== SUMMARY TABLE (12 Holdout Tickets) ===")
    for s in all_summaries:
        m = s["metrics"]
        print(
            f"{s['run_id']}: schema={m['schema_valid_rate']}% prio={m['priority_acc']}% "
            f"team={m['team_acc']}% repro_null={m['repro_nullability_acc']}% "
            f"status={m['extraction_status_acc']}% exact={m['exact_match_rate']}% "
            f"abstain={m['abstention_rate']}% avg_lat={m['avg_latency_ms']}ms "
            f"tokens={m['total_tokens']} thoughts={m['thoughts_tokens']}"
        )


if __name__ == "__main__":
    main()

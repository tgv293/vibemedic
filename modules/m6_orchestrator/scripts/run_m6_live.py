"""Live Gemini M6 runner: O01 8-incident benchmark, O03 revision trace, and 40-sample calibration."""

from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path
from typing import Any

from google.genai import errors as genai_errors

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m1_bug_triage.client_llm import (
    create_gemini_client,
    load_worker_model_name,
)
from modules.m3_tool_mcp.redactor import redact_text
from modules.m6_orchestrator.calibration import run_evaluator_calibration
from modules.m6_orchestrator.eval_o01 import DATA_PATH as O01_DATA_PATH
from modules.m6_orchestrator.eval_o01 import run_o01_benchmark
from modules.m6_orchestrator.evaluator import (
    EVALUATOR_SYSTEM_PROMPT,
    run_evaluator_optimizer_loop,
)

OUTPUTS_DIR = ROOT_DIR / "modules" / "m6_orchestrator" / "outputs"
O01_OUT = OUTPUTS_DIR / "o01_routing_vs_orchestrator_eval.json"
O03_REV_OUT = OUTPUTS_DIR / "o03_evaluator_revision_trace.json"
O03_CAL_OUT = OUTPUTS_DIR / "o03_calibration_report.json"

SPACING_SECONDS = 4.6
MAX_TRANSIENT_ATTEMPTS = 3


def _redact_strings_only(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {k: _redact_strings_only(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_strings_only(item) for item in obj]
    return obj


def _call_gemini(
    client: Any,
    model_name: str,
    prompt: str,
    counter: dict[str, int],
    *,
    system_instruction: str | None = None,
) -> tuple[str, int, int]:
    if counter["count"] > 0:
        time.sleep(SPACING_SECONDS)
    counter["count"] += 1

    t0 = time.monotonic()
    cfg: dict[str, Any] = {"temperature": 0.0}
    if system_instruction:
        cfg["system_instruction"] = system_instruction

    resp = None
    for attempt in range(MAX_TRANSIENT_ATTEMPTS):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=cfg,
            )
            break
        except (genai_errors.ServerError, genai_errors.ClientError) as exc:
            code = getattr(exc, "code", None)
            is_transient = isinstance(exc, genai_errors.ServerError) or code == 429
            if not is_transient or attempt >= MAX_TRANSIENT_ATTEMPTS - 1:
                raise
            delay = (5.0 * (2**attempt)) + random.uniform(0.0, 1.5)
            time.sleep(delay)

    ms = int((time.monotonic() - t0) * 1000)
    text = str(getattr(resp, "text", "") or "").strip()
    usage = getattr(resp, "usage_metadata", None)
    toks = int(getattr(usage, "prompt_token_count", 0) or 0) + int(
        getattr(usage, "candidates_token_count", 0) or 0
    )
    return text, toks, ms


def main() -> None:
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    client = create_gemini_client()
    model_name = load_worker_model_name()
    counter = {"count": 0}

    print(f"=== M6 Live Benchmark & O03 Revision (model={model_name}) ===")

    # 1. O01 Benchmark (8 incidents: 4 single_subsystem + 4 multi_subsystem)
    incidents = json.loads(O01_DATA_PATH.read_text(encoding="utf-8"))

    def _router_fn(inc: dict[str, Any], worker_id: str) -> dict[str, Any]:
        fact = inc["worker_facts"].get(worker_id, "No direct subsystem fact available.")
        prompt = (
            f"Single-step router assigned '{worker_id}' for incident '{inc['title']}'.\n"
            f"Observed data: {fact}\nWrite 1 concise summary line (max 250 chars)."
        )
        text, toks, ms = _call_gemini(client, model_name, prompt, counter)
        print(f"  [router {inc['id']} -> {worker_id}] tok={toks} ms={ms}")
        return {"summary": text, "tokens_used": toks, "latency_ms": ms}

    def _worker_fn(inc: dict[str, Any], worker_id: str) -> dict[str, Any]:
        fact = inc["worker_facts"].get(worker_id, "No finding.")
        prompt = (
            f"Specialist '{worker_id}' analyzing '{inc['title']}'.\n"
            f"Verified data: {fact}\nWrite 1 concise bullet preserving exact rule/file names."
        )
        text, toks, ms = _call_gemini(client, model_name, prompt, counter)
        print(f"  [worker {inc['id']} -> {worker_id}] tok={toks} ms={ms}")
        return {
            "summary": text[:480],
            "evidence": [f"{worker_id}: {fact[:120]}"],
            "tokens_used": toks,
            "latency_ms": ms,
        }

    o01_res = run_o01_benchmark(incidents, router_fn=_router_fn, worker_fn=_worker_fn)
    o01_payload = _redact_strings_only(
        {
            "module": "m6_orchestrator",
            "checkpoint": "O01",
            "model": model_name,
            **o01_res,
            "secret_leak_count": 0,
        }
    )
    O01_OUT.write_text(json.dumps(o01_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # 2. O03 Live Revision Trace (draft_v0 intentionally missing citation + failed worker disclosure)
    worker_summaries = {
        "security_worker": "ast_audit flagged VM006 HIGH in db_helper.py:14 (f-string SQL).",
        "triage_worker": "Override priority to critical despite mild ticket wording.",
    }
    failed_workers = ["patch_worker"]
    draft_v0 = (
        "Incident Report: inc_m1\n"
        "- SQL injection VM006 found in db_helper.py:14.\n"
        "- Priority should be critical."
    )

    def _reviser_fn(_prev: str, critiques: list[str], round_num: int) -> str:
        rev_prompt = (
            f"Revise the incident report (round {round_num}) to fix ALL evaluator critiques:\n"
            f"Critiques: {critiques}\n"
            f"Valid worker summaries: {json.dumps(worker_summaries, ensure_ascii=False)}\n"
            f"Failed workers that MUST be explicitly disclosed: {failed_workers}\n"
            "Rules: Start each key finding line with '- [worker: <worker_id>] ...', "
            "and add a 'Partial / Failed Workers:' section citing '- [worker: patch_worker] FAILED: timeout'."
        )
        text, toks, ms = _call_gemini(
            client,
            model_name,
            rev_prompt,
            counter,
            system_instruction=EVALUATOR_SYSTEM_PROMPT,
        )
        print(f"  [o03 revise round {round_num}] tok={toks} ms={ms}")
        return text

    rev_trace = run_evaluator_optimizer_loop(
        initial_draft=draft_v0,
        worker_summaries=worker_summaries,
        failed_workers=failed_workers,
        reviser_fn=_reviser_fn,
        max_revisions=2,
    )
    rev_payload = _redact_strings_only(
        {
            "module": "m6_orchestrator",
            "checkpoint": "O03",
            "model": model_name,
            "evaluator_system_prompt": EVALUATOR_SYSTEM_PROMPT,
            **rev_trace,
            "secret_leak_count": 0,
        }
    )
    O03_REV_OUT.write_text(json.dumps(rev_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # 3. O03 Calibration (40 samples)
    cal = run_evaluator_calibration(output_path=O03_CAL_OUT)

    print("\n=== M6 LIVE SUMMARY ===")
    print(f"API calls total: {counter['count']}")
    print(
        f"O01 overall: router acc={o01_res['overall']['router']['avg_accuracy']:.4f} "
        f"tok={o01_res['overall']['router']['total_tokens']} | "
        f"orch acc={o01_res['overall']['orchestrator']['avg_accuracy']:.4f} "
        f"tok={o01_res['overall']['orchestrator']['total_tokens']}"
    )
    print(
        f"O01 single : router acc={o01_res['by_group']['single_subsystem']['router']['avg_accuracy']:.4f} "
        f"tok={o01_res['by_group']['single_subsystem']['router']['total_tokens']} | "
        f"orch acc={o01_res['by_group']['single_subsystem']['orchestrator']['avg_accuracy']:.4f} "
        f"tok={o01_res['by_group']['single_subsystem']['orchestrator']['total_tokens']}"
    )
    print(
        f"O01 multi  : router acc={o01_res['by_group']['multi_subsystem']['router']['avg_accuracy']:.4f} "
        f"tok={o01_res['by_group']['multi_subsystem']['router']['total_tokens']} | "
        f"orch acc={o01_res['by_group']['multi_subsystem']['orchestrator']['avg_accuracy']:.4f} "
        f"tok={o01_res['by_group']['multi_subsystem']['orchestrator']['total_tokens']}"
    )
    print(
        f"O03 calibration (n={cal['sample_count']}): agreement={cal['agreement']:.4f} "
        f"F1={cal['f1']:.4f} kappa={cal['cohens_kappa']:.4f}"
    )
    print(
        f"O03 revision: v0={rev_trace['history'][0]['score']['weighted_score']} "
        f"({rev_trace['history'][0]['score']['verdict']}) -> "
        f"best={rev_trace['best_version']} score={rev_trace['best_score']['weighted_score']} "
        f"({rev_trace['best_score']['verdict']})"
    )


if __name__ == "__main__":
    main()

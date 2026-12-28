"""Tool-selection and parameter accuracy eval on 20 labelled prompts (Turn 1 only)."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from google.genai import types

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m1_bug_triage.client_llm import (
    create_gemini_client,
    load_worker_model_name,
)
from modules.m3_tool_mcp.redactor import redact_obj
from modules.m3_tool_mcp.runner import (
    DEFAULT_SPACING_SECONDS,
    SYSTEM_INSTRUCTION,
    _call_generate_with_retry,
    _extract_function_calls,
    build_gemini_tools,
    build_tool_config,
)

DATA_PATH = ROOT_DIR / "modules" / "m3_tool_mcp" / "data" / "tool_eval_20.json"
OUTPUT_PATH = ROOT_DIR / "modules" / "m3_tool_mcp" / "outputs" / "t04_tool_selection_eval.json"
IDEMPOTENCY_RE = re.compile(r"^[a-zA-Z0-9_-]{8,64}$")
TOOL_GROUPS: tuple[str, ...] = ("search_issues", "get_issue", "update_issue_status", "none")

EVAL_SYSTEM_INSTRUCTION = (
    f"{SYSTEM_INSTRUCTION}\n"
    "For general conceptual/theory questions that do not need tracker data, answer directly "
    "without calling any tool.\n"
    "When calling update_issue_status and the user does not supply an idempotency_key, "
    "generate a unique alphanumeric key (8-64 chars, e.g. 'auto-key-001')."
)


def score_prediction(
    case: dict[str, Any],
    predicted_tool: str,
    predicted_args: dict[str, Any] | None,
) -> dict[str, Any]:
    """Pure offline scorer for a single labelled tool-selection prediction."""
    expected_tool = str(case["expected_tool"])
    expected_params: dict[str, Any] = dict(case.get("expected_params") or {})
    args = predicted_args if isinstance(predicted_args, dict) else {}

    tool_correct = predicted_tool == expected_tool
    param_errors: list[str] = []

    if expected_tool == "none":
        params_correct = tool_correct
    elif not tool_correct:
        params_correct = False
        param_errors.append(f"wrong_tool:{predicted_tool}")
    else:
        for key, exp_val in expected_params.items():
            actual_val = args.get(key)
            if isinstance(exp_val, str) and isinstance(actual_val, str):
                if key == "query":
                    if exp_val.lower() not in actual_val.lower():
                        param_errors.append(f"{key}:{actual_val!r}!={exp_val!r}")
                elif actual_val.strip().lower() != exp_val.strip().lower():
                    param_errors.append(f"{key}:{actual_val!r}!={exp_val!r}")
            elif actual_val != exp_val:
                param_errors.append(f"{key}:{actual_val!r}!={exp_val!r}")

        if expected_tool == "update_issue_status":
            idem = args.get("idempotency_key")
            if not isinstance(idem, str) or not IDEMPOTENCY_RE.match(idem):
                param_errors.append(f"invalid_idempotency_key:{idem!r}")

        params_correct = len(param_errors) == 0

    return {
        "tool_correct": tool_correct,
        "params_correct": params_correct,
        "param_errors": param_errors,
    }


def compute_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    tool_hits = sum(1 for r in rows if r["tool_correct"])
    tool_cases = [r for r in rows if r["expected_tool"] != "none"]
    param_hits = sum(1 for r in tool_cases if r["params_correct"])
    avg_latency_ms = round(sum(r["latency_ms"] for r in rows) / n, 1) if n else 0.0

    by_group: dict[str, dict[str, Any]] = {}
    for group in TOOL_GROUPS:
        g_rows = [r for r in rows if r["expected_tool"] == group]
        g_tool_ok = sum(1 for r in g_rows if r["tool_correct"])
        g_param_ok = sum(1 for r in g_rows if r["params_correct"])
        by_group[group] = {
            "total": len(g_rows),
            "tool_correct": g_tool_ok,
            "params_correct": g_param_ok,
        }

    tool_acc = round(tool_hits / n, 4) if n else 0.0
    param_acc = round(param_hits / len(tool_cases), 4) if tool_cases else 0.0
    mismatches = [r["id"] for r in rows if not r["tool_correct"] or not r["params_correct"]]

    return {
        "n": n,
        "tool_cases_count": len(tool_cases),
        "tool_selection_correct": tool_hits,
        "tool_selection_accuracy": tool_acc,
        "tool_selection_pass": tool_acc >= 0.90,
        "parameter_correct": param_hits,
        "parameter_accuracy": param_acc,
        "parameter_pass": param_acc >= 0.85,
        "avg_latency_ms": avg_latency_ms,
        "by_group": by_group,
        "mismatches": mismatches,
    }


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    cases = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    client = create_gemini_client()
    model_name = load_worker_model_name()

    config = types.GenerateContentConfig(
        system_instruction=EVAL_SYSTEM_INSTRUCTION,
        tools=build_gemini_tools(scope="triage"),
        tool_config=build_tool_config("AUTO"),
        temperature=0.0,
    )

    rows: list[dict[str, Any]] = []
    print(f"=== M3 Tool-Selection Eval (n={len(cases)}, model={model_name}, Turn 1 only) ===")
    for idx, case in enumerate(cases):
        if idx > 0:
            time.sleep(DEFAULT_SPACING_SECONDS)

        contents = [types.Content(role="user", parts=[types.Part.from_text(text=case["prompt"])])]
        resp, latency_ms = _call_generate_with_retry(
            client=client,
            model_name=model_name,
            contents=contents,
            config=config,
        )
        calls = _extract_function_calls(resp)
        if calls:
            pred_tool = calls[0]["name"]
            pred_args = calls[0]["args"]
        else:
            pred_tool = "none"
            pred_args = {}

        score = score_prediction(case, pred_tool, pred_args)
        mark = "OK  " if (score["tool_correct"] and score["params_correct"]) else "MISS"
        print(
            f"  [{mark}] {case['id']} exp={case['expected_tool']} pred={pred_tool} "
            f"args={pred_args} errs={score['param_errors']} ({latency_ms}ms)"
        )
        rows.append(
            {
                "id": case["id"],
                "prompt": case["prompt"],
                "expected_tool": case["expected_tool"],
                "expected_params": case["expected_params"],
                "predicted_tool": pred_tool,
                "predicted_args": pred_args,
                "latency_ms": latency_ms,
                **score,
            }
        )

    summary = compute_summary(rows)
    payload = redact_obj(
        {
            "module": "m3_tool_mcp",
            "checkpoint": "T04_eval",
            "model": model_name,
            "scope": "triage",
            "mode": "AUTO",
            "summary": summary,
            "items": rows,
        }
    )

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    raw_json = json.dumps(payload, ensure_ascii=False, indent=2)
    secret_leak_count = raw_json.count(gemini_key) if gemini_key else 0
    payload["secret_leak_count"] = secret_leak_count
    OUTPUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== EVAL SUMMARY ===")
    print(
        f"tool_selection_accuracy={summary['tool_selection_accuracy']*100:.1f}% "
        f"({summary['tool_selection_correct']}/{summary['n']}, pass={summary['tool_selection_pass']})"
    )
    print(
        f"parameter_accuracy={summary['parameter_accuracy']*100:.1f}% "
        f"({summary['parameter_correct']}/{summary['tool_cases_count']}, pass={summary['parameter_pass']})"
    )
    print(f"mismatches={summary['mismatches']} secret_leak_count={secret_leak_count}")
    print(f"Saved to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()

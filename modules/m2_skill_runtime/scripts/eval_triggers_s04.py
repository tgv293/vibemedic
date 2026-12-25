"""S04 Trigger Evaluation: routes 24 labelled prompts using Tier 1 metadata only."""

from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path
from typing import Any, Literal

from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, ConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m1_bug_triage.client_llm import (
    _strip_additional_properties,
    create_gemini_client,
    load_worker_model_name,
)
from modules.m2_skill_runtime.loader import parse_skill_md

SKILL_DIR = ROOT_DIR / "skills" / "vibemedic-security-audit"
DATA_PATH = ROOT_DIR / "modules" / "m2_skill_runtime" / "data" / "trigger_eval_24.json"
OUTPUT_PATH = ROOT_DIR / "modules" / "m2_skill_runtime" / "outputs" / "s04_trigger_eval_v1.json"
REQUEST_SPACING_SECONDS = 4.6

TargetSkillChoice = Literal["vibemedic-security-audit", "bug-ticket-triage", "none"]

SIBLING_BUG_TRIAGE_META = {
    "name": "bug-ticket-triage",
    "description": (
        "Classifies raw customer bug tickets or complaints (payment, login, OTP, UI glitches) "
        "into structured JSON records with title, priority (P0/P1/P2/unknown), team (auth/billing/ui/unknown), "
        "repro_steps, and evidence_quote. Use when triaging customer support messages or bug emails. "
        "Do not use for scanning source code repositories or answering general security theory questions."
    ),
}


class RouteDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selected_skill: TargetSkillChoice
    reason: str


def build_tier1_catalog(skill_dir: Path = SKILL_DIR) -> list[dict[str, str]]:
    fm, _body, _raw = parse_skill_md(skill_dir / "SKILL.md")
    return [
        {"name": str(fm["name"]), "description": str(fm["description"])},
        SIBLING_BUG_TRIAGE_META,
    ]


def route_prompt_with_gemini(
    client: Any,
    model_name: str,
    user_prompt: str,
    catalog: list[dict[str, str]],
    *,
    max_transient_attempts: int = 3,
) -> tuple[RouteDecision, int]:
    """Call Gemini with Tier 1 metadata only to select the matching skill (or 'none').

    Retries transient 5xx / 429 errors up to `max_transient_attempts` with backoff + jitter.
    """
    sys_prompt = (
        "You are an agent skill router. At startup you only see each installed skill's "
        "name and description.\n"
        "Select the single best skill for the user request, or 'none' if no skill applies.\n\n"
        f"<available_skills>\n{json.dumps(catalog, ensure_ascii=False, indent=2)}\n</available_skills>"
    )
    schema = _strip_additional_properties(RouteDecision.model_json_schema())
    start = time.perf_counter()
    resp = None
    for attempt in range(max_transient_attempts):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=f"<user_request>\n{user_prompt}\n</user_request>",
                config=types.GenerateContentConfig(
                    system_instruction=sys_prompt,
                    response_mime_type="application/json",
                    response_schema=schema,
                    temperature=0.0,
                ),
            )
            break
        except (genai_errors.ServerError, genai_errors.ClientError) as exc:
            code = getattr(exc, "code", None)
            is_transient = isinstance(exc, genai_errors.ServerError) or code == 429
            if not is_transient or attempt >= max_transient_attempts - 1:
                raise
            delay = (5.0 * (2**attempt)) + random.uniform(0.0, 1.5)
            print(f"    [retry {attempt + 1}/{max_transient_attempts - 1}] transient HTTP {code}; sleeping {delay:.1f}s")
            time.sleep(delay)
    if resp is None:
        raise RuntimeError("No response received from Gemini router.")
    latency_ms = int((time.perf_counter() - start) * 1000)
    decision = RouteDecision.model_validate_json((resp.text or "").strip())
    return decision, latency_ms


def compute_trigger_metrics(
    rows: list[dict[str, Any]],
    *,
    positive_skill: str = "vibemedic-security-audit",
) -> dict[str, Any]:
    tp = sum(1 for r in rows if r["expected"] == positive_skill and r["predicted"] == positive_skill)
    fp = sum(1 for r in rows if r["expected"] != positive_skill and r["predicted"] == positive_skill)
    fn = sum(1 for r in rows if r["expected"] == positive_skill and r["predicted"] != positive_skill)
    tn = sum(1 for r in rows if r["expected"] != positive_skill and r["predicted"] != positive_skill)
    three_class_ok = sum(1 for r in rows if r["expected"] == r["predicted"])

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    return {
        "n": len(rows),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "three_class_accuracy": round(three_class_ok / len(rows), 4) if rows else 0.0,
        "three_class_correct": three_class_ok,
        "mismatches": [r["id"] for r in rows if r["expected"] != r["predicted"]],
    }


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    items = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    catalog = build_tier1_catalog(SKILL_DIR)
    client = create_gemini_client()
    model_name = load_worker_model_name()

    rows: list[dict[str, Any]] = []
    print(f"=== S04 Trigger Eval (n={len(items)}, model={model_name}) ===")
    for idx, item in enumerate(items):
        if idx > 0:
            time.sleep(REQUEST_SPACING_SECONDS)
        decision, latency_ms = route_prompt_with_gemini(client, model_name, item["prompt"], catalog)
        ok = decision.selected_skill == item["expected"]
        mark = "OK  " if ok else "MISS"
        print(
            f"  [{mark}] {item['id']} ({item['group']}) -> "
            f"pred={decision.selected_skill} expected={item['expected']} ({latency_ms}ms)"
        )
        rows.append(
            {
                "id": item["id"],
                "group": item["group"],
                "prompt": item["prompt"],
                "expected": item["expected"],
                "predicted": decision.selected_skill,
                "reason": decision.reason,
                "correct": ok,
                "latency_ms": latency_ms,
            }
        )

    metrics = compute_trigger_metrics(rows)
    payload = {
        "skill_name": "vibemedic-security-audit",
        "skill_version": "1.0.0",
        "model": model_name,
        "catalog": catalog,
        "metrics": metrics,
        "items": rows,
    }
    OUTPUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== S04 SUMMARY ===")
    print(
        f"Precision={metrics['precision']*100:.1f}% Recall={metrics['recall']*100:.1f}% "
        f"F1={metrics['f1']*100:.1f}% 3-class={metrics['three_class_correct']}/{metrics['n']} "
        f"({metrics['three_class_accuracy']*100:.1f}%) mismatches={metrics['mismatches']}"
    )


if __name__ == "__main__":
    main()

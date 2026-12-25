"""Unit tests for Module 1 Checkpoint P02 (Few-shot, Holdout, Metrics)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from jinja2 import UndefinedError

from modules.m1_bug_triage.prompt_renderer import _make_env, render_triage_prompt
from modules.m1_bug_triage.schemas import normalize_text
from modules.m1_bug_triage.scripts.eval_p02 import compute_metrics, score_item

MODULE_DIR = Path(__file__).resolve().parent.parent / "modules" / "m1_bug_triage"
SMOKE_PATH = MODULE_DIR / "data" / "p01_smoke_5.json"
HOLDOUT_PATH = MODULE_DIR / "data" / "p02_holdout_12.json"
V2_SYS_PATH = MODULE_DIR / "prompts" / "triage_v2_fewshot_system.j2"


def _extract_fewshot_inputs() -> list[str]:
    text = V2_SYS_PATH.read_text(encoding="utf-8")
    return [normalize_text(m) for m in re.findall(r"<input>(.*?)</input>", text, flags=re.DOTALL)]


def test_zero_overlap_between_fewshot_smoke_and_holdout() -> None:
    smoke_texts = {normalize_text(item["text"]) for item in json.loads(SMOKE_PATH.read_text("utf-8"))}
    holdout_texts = {
        normalize_text(item["text"]) for item in json.loads(HOLDOUT_PATH.read_text("utf-8"))
    }
    fewshot_inputs = set(_extract_fewshot_inputs())

    assert len(fewshot_inputs) == 5
    assert len(holdout_texts) == 12
    assert fewshot_inputs.isdisjoint(holdout_texts)
    assert smoke_texts.isdisjoint(holdout_texts)
    assert fewshot_inputs.isdisjoint(smoke_texts)


def test_v2_template_renders_and_strict_undefined(tmp_path: Path) -> None:
    rendered = render_triage_prompt(
        "Test bug ticket",
        template_id="triage_v2_fewshot",
        template_version="2.0.0",
    )
    assert rendered.template_id == "triage_v2_fewshot"
    assert rendered.template_version == "2.0.0"
    assert rendered.system_prompt.count("<example id=") == 5
    assert rendered.user_prompt.count("<ticket>") == 1
    assert rendered.user_prompt.count("</ticket>") == 1

    # StrictUndefined must fail when a required variable is missing.
    bad_tpl = tmp_path / "v2_bad.j2"
    bad_tpl.write_text("Ticket: {{ sanitized_ticket }} / {{ forgotten_var }}", encoding="utf-8")
    env = _make_env(tmp_path)
    with pytest.raises(UndefinedError):
        env.get_template("v2_bad.j2").render(sanitized_ticket="ok")


def test_compute_metrics_and_abstention_rate() -> None:
    items = [
        {
            "id": "a",
            "ground_truth": {
                "priority": "P0",
                "team": "billing",
                "repro_steps_is_null": True,
                "extraction_status": "extracted",
            },
            "pred": {
                "priority": "P0",
                "team": "billing",
                "repro_steps": None,
                "extraction_status": "extracted",
            },
            "latency_ms": 1000,
            "total_tokens": 500,
            "thoughts_tokens": 0,
        },
        {
            "id": "b",
            "ground_truth": {
                "priority": "unknown",
                "team": "unknown",
                "repro_steps_is_null": True,
                "extraction_status": "insufficient_evidence",
            },
            "pred": {
                "priority": "unknown",
                "team": "unknown",
                "repro_steps": None,
                "extraction_status": "insufficient_evidence",
            },
            "latency_ms": 800,
            "total_tokens": 400,
            "thoughts_tokens": 100,
        },
        {
            "id": "c",
            "ground_truth": {
                "priority": "P1",
                "team": "auth",
                "repro_steps_is_null": True,
                "extraction_status": "extracted",
            },
            "pred": {
                "priority": "P1",
                "team": "billing",  # wrong team
                "repro_steps": ["bước 1"],  # wrong nullability
                "extraction_status": "extracted",
            },
            "latency_ms": 1200,
            "total_tokens": 600,
            "thoughts_tokens": 200,
        },
    ]

    scored = [
        {
            "prediction": row["pred"],
            "latency_ms": row["latency_ms"],
            "total_tokens": row["total_tokens"],
            "thoughts_tokens": row["thoughts_tokens"],
            **score_item(row, row["pred"]),
        }
        for row in items
    ]
    m = compute_metrics(scored)
    assert m["n"] == 3
    assert m["schema_valid_rate"] == 100.0
    assert m["priority_acc"] == 100.0
    assert m["team_acc"] == 66.7
    assert m["repro_nullability_acc"] == 66.7
    assert m["extraction_status_acc"] == 100.0
    assert m["exact_match_rate"] == 66.7
    assert m["abstention_rate"] == 33.3
    assert m["avg_latency_ms"] == 1000
    assert m["total_tokens"] == 1500
    assert m["thoughts_tokens"] == 300

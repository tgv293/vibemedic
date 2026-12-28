"""Live Gemini tool-calling demo for Module 3 T01 (runs on a tempfile SQLite copy)."""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m1_bug_triage.client_llm import (
    create_gemini_client,
    load_worker_model_name,
)
from modules.m3_tool_mcp.runner import run_tool_calling_turn
from modules.m3_tool_mcp.scripts.seed_issues import seed_issues

OUTPUT_PATH = ROOT_DIR / "modules" / "m3_tool_mcp" / "outputs" / "t01_live_trace.json"
SCENARIO_SPACING_SECONDS = 4.6

SCENARIOS: tuple[tuple[str, str], ...] = (
    (
        "s1_parallel_compare",
        "So sánh ngắn gọn priority, status và assignee của hai issue VM-101 và VM-102.",
    ),
    (
        "s2_validation_error_self_fix",
        (
            "Cập nhật issue VM-101 sang trạng thái 'done' với idempotency_key 'live-fix-001'. "
            "Nếu trạng thái không hợp lệ, hãy chọn trạng thái tương đương hợp lệ nhất và thực hiện lại."
        ),
    ),
    (
        "s3_not_found_honest",
        "Kiểm tra giúp mình issue VM-999 xem đang giao cho ai.",
    ),
)


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    client = create_gemini_client()
    model_name = load_worker_model_name()

    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "t01_live.db"
        total_seeded = seed_issues(db_path)
        print(f"=== T01 Live Demo (model={model_name}, seeded={total_seeded}, tempfile DB) ===")

        for idx, (scenario_id, prompt) in enumerate(SCENARIOS):
            if idx > 0:
                time.sleep(SCENARIO_SPACING_SECONDS)
            print(f"\n--- {scenario_id} ---")
            res = run_tool_calling_turn(
                client=client,
                model_name=model_name,
                user_prompt=prompt,
                scope="triage",
                db_path=db_path,
                max_turns=5,
                mode="AUTO",
                spacing_seconds=SCENARIO_SPACING_SECONDS,
            )
            res["scenario_id"] = scenario_id
            results.append(res)
            print(
                f"  turns={res['turns_executed']} parallel={res['had_parallel_turn']} "
                f"had_is_error={res['had_is_error']}"
            )
            print(f"  final: {res['final_text'][:220]}")

    payload = {
        "module": "m3_tool_mcp",
        "checkpoint": "T01",
        "model": model_name,
        "scope": "triage",
        "mode": "AUTO",
        "scenarios": results,
    }
    OUTPUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved T01 live trace to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()

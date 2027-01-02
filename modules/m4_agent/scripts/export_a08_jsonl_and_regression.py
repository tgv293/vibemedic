"""Offline script exporting A08 JSONL traces and running A03 regression case t6."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m4_agent.eval_agent import run_regression_eval
from modules.m4_agent.tracing import export_traces_jsonl

OUTPUTS_DIR = ROOT_DIR / "modules" / "m4_agent" / "outputs"
A08_JSON_PATH = OUTPUTS_DIR / "a08_traces_and_taxonomy.json"
A08_JSONL_PATH = OUTPUTS_DIR / "a08_traces.jsonl"
A03_JSON_PATH = OUTPUTS_DIR / "a03_eval_pass_k.json"


def main() -> None:
    a08_data = json.loads(A08_JSON_PATH.read_text(encoding="utf-8"))
    a03_data = json.loads(A03_JSON_PATH.read_text(encoding="utf-8"))

    # Map each run_id/task_id to its observed failure modes from A03 (or 'none').
    failure_map: dict[str, str] = {}
    for task in a03_data.get("summary", {}).get("tasks", []):
        tid = task["id"]
        for tr in task.get("trials", []):
            modes = tr.get("failure_modes") or []
            failure_map[f"{tid}-t{tr['trial']}"] = ",".join(modes) if modes else "none"

    sample_traces = a08_data.get("sample_traces", [])
    jsonl_stats = export_traces_jsonl(
        sample_traces,
        A08_JSONL_PATH,
        failure_class_by_run=failure_map,
    )

    # Run deterministic offline regression case t6_read_write_readback_regression (k=3)
    reg_summary = run_regression_eval(k_trials=3)
    a03_data["regression_cases"] = reg_summary
    A03_JSON_PATH.write_text(json.dumps(a03_data, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== A08 JSONL & A03 Regression Export Complete ===")
    print(f"jsonl_path={jsonl_stats['path']}")
    print(f"jsonl_line_count={jsonl_stats['line_count']}")
    print(f"jsonl_secret_leak_count={jsonl_stats['secret_leak_count']}")
    print(
        f"t6_regression pass@3={reg_summary['pass_at_k']:.4f} "
        f"pass^3={reg_summary['pass_pow_k']:.4f} "
        f"loop_no_progress={reg_summary['failure_taxonomy_counts']['loop_no_progress']}"
    )


if __name__ == "__main__":
    main()

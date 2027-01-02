"""Offline demo runner for Module 5 Phase 1 (M01 worktrees + M02 delegation contracts)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m5_multi_agent.contracts import (
    WorkerReport,
    build_default_briefs,
    export_delegation_contracts,
)
from modules.m5_multi_agent.worktree_runner import run_worktree_multiplexing_demo

OUTPUTS_DIR = ROOT_DIR / "modules" / "m5_multi_agent" / "outputs"


def main() -> None:
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    briefs = build_default_briefs()
    trace = run_worktree_multiplexing_demo(briefs=briefs)
    reports = [WorkerReport.model_validate(r) for r in trace["worker_reports"]]

    m01_path = OUTPUTS_DIR / "m01_worktree_trace.json"
    m01_path.write_text(json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")

    contract_json = OUTPUTS_DIR / "delegation_contract.json"
    contract_md = OUTPUTS_DIR / "delegation_contract.md"
    export_delegation_contracts(briefs, contract_json, contract_md, reports=reports)

    print("=== M5 Phase 1 Demo Complete ===")
    print(f"base_commit={trace['base_commit']}")
    print(f"baseline_pytest_exit_code={trace['baseline_pytest_exit_code']}")
    print(f"merged_pytest_exit_code={trace['merged_pytest_exit_code']}")
    print(f"file_collisions={trace['file_collisions']}")
    print(f"branch_diffs={trace['branch_diffs']}")
    print(f"Saved: {m01_path}, {contract_json}, {contract_md}")


if __name__ == "__main__":
    main()

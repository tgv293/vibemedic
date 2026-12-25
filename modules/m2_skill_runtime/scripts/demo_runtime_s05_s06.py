"""Demo script for Module 2 Batch 1: S01/S02 validation + 3-tier trace + S05/S06 bounded loop."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m2_skill_runtime.loader import (
    trace_three_tier_loading,
    validate_skill_folder,
)

SKILL_DIR = ROOT_DIR / "skills" / "vibemedic-security-audit"
AST_AUDIT_PATH = SKILL_DIR / "scripts" / "ast_audit.py"
SAMPLE_REPO = ROOT_DIR / "modules" / "m2_skill_runtime" / "data" / "sample_vuln_repo"
OUTPUT_DIR = ROOT_DIR / "modules" / "m2_skill_runtime" / "outputs"
MAX_ROUNDS = 3


def _load_scan_repository() -> Any:
    spec = importlib.util.spec_from_file_location("ast_audit", AST_AUDIT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {AST_AUDIT_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.scan_repository


scan_repository = _load_scan_repository()


def _run_bounded_loop_demo() -> dict[str, Any]:
    """Run a realistic scan -> fix -> re-scan loop capped at MAX_ROUNDS=3 on a temp copy."""
    rounds_log: list[dict[str, Any]] = []
    exit_reason = "unknown"

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        work_repo = tmp_root / "sample_vuln_repo"
        shutil.copytree(SAMPLE_REPO, work_repo)

        prev_count: int | None = None
        for round_num in range(1, MAX_ROUNDS + 1):
            report = scan_repository(tmp_root, work_repo)
            count = report["finding_count"]
            rule_ids = sorted({f["rule_id"] for f in report["findings"]})

            action = "none"
            if count == 0:
                exit_reason = "clean"
                rounds_log.append(
                    {"round": round_num, "finding_count": count, "rule_ids": rule_ids, "action": action}
                )
                break
            if prev_count is not None and count >= prev_count:
                exit_reason = "no_progress"
                rounds_log.append(
                    {"round": round_num, "finding_count": count, "rule_ids": rule_ids, "action": action}
                )
                break

            if round_num == 1:
                # Patch VM001 (eval -> ast.literal_eval) and VM006 (parameterized SQL)
                app_py = work_repo / "app.py"
                app_py.write_text(
                    "import ast\n" + app_py.read_text(encoding="utf-8").replace("eval(expr)", "ast.literal_eval(expr)"),
                    encoding="utf-8",
                )
                db_py = work_repo / "db_helper.py"
                db_py.write_text(
                    db_py.read_text(encoding="utf-8").replace(
                        'cur.execute(f"SELECT id, username FROM users WHERE username = \'{username}\'")',
                        'cur.execute("SELECT id, username FROM users WHERE username = ?", (username,))',
                    ),
                    encoding="utf-8",
                )
                action = "patched VM001 (ast.literal_eval) and VM006 (parameterized SQL)"
            elif round_num == 2:
                # Patch VM004 (shell=False with list args)
                app_py = work_repo / "app.py"
                app_py.write_text(
                    app_py.read_text(encoding="utf-8").replace(
                        'subprocess.run(f"ping -n 1 {host}", shell=True, capture_output=True, text=True, check=False)',
                        'subprocess.run(["ping", "-n", "1", host], shell=False, capture_output=True, text=True, check=False)',
                    ),
                    encoding="utf-8",
                )
                action = "patched VM004 (shell=False argument list)"
            else:
                # Stop at cap and escalate remaining findings (VM003, VM005)
                action = "cap reached: stop and report remaining findings to human reviewer"
                exit_reason = "max_rounds_reached"

            prev_count = count
            rounds_log.append(
                {
                    "round": round_num,
                    "finding_count": count,
                    "rule_ids": rule_ids,
                    "action": action,
                }
            )

        final_report = scan_repository(tmp_root, work_repo)

    return {
        "max_rounds": MAX_ROUNDS,
        "rounds_executed": len(rounds_log),
        "exit_reason": exit_reason,
        "rounds": rounds_log,
        "final_finding_count": final_report["finding_count"],
        "remaining_findings": final_report["findings"],
    }


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    validation = validate_skill_folder(SKILL_DIR)
    print(f"=== S01 Spec Validation: valid={validation.valid} ===")
    print(
        f"  name={validation.name}, desc_len={validation.description_length}, "
        f"skill_md_lines={validation.skill_md_lines}, refs_depth={validation.references_max_depth}"
    )
    if not validation.valid:
        raise SystemExit(f"Skill validation failed: {validation.errors}")

    trace = trace_three_tier_loading(
        SKILL_DIR,
        allowed_root=ROOT_DIR,
        target_dir=SAMPLE_REPO,
    )
    trace_payload = {
        "validation": {
            "name": validation.name,
            "description_length": validation.description_length,
            "skill_md_lines": validation.skill_md_lines,
            "references_max_depth": validation.references_max_depth,
            "metadata": validation.metadata,
            "valid": validation.valid,
            "errors": validation.errors,
        },
        "three_tier_trace": trace,
    }
    (OUTPUT_DIR / "s01_s02_trace.json").write_text(
        json.dumps(trace_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n=== S02 Three-Tier Loading Trace ===")
    for t in trace["tiers"]:
        print(
            f"  {t['tier']}: lines={t['lines']} chars={t['chars']} est_tokens={t['est_tokens']}"
        )
    print(f"  TOTAL est_tokens={trace['total_est_tokens']}")

    sr = trace["script_report"]
    print(
        f"\n=== S05 ast_audit.py Scan: files={sr['files_scanned']} findings={sr['finding_count']} ==="
    )
    for f in sr["findings"]:
        print(f"  [{f['rule_id']}] {f['severity']} {f['file']}:{f['line']} - {f['message']}")

    loop_result = _run_bounded_loop_demo()
    (OUTPUT_DIR / "s06_bounded_loop.json").write_text(
        json.dumps(loop_result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        f"\n=== S06 Bounded Loop: rounds={loop_result['rounds_executed']}/{loop_result['max_rounds']} "
        f"exit_reason={loop_result['exit_reason']} remaining={loop_result['final_finding_count']} ==="
    )
    for r in loop_result["rounds"]:
        print(f"  Round {r['round']}: findings={r['finding_count']} rules={r['rule_ids']} | {r['action']}")


if __name__ == "__main__":
    main()

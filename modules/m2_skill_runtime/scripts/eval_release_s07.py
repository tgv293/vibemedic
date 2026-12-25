"""S07 Release Regression Eval for `vibemedic-security-audit` v1.1.0.

Runs:
  1. Spec validation & 3-tier loading trace on v1.1.0
  2. 28-prompt trigger regression eval (24 original v1.0.0 + 4 new VM007 prompts)
  3. End-to-end outcome regression on a tempfile copy of sample_vuln_repo + cfg_loader.py (VM007)
     (1 route call + 1 with-skill report call)
Total API calls: 28 + 2 = 30 calls (spaced 4.6s/req, with transient backoff+jitter).
"""

from __future__ import annotations

import json
import shutil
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
from modules.m2_skill_runtime.loader import (
    trace_three_tier_loading,
    validate_skill_folder,
)
from modules.m2_skill_runtime.scripts.eval_outcome_s03 import _call_audit_llm
from modules.m2_skill_runtime.scripts.eval_triggers_s04 import (
    build_tier1_catalog,
    compute_trigger_metrics,
    route_prompt_with_gemini,
)

SKILL_DIR = ROOT_DIR / "skills" / "vibemedic-security-audit"
SAMPLE_VULN_REPO = ROOT_DIR / "modules" / "m2_skill_runtime" / "data" / "sample_vuln_repo"
DATA_28_PATH = ROOT_DIR / "modules" / "m2_skill_runtime" / "data" / "trigger_eval_28.json"
OUTPUT_PATH = ROOT_DIR / "modules" / "m2_skill_runtime" / "outputs" / "s07_release_eval_v1_1.json"
REQUEST_SPACING_SECONDS = 4.6

EXPECTED_RULES_V1_1 = {"VM001", "VM003", "VM004", "VM005", "VM006", "VM007"}


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    client = create_gemini_client()
    model_name = load_worker_model_name()

    validation = validate_skill_folder(SKILL_DIR)
    if not validation.valid:
        raise SystemExit(f"Skill v1.1.0 validation failed: {validation.errors}")

    print(
        f"=== S07 v1.1.0 Spec OK: name={validation.name}, desc_len={validation.description_length}, "
        f"lines={validation.skill_md_lines}, refs_depth={validation.references_max_depth} ==="
    )

    # 1) 28-prompt trigger regression eval
    items = json.loads(DATA_28_PATH.read_text(encoding="utf-8"))
    catalog = build_tier1_catalog(SKILL_DIR)
    trigger_rows: list[dict[str, Any]] = []
    print(f"\n=== S07 Trigger Regression (n={len(items)}, model={model_name}) ===")
    for idx, item in enumerate(items):
        if idx > 0:
            time.sleep(REQUEST_SPACING_SECONDS)
        dec, lat = route_prompt_with_gemini(client, model_name, item["prompt"], catalog)
        ok = dec.selected_skill == item["expected"]
        print(
            f"  [{'OK  ' if ok else 'MISS'}] {item['id']} ({item['group']}) -> "
            f"pred={dec.selected_skill} expected={item['expected']} ({lat}ms)"
        )
        trigger_rows.append(
            {
                "id": item["id"],
                "group": item["group"],
                "expected": item["expected"],
                "predicted": dec.selected_skill,
                "reason": dec.reason,
                "correct": ok,
                "latency_ms": lat,
            }
        )
    trigger_metrics = compute_trigger_metrics(trigger_rows)
    print(
        f"TRIGGER SUMMARY: Precision={trigger_metrics['precision']*100:.1f}% "
        f"Recall={trigger_metrics['recall']*100:.1f}% F1={trigger_metrics['f1']*100:.1f}% "
        f"3-class={trigger_metrics['three_class_correct']}/{trigger_metrics['n']}"
    )

    # 2) Outcome regression + 3-tier loading trace on tempfile copy with VM007
    time.sleep(REQUEST_SPACING_SECONDS)
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        work_repo = tmp_root / "sample_vuln_v1_1"
        shutil.copytree(SAMPLE_VULN_REPO, work_repo)
        (work_repo / "cfg_loader.py").write_text(
            "import yaml\n\n\ndef load_cfg(raw: str) -> object:\n    return yaml.load(raw)\n",
            encoding="utf-8",
        )

        trace = trace_three_tier_loading(
            SKILL_DIR,
            allowed_root=tmp_root,
            target_dir=work_repo,
        )
        user_prompt = "Audit the Python repository sample_vuln_v1_1 for security vulnerabilities including unsafe yaml.load."
        route_dec, route_lat = route_prompt_with_gemini(client, model_name, user_prompt, catalog)
        time.sleep(REQUEST_SPACING_SECONDS)

        skill_body = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        ref_rules = (SKILL_DIR / "references" / "security_rules.md").read_text(encoding="utf-8")
        report_template = (SKILL_DIR / "assets" / "report-template.md").read_text(encoding="utf-8")
        with_skill_sys = (
            f"{skill_body}\n\n"
            f"<reference_rules>\n{ref_rules}\n</reference_rules>\n\n"
            f"<report_template>\n{report_template}\n</report_template>\n\n"
            "Use ONLY the deterministic ast_audit.py JSON output provided below. "
            "Preserve exact rule_id, file, and line."
        )
        outcome, outcome_lat = _call_audit_llm(
            client,
            model_name,
            with_skill_sys,
            f"User request: {user_prompt}\n\n<ast_audit_stdout>\n"
            f"{json.dumps(trace['script_report'], ensure_ascii=False, indent=2)}\n</ast_audit_stdout>",
        )

    found_rules = {(f.rule_id or "").upper() for f in outcome.findings}
    missing_rules = sorted(EXPECTED_RULES_V1_1 - found_rules)
    template_ok = all(
        m in outcome.report_markdown
        for m in ("# Security Audit Report", "## Findings", "| Rule ID |", "1.1.0", "findings_detected")
    )

    print("\n=== S07 v1.1.0 Three-Tier Trace ===")
    for t in trace["tiers"]:
        print(f"  {t['tier']}: lines={t['lines']} chars={t['chars']} est_tokens={t['est_tokens']}")
    print(f"  TOTAL est_tokens={trace['total_est_tokens']}")

    print(
        f"\n=== S07 v1.1.0 Outcome Regression ===\n"
        f"  routed={route_dec.selected_skill} ({route_lat}ms), status={outcome.status}, "
        f"rules={sorted(found_rules)}, missing={missing_rules}, template_ok={template_ok} ({outcome_lat}ms)"
    )

    payload = {
        "skill_name": "vibemedic-security-audit",
        "skill_version": "1.1.0",
        "model": model_name,
        "validation": {
            "name": validation.name,
            "description_length": validation.description_length,
            "skill_md_lines": validation.skill_md_lines,
            "references_max_depth": validation.references_max_depth,
            "metadata": validation.metadata,
            "valid": validation.valid,
        },
        "three_tier_trace": trace,
        "trigger_metrics": trigger_metrics,
        "trigger_items": trigger_rows,
        "outcome_regression": {
            "routed_skill": route_dec.selected_skill,
            "route_latency_ms": route_lat,
            "status": outcome.status,
            "finding_count": len(outcome.findings),
            "found_rules": sorted(found_rules),
            "missing_rules": missing_rules,
            "template_compliance": template_ok,
            "outcome_latency_ms": outcome_lat,
            "findings": [f.model_dump() for f in outcome.findings],
            "report_markdown": outcome.report_markdown,
        },
    }
    OUTPUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved S07 results to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()

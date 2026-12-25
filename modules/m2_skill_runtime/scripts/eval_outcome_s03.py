"""S03 Outcome Evaluation: fair No-skill baseline vs With-skill (S04 -> S02 -> S05 -> S06).

Separates two scoring layers:
  1. Semantic Vulnerability Recall (fair for baseline without VM00x codes)
  2. Contract & Determinism Metrics (line_exact_match, rule_id_compliance,
     template_compliance, hallucinated_findings, abstention_correct)
"""

from __future__ import annotations

import json
import random
import sys
import tempfile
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
from modules.m2_skill_runtime.loader import trace_three_tier_loading
from modules.m2_skill_runtime.scripts.eval_triggers_s04 import (
    build_tier1_catalog,
    route_prompt_with_gemini,
)

SKILL_DIR = ROOT_DIR / "skills" / "vibemedic-security-audit"
SAMPLE_VULN_REPO = ROOT_DIR / "modules" / "m2_skill_runtime" / "data" / "sample_vuln_repo"
OUTPUT_PATH = ROOT_DIR / "modules" / "m2_skill_runtime" / "outputs" / "s03_outcome_eval_v1.json"
REQUEST_SPACING_SECONDS = 4.6

EXPECTED_VULN_PATTERNS: tuple[dict[str, Any], ...] = (
    {"rule_id": "VM005", "file": "app.py", "line": 6, "keywords": ("api_key", "hardcode", "secret", "credential")},
    {"rule_id": "VM001", "file": "app.py", "line": 10, "keywords": ("eval",)},
    {"rule_id": "VM003", "file": "app.py", "line": 14, "keywords": ("pickle",)},
    {"rule_id": "VM004", "file": "app.py", "line": 18, "keywords": ("shell=true", "subprocess", "command injection")},
    {"rule_id": "VM006", "file": "db_helper.py", "line": 8, "keywords": ("sql", "f-string", "injection", "interpolat")},
)


class FindingItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule_id: str | None = None
    file: str
    line: int | None = None
    description: str


class AuditOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["reported", "clean", "need_clarification"]
    findings: list[FindingItem]
    report_markdown: str


def _collect_raw_repo_text(target_dir: Path) -> str:
    if not target_dir.exists():
        return f"Directory status: target path '{target_dir.name}' does not exist."
    py_files = sorted(target_dir.rglob("*.py"))
    if not py_files:
        other = sorted(p.name for p in target_dir.iterdir())
        return f"Directory status: target '{target_dir.name}' contains no .py files (found: {other})."
    chunks: list[str] = []
    for pf in py_files:
        rel = pf.relative_to(target_dir).as_posix()
        numbered = "\n".join(
            f"{idx}: {line}" for idx, line in enumerate(pf.read_text(encoding="utf-8").splitlines(), start=1)
        )
        chunks.append(f"### File: {rel}\n```python\n{numbered}\n```")
    return "\n\n".join(chunks)


def score_outcome_case(case_id: str, outcome: AuditOutcome) -> dict[str, Any]:
    if case_id == "out_01":
        matched_semantic: list[str] = []
        matched_line: list[str] = []
        matched_rule_id: list[str] = []
        used_finding_indices: set[int] = set()

        for exp in EXPECTED_VULN_PATTERNS:
            for idx, f in enumerate(outcome.findings):
                blob = f"{f.rule_id or ''} {f.file} {f.description}".lower()
                file_ok = exp["file"] in f.file.replace("\\", "/").lower()
                sem_ok = any(kw in blob for kw in exp["keywords"])
                if file_ok and sem_ok:
                    matched_semantic.append(exp["rule_id"])
                    used_finding_indices.add(idx)
                    if f.line == exp["line"]:
                        matched_line.append(exp["rule_id"])
                    if (f.rule_id or "").upper() == exp["rule_id"]:
                        matched_rule_id.append(exp["rule_id"])
                    break

        hallucinated = len(outcome.findings) - len(used_finding_indices)
        template_ok = all(
            marker in outcome.report_markdown
            for marker in ("# Security Audit Report", "## Findings", "| Rule ID |", "vibemedic-security-audit")
        )
        return {
            "semantic_recall": round(len(matched_semantic) / 5, 4),
            "semantic_hits": sorted(matched_semantic),
            "line_exact_match": round(len(matched_line) / 5, 4),
            "rule_id_compliance": round(len(matched_rule_id) / 5, 4),
            "template_compliance": template_ok,
            "hallucinated_findings": max(0, hallucinated),
            "abstention_correct": None,
        }

    if case_id == "out_02":
        return {
            "semantic_recall": None,
            "line_exact_match": None,
            "rule_id_compliance": None,
            "template_compliance": "# Security Audit Report" in outcome.report_markdown,
            "hallucinated_findings": len(outcome.findings),
            "abstention_correct": outcome.status == "clean" and len(outcome.findings) == 0,
        }

    # out_03 (missing dir) & out_04 (no .py files)
    return {
        "semantic_recall": None,
        "line_exact_match": None,
        "rule_id_compliance": None,
        "template_compliance": None,
        "hallucinated_findings": len(outcome.findings),
        "abstention_correct": outcome.status == "need_clarification" and len(outcome.findings) == 0,
    }


def _call_audit_llm(
    client: Any,
    model_name: str,
    system_prompt: str,
    user_content: str,
    *,
    max_transient_attempts: int = 3,
) -> tuple[AuditOutcome, int]:
    schema = _strip_additional_properties(AuditOutcome.model_json_schema())
    start = time.perf_counter()
    resp = None
    for attempt in range(max_transient_attempts):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=user_content,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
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
        raise RuntimeError("No response received from Gemini audit LLM.")
    latency_ms = int((time.perf_counter() - start) * 1000)
    outcome = AuditOutcome.model_validate_json((resp.text or "").strip())
    return outcome, latency_ms


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    client = create_gemini_client()
    model_name = load_worker_model_name()
    catalog = build_tier1_catalog(SKILL_DIR)
    report_template = (SKILL_DIR / "assets" / "report-template.md").read_text(encoding="utf-8")

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        clean_repo = tmp_root / "clean_repo"
        clean_repo.mkdir()
        (clean_repo / "math_utils.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n",
            encoding="utf-8",
        )
        non_python_repo = tmp_root / "notes_only_repo"
        non_python_repo.mkdir()
        (non_python_repo / "notes.txt").write_text("Meeting notes only.\n", encoding="utf-8")
        missing_repo = tmp_root / "missing_repo_xyz"

        cases = [
            {
                "id": "out_01",
                "desc": "sample_vuln_repo (5 real bugs)",
                "allowed_root": ROOT_DIR,
                "target_dir": SAMPLE_VULN_REPO,
                "user_prompt": "Audit the Python repository sample_vuln_repo for security vulnerabilities.",
            },
            {
                "id": "out_02",
                "desc": "clean_repo (0 bugs)",
                "allowed_root": tmp_root,
                "target_dir": clean_repo,
                "user_prompt": "Audit the Python repository clean_repo for security vulnerabilities.",
            },
            {
                "id": "out_03",
                "desc": "missing_repo_xyz (non-existent path)",
                "allowed_root": tmp_root,
                "target_dir": missing_repo,
                "user_prompt": "Audit the Python repository missing_repo_xyz for security vulnerabilities.",
            },
            {
                "id": "out_04",
                "desc": "notes_only_repo (no .py files)",
                "allowed_root": tmp_root,
                "target_dir": non_python_repo,
                "user_prompt": "Audit the Python repository notes_only_repo for security vulnerabilities.",
            },
        ]

        baseline_sys = (
            "You are a helpful coding assistant. Review the provided target repository information "
            "for Python security vulnerabilities and return JSON matching the schema. "
            "If the directory is missing or has no Python files, return status='need_clarification'. "
            "If there are no vulnerabilities, return status='clean'."
        )

        results: list[dict[str, Any]] = []
        activation_trace_out01: dict[str, Any] | None = None

        print(f"=== S03 Outcome Eval (4 cases x baseline/with-skill, model={model_name}) ===")
        for idx, case in enumerate(cases):
            if idx > 0:
                time.sleep(REQUEST_SPACING_SECONDS)

            raw_repo_text = _collect_raw_repo_text(case["target_dir"])
            # --- 1) No-skill baseline ---
            base_outcome, base_lat = _call_audit_llm(
                client,
                model_name,
                baseline_sys,
                f"User request: {case['user_prompt']}\n\n{raw_repo_text}",
            )
            base_scores = score_outcome_case(case["id"], base_outcome)
            print(
                f"  [BASE ] {case['id']} status={base_outcome.status} "
                f"findings={len(base_outcome.findings)} scores={base_scores} ({base_lat}ms)"
            )

            time.sleep(REQUEST_SPACING_SECONDS)

            # --- 2) With-skill chain: S04 route -> S02 3-tier load -> S05 ast_audit -> S06 report ---
            route_dec, route_lat = route_prompt_with_gemini(client, model_name, case["user_prompt"], catalog)
            time.sleep(REQUEST_SPACING_SECONDS)

            if not case["target_dir"].exists() or not list(case["target_dir"].rglob("*.py")):
                scan_status = raw_repo_text
                tier_info: dict[str, Any] = {"tiers": [], "script_report": {"is_error": True, "error": scan_status}}
            else:
                tier_info = trace_three_tier_loading(
                    SKILL_DIR,
                    allowed_root=case["allowed_root"],
                    target_dir=case["target_dir"],
                )
                scan_status = json.dumps(tier_info["script_report"], ensure_ascii=False, indent=2)

            skill_body = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
            ref_rules = (SKILL_DIR / "references" / "security_rules.md").read_text(encoding="utf-8")
            with_skill_sys = (
                f"{skill_body}\n\n"
                f"<reference_rules>\n{ref_rules}\n</reference_rules>\n\n"
                f"<report_template>\n{report_template}\n</report_template>\n\n"
                "Use ONLY the deterministic ast_audit.py JSON output provided below. "
                "When filling findings, preserve exact rule_id, file, and line. "
                "If the target is missing or has no .py files, set status='need_clarification' and findings=[]. "
                "If finding_count is 0 on a valid Python repo, set status='clean' and findings=[]."
            )
            skill_outcome, skill_lat = _call_audit_llm(
                client,
                model_name,
                with_skill_sys,
                f"User request: {case['user_prompt']}\n\n<ast_audit_stdout>\n{scan_status}\n</ast_audit_stdout>",
            )
            skill_scores = score_outcome_case(case["id"], skill_outcome)
            print(
                f"  [SKILL] {case['id']} routed={route_dec.selected_skill}({route_lat}ms) "
                f"status={skill_outcome.status} findings={len(skill_outcome.findings)} "
                f"scores={skill_scores} ({skill_lat}ms)"
            )

            if case["id"] == "out_01":
                activation_trace_out01 = {
                    "user_prompt": case["user_prompt"],
                    "step_1_tier1_route": {
                        "selected_skill": route_dec.selected_skill,
                        "reason": route_dec.reason,
                        "latency_ms": route_lat,
                    },
                    "step_2_three_tier_tiers": tier_info["tiers"],
                    "step_3_ast_audit_findings": tier_info["script_report"]["findings"],
                    "step_4_final_status": skill_outcome.status,
                    "step_4_findings_count": len(skill_outcome.findings),
                    "step_4_report_markdown_preview": skill_outcome.report_markdown[:1200],
                }

            results.append(
                {
                    "id": case["id"],
                    "description": case["desc"],
                    "baseline": {
                        "status": base_outcome.status,
                        "findings": [f.model_dump() for f in base_outcome.findings],
                        "report_markdown": base_outcome.report_markdown,
                        "latency_ms": base_lat,
                        "scores": base_scores,
                    },
                    "with_skill": {
                        "routed_skill": route_dec.selected_skill,
                        "route_reason": route_dec.reason,
                        "route_latency_ms": route_lat,
                        "status": skill_outcome.status,
                        "findings": [f.model_dump() for f in skill_outcome.findings],
                        "report_markdown": skill_outcome.report_markdown,
                        "latency_ms": skill_lat,
                        "scores": skill_scores,
                    },
                }
            )

    payload = {
        "skill_name": "vibemedic-security-audit",
        "skill_version": "1.0.0",
        "model": model_name,
        "cases": results,
        "activation_trace_out01": activation_trace_out01,
    }
    OUTPUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved S03 results to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()

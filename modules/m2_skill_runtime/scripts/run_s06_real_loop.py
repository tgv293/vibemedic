"""Real bounded remediation loop for Checkpoint S06 (LLM self-fix + ast_audit + pytest).

Runs strictly on a tempfile copy of `sample_vuln_repo` and `sample_vuln_tests`
(never mutates the original fixture files).

Maximum rounds: MAX_ROUNDS = 3.
Exit reasons:
  - "all_passed": ast_audit finding_count == 0 and pytest exit_code == 0
  - "no_progress": round produced no reduction in findings (or repeated identical state)
  - "max_rounds_reached": reached round 3 while findings or pytest failures remain
"""

from __future__ import annotations

import ast
import difflib
import importlib.util
import json
import random
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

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

SKILL_DIR = ROOT_DIR / "skills" / "vibemedic-security-audit"
AST_AUDIT_PATH = SKILL_DIR / "scripts" / "ast_audit.py"
RULES_PATH = SKILL_DIR / "references" / "security_rules.md"
SAMPLE_REPO_DIR = ROOT_DIR / "modules" / "m2_skill_runtime" / "data" / "sample_vuln_repo"
SAMPLE_TESTS_DIR = ROOT_DIR / "modules" / "m2_skill_runtime" / "data" / "sample_vuln_tests"
OUTPUT_PATH = ROOT_DIR / "modules" / "m2_skill_runtime" / "outputs" / "s06_real_fix_loop.json"

MAX_ROUNDS = 3
REQUEST_SPACING_SECONDS = 4.6


class FilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    relative_path: str
    new_content: str


class PatchBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rationale: str
    files: list[FilePatch]


def _load_scan_repository() -> Callable[[Path, Path], dict[str, Any]]:
    spec = importlib.util.spec_from_file_location("ast_audit", AST_AUDIT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {AST_AUDIT_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.scan_repository


scan_repository = _load_scan_repository()


def _run_pytest(work_root: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", str(work_root / "sample_vuln_tests")],
        cwd=str(work_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    output = (proc.stdout + "\n" + proc.stderr).strip()
    return proc.returncode, output


def _build_unified_diff(rel_path: str, old_text: str, new_text: str) -> str:
    return "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
        )
    )


def apply_validated_patches(work_repo: Path, patches: list[FilePatch]) -> tuple[list[str], list[str]]:
    """Validate syntax with ast.parse() and containment before writing to work_repo.

    Returns (applied_diffs, rejected_errors).
    """
    diffs: list[str] = []
    rejected: list[str] = []
    resolved_repo = work_repo.resolve()

    for patch in patches:
        rel = Path(patch.relative_path)
        if ".." in rel.parts or rel.is_absolute():
            rejected.append(f"Rejected unsafe patch path: {patch.relative_path}")
            continue
        target = (resolved_repo / rel).resolve()
        if not target.is_relative_to(resolved_repo) or not target.is_file():
            rejected.append(f"Rejected invalid or missing target: {patch.relative_path}")
            continue

        try:
            ast.parse(patch.new_content, filename=patch.relative_path)
        except SyntaxError as exc:
            rejected.append(f"SyntaxError in {patch.relative_path}: {exc.msg} (line {exc.lineno})")
            continue

        old_text = target.read_text(encoding="utf-8")
        if old_text != patch.new_content:
            diffs.append(_build_unified_diff(patch.relative_path, old_text, patch.new_content))
            target.write_text(patch.new_content, encoding="utf-8")

    return diffs, rejected


def request_llm_patches(
    *,
    client: Any,
    model_name: str,
    files_content: dict[str, str],
    audit_report: dict[str, Any],
    pytest_output: str,
    rules_text: str,
    max_transient_attempts: int = 3,
) -> tuple[PatchBatch, int]:
    """Call Gemini with structured output to propose minimal safe fixes."""
    sys_prompt = (
        "You are a Python security remediation assistant. Fix the reported static security "
        "findings while keeping all existing function signatures and behavioral tests working.\n"
        "- Replace eval() with ast.literal_eval().\n"
        "- Replace pickle.loads() with json.loads() (utf-8 decode bytes if needed).\n"
        "- Replace subprocess.run(..., shell=True) with an argument list and shell=False.\n"
        "- Read API_KEY from os.getenv('API_KEY', '') instead of a hardcoded literal.\n"
        "- Use parameterized SQLite queries ('?') instead of f-string SQL.\n"
        "Return full valid Python file content for each modified file in `files`.\n\n"
        f"<security_rules>\n{rules_text}\n</security_rules>"
    )
    user_payload = (
        f"<source_files>\n{json.dumps(files_content, ensure_ascii=False, indent=2)}\n</source_files>\n\n"
        f"<ast_audit_findings>\n{json.dumps(audit_report['findings'], ensure_ascii=False, indent=2)}\n</ast_audit_findings>\n\n"
        f"<pytest_output>\n{pytest_output}\n</pytest_output>"
    )
    schema = _strip_additional_properties(PatchBatch.model_json_schema())
    start = time.perf_counter()
    resp = None
    for attempt in range(max_transient_attempts):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=user_payload,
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
            time.sleep(delay)
    if resp is None:
        raise RuntimeError("No response received from Gemini remediation call.")
    latency_ms = int((time.perf_counter() - start) * 1000)
    return PatchBatch.model_validate_json((resp.text or "").strip()), latency_ms


PatchFn = Callable[[dict[str, str], dict[str, Any], str], tuple[PatchBatch, int]]


def run_remediation_loop(
    *,
    patch_fn: PatchFn,
    sample_repo_dir: Path = SAMPLE_REPO_DIR,
    sample_tests_dir: Path = SAMPLE_TESTS_DIR,
    max_rounds: int = MAX_ROUNDS,
    sleep_between_rounds: float = 0.0,
) -> dict[str, Any]:
    """Execute bounded validate -> patch -> re-validate loop on a tempfile copy."""
    rounds_log: list[dict[str, Any]] = []
    exit_reason = "max_rounds_reached"

    with tempfile.TemporaryDirectory() as tmp_dir:
        work_root = Path(tmp_dir)
        work_repo = work_root / "sample_vuln_repo"
        work_tests = work_root / "sample_vuln_tests"
        shutil.copytree(sample_repo_dir, work_repo)
        shutil.copytree(sample_tests_dir, work_tests)

        # Initial validation (Round 0 baseline)
        report = scan_repository(work_root, work_repo)
        pytest_code, pytest_out = _run_pytest(work_root)
        baseline = {
            "findings_count": report["finding_count"],
            "rule_ids": sorted({f["rule_id"] for f in report["findings"]}),
            "pytest_exit_code": pytest_code,
            "pytest_summary": pytest_out.splitlines()[-1] if pytest_out else "",
        }

        if report["finding_count"] == 0 and pytest_code == 0:
            return {
                "max_rounds": max_rounds,
                "rounds_executed": 0,
                "exit_reason": "all_passed",
                "baseline": baseline,
                "rounds": [],
                "final": baseline,
            }

        prev_state = (report["finding_count"], pytest_code == 0)
        for round_num in range(1, max_rounds + 1):
            if round_num > 1 and sleep_between_rounds > 0:
                time.sleep(sleep_between_rounds)

            files_content = {
                pf.relative_to(work_repo).as_posix(): pf.read_text(encoding="utf-8")
                for pf in sorted(work_repo.rglob("*.py"))
            }
            patch_batch, latency_ms = patch_fn(files_content, report, pytest_out)
            diffs, rejected = apply_validated_patches(work_repo, patch_batch.files)

            report = scan_repository(work_root, work_repo)
            pytest_code, pytest_out = _run_pytest(work_root)
            curr_state = (report["finding_count"], pytest_code == 0)

            rounds_log.append(
                {
                    "round": round_num,
                    "rationale": patch_batch.rationale,
                    "llm_latency_ms": latency_ms,
                    "rejected_patches": rejected,
                    "unified_diff": "\n".join(diffs),
                    "findings_count": report["finding_count"],
                    "rule_ids": sorted({f["rule_id"] for f in report["findings"]}),
                    "pytest_exit_code": pytest_code,
                    "pytest_summary": pytest_out.splitlines()[-1] if pytest_out else "",
                }
            )

            if curr_state[0] == 0 and curr_state[1]:
                exit_reason = "all_passed"
                break

            improved_findings = curr_state[0] < prev_state[0]
            improved_pytest = (not prev_state[1]) and curr_state[1]
            if not improved_findings and not improved_pytest:
                exit_reason = "no_progress"
                break

            prev_state = curr_state

        final = {
            "findings_count": report["finding_count"],
            "rule_ids": sorted({f["rule_id"] for f in report["findings"]}),
            "pytest_exit_code": pytest_code,
            "pytest_summary": pytest_out.splitlines()[-1] if pytest_out else "",
        }

    return {
        "max_rounds": max_rounds,
        "rounds_executed": len(rounds_log),
        "exit_reason": exit_reason,
        "baseline": baseline,
        "rounds": rounds_log,
        "final": final,
    }


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    client = create_gemini_client()
    model_name = load_worker_model_name()
    rules_text = RULES_PATH.read_text(encoding="utf-8")

    def _live_patch_fn(
        files_content: dict[str, str],
        audit_report: dict[str, Any],
        pytest_output: str,
    ) -> tuple[PatchBatch, int]:
        return request_llm_patches(
            client=client,
            model_name=model_name,
            files_content=files_content,
            audit_report=audit_report,
            pytest_output=pytest_output,
            rules_text=rules_text,
        )

    result = run_remediation_loop(
        patch_fn=_live_patch_fn,
        max_rounds=MAX_ROUNDS,
        sleep_between_rounds=REQUEST_SPACING_SECONDS,
    )
    result["model"] = model_name
    OUTPUT_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"S06 Real Loop complete: rounds={result['rounds_executed']}/{result['max_rounds']} "
        f"exit_reason={result['exit_reason']} "
        f"findings={result['baseline']['findings_count']}->{result['final']['findings_count']} "
        f"pytest={result['baseline']['pytest_exit_code']}->{result['final']['pytest_exit_code']}"
    )


if __name__ == "__main__":
    main()

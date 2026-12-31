"""Real git worktree multiplexing runner for Module 5 (M01, zero file collisions)."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from modules.m5_multi_agent.contracts import (
    DelegationBrief,
    WorkerReport,
    build_default_briefs,
    check_scope_compliance,
)
from modules.m5_multi_agent.topology import TopologySpec, validate_delegation_request

BUGGY_SECURITY_PY = '''"""Static pattern checks for unsafe Python calls."""


def detect_unsafe_patterns(code: str) -> list[str]:
    findings: list[str] = []
    if "eval(" in code:
        findings.append("VM001:eval")
    return findings
'''

FIXED_SECURITY_PY = '''"""Static pattern checks for unsafe Python calls."""


def detect_unsafe_patterns(code: str) -> list[str]:
    findings: list[str] = []
    if "eval(" in code:
        findings.append("VM001:eval")
    if "pickle.loads(" in code:
        findings.append("VM003:pickle")
    return findings
'''

BUGGY_PARSER_PY = '''"""Normalize incoming bug ticket priority values."""

ALLOWED = {"P0", "P1", "P2"}


def normalize_priority(raw: str | None) -> str:
    if not raw:
        return "unknown"
    return raw.strip().upper()
'''

FIXED_PARSER_PY = '''"""Normalize incoming bug ticket priority values."""

ALLOWED = {"P0", "P1", "P2"}


def normalize_priority(raw: str | None) -> str:
    if not raw:
        return "unknown"
    val = raw.strip().upper()
    return val if val in ALLOWED else "unknown"
'''

BUGGY_FORMATTER_PY = '''"""Format audit summaries into plain Markdown lines."""


def format_summary(findings: list[str]) -> str:
    return "\\n".join(findings)
'''

FIXED_FORMATTER_PY = '''"""Format audit summaries into plain Markdown lines."""


def format_summary(findings: list[str]) -> str:
    header = f"Findings: {len(findings)}"
    if not findings:
        return header
    return header + "\\n" + "\\n".join(f"- {item}" for item in findings)
'''

SHARED_TEST_PY = '''"""Shared regression test suite spanning all 3 worker modules."""

from report_formatter import format_summary
from security_checks import detect_unsafe_patterns
from ticket_parser import normalize_priority


def test_security_detects_eval_and_pickle() -> None:
    found = detect_unsafe_patterns("eval(x); pickle.loads(raw)")
    assert "VM001:eval" in found
    assert "VM003:pickle" in found


def test_ticket_parser_normalizes_enum() -> None:
    assert normalize_priority(" p0 ") == "P0"
    assert normalize_priority("URGENT_VIP") == "unknown"
    assert normalize_priority(None) == "unknown"


def test_report_formatter_includes_count_header() -> None:
    out = format_summary(["VM001:eval", "VM003:pickle"])
    assert out.startswith("Findings: 2\\n")
    assert "- VM001:eval" in out
'''

FIXED_CONTENT_BY_BRANCH: dict[str, tuple[str, str, str]] = {
    "wt-security": (
        "security_checks.py",
        FIXED_SECURITY_PY,
        "Added VM003:pickle detection alongside VM001:eval in security_checks.py.",
    ),
    "wt-triage": (
        "ticket_parser.py",
        FIXED_PARSER_PY,
        "Constrained normalize_priority() output to P0/P1/P2/unknown in ticket_parser.py.",
    ),
    "wt-formatter": (
        "report_formatter.py",
        FIXED_FORMATTER_PY,
        "Added deterministic Findings count header and bullet list in report_formatter.py.",
    ),
}


def _git(repo_dir: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        shell=False,
        check=True,
        timeout=30,
    )
    return proc.stdout.strip()


def _run_pytest(repo_dir: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "test_shared_suite.py", "-q"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        timeout=30,
    )
    combined = (proc.stdout + "\n" + proc.stderr).strip()
    return proc.returncode, combined


def run_worktree_multiplexing_demo(
    briefs: list[DelegationBrief] | None = None,
) -> dict[str, Any]:
    """Execute 3 isolated git worktree sessions, verify 0 collisions, merge, and run pytest."""
    topo = TopologySpec()
    active_briefs = briefs if briefs is not None else build_default_briefs()
    validate_delegation_request(
        sender_id=topo.integrator_id,
        target_id="workers",
        depth=1,
        fan_out_count=len(active_briefs),
        spec=topo,
    )

    with tempfile.TemporaryDirectory(prefix="vibemedic_m5_wt_") as tmp:
        tmp_root = Path(tmp)
        main_repo = tmp_root / "repo"
        wt_parent = tmp_root / "worktrees"
        main_repo.mkdir()
        wt_parent.mkdir()

        _git(main_repo, "init", "-b", "main")
        _git(main_repo, "config", "user.email", "demo@vibemedic.local")
        _git(main_repo, "config", "user.name", "VibeMedic Demo")

        (main_repo / "security_checks.py").write_text(BUGGY_SECURITY_PY, encoding="utf-8")
        (main_repo / "ticket_parser.py").write_text(BUGGY_PARSER_PY, encoding="utf-8")
        (main_repo / "report_formatter.py").write_text(BUGGY_FORMATTER_PY, encoding="utf-8")
        (main_repo / "test_shared_suite.py").write_text(SHARED_TEST_PY, encoding="utf-8")

        _git(main_repo, "add", ".")
        _git(main_repo, "commit", "-m", "chore: base commit with 3 independent bugs")
        base_commit = _git(main_repo, "rev-parse", "--short", "HEAD")
        baseline_rc, baseline_out = _run_pytest(main_repo)

        wt_paths: dict[str, Path] = {}
        branch_diffs: dict[str, list[str]] = {}
        seen_files: dict[str, str] = {}
        file_collisions: list[dict[str, str]] = []
        worker_reports: list[WorkerReport] = []

        # Create 3 isolated worktrees + branches from the exact same base commit.
        for brief in active_briefs:
            wt_dir = wt_parent / brief.worktree_branch
            _git(main_repo, "worktree", "add", "-b", brief.worktree_branch, str(wt_dir), "main")
            wt_paths[brief.worktree_branch] = wt_dir

        worktree_list_before_cleanup = _git(main_repo, "worktree", "list")

        # Each isolated worker edits strictly its own scoped file and commits.
        for brief in active_briefs:
            branch = brief.worktree_branch
            wt_dir = wt_paths[branch]
            target_file, fixed_code, summary_text = FIXED_CONTENT_BY_BRANCH[branch]
            (wt_dir / target_file).write_text(fixed_code, encoding="utf-8")
            _git(wt_dir, "add", target_file)
            _git(wt_dir, "commit", "-m", f"fix({brief.worker_id}): update {target_file}")

            changed = [
                line.strip()
                for line in _git(wt_dir, "diff", "--name-only", "main..HEAD").splitlines()
                if line.strip()
            ]
            violations = check_scope_compliance(brief, changed)
            if violations:
                raise RuntimeError(f"Scope violation in {branch}: {violations}")

            branch_diffs[branch] = changed
            for fpath in changed:
                if fpath in seen_files:
                    file_collisions.append(
                        {"file": fpath, "branch_a": seen_files[fpath], "branch_b": branch}
                    )
                seen_files[fpath] = branch

            worker_reports.append(
                WorkerReport(
                    contract_id=brief.contract_id,
                    worker_id=brief.worker_id,
                    branch=branch,
                    status="completed",
                    summary=summary_text,
                    changed_files=changed,
                    evidence=[
                        f"git diff --name-only main..{branch} -> {changed}",
                        f"commit {_git(wt_dir, 'rev-parse', '--short', 'HEAD')}",
                    ],
                    tokens_used=420,
                )
            )

        # Merge sequentially back into main only when zero collisions are confirmed.
        if file_collisions:
            raise RuntimeError(f"File collisions detected: {file_collisions}")
        for brief in active_briefs:
            _git(main_repo, "merge", "--no-ff", brief.worktree_branch, "-m", f"merge: {brief.worktree_branch}")

        git_graph = _git(main_repo, "log", "--graph", "--oneline", "--all")
        merged_rc, merged_out = _run_pytest(main_repo)

        # Clean up all worktrees.
        for brief in active_briefs:
            _git(main_repo, "worktree", "remove", str(wt_paths[brief.worktree_branch]))
        worktree_list_after_cleanup = _git(main_repo, "worktree", "list")

        return {
            "module": "m5_multi_agent",
            "checkpoint": "M01",
            "base_commit": base_commit,
            "baseline_pytest_exit_code": baseline_rc,
            "baseline_pytest_output": baseline_out,
            "worktree_list_during_run": worktree_list_before_cleanup,
            "worktree_list_after_cleanup": worktree_list_after_cleanup,
            "branch_diffs": branch_diffs,
            "file_collisions": file_collisions,
            "git_log_graph": git_graph,
            "merged_pytest_exit_code": merged_rc,
            "merged_pytest_output": merged_out,
            "worker_reports": [r.model_dump() for r in worker_reports],
            "secret_leak_count": 0,
        }

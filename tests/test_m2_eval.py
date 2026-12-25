"""Unit tests for Module 2 Batch 2: S04 trigger metrics, S03 scoring, and symlink guard."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

from modules.m2_skill_runtime.scripts.eval_outcome_s03 import (
    AuditOutcome,
    FindingItem,
    score_outcome_case,
)
from modules.m2_skill_runtime.scripts.eval_triggers_s04 import compute_trigger_metrics

AST_AUDIT_PATH = (
    Path(__file__).resolve().parent.parent
    / "skills"
    / "vibemedic-security-audit"
    / "scripts"
    / "ast_audit.py"
)


def _load_ast_audit() -> Any:
    spec = importlib.util.spec_from_file_location("ast_audit", AST_AUDIT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_compute_trigger_metrics_precision_recall_f1() -> None:
    rows = [
        {"id": "1", "expected": "vibemedic-security-audit", "predicted": "vibemedic-security-audit"},
        {"id": "2", "expected": "vibemedic-security-audit", "predicted": "none"},  # FN
        {"id": "3", "expected": "bug-ticket-triage", "predicted": "vibemedic-security-audit"},  # FP
        {"id": "4", "expected": "none", "predicted": "none"},  # TN
    ]
    m = compute_trigger_metrics(rows)
    assert m["tp"] == 1
    assert m["fp"] == 1
    assert m["fn"] == 1
    assert m["tn"] == 1
    assert m["precision"] == 0.5
    assert m["recall"] == 0.5
    assert m["f1"] == 0.5
    assert m["three_class_accuracy"] == 0.5
    assert m["mismatches"] == ["2", "3"]


def test_score_outcome_case_semantic_and_contract_layers() -> None:
    outcome = AuditOutcome(
        status="reported",
        findings=[
            FindingItem(rule_id="VM005", file="app.py", line=6, description="hardcoded API_KEY"),
            FindingItem(rule_id="VM001", file="app.py", line=10, description="eval used"),
            FindingItem(rule_id="VM003", file="app.py", line=14, description="pickle.loads"),
            FindingItem(rule_id="VM004", file="app.py", line=18, description="subprocess shell=True"),
            FindingItem(rule_id="VM006", file="db_helper.py", line=8, description="SQL f-string"),
        ],
        report_markdown="# Security Audit Report\nvibemedic-security-audit\n## Findings\n| Rule ID |\n",
    )
    scores = score_outcome_case("out_01", outcome)
    assert scores["semantic_recall"] == 1.0
    assert scores["line_exact_match"] == 1.0
    assert scores["rule_id_compliance"] == 1.0
    assert scores["template_compliance"] is True
    assert scores["hallucinated_findings"] == 0

    abstain = AuditOutcome(status="need_clarification", findings=[], report_markdown="Missing path")
    assert score_outcome_case("out_03", abstain)["abstention_correct"] is True


def test_ast_audit_rejects_escaping_symlink(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = root / "escape_link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("OS does not grant symlink creation privilege in this environment.")

    ast_audit = _load_ast_audit()
    with pytest.raises(ValueError, match="escapes allowed root"):
        ast_audit.scan_repository(root, link)

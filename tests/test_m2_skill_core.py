"""Unit tests for Module 2 Batch 1: S01/S02/S05/S06."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

from modules.m2_skill_runtime.loader import (
    trace_three_tier_loading,
    validate_skill_folder,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT_DIR / "skills" / "vibemedic-security-audit"
SAMPLE_REPO = ROOT_DIR / "modules" / "m2_skill_runtime" / "data" / "sample_vuln_repo"
AST_AUDIT_PATH = SKILL_DIR / "scripts" / "ast_audit.py"


def _load_ast_audit() -> Any:
    spec = importlib.util.spec_from_file_location("ast_audit", AST_AUDIT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_vibemedic_skill_passes_spec_validation() -> None:
    res = validate_skill_folder(SKILL_DIR)
    assert res.valid is True, res.errors
    assert res.name == "vibemedic-security-audit"
    assert 1 <= res.description_length <= 1024
    assert res.skill_md_lines < 250
    assert res.references_max_depth <= 1
    assert res.metadata["owner"] == "tgv293"
    assert res.metadata["version"] == "1.1.0"


def test_validator_rejects_bad_name_and_nested_references(tmp_path: Path) -> None:
    bad_dir = tmp_path / "bad-skill"
    bad_dir.mkdir()
    (bad_dir / "SKILL.md").write_text(
        "---\nname: Bad_Name--\ndescription: test\n---\n\n# Body\n",
        encoding="utf-8",
    )
    nested = bad_dir / "references" / "deep"
    nested.mkdir(parents=True)
    (nested / "nested.md").write_text("nested", encoding="utf-8")

    res = validate_skill_folder(bad_dir)
    assert res.valid is False
    assert any("Invalid skill name" in e for e in res.errors)
    assert any("does not match folder name" in e for e in res.errors)
    assert any("one level deep" in e for e in res.errors)


def test_three_tier_loading_trace_and_ast_findings() -> None:
    trace = trace_three_tier_loading(
        SKILL_DIR,
        allowed_root=ROOT_DIR,
        target_dir=SAMPLE_REPO,
    )
    assert trace["script_exit_code"] == 0
    assert len(trace["tiers"]) == 4
    assert trace["tiers"][0]["tier"] == "tier_1_metadata"
    assert trace["tiers"][1]["tier"] == "tier_2_body"
    assert trace["total_est_tokens"] > 0

    report = trace["script_report"]
    assert report["is_error"] is False
    assert report["files_scanned"] == 2
    found_rules = {f["rule_id"] for f in report["findings"]}
    assert found_rules == {"VM001", "VM003", "VM004", "VM005", "VM006"}


def test_ast_audit_rejects_path_traversal_and_missing_target(tmp_path: Path) -> None:
    ast_audit = _load_ast_audit()
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    with pytest.raises(ValueError, match="traversal"):
        ast_audit.scan_repository(root, Path("../outside"))

    with pytest.raises(ValueError, match="does not exist"):
        ast_audit.scan_repository(root, Path("nonexistent"))

    with pytest.raises(ValueError, match="escapes allowed root"):
        ast_audit.scan_repository(root, outside)


def test_vm007_yaml_load_detects_unsafe_and_ignores_safe(tmp_path: Path) -> None:
    ast_audit = _load_ast_audit()
    root = tmp_path / "workspace"
    repo = root / "yaml_repo"
    repo.mkdir(parents=True)

    (repo / "unsafe_cases.py").write_text(
        "import yaml\n"
        "def a(raw):\n"
        "    return yaml.load(raw)\n"
        "def b(raw):\n"
        "    return yaml.load(raw, Loader=yaml.UnsafeLoader)\n"
        "def c(raw):\n"
        "    return yaml.load(raw, Loader=yaml.Loader)\n",
        encoding="utf-8",
    )
    (repo / "safe_cases.py").write_text(
        "import yaml\n"
        "from yaml import CSafeLoader\n"
        "def s1(raw):\n"
        "    return yaml.safe_load(raw)\n"
        "def s2(raw):\n"
        "    return yaml.load(raw, Loader=yaml.SafeLoader)\n"
        "def s3(raw):\n"
        "    return yaml.load(raw, Loader=CSafeLoader)\n",
        encoding="utf-8",
    )

    report = ast_audit.scan_repository(root, repo)
    vm007 = [f for f in report["findings"] if f["rule_id"] == "VM007"]
    assert len(vm007) == 3
    assert all(f["file"] == "unsafe_cases.py" and f["severity"] == "HIGH" for f in vm007)
    assert sorted(f["line"] for f in vm007) == [3, 5, 7]
    # Zero false positives on safe_cases.py
    assert not any(f["file"] == "safe_cases.py" for f in report["findings"])

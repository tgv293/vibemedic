"""Offline unit tests for S06 real remediation loop (mocked LLM patches, 0 API calls)."""

from __future__ import annotations

from pathlib import Path

from modules.m2_skill_runtime.scripts.run_s06_real_loop import (
    FilePatch,
    PatchBatch,
    apply_validated_patches,
    run_remediation_loop,
)

FIXED_APP_PY = (
    '"""Fixed sample module."""\n\n'
    "import ast\n"
    "import json\n"
    "import os\n"
    "import subprocess\n\n"
    'API_KEY = os.getenv("API_KEY", "")\n\n\n'
    "def calculate(expr: str) -> object:\n"
    "    return ast.literal_eval(expr)\n\n\n"
    "def load_cache(blob: bytes) -> object:\n"
    '    return json.loads(blob.decode("utf-8"))\n\n\n'
    "def ping_host(host: str) -> str:\n"
    '    result = subprocess.run(["ping", "-n", "1", host], shell=False, capture_output=True, text=True, check=False)\n'
    "    return result.stdout\n"
)

FIXED_DB_PY = (
    '"""Fixed SQLite helper."""\n\n'
    "import sqlite3\n\n\n"
    "def get_user_by_name(conn: sqlite3.Connection, username: str) -> list[tuple]:\n"
    "    cur = conn.cursor()\n"
    '    cur.execute("SELECT id, username FROM users WHERE username = ?", (username,))\n'
    "    return cur.fetchall()\n"
)


def test_loop_exits_all_passed_when_all_findings_and_tests_fixed() -> None:
    def _mock_patch(
        _files: dict[str, str], _report: dict, _pytest_out: str
    ) -> tuple[PatchBatch, int]:
        return (
            PatchBatch(
                rationale="Fix all 5 security defects cleanly.",
                files=[
                    FilePatch(relative_path="app.py", new_content=FIXED_APP_PY),
                    FilePatch(relative_path="db_helper.py", new_content=FIXED_DB_PY),
                ],
            ),
            12,
        )

    res = run_remediation_loop(patch_fn=_mock_patch, max_rounds=3)
    assert res["exit_reason"] == "all_passed"
    assert res["rounds_executed"] == 1
    assert res["baseline"]["findings_count"] == 5
    assert res["baseline"]["pytest_exit_code"] != 0
    assert res["final"]["findings_count"] == 0
    assert res["final"]["pytest_exit_code"] == 0
    assert "unified_diff" in res["rounds"][0]
    assert "--- a/app.py" in res["rounds"][0]["unified_diff"]


def test_loop_exits_no_progress_when_patch_changes_nothing() -> None:
    def _noop_patch(
        _files: dict[str, str], _report: dict, _pytest_out: str
    ) -> tuple[PatchBatch, int]:
        return PatchBatch(rationale="No changes made.", files=[]), 5

    res = run_remediation_loop(patch_fn=_noop_patch, max_rounds=3)
    assert res["exit_reason"] == "no_progress"
    assert res["rounds_executed"] == 1


def test_loop_exits_max_rounds_reached_when_fixing_incrementally() -> None:
    calls = {"n": 0}

    def _incremental_patch(
        files: dict[str, str], _report: dict, _pytest_out: str
    ) -> tuple[PatchBatch, int]:
        calls["n"] += 1
        round_idx = calls["n"]
        app_src = files["app.py"]
        if round_idx == 1:
            patched = "import ast\n" + app_src.replace("eval(expr)", "ast.literal_eval(expr)")
            return PatchBatch(rationale="Fix eval only.", files=[FilePatch(relative_path="app.py", new_content=patched)]), 5
        if round_idx == 2:
            patched = app_src.replace(
                'subprocess.run(f"ping -n 1 {host}", shell=True, capture_output=True, text=True, check=False)',
                'subprocess.run(["ping", "-n", "1", host], shell=False, capture_output=True, text=True, check=False)',
            )
            return PatchBatch(rationale="Fix shell=True only.", files=[FilePatch(relative_path="app.py", new_content=patched)]), 5
        # Round 3 fixes SQLi only; VM003 & VM005 still remain -> max_rounds_reached.
        return PatchBatch(rationale="Fix SQLi only.", files=[FilePatch(relative_path="db_helper.py", new_content=FIXED_DB_PY)]), 5

    res = run_remediation_loop(patch_fn=_incremental_patch, max_rounds=3)
    assert res["exit_reason"] == "max_rounds_reached"
    assert res["rounds_executed"] == 3
    assert res["final"]["findings_count"] == 2


def test_ast_parse_gate_rejects_broken_syntax(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    original = "def ok() -> int:\n    return 1\n"
    target.write_text(original, encoding="utf-8")

    diffs, rejected = apply_validated_patches(
        tmp_path,
        [FilePatch(relative_path="app.py", new_content="def broken(:\n    pass\n")],
    )
    assert diffs == []
    assert len(rejected) == 1
    assert "SyntaxError" in rejected[0]
    # Original file must remain untouched.
    assert target.read_text(encoding="utf-8") == original

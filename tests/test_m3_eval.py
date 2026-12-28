"""Offline unit tests for Module 3 tool-selection eval dataset and scorer."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from modules.m3_tool_mcp.scripts.eval_tool_selection import (
    DATA_PATH,
    compute_summary,
    score_prediction,
)


def test_tool_eval_20_dataset_distribution() -> None:
    cases = json.loads(Path(DATA_PATH).read_text(encoding="utf-8"))
    assert len(cases) == 20
    counts = Counter(c["expected_tool"] for c in cases)
    assert counts["search_issues"] == 6
    assert counts["get_issue"] == 5
    assert counts["update_issue_status"] == 5
    assert counts["none"] == 4


def test_score_prediction_covers_correct_wrong_tool_bad_params_and_none() -> None:
    # 1) Correct tool & params (update_issue_status checks idempotency_key regex)
    upd_case = {
        "id": "ev_12",
        "expected_tool": "update_issue_status",
        "expected_params": {"issue_key": "VM-101", "new_status": "in_progress"},
    }
    ok = score_prediction(
        upd_case,
        "update_issue_status",
        {"issue_key": "VM-101", "new_status": "in_progress", "idempotency_key": "auto-key-123"},
    )
    assert ok["tool_correct"] is True
    assert ok["params_correct"] is True

    # 2) Right tool, wrong param + missing idempotency key
    bad_params = score_prediction(
        upd_case,
        "update_issue_status",
        {"issue_key": "VM-101", "new_status": "closed"},
    )
    assert bad_params["tool_correct"] is True
    assert bad_params["params_correct"] is False
    assert any("new_status" in e for e in bad_params["param_errors"])
    assert any("invalid_idempotency_key" in e for e in bad_params["param_errors"])

    # 3) Wrong tool selected
    wrong_tool = score_prediction(upd_case, "get_issue", {"issue_key": "VM-101"})
    assert wrong_tool["tool_correct"] is False
    assert wrong_tool["params_correct"] is False

    # 4) 'none' case
    none_case = {"id": "ev_17", "expected_tool": "none", "expected_params": {}}
    assert score_prediction(none_case, "none", {})["tool_correct"] is True
    assert score_prediction(none_case, "none", {})["params_correct"] is True
    assert score_prediction(none_case, "search_issues", {"query": "mcp"})["tool_correct"] is False

    summary = compute_summary(
        [
            {"id": "1", "expected_tool": "update_issue_status", "latency_ms": 100, **ok},
            {"id": "2", "expected_tool": "none", "latency_ms": 50, "tool_correct": True, "params_correct": True},
        ]
    )
    assert summary["tool_selection_accuracy"] == 1.0
    assert summary["parameter_accuracy"] == 1.0
    assert summary["tool_selection_pass"] is True
    assert summary["parameter_pass"] is True

"""Offline unit tests for Module 3 T01 runner (0 API calls)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import types

from modules.m3_tool_mcp.runner import build_tool_config, run_tool_calling_turn
from modules.m3_tool_mcp.scripts.seed_issues import seed_issues


def _make_fc_response(calls: list[tuple[str, str, dict[str, Any]]]) -> Any:
    parts = [
        types.Part(
            function_call=types.FunctionCall(id=cid, name=name, args=args)
        )
        for cid, name, args in calls
    ]
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=types.Content(role="model", parts=parts))]
    )


def _make_text_response(text: str) -> Any:
    return SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=types.Content(role="model", parts=[types.Part.from_text(text=text)])
            )
        ]
    )


class _FakeModels:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.recorded_contents: list[list[types.Content]] = []

    def generate_content(self, *, model: str, contents: list[types.Content], config: Any) -> Any:
        # Snapshot list so later mutations don't hide what was sent on each turn.
        self.recorded_contents.append(list(contents))
        return self._responses.pop(0)


class _FakeClient:
    def __init__(self, responses: list[Any]) -> None:
        self.models = _FakeModels(responses)


def test_build_tool_config_allows_auto_and_none_rejects_any() -> None:
    auto_cfg = build_tool_config("AUTO")
    assert auto_cfg.function_calling_config is not None
    assert auto_cfg.function_calling_config.mode == types.FunctionCallingConfigMode.AUTO

    none_cfg = build_tool_config("NONE")
    assert none_cfg.function_calling_config is not None
    assert none_cfg.function_calling_config.mode == types.FunctionCallingConfigMode.NONE

    with pytest.raises(ValueError, match="Only 'AUTO' or 'NONE'"):
        build_tool_config("ANY")


def test_runner_batches_parallel_function_responses_in_single_next_message(tmp_path: Path) -> None:
    db_path = tmp_path / "runner_parallel.db"
    assert seed_issues(db_path) == 12

    fake_client = _FakeClient(
        [
            _make_fc_response(
                [
                    ("call_a", "get_issue", {"issue_key": "VM-101"}),
                    ("call_b", "get_issue", {"issue_key": "VM-102"}),
                ]
            ),
            _make_text_response("Both VM-101 and VM-102 are critical."),
        ]
    )

    result = run_tool_calling_turn(
        client=fake_client,
        model_name="mock-model",
        user_prompt="Compare VM-101 and VM-102",
        scope="triage",
        db_path=db_path,
        spacing_seconds=0.0,
    )

    assert result["had_parallel_turn"] is True
    assert result["had_is_error"] is False
    assert result["turns_executed"] == 2
    assert result["final_text"] == "Both VM-101 and VM-102 are critical."

    # Verify turn 2 received ALL 2 function_response parts in ONE single user message.
    turn2_contents = fake_client.models.recorded_contents[1]
    last_msg = turn2_contents[-1]
    assert last_msg.role == "user"
    assert len(last_msg.parts) == 2
    fr_ids = [p.function_response.id for p in last_msg.parts if p.function_response is not None]
    assert fr_ids == ["call_a", "call_b"]


def test_runner_returns_is_error_and_hint_for_self_correction(tmp_path: Path) -> None:
    db_path = tmp_path / "runner_retry.db"
    assert seed_issues(db_path) == 12

    fake_client = _FakeClient(
        [
            _make_fc_response(
                [
                    (
                        "call_1",
                        "update_issue_status",
                        {
                            "issue_key": "VM-101",
                            "new_status": "done",
                            "idempotency_key": "mock-fix-001",
                        },
                    )
                ]
            ),
            _make_fc_response(
                [
                    (
                        "call_2",
                        "update_issue_status",
                        {
                            "issue_key": "VM-101",
                            "new_status": "resolved",
                            "idempotency_key": "mock-fix-001",
                        },
                    )
                ]
            ),
            _make_text_response("Updated VM-101 to resolved."),
        ]
    )

    result = run_tool_calling_turn(
        client=fake_client,
        model_name="mock-model",
        user_prompt="Set VM-101 to done",
        scope="triage",
        db_path=db_path,
        spacing_seconds=0.0,
        host_confirmed=True,
    )

    assert result["had_is_error"] is True
    assert result["turns_executed"] == 3
    assert result["trace"][0]["batch_results"][0]["error_code"] == "VALIDATION_ERROR"
    assert "resolved" in result["trace"][0]["batch_results"][0]["hint"]
    assert result["trace"][1]["batch_results"][0]["is_error"] is False
    assert result["trace"][1]["batch_results"][0]["data"]["new_status"] == "resolved"

"""Gemini API adapter mapping responses cleanly into ModelTurnResult (reuses M1 & M3)."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable
from typing import Any

from google.genai import errors as genai_errors
from google.genai import types

from modules.m1_bug_triage.client_llm import (
    _strip_additional_properties,
    create_gemini_client,
    load_worker_model_name,
)
from modules.m3_tool_mcp.runner import build_tool_config
from modules.m4_agent.context import estimate_tokens
from modules.m4_agent.schemas import ModelTurnResult, StopReason

__all__ = [
    "create_gemini_client",
    "create_gemini_model_fn",
    "load_worker_model_name",
    "map_gemini_response_to_turn",
]

_REFUSAL_REASONS = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}
)


def _normalize_finish_reason(raw_reason: Any) -> str:
    if raw_reason is None:
        return ""
    name = getattr(raw_reason, "name", None)
    if name:
        return str(name).upper()
    return str(raw_reason).split(".")[-1].upper()


def map_gemini_response_to_turn(response: Any, model_id: str) -> ModelTurnResult:
    """Convert a google-genai response object into a normalized ModelTurnResult."""
    candidates = getattr(response, "candidates", None) or []
    tool_calls: list[dict[str, Any]] = []
    text_parts: list[str] = []
    finish_reason = ""

    if candidates:
        cand = candidates[0]
        finish_reason = _normalize_finish_reason(getattr(cand, "finish_reason", None))
        content = getattr(cand, "content", None)
        parts = getattr(content, "parts", None) or []
        for idx, part in enumerate(parts, start=1):
            fc = getattr(part, "function_call", None)
            if fc is not None:
                raw_args = getattr(fc, "args", None)
                tool_calls.append(
                    {
                        "id": str(getattr(fc, "id", None) or f"call_{idx}"),
                        "name": str(getattr(fc, "name", "")),
                        "args": dict(raw_args) if raw_args is not None else {},
                    }
                )
            txt = getattr(part, "text", None)
            if txt:
                text_parts.append(str(txt))

    joined_text = "\n".join(text_parts).strip() or None

    stop_reason: StopReason
    if tool_calls:
        stop_reason = "tool_use"
    elif finish_reason == "MAX_TOKENS":
        stop_reason = "max_tokens"
    elif finish_reason in _REFUSAL_REASONS:
        stop_reason = "refusal"
    elif finish_reason == "OTHER":
        stop_reason = "pause_turn"
    else:
        stop_reason = "end_turn"

    usage = getattr(response, "usage_metadata", None)
    prompt_toks = getattr(usage, "prompt_token_count", None) if usage is not None else None
    cand_toks = getattr(usage, "candidates_token_count", None) if usage is not None else None

    tokens_in = int(prompt_toks) if isinstance(prompt_toks, int) else 0
    if isinstance(cand_toks, int):
        tokens_out = cand_toks
    elif joined_text:
        tokens_out = estimate_tokens(joined_text)
    elif tool_calls:
        tokens_out = estimate_tokens(json.dumps(tool_calls, ensure_ascii=False))
    else:
        tokens_out = 0

    return ModelTurnResult(
        stop_reason=stop_reason,
        text=joined_text,
        tool_calls=tool_calls,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        model_id=model_id,
    )


def create_gemini_model_fn(
    *,
    client: Any,
    model_id: str,
    system_prompt: str,
    tool_specs: list[dict[str, Any]],
    mode: str = "AUTO",
    spacing_seconds: float = 4.6,
    max_transient_attempts: int = 3,
) -> Callable[[list[dict[str, Any]], list[dict[str, Any]]], ModelTurnResult]:
    """Create a loop-compatible model_fn with stable system+tools prefix and API-only retries."""
    declarations = [
        types.FunctionDeclaration(
            name=spec["name"],
            description=spec["description"],
            parameters_json_schema=_strip_additional_properties(spec["input_schema"]),
        )
        for spec in tool_specs
    ]
    tool_config = build_tool_config(mode=mode)
    gen_config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        tools=[types.Tool(function_declarations=declarations)] if declarations else None,
        tool_config=tool_config if declarations else None,
        temperature=0.0,
    )
    state = {"calls": 0}

    def _model_fn(
        messages: list[dict[str, Any]],
        _ignored_tools: list[dict[str, Any]],
    ) -> ModelTurnResult:
        if state["calls"] > 0 and spacing_seconds > 0:
            time.sleep(spacing_seconds)
        state["calls"] += 1

        prompt_text = json.dumps(messages, ensure_ascii=False)
        contents = [types.Content(role="user", parts=[types.Part.from_text(text=prompt_text)])]
        resp = None
        for attempt in range(max_transient_attempts):
            try:
                resp = client.models.generate_content(
                    model=model_id,
                    contents=contents,
                    config=gen_config,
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
            raise RuntimeError("No response received from Gemini adapter.")
        return map_gemini_response_to_turn(resp, model_id=model_id)

    return _model_fn

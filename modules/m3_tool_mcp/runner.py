"""Gemini tool-calling runner for Module 3 (T01): AUTO/NONE only, parallel batching, full trace."""

from __future__ import annotations

import random
import time
from pathlib import Path
from typing import Any

from google.genai import errors as genai_errors
from google.genai import types

from modules.m3_tool_mcp.tools import (
    ToolScope,
    execute_tool_calls_batch,
    get_tool_specs,
)

ALLOWED_TOOL_MODES = frozenset({"AUTO", "NONE"})
DEFAULT_SPACING_SECONDS = 4.6
DEFAULT_MAX_TRANSIENT_ATTEMPTS = 3

SYSTEM_INSTRUCTION = (
    "You are VibeMedic's issue-tracker assistant. Answer strictly from tool outputs.\n"
    "When calling multiple independent read tools, call them together in parallel.\n"
    "If a tool returns is_error=true, read the error message and hint carefully: "
    "fix invalid arguments and retry if appropriate, or report clearly when an issue is not found."
)


def build_tool_config(mode: str = "AUTO") -> types.ToolConfig:
    """Build Gemini ToolConfig permitting only AUTO or NONE (rejects forced ANY mode)."""
    normalized = mode.strip().upper()
    if normalized not in ALLOWED_TOOL_MODES:
        raise ValueError(
            f"Unsupported tool_choice mode {mode!r}. Only 'AUTO' or 'NONE' are allowed "
            "(forced 'ANY' mode is rejected for compatibility with strict-tool models)."
        )
    fc_mode = (
        types.FunctionCallingConfigMode.AUTO
        if normalized == "AUTO"
        else types.FunctionCallingConfigMode.NONE
    )
    return types.ToolConfig(
        function_calling_config=types.FunctionCallingConfig(mode=fc_mode)
    )


def build_gemini_tools(scope: ToolScope = "triage") -> list[types.Tool]:
    """Convert scoped Pydantic tool specs into Gemini FunctionDeclaration objects."""
    specs = get_tool_specs(scope=scope, strip_additional_properties=True)
    declarations = [
        types.FunctionDeclaration(
            name=spec["name"],
            description=spec["description"],
            parameters_json_schema=spec["input_schema"],
        )
        for spec in specs
    ]
    return [types.Tool(function_declarations=declarations)]


def _extract_function_calls(response: Any) -> list[dict[str, Any]]:
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return []
    content = getattr(candidates[0], "content", None)
    parts = getattr(content, "parts", None) or []
    extracted: list[dict[str, Any]] = []
    for idx, part in enumerate(parts, start=1):
        fc = getattr(part, "function_call", None)
        if fc is None:
            continue
        call_id = getattr(fc, "id", None) or f"call_{idx}"
        raw_args = getattr(fc, "args", None)
        args_dict = dict(raw_args) if raw_args is not None else {}
        extracted.append(
            {
                "id": str(call_id),
                "name": str(getattr(fc, "name", "")),
                "args": args_dict,
            }
        )
    return extracted


def _extract_text(response: Any) -> str:
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return ""
    content = getattr(candidates[0], "content", None)
    parts = getattr(content, "parts", None) or []
    texts = [str(part.text) for part in parts if getattr(part, "text", None)]
    return "\n".join(texts).strip()


def _call_generate_with_retry(
    client: Any,
    model_name: str,
    contents: list[types.Content],
    config: types.GenerateContentConfig,
    *,
    max_transient_attempts: int = DEFAULT_MAX_TRANSIENT_ATTEMPTS,
) -> tuple[Any, int]:
    start = time.perf_counter()
    resp = None
    for attempt in range(max_transient_attempts):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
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
        raise RuntimeError("No response received from Gemini model.")
    latency_ms = int((time.perf_counter() - start) * 1000)
    return resp, latency_ms


def run_tool_calling_turn(
    *,
    client: Any,
    model_name: str,
    user_prompt: str,
    scope: ToolScope = "triage",
    db_path: Path | None = None,
    max_turns: int = 5,
    mode: str = "AUTO",
    spacing_seconds: float = DEFAULT_SPACING_SECONDS,
    max_transient_attempts: int = DEFAULT_MAX_TRANSIENT_ATTEMPTS,
    system_instruction: str = SYSTEM_INSTRUCTION,
    host_confirmed: bool = False,
) -> dict[str, Any]:
    """Run a bounded multi-turn tool-calling loop with parallel response batching."""
    tool_config = build_tool_config(mode=mode)
    tools = build_gemini_tools(scope=scope)
    gen_config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        tools=tools,
        tool_config=tool_config,
        temperature=0.0,
    )

    contents: list[types.Content] = [
        types.Content(role="user", parts=[types.Part.from_text(text=user_prompt)])
    ]
    trace: list[dict[str, Any]] = []
    final_text = ""
    had_parallel_turn = False
    had_is_error = False

    for turn_num in range(1, max_turns + 1):
        if turn_num > 1 and spacing_seconds > 0:
            time.sleep(spacing_seconds)

        resp, latency_ms = _call_generate_with_retry(
            client=client,
            model_name=model_name,
            contents=contents,
            config=gen_config,
            max_transient_attempts=max_transient_attempts,
        )
        calls = _extract_function_calls(resp)
        text = _extract_text(resp)

        if not calls:
            final_text = text
            trace.append(
                {
                    "turn": turn_num,
                    "latency_ms": latency_ms,
                    "function_calls": [],
                    "batch_results": [],
                    "text": text,
                }
            )
            break

        if len(calls) >= 2:
            had_parallel_turn = True

        # Preserve model turn verbatim in conversation history.
        model_content = resp.candidates[0].content
        contents.append(model_content)

        # Execute every call in this turn and return all responses in ONE user message.
        batch_input = [(c["id"], c["name"], c["args"]) for c in calls]
        batch_results = execute_tool_calls_batch(
            batch_input,
            db_path=db_path,
            host_confirmed=host_confirmed,
        )
        if any(r.get("is_error") for r in batch_results):
            had_is_error = True

        response_parts: list[types.Part] = []
        for call, result in zip(calls, batch_results, strict=True):
            payload = {k: v for k, v in result.items() if k != "call_id"}
            part = types.Part.from_function_response(
                name=call["name"],
                response=payload,
            )
            # Attach matching call id when present in the SDK schema.
            if part.function_response is not None:
                part.function_response.id = call["id"]
            response_parts.append(part)

        contents.append(types.Content(role="user", parts=response_parts))
        trace.append(
            {
                "turn": turn_num,
                "latency_ms": latency_ms,
                "function_calls": calls,
                "batch_results": batch_results,
                "text": text,
            }
        )

    return {
        "user_prompt": user_prompt,
        "scope": scope,
        "mode": mode.upper(),
        "model": model_name,
        "turns_executed": len(trace),
        "had_parallel_turn": had_parallel_turn,
        "had_is_error": had_is_error,
        "final_text": final_text,
        "trace": trace,
    }

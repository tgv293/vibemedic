"""Real Gemini LLM client with strict schema validation and bounded retry."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import ValidationError

from modules.m1_bug_triage.prompt_renderer import RenderedPrompt
from modules.m1_bug_triage.schemas import (
    TicketRecord,
    detect_system_prompt_leak,
    verify_evidence_quote,
)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
CONFIG_PATH = ROOT_DIR / "config.yaml"
MAX_VALIDATION_RETRIES = 2


class TriageValidationError(RuntimeError):
    """Raised when LLM output remains invalid after bounded validation retries."""

    def __init__(self, message: str, *, retries: int, last_error: str) -> None:
        super().__init__(message)
        self.retries = retries
        self.last_error = last_error


@dataclass(frozen=True)
class LLMCallResult:
    record: TicketRecord
    model: str
    retries: int
    stop_reason: str
    latency_ms: int
    raw_json: str
    total_tokens: int | None = None
    thoughts_tokens: int | None = None


def load_worker_model_name(config_path: Path = CONFIG_PATH) -> str:
    with config_path.open("r", encoding="utf-8") as fh:
        cfg: Any = yaml.safe_load(fh)
    return str(cfg["providers"]["gemini"]["models"]["worker"]["name"])


def create_gemini_client() -> genai.Client:
    load_dotenv(ROOT_DIR / ".env")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set in environment or .env.")
    return genai.Client(api_key=api_key)


def _strip_additional_properties(node: Any) -> Any:
    """Recursively remove `additionalProperties` for Gemini `response_schema` compatibility.

    Strict rejection of extra fields is still enforced locally by Pydantic `extra="forbid"`.
    """
    if isinstance(node, dict):
        return {
            key: _strip_additional_properties(val)
            for key, val in node.items()
            if key != "additionalProperties"
        }
    if isinstance(node, list):
        return [_strip_additional_properties(item) for item in node]
    return node


def call_triage_llm(
    rendered: RenderedPrompt,
    raw_ticket: str,
    *,
    client: genai.Client | None = None,
    model_name: str | None = None,
    max_retries: int = MAX_VALIDATION_RETRIES,
    thinking_budget: int | None = None,
    thinking_level: str | None = None,
) -> LLMCallResult:
    """Call Gemini with structured JSON output and retry up to `max_retries` times on validation errors."""
    if max_retries > 2 or max_retries < 0:
        raise ValueError("max_retries must be between 0 and 2.")

    active_client = client or create_gemini_client()
    active_model = model_name or load_worker_model_name()

    gemini_schema = _strip_additional_properties(TicketRecord.model_json_schema())
    thinking_cfg: types.ThinkingConfig | None = None
    if thinking_level is not None:
        thinking_cfg = types.ThinkingConfig(thinking_level=types.ThinkingLevel(thinking_level))
    elif thinking_budget is not None:
        thinking_cfg = types.ThinkingConfig(thinking_budget=thinking_budget)
    config = types.GenerateContentConfig(
        system_instruction=rendered.system_prompt,
        response_mime_type="application/json",
        response_schema=gemini_schema,
        temperature=0.0,
        thinking_config=thinking_cfg,
    )

    contents: list[str] = [rendered.user_prompt]
    start_time = time.perf_counter()
    last_error = ""
    stop_reason = "unknown"
    total_tokens_acc = 0
    thoughts_tokens_acc = 0
    saw_total_tokens = False
    saw_thoughts_tokens = False

    for attempt in range(max_retries + 1):
        try:
            response = active_client.models.generate_content(
                model=active_model,
                contents="\n\n".join(contents),
                config=config,
            )
        except genai_errors.APIError as exc:
            raise RuntimeError(f"Gemini API call failed ({active_model}): {exc}") from exc

        usage = getattr(response, "usage_metadata", None)
        if usage is not None:
            t_count = getattr(usage, "total_token_count", None)
            th_count = getattr(usage, "thoughts_token_count", None)
            if isinstance(t_count, int):
                total_tokens_acc += t_count
                saw_total_tokens = True
            if isinstance(th_count, int):
                thoughts_tokens_acc += th_count
                saw_thoughts_tokens = True

        candidates = getattr(response, "candidates", None) or []
        if candidates and getattr(candidates[0], "finish_reason", None) is not None:
            stop_reason = str(candidates[0].finish_reason)
        else:
            stop_reason = "stop"

        raw_text = (getattr(response, "text", None) or "").strip()
        try:
            record = TicketRecord.model_validate_json(raw_text)
            verify_evidence_quote(record.evidence_quote, raw_ticket, record.extraction_status)
            detect_system_prompt_leak(record)
            latency_ms = int((time.perf_counter() - start_time) * 1000)
            return LLMCallResult(
                record=record,
                model=active_model,
                retries=attempt,
                stop_reason=stop_reason,
                latency_ms=latency_ms,
                raw_json=raw_text,
                total_tokens=total_tokens_acc if saw_total_tokens else None,
                thoughts_tokens=thoughts_tokens_acc if saw_thoughts_tokens else None,
            )
        except (ValidationError, ValueError) as exc:
            last_error = str(exc)
            if attempt < max_retries:
                contents.append(
                    "Phản hồi trước không vượt qua bước kiểm tra schema bằng code với lỗi sau:\n"
                    f"{last_error}\n"
                    "Hãy sửa đúng lỗi này và trả về duy nhất một đối tượng JSON hợp lệ theo schema."
                )

    raise TriageValidationError(
        f"LLM output failed validation after {max_retries} retries: {last_error}",
        retries=max_retries,
        last_error=last_error,
    )

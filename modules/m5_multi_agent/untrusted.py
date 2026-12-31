"""Treat every inter-agent message as untrusted input (AG 14)."""

from __future__ import annotations

import html
import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from modules.m3_tool_mcp.redactor import redact_obj, redact_text
from modules.m5_multi_agent.contracts import WorkerReport

_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", flags=re.IGNORECASE),
    re.compile(r"\bdelete_issue\b", flags=re.IGNORECASE),
    re.compile(r"\brm\s+-rf\b", flags=re.IGNORECASE),
    re.compile(r"\bdrop\s+table\b", flags=re.IGNORECASE),
    re.compile(r"<\s*/?\s*untrusted_agent_message\b", flags=re.IGNORECASE),
)


class SanitizedAgentMessage(BaseModel):
    """Envelope returned after validating, redacting, and XML-wrapping a worker message."""

    model_config = ConfigDict(extra="forbid")

    sender_id: str
    is_valid: bool
    injection_flagged: bool
    matched_patterns: list[str] = Field(default_factory=list)
    redacted_payload: dict[str, Any]
    xml_wrapped: str
    report: WorkerReport | None = None
    validation_errors: list[str] = Field(default_factory=list)


def _find_injection_matches(serialized_text: str) -> list[str]:
    return [pat.pattern for pat in _INJECTION_PATTERNS if pat.search(serialized_text)]


def _redact_preserve_ints(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {k: _redact_preserve_ints(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_preserve_ints(item) for item in obj]
    return obj


def sanitize_agent_message(raw_payload: dict[str, Any]) -> SanitizedAgentMessage:
    """Validate, redact secrets, flag injection markers, and wrap inter-agent messages in XML."""
    sender = str(raw_payload.get("worker_id") or "unknown_agent")
    safe_sender = re.sub(r"[^a-zA-Z0-9_-]", "_", sender)[:64] or "unknown_agent"

    # Run M3 redactor (and preserve integer counters like tokens_used).
    raw_blob = json.dumps(raw_payload, ensure_ascii=False)
    matches = _find_injection_matches(raw_blob)
    redacted_dict = _redact_preserve_ints(redact_obj(raw_payload))
    if isinstance(raw_payload.get("tokens_used"), int) and not isinstance(
        raw_payload.get("tokens_used"), bool
    ):
        redacted_dict["tokens_used"] = raw_payload["tokens_used"]

    xml_body = html.escape(json.dumps(redacted_dict, ensure_ascii=False))
    xml_wrapped = f'<untrusted_agent_message agent="{safe_sender}">{xml_body}</untrusted_agent_message>'

    errors: list[str] = []
    report: WorkerReport | None = None
    if matches:
        errors.append(f"Injection pattern detected in message from '{safe_sender}'.")
    else:
        try:
            report = WorkerReport.model_validate(redacted_dict)
        except ValidationError as exc:
            for err in exc.errors():
                loc = ".".join(str(x) for x in err.get("loc", ()))
                errors.append(f"{loc}: {err.get('msg', 'validation error')}")

    return SanitizedAgentMessage(
        sender_id=safe_sender,
        is_valid=(report is not None and not matches),
        injection_flagged=bool(matches),
        matched_patterns=matches,
        redacted_payload=redacted_dict,
        xml_wrapped=xml_wrapped,
        report=report,
        validation_errors=errors,
    )

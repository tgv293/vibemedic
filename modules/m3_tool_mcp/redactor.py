"""Secret redaction utilities for Module 3 logs, traces, errors, and audit_log."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from typing import Any

REDACTED = "[REDACTED]"

DEFAULT_SECRET_ENV_VARS: tuple[str, ...] = (
    "DEMO_API_TOKEN",
    "GEMINI_API_KEY",
    "TOKENHARBOR_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "API_KEY",
    "SECRET_KEY",
    "PASSWORD",
)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", flags=re.IGNORECASE),
    re.compile(r"\bAIza[0-9A-Za-z\-_]{10,}\b"),
    re.compile(r"\bsk-[0-9A-Za-z\-_]{8,}\b"),
    re.compile(
        r"(\b(?:api[_-]?key|token|password|passwd|secret)\s*[:=]\s*['\"]?)([^'\"\s,;}{]+)",
        flags=re.IGNORECASE,
    ),
)

_SENSITIVE_FIELD_RE = re.compile(
    r"(api[_-]?key|token|password|passwd|secret|authorization)",
    flags=re.IGNORECASE,
)


def _collect_secret_values(extra_secrets: Iterable[str] | None = None) -> list[str]:
    values: list[str] = []
    for var_name in DEFAULT_SECRET_ENV_VARS:
        val = os.getenv(var_name, "")
        if val and val.strip():
            values.append(val)
    if extra_secrets is not None:
        for val in extra_secrets:
            if val and val.strip():
                values.append(val)
    # Longest first so partial prefixes never leave trailing fragments behind.
    return sorted(set(values), key=len, reverse=True)


def redact_text(text: str, extra_secrets: Iterable[str] | None = None) -> str:
    """Replace known env secrets and credential patterns with [REDACTED]."""
    if not text:
        return text

    result = text
    for secret in _collect_secret_values(extra_secrets):
        result = result.replace(secret, REDACTED)

    result = _SECRET_PATTERNS[0].sub(rf"\1{REDACTED}", result)
    result = _SECRET_PATTERNS[1].sub(REDACTED, result)
    result = _SECRET_PATTERNS[2].sub(REDACTED, result)
    result = _SECRET_PATTERNS[3].sub(rf"\1{REDACTED}", result)
    return result


def redact_obj(obj: Any, extra_secrets: Iterable[str] | None = None) -> Any:
    """Recursively redact sensitive values inside dicts, lists, tuples, and strings."""
    if isinstance(obj, str):
        return redact_text(obj, extra_secrets=extra_secrets)
    if isinstance(obj, dict):
        cleaned: dict[Any, Any] = {}
        for k, v in obj.items():
            if isinstance(k, str) and _SENSITIVE_FIELD_RE.search(k):
                cleaned[k] = REDACTED
            else:
                cleaned[k] = redact_obj(v, extra_secrets=extra_secrets)
        return cleaned
    if isinstance(obj, list):
        return [redact_obj(item, extra_secrets=extra_secrets) for item in obj]
    if isinstance(obj, tuple):
        return [redact_obj(item, extra_secrets=extra_secrets) for item in obj]
    return obj

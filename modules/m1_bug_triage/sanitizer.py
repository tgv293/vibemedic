"""Input sanitization helpers for XML-delimited ticket boundaries."""

from __future__ import annotations

import html
import re

_STRUCTURAL_TAGS = (
    "ticket",
    "system",
    "role",
    "instructions",
    "context",
    "example",
    "examples",
    "output_contract",
)
_STRUCTURAL_TAG_PATTERN = re.compile(
    rf"</?\s*(?:{'|'.join(_STRUCTURAL_TAGS)})\b[^>]*>",
    flags=re.IGNORECASE,
)


def sanitize_ticket_text(raw_ticket: str) -> str:
    """Neutralize fake XML structural delimiters inside untrusted customer ticket text.

    Escapes only structural prompt tags (`ticket`, `system`, `role`, `instructions`,
    `context`, `example`, `examples`, `output_contract`) so user text cannot break
    out of `<ticket>...</ticket>` without corrupting normal quotes for `evidence_quote`.
    """
    neutralized = _STRUCTURAL_TAG_PATTERN.sub(
        lambda m: html.escape(m.group(0), quote=False),
        raw_ticket,
    )
    return neutralized.strip()

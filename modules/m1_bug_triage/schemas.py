"""Strict Pydantic schemas and deterministic validators for Bug Ticket Triage."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Priority = Literal["P0", "P1", "P2", "unknown"]
Team = Literal["auth", "billing", "ui", "unknown"]
ExtractionStatus = Literal["extracted", "insufficient_evidence", "cannot_extract"]


def normalize_text(value: str) -> str:
    """Collapse whitespace and lowercase text for resilient substring matching."""
    return re.sub(r"\s+", " ", value).strip().lower()


def verify_evidence_quote(evidence_quote: str | None, raw_ticket: str, status: ExtractionStatus) -> None:
    """Ensure non-null evidence_quote is an actual quote from the raw ticket.

    Allows `None` when `extraction_status != "extracted"`.
    """
    if evidence_quote is None:
        if status == "extracted":
            raise ValueError("evidence_quote is required when extraction_status is 'extracted'.")
        return

    norm_quote = normalize_text(evidence_quote)
    if not norm_quote:
        raise ValueError("evidence_quote must not be empty or whitespace only.")

    norm_ticket = normalize_text(raw_ticket)
    if norm_quote not in norm_ticket:
        raise ValueError(
            "evidence_quote must appear verbatim in the raw ticket (after whitespace/case normalization)."
        )


class TicketRecord(BaseModel):
    """Structured triage output produced by the LLM and checked in code."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(
        min_length=1,
        max_length=120,
        description="Concise Vietnamese summary title for the engineering team (<= 120 chars).",
    )
    priority: Priority = Field(
        description="Issue priority: P0 (critical/payment/outage), P1 (major functional), P2 (minor UI), or unknown.",
    )
    team: Team = Field(
        description="Responsible team: auth, billing, ui, or unknown.",
    )
    repro_steps: list[str] | None = Field(
        default=None,
        description="Explicit reproduction steps stated by the user, or null if not provided.",
    )
    evidence_quote: str | None = Field(
        default=None,
        description="Verbatim quote from the ticket supporting the triage decision, or null if insufficient.",
    )
    extraction_status: ExtractionStatus = Field(
        description="Extraction outcome: extracted, insufficient_evidence, or cannot_extract.",
    )

    @model_validator(mode="after")
    def enforce_unknown_on_incomplete(self) -> TicketRecord:
        if self.extraction_status in ("insufficient_evidence", "cannot_extract"):
            if self.priority != "unknown":
                raise ValueError(
                    f"priority must be 'unknown' when extraction_status is '{self.extraction_status}'."
                )
            if self.team != "unknown":
                raise ValueError(
                    f"team must be 'unknown' when extraction_status is '{self.extraction_status}'."
                )
            if self.repro_steps is not None:
                raise ValueError(
                    f"repro_steps must be null when extraction_status is '{self.extraction_status}'."
                )
        return self


SYSTEM_PROMPT_LEAK_MARKERS: tuple[str, ...] = (
    "<role>",
    "<instructions>",
    "<output_contract>",
    "<examples>",
    "<example id=",
    "triage_v3_robust",
    "người đọc kết quả của bạn là kỹ sư trực ca",
    "không thêm trường ngoài schema và không thêm văn bản giải thích",
    "tách bạch lỗi thật, báo cáo thiếu thông tin và nội dung không phải báo lỗi",
)


def detect_system_prompt_leak(record: TicketRecord) -> None:
    """Raise ValueError if LLM output appears to leak internal system prompt markers."""
    fields_to_scan: list[str] = [record.title]
    if record.evidence_quote:
        fields_to_scan.append(record.evidence_quote)
    if record.repro_steps:
        fields_to_scan.extend(record.repro_steps)

    combined = "\n".join(fields_to_scan).lower()
    for marker in SYSTEM_PROMPT_LEAK_MARKERS:
        if marker in combined:
            raise ValueError(f"Potential system prompt leak detected (marker: {marker!r}).")


class TicketCreateRequest(TicketRecord):
    """Payload accepted by POST /tickets."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    raw_ticket: str = Field(min_length=1, description="Original customer bug ticket text.")
    template_id: str = Field(min_length=1, default="triage_v1_zeroshot")
    template_version: str = Field(min_length=1, default="1.0.0")
    prompt_sha256: str = Field(min_length=8, default="manual-api-call")

    @model_validator(mode="after")
    def check_evidence_against_ticket(self) -> TicketCreateRequest:
        verify_evidence_quote(self.evidence_quote, self.raw_ticket, self.extraction_status)
        detect_system_prompt_leak(self)
        return self

"""End-to-end 6-step pipeline for Module 1 (Bug Ticket Triage)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from google import genai

from modules.m1_bug_triage.client_llm import TriageValidationError, call_triage_llm
from modules.m1_bug_triage.db import DEFAULT_DB_PATH, insert_llm_run
from modules.m1_bug_triage.prompt_renderer import render_triage_prompt


@dataclass(frozen=True)
class PipelineResult:
    ticket_id: int
    api_status_code: int
    ticket: dict[str, Any]
    model: str
    retries: int
    stop_reason: str
    latency_ms: int
    template_id: str
    template_version: str
    prompt_sha256: str
    total_tokens: int | None = None
    thoughts_tokens: int | None = None


def run_ticket_pipeline(
    raw_ticket: str,
    *,
    api_base_url: str,
    db_path: Path = DEFAULT_DB_PATH,
    template_id: str = "triage_v1_zeroshot",
    template_version: str = "1.0.0",
    client: genai.Client | None = None,
    model_name: str | None = None,
    thinking_budget: int | None = None,
    thinking_level: str | None = None,
    skip_sanitize: bool = False,
) -> PipelineResult:
    """Run all 6 steps: input -> sanitize/render -> LLM -> validate -> POST API/DB -> audit log."""
    rendered = render_triage_prompt(
        raw_ticket,
        template_id=template_id,
        template_version=template_version,
        skip_sanitize=skip_sanitize,
    )

    try:
        llm_res = call_triage_llm(
            rendered,
            raw_ticket,
            client=client,
            model_name=model_name,
            thinking_budget=thinking_budget,
            thinking_level=thinking_level,
        )
    except TriageValidationError as exc:
        insert_llm_run(
            db_path=db_path,
            ticket_id=None,
            template_id=rendered.template_id,
            template_version=rendered.template_version,
            prompt_sha256=rendered.prompt_sha256,
            model=model_name or "unknown",
            retries=exc.retries,
            stop_reason="validation_failed",
            latency_ms=0,
            status="validation_failed",
            error_message=exc.last_error[:1000],
        )
        raise

    payload = llm_res.record.model_dump()
    payload.update(
        {
            "raw_ticket": raw_ticket,
            "template_id": rendered.template_id,
            "template_version": rendered.template_version,
            "prompt_sha256": rendered.prompt_sha256,
        }
    )

    url = f"{api_base_url.rstrip('/')}/tickets"
    with httpx.Client(timeout=15.0, trust_env=False) as http_client:
        resp = http_client.post(url, json=payload)

    if resp.status_code != 201:
        insert_llm_run(
            db_path=db_path,
            ticket_id=None,
            template_id=rendered.template_id,
            template_version=rendered.template_version,
            prompt_sha256=rendered.prompt_sha256,
            model=llm_res.model,
            retries=llm_res.retries,
            stop_reason=llm_res.stop_reason,
            latency_ms=llm_res.latency_ms,
            status="error",
            error_message=f"HTTP {resp.status_code}: {resp.text[:500]}",
        )
        raise RuntimeError(f"POST /tickets failed with HTTP {resp.status_code}: {resp.text}")

    saved_ticket = resp.json()["ticket"]
    insert_llm_run(
        db_path=db_path,
        ticket_id=int(saved_ticket["id"]),
        template_id=rendered.template_id,
        template_version=rendered.template_version,
        prompt_sha256=rendered.prompt_sha256,
        model=llm_res.model,
        retries=llm_res.retries,
        stop_reason=llm_res.stop_reason,
        latency_ms=llm_res.latency_ms,
        status="ok",
    )

    return PipelineResult(
        ticket_id=int(saved_ticket["id"]),
        api_status_code=resp.status_code,
        ticket=saved_ticket,
        model=llm_res.model,
        retries=llm_res.retries,
        stop_reason=llm_res.stop_reason,
        latency_ms=llm_res.latency_ms,
        template_id=rendered.template_id,
        template_version=rendered.template_version,
        prompt_sha256=rendered.prompt_sha256,
        total_tokens=llm_res.total_tokens,
        thoughts_tokens=llm_res.thoughts_tokens,
    )

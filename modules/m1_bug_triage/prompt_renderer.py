"""Strict Jinja2 prompt renderer with version tracking and SHA-256 hashing."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from modules.m1_bug_triage.sanitizer import sanitize_ticket_text

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


@dataclass(frozen=True)
class RenderedPrompt:
    template_id: str
    template_version: str
    prompt_sha256: str
    system_prompt: str
    user_prompt: str


def _make_env(prompts_dir: Path) -> Environment:
    return Environment(
        loader=FileSystemLoader(str(prompts_dir)),
        undefined=StrictUndefined,
        autoescape=False,
        trim_blocks=True,
        lstrip_blocks=True,
    )


def render_triage_prompt(
    raw_ticket: str,
    *,
    template_id: str = "triage_v1_zeroshot",
    template_version: str = "1.0.0",
    prompts_dir: Path = PROMPTS_DIR,
    extra_vars: dict[str, object] | None = None,
    skip_sanitize: bool = False,
) -> RenderedPrompt:
    """Render system and user prompts strictly; missing variables raise UndefinedError."""
    env = _make_env(prompts_dir)
    sanitized_ticket = raw_ticket.strip() if skip_sanitize else sanitize_ticket_text(raw_ticket)

    context: dict[str, object] = {"sanitized_ticket": sanitized_ticket}
    if extra_vars:
        context.update(extra_vars)

    system_template = env.get_template(f"{template_id}_system.j2")
    user_template = env.get_template(f"{template_id}_user.j2")

    system_prompt = system_template.render().strip()
    user_prompt = user_template.render(**context).strip()

    digest = hashlib.sha256(
        f"{template_id}:{template_version}\n---SYSTEM---\n{system_prompt}\n---USER---\n{user_prompt}".encode()
    ).hexdigest()

    return RenderedPrompt(
        template_id=template_id,
        template_version=template_version,
        prompt_sha256=digest,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
    )

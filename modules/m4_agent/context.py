"""Context budget management, stable prefix hashing, and compaction (A05, AG 05)."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from pydantic import BaseModel, ConfigDict

from modules.m4_agent.schemas import AgentPlan


def estimate_tokens(text: str) -> int:
    """Estimate token count consistently with M2 (ceil(chars / 4))."""
    return math.ceil(len(text) / 4) if text else 0


def _messages_text(messages: list[dict[str, Any]]) -> str:
    return json.dumps(messages, ensure_ascii=False, sort_keys=True)


def build_stable_prefix(
    system_prompt: str,
    tool_specs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build an immutable system+tools prefix with deterministic SHA-256 hash for caching."""
    canonical = json.dumps(
        {"system_prompt": system_prompt, "tools": tool_specs},
        sort_keys=True,
        ensure_ascii=False,
    )
    prefix_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return {
        "system_prompt": system_prompt,
        "tools": tool_specs,
        "prefix_hash": prefix_hash,
        "est_tokens": estimate_tokens(canonical),
    }


class CompactionReport(BaseModel):
    """Metrics recorded before and after context cleanup/compaction."""

    model_config = ConfigDict(extra="forbid")

    compacted: bool
    tokens_before: int
    tokens_after: int
    saved_tokens: int
    utilization_before: float
    utilization_after: float
    prefix_hash: str
    goal_preserved: bool


class ContextBudgetManager:
    """Keep working context within budget via stale tool clearing and goal-preserving compaction."""

    def __init__(
        self,
        max_context_tokens: int = 4000,
        compact_threshold: float = 0.75,
        keep_recent_turns: int = 2,
    ) -> None:
        if max_context_tokens <= 0:
            raise ValueError("max_context_tokens must be positive.")
        if not (0.1 <= compact_threshold <= 0.99):
            raise ValueError("compact_threshold must be between 0.1 and 0.99.")
        self.max_context_tokens = max_context_tokens
        self.compact_threshold = compact_threshold
        self.keep_recent_turns = max(1, keep_recent_turns)

    def clear_stale_tool_results(
        self,
        messages: list[dict[str, Any]],
        keep_recent: int | None = None,
    ) -> list[dict[str, Any]]:
        """Replace old tool_result contents with concise placeholders while preserving recent turns."""
        keep = self.keep_recent_turns if keep_recent is None else max(0, keep_recent)
        cutoff = max(0, len(messages) - keep)
        cleaned: list[dict[str, Any]] = []
        for idx, msg in enumerate(messages):
            if idx < cutoff and msg.get("role") == "tool":
                raw_content = msg.get("content", "")
                content_str = (
                    raw_content
                    if isinstance(raw_content, str)
                    else json.dumps(raw_content, ensure_ascii=False)
                )
                tool_name = str(msg.get("name", "unknown"))
                cleaned.append(
                    {
                        **msg,
                        "content": (
                            f"[Cleared stale tool_result: tool={tool_name}, "
                            f"orig_chars={len(content_str)}]"
                        ),
                    }
                )
            else:
                cleaned.append(dict(msg))
        return cleaned

    def compact_if_needed(
        self,
        messages: list[dict[str, Any]],
        goal: str,
        plan: AgentPlan,
        *,
        prefix_hash: str = "",
    ) -> tuple[list[dict[str, Any]], CompactionReport]:
        """Clear stale tool outputs and compact history near 70-80% while preserving goal+plan."""
        tokens_before = estimate_tokens(_messages_text(messages))
        util_before = round(tokens_before / self.max_context_tokens, 4)

        if util_before < self.compact_threshold:
            return (
                list(messages),
                CompactionReport(
                    compacted=False,
                    tokens_before=tokens_before,
                    tokens_after=tokens_before,
                    saved_tokens=0,
                    utilization_before=util_before,
                    utilization_after=util_before,
                    prefix_hash=prefix_hash,
                    goal_preserved=True,
                ),
            )

        # Pass 1: Clear stale tool_result payloads first (least destructive).
        working = self.clear_stale_tool_results(messages, keep_recent=self.keep_recent_turns)
        tokens_mid = estimate_tokens(_messages_text(working))

        # Pass 2: If still over threshold, summarize older turns and restate goal + plan steps.
        if (tokens_mid / self.max_context_tokens) >= self.compact_threshold:
            recent = working[-self.keep_recent_turns :]
            older = working[: -self.keep_recent_turns] if len(working) > self.keep_recent_turns else []
            step_lines = [f"{s.step_id}:{s.status}" for s in plan.steps]
            summary_msg = {
                "role": "system",
                "content": (
                    f"[Compacted {len(older)} earlier messages]\n"
                    f"Goal: {goal}\n"
                    f"Plan v{plan.version} steps: {', '.join(step_lines)}"
                ),
            }
            working = [summary_msg, *recent]

        tokens_after = estimate_tokens(_messages_text(working))
        util_after = round(tokens_after / self.max_context_tokens, 4)
        blob = _messages_text(working)
        goal_preserved = goal in blob

        return (
            working,
            CompactionReport(
                compacted=True,
                tokens_before=tokens_before,
                tokens_after=tokens_after,
                saved_tokens=max(0, tokens_before - tokens_after),
                utilization_before=util_before,
                utilization_after=util_after,
                prefix_hash=prefix_hash,
                goal_preserved=goal_preserved,
            ),
        )

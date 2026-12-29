"""Scoped long-term memory tools backed by SQLite agent_memory (AG 08)."""

from __future__ import annotations

import re
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from modules.m3_tool_mcp.redactor import redact_text
from modules.m4_agent.db import get_connection, init_db

_CREDENTIAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-+/=]+", flags=re.IGNORECASE),
    re.compile(r"\bAIza[0-9A-Za-z\-_]{10,}\b"),
    re.compile(r"\bsk-[0-9A-Za-z\-_]{8,}\b"),
    re.compile(r"\b(?:api[_-]?key|token|password|passwd|secret)\s*[:=]\s*\S+", flags=re.IGNORECASE),
)


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _contains_credential(text: str) -> bool:
    if not text:
        return False
    if redact_text(text) != text:
        return True
    return any(pat.search(text) for pat in _CREDENTIAL_PATTERNS)


class MemoryUpsertInput(BaseModel):
    """Input schema for storing/updating scoped long-term memory (never credentials)."""

    model_config = ConfigDict(extra="forbid")

    scope_key: str = Field(
        ...,
        pattern=r"^[a-zA-Z0-9:_-]{3,64}$",
        description="Tenant/user isolation scope, e.g. 'tenant:acme:user:dev1'.",
    )
    memory_key: str = Field(
        ...,
        min_length=3,
        max_length=64,
        pattern=r"^[a-zA-Z0-9:_-]+$",
        description="Unique key within scope_key so updates overwrite instead of appending.",
    )
    value_text: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="Concise durable fact or decision text (no secrets or credentials).",
    )
    source: str = Field(
        ...,
        min_length=3,
        max_length=160,
        description="Origin reference for the memory (e.g. file path, PR URL, or run ID).",
    )
    updated_at: str | None = Field(
        default=None,
        description="Optional ISO-8601 UTC timestamp (defaults to current UTC time).",
    )


class MemorySearchInput(BaseModel):
    """Input schema for searching memory strictly inside one tenant/user scope."""

    model_config = ConfigDict(extra="forbid")

    scope_key: str = Field(
        ...,
        pattern=r"^[a-zA-Z0-9:_-]{3,64}$",
        description="Tenant/user isolation scope to search inside.",
    )
    query: str | None = Field(
        default=None,
        max_length=100,
        description="Optional substring matched against memory_key or value_text.",
    )
    limit: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum number of memory entries returned (1..20).",
    )


def memory_upsert(
    raw_args: dict[str, Any] | None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Insert or update a scoped memory record while hard-blocking credentials."""
    if not isinstance(raw_args, dict):
        return {
            "is_error": True,
            "tool_name": "memory_upsert",
            "error_code": "VALIDATION_ERROR",
            "message": "Tool arguments must be a JSON object.",
            "hint": "Provide scope_key, memory_key, value_text, and source.",
        }
    try:
        args = MemoryUpsertInput.model_validate(raw_args)
    except ValidationError as exc:
        return {
            "is_error": True,
            "tool_name": "memory_upsert",
            "error_code": "VALIDATION_ERROR",
            "message": str(exc.errors()[0].get("msg", "Invalid memory_upsert input.")),
            "hint": "Check scope_key/memory_key pattern, value_text length, and source.",
        }

    if _contains_credential(args.value_text) or _contains_credential(args.source):
        return {
            "is_error": True,
            "tool_name": "memory_upsert",
            "error_code": "SECRET_NOT_ALLOWED",
            "message": "Credentials or secret tokens are strictly forbidden in long-term memory.",
            "hint": "Remove API keys, tokens, or passwords before storing durable notes.",
        }

    target = init_db(db_path)
    ts = args.updated_at or _utc_now_iso()
    with closing(get_connection(target)) as conn:
        existing = conn.execute(
            "SELECT id FROM agent_memory WHERE scope_key = ? AND memory_key = ?",
            (args.scope_key, args.memory_key),
        ).fetchone()
        action = "updated" if existing is not None else "inserted"
        conn.execute(
            """
            INSERT INTO agent_memory (scope_key, memory_key, value_text, source, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(scope_key, memory_key) DO UPDATE SET
                value_text = excluded.value_text,
                source = excluded.source,
                updated_at = excluded.updated_at
            """,
            (args.scope_key, args.memory_key, args.value_text, args.source, ts),
        )
        conn.commit()

    return {
        "is_error": False,
        "tool_name": "memory_upsert",
        "data": {
            "action": action,
            "scope_key": args.scope_key,
            "memory_key": args.memory_key,
            "source": args.source,
            "updated_at": ts,
        },
    }


def memory_search(
    raw_args: dict[str, Any] | None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Search durable memories strictly within the requested scope_key."""
    if not isinstance(raw_args, dict):
        return {
            "is_error": True,
            "tool_name": "memory_search",
            "error_code": "VALIDATION_ERROR",
            "message": "Tool arguments must be a JSON object.",
            "hint": "Provide scope_key and optional query/limit.",
        }
    try:
        args = MemorySearchInput.model_validate(raw_args)
    except ValidationError as exc:
        return {
            "is_error": True,
            "tool_name": "memory_search",
            "error_code": "VALIDATION_ERROR",
            "message": str(exc.errors()[0].get("msg", "Invalid memory_search input.")),
            "hint": "Check scope_key pattern and limit (1..20).",
        }

    clauses = ["scope_key = ?"]
    params: list[Any] = [args.scope_key]
    if args.query:
        like_q = f"%{args.query}%"
        clauses.append("(memory_key LIKE ? OR value_text LIKE ?)")
        params.extend([like_q, like_q])

    where_sql = " AND ".join(clauses)
    target = init_db(db_path)
    with closing(get_connection(target)) as conn:
        rows = conn.execute(
            f"""
            SELECT scope_key, memory_key, value_text, source, updated_at
            FROM agent_memory
            WHERE {where_sql}
            ORDER BY updated_at DESC, memory_key ASC
            LIMIT ?
            """,
            [*params, args.limit],
        ).fetchall()

    items = [dict(row) for row in rows]
    return {
        "is_error": False,
        "tool_name": "memory_search",
        "data": {
            "scope_key": args.scope_key,
            "count": len(items),
            "items": items,
        },
    }

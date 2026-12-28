"""SQLite-backed issue-tracker tools, tool scoping, and batch dispatcher (T01)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from modules.m3_tool_mcp.db import get_connection
from modules.m3_tool_mcp.policy import get_tool_decision, record_audit_log
from modules.m3_tool_mcp.redactor import redact_obj
from modules.m3_tool_mcp.schemas import (
    VALID_PRIORITIES,
    VALID_STATUSES,
    DeleteIssueInput,
    GetIssueInput,
    SearchIssuesInput,
    ToolResult,
    UpdateIssueStatusInput,
)

ToolScope = Literal["read_only", "triage", "all"]
DESCRIPTION_PREVIEW_MAX = 120


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _truncate_preview(text: str, max_len: int = DESCRIPTION_PREVIEW_MAX) -> str:
    if len(text) <= max_len:
        return text
    return text[: max_len - 3].rstrip() + "..."


def _strip_additional_properties(node: Any) -> Any:
    """Recursively strip JSON Schema `additionalProperties` for Gemini compatibility."""
    if isinstance(node, dict):
        return {
            k: _strip_additional_properties(v)
            for k, v in node.items()
            if k != "additionalProperties"
        }
    if isinstance(node, list):
        return [_strip_additional_properties(item) for item in node]
    return node


def _ok(tool_name: str, data: dict[str, Any]) -> dict[str, Any]:
    return ToolResult(is_error=False, tool_name=tool_name, data=data).to_payload()


def _err(tool_name: str, error_code: str, message: str, hint: str) -> dict[str, Any]:
    return ToolResult(
        is_error=True,
        tool_name=tool_name,
        error_code=error_code,
        message=message,
        hint=hint,
    ).to_payload()


def _format_validation_error(tool_name: str, exc: ValidationError) -> dict[str, Any]:
    """Convert Pydantic ValidationError into an actionable, safe error dict."""
    parts: list[str] = []
    hints: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ())) or "arguments"
        err_type = err.get("type", "")
        msg = err.get("msg", "invalid value")
        parts.append(f"{loc}: {msg}")

        if "status" in loc:
            hints.append(f"Use one of status values: {', '.join(VALID_STATUSES)}.")
        elif "priority" in loc:
            hints.append(f"Use one of priority values: {', '.join(VALID_PRIORITIES)}.")
        elif "issue_key" in loc:
            hints.append("Use issue_key matching '^VM-\\d{3,6}$' (for example, 'VM-101').")
        elif "idempotency_key" in loc:
            hints.append("Provide idempotency_key (8-64 chars matching '^[a-zA-Z0-9_-]+$').")
        elif err_type == "extra_forbidden":
            hints.append(f"Remove unexpected field '{loc}'.")
        elif err_type == "missing":
            hints.append(f"Provide required field '{loc}'.")

    hint_text = " ".join(dict.fromkeys(hints)) or "Match the tool input schema types and constraints."
    return _err(
        tool_name=tool_name,
        error_code="VALIDATION_ERROR",
        message="; ".join(parts),
        hint=hint_text,
    )


def search_issues(args: SearchIssuesInput, db_path: Path | None = None) -> dict[str, Any]:
    """Search issues with optional query/status/priority filters and pagination."""
    clauses: list[str] = []
    params: list[Any] = []

    if args.query:
        like_pattern = f"%{args.query}%"
        clauses.append("(title LIKE ? OR description LIKE ?)")
        params.extend([like_pattern, like_pattern])
    if args.status is not None:
        clauses.append("status = ?")
        params.append(args.status)
    if args.priority is not None:
        clauses.append("priority = ?")
        params.append(args.priority)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with closing(get_connection(db_path)) as conn:
        total = int(
            conn.execute(f"SELECT COUNT(*) FROM issues {where_sql}", params).fetchone()[0]
        )
        rows = conn.execute(
            f"""
            SELECT issue_key, title, description, status, priority, assignee, updated_at
            FROM issues
            {where_sql}
            ORDER BY issue_key ASC
            LIMIT ? OFFSET ?
            """,
            [*params, args.limit, args.offset],
        ).fetchall()

    items = [
        {
            "issue_key": row["issue_key"],
            "title": row["title"],
            "description_preview": _truncate_preview(row["description"]),
            "status": row["status"],
            "priority": row["priority"],
            "assignee": row["assignee"],
            "updated_at": row["updated_at"],
        }
        for row in rows
    ]
    return _ok(
        "search_issues",
        {
            "items": items,
            "total": total,
            "limit": args.limit,
            "offset": args.offset,
            "has_more": (args.offset + len(items)) < total,
        },
    )


def get_issue(args: GetIssueInput, db_path: Path | None = None) -> dict[str, Any]:
    """Return full issue details for a readable issue_key."""
    with closing(get_connection(db_path)) as conn:
        row = conn.execute(
            """
            SELECT issue_key, title, description, status, priority, assignee, created_at, updated_at
            FROM issues
            WHERE issue_key = ?
            """,
            (args.issue_key,),
        ).fetchone()

    if row is None:
        return _err(
            "get_issue",
            "NOT_FOUND",
            f"Issue '{args.issue_key}' was not found.",
            "Call search_issues to list valid issue_key values before retrying.",
        )

    return _ok(
        "get_issue",
        {
            "issue_key": row["issue_key"],
            "title": row["title"],
            "description": row["description"],
            "status": row["status"],
            "priority": row["priority"],
            "assignee": row["assignee"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        },
    )


def update_issue_status(
    args: UpdateIssueStatusInput,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Update an issue's status atomically with idempotency_key replay protection."""
    with closing(get_connection(db_path)) as conn:
        cached = conn.execute(
            """
            SELECT response_json
            FROM idempotency_records
            WHERE idempotency_key = ? AND tool_name = ?
            """,
            (args.idempotency_key, "update_issue_status"),
        ).fetchone()
        if cached is not None:
            replayed_data = json.loads(cached["response_json"])
            replayed_data["replayed"] = True
            return _ok("update_issue_status", replayed_data)

        existing = conn.execute(
            "SELECT issue_key, status FROM issues WHERE issue_key = ?",
            (args.issue_key,),
        ).fetchone()
        if existing is None:
            return _err(
                "update_issue_status",
                "NOT_FOUND",
                f"Issue '{args.issue_key}' was not found.",
                "Call search_issues to confirm the issue_key exists before updating.",
            )

        now_iso = _utc_now_iso()
        data = {
            "issue_key": args.issue_key,
            "previous_status": existing["status"],
            "new_status": args.new_status,
            "reason": args.reason,
            "idempotency_key": args.idempotency_key,
            "updated_at": now_iso,
            "replayed": False,
        }
        with conn:
            conn.execute(
                "UPDATE issues SET status = ?, updated_at = ? WHERE issue_key = ?",
                (args.new_status, now_iso, args.issue_key),
            )
            conn.execute(
                """
                INSERT INTO idempotency_records (idempotency_key, tool_name, response_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    args.idempotency_key,
                    "update_issue_status",
                    json.dumps(data, ensure_ascii=False),
                    now_iso,
                ),
            )
        return _ok("update_issue_status", data)


def delete_issue(args: DeleteIssueInput, db_path: Path | None = None) -> dict[str, Any]:
    """Delete an issue atomically with idempotency_key replay (policy-denied in T03)."""
    with closing(get_connection(db_path)) as conn:
        cached = conn.execute(
            """
            SELECT response_json
            FROM idempotency_records
            WHERE idempotency_key = ? AND tool_name = ?
            """,
            (args.idempotency_key, "delete_issue"),
        ).fetchone()
        if cached is not None:
            replayed_data = json.loads(cached["response_json"])
            replayed_data["replayed"] = True
            return _ok("delete_issue", replayed_data)

        existing = conn.execute(
            "SELECT issue_key FROM issues WHERE issue_key = ?",
            (args.issue_key,),
        ).fetchone()
        if existing is None:
            return _err(
                "delete_issue",
                "NOT_FOUND",
                f"Issue '{args.issue_key}' was not found.",
                "Call search_issues to confirm the issue_key exists.",
            )

        now_iso = _utc_now_iso()
        data = {
            "issue_key": args.issue_key,
            "deleted": True,
            "reason": args.reason,
            "idempotency_key": args.idempotency_key,
            "deleted_at": now_iso,
            "replayed": False,
        }
        with conn:
            conn.execute("DELETE FROM issues WHERE issue_key = ?", (args.issue_key,))
            conn.execute(
                """
                INSERT INTO idempotency_records (idempotency_key, tool_name, response_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    args.idempotency_key,
                    "delete_issue",
                    json.dumps(data, ensure_ascii=False),
                    now_iso,
                ),
            )
        return _ok("delete_issue", data)


ToolHandler = Callable[[Any, Path | None], dict[str, Any]]

_TOOL_REGISTRY: dict[str, tuple[type[BaseModel], ToolHandler, str]] = {
    "search_issues": (
        SearchIssuesInput,
        search_issues,
        "Search and paginate VibeMedic issues by keyword, status, or priority.",
    ),
    "get_issue": (
        GetIssueInput,
        get_issue,
        "Fetch full details for a single VibeMedic issue using its readable issue_key (e.g. VM-101).",
    ),
    "update_issue_status": (
        UpdateIssueStatusInput,
        update_issue_status,
        "Update the workflow status of an existing VibeMedic issue (requires idempotency_key).",
    ),
    "delete_issue": (
        DeleteIssueInput,
        delete_issue,
        "Delete an existing VibeMedic issue permanently (requires idempotency_key and reason).",
    ),
}

_SCOPE_ALLOWLIST: dict[ToolScope, tuple[str, ...]] = {
    "read_only": ("search_issues", "get_issue"),
    "triage": ("search_issues", "get_issue", "update_issue_status"),
    "all": ("search_issues", "get_issue", "update_issue_status", "delete_issue"),
}


def get_tool_specs(
    scope: ToolScope = "read_only",
    *,
    strip_additional_properties: bool = False,
) -> list[dict[str, Any]]:
    """Return scoped tool specifications containing only tools needed by the task."""
    names = _SCOPE_ALLOWLIST[scope]
    specs: list[dict[str, Any]] = []
    for name in names:
        model_cls, _handler, description = _TOOL_REGISTRY[name]
        schema = model_cls.model_json_schema()
        if strip_additional_properties:
            schema = _strip_additional_properties(schema)
        specs.append(
            {
                "name": name,
                "description": description,
                "input_schema": schema,
            }
        )
    return specs


def execute_tool_call(
    tool_name: str,
    raw_args: dict[str, Any] | None,
    db_path: Path | None = None,
    *,
    host_confirmed: bool = False,
    permissions_path: Path | None = None,
    enforce_policy: bool = True,
) -> dict[str, Any]:
    """Enforce policy, validate raw_args via Pydantic, execute SQLite tool, and audit-log."""
    entry = _TOOL_REGISTRY.get(tool_name)
    if entry is None:
        if enforce_policy:
            record_audit_log(
                db_path,
                tool_name,
                "deny",
                raw_args,
                "unknown_tool_denied",
                "Unknown tool rejected fail-closed.",
            )
        return redact_obj(
            _err(
                tool_name=tool_name,
                error_code="UNKNOWN_TOOL",
                message=f"Unknown tool '{tool_name}'.",
                hint=f"Allowed tools: {', '.join(_TOOL_REGISTRY)}.",
            )
        )

    decision = get_tool_decision(tool_name, permissions_path) if enforce_policy else "allow"
    if enforce_policy and decision == "deny":
        record_audit_log(
            db_path,
            tool_name,
            "deny",
            raw_args,
            "denied",
            "Blocked by server-side permission policy.",
        )
        return redact_obj(
            _err(
                tool_name=tool_name,
                error_code="PERMISSION_DENIED",
                message=f"Tool '{tool_name}' is denied by server permission policy.",
                hint="Do not retry denied destructive operations. Ask a human operator instead.",
            )
        )

    if enforce_policy and decision == "ask" and not host_confirmed:
        record_audit_log(
            db_path,
            tool_name,
            "ask",
            raw_args,
            "confirmation_required",
            "Write operation held awaiting host/user confirmation.",
        )
        return redact_obj(
            _err(
                tool_name=tool_name,
                error_code="CONFIRMATION_REQUIRED",
                message=f"Tool '{tool_name}' requires explicit host confirmation before writing.",
                hint="Wait for the host/user to confirm this state-changing action.",
            )
        )

    model_cls, handler, _description = entry
    if not isinstance(raw_args, dict):
        if enforce_policy:
            record_audit_log(
                db_path, tool_name, decision, raw_args, "validation_error", "Arguments not object."
            )
        return redact_obj(
            _err(
                tool_name=tool_name,
                error_code="VALIDATION_ERROR",
                message="Tool arguments must be a JSON object.",
                hint="Pass a dict matching the tool input schema.",
            )
        )

    try:
        validated = model_cls.model_validate(raw_args)
    except ValidationError as exc:
        err_payload = _format_validation_error(tool_name, exc)
        if enforce_policy:
            record_audit_log(
                db_path,
                tool_name,
                decision,
                raw_args,
                "validation_error",
                err_payload["message"],
            )
        return redact_obj(err_payload)

    try:
        outcome = handler(validated, db_path)
    except sqlite3.Error:
        if enforce_policy:
            record_audit_log(
                db_path, tool_name, decision, raw_args, "database_error", "SQLite error caught."
            )
        return _err(
            tool_name=tool_name,
            error_code="DATABASE_ERROR",
            message="A safe database error occurred while executing the tool.",
            hint="Verify the database is initialized and retry with valid arguments.",
        )

    if enforce_policy:
        record_audit_log(
            db_path,
            tool_name,
            decision,
            raw_args,
            "error" if outcome.get("is_error") else "ok",
            "host_confirmed=True" if (decision == "ask" and host_confirmed) else "",
        )
    return redact_obj(outcome)


def execute_tool_calls_batch(
    calls: Sequence[tuple[str, str, dict[str, Any] | None]],
    db_path: Path | None = None,
    *,
    host_confirmed: bool = False,
    permissions_path: Path | None = None,
    enforce_policy: bool = True,
) -> list[dict[str, Any]]:
    """Execute a batch of (call_id, tool_name, raw_args) preserving order and call_id matching."""
    results: list[dict[str, Any]] = []
    for call_id, tool_name, raw_args in calls:
        outcome = execute_tool_call(
            tool_name,
            raw_args,
            db_path=db_path,
            host_confirmed=host_confirmed,
            permissions_path=permissions_path,
            enforce_policy=enforce_policy,
        )
        results.append({"call_id": call_id, **outcome})
    return results

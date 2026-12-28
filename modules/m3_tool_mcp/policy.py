"""Host/Server-side permission policy enforcement and redacted audit logging (T03)."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from modules.m3_tool_mcp.db import get_connection, init_db
from modules.m3_tool_mcp.redactor import redact_obj, redact_text

Decision = Literal["allow", "ask", "deny"]
VALID_DECISIONS = frozenset({"allow", "ask", "deny"})
DEFAULT_PERMISSIONS_PATH = Path(__file__).resolve().parent / "permissions.json"


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_permissions(permissions_path: Path | None = None) -> dict[str, Any]:
    """Load permissions JSON config (defaults to fail-closed deny on missing entries)."""
    path = permissions_path if permissions_path is not None else DEFAULT_PERMISSIONS_PATH
    return json.loads(path.read_text(encoding="utf-8"))


def get_tool_decision(
    tool_name: str,
    permissions_path: Path | None = None,
) -> Decision:
    """Return 'allow', 'ask', or 'deny' for a tool (fail-closed 'deny' for unknown tools)."""
    config = load_permissions(permissions_path)
    default_raw = str(config.get("default_decision", "deny")).lower()
    default_decision: Decision = (
        default_raw if default_raw in VALID_DECISIONS else "deny"  # type: ignore[assignment]
    )
    tools_map = config.get("tools", {})
    if not isinstance(tools_map, dict):
        return "deny"
    raw = str(tools_map.get(tool_name, default_decision)).lower()
    if raw in VALID_DECISIONS:
        return raw  # type: ignore[return-value]
    return "deny"


def record_audit_log(
    db_path: Path | None,
    tool_name: str,
    decision: Decision,
    raw_args: dict[str, Any] | None,
    result_status: str,
    note: str = "",
) -> None:
    """Write a redacted audit_log entry without exposing any secrets."""
    target = init_db(db_path)
    safe_args = redact_obj(raw_args if isinstance(raw_args, dict) else {"raw": str(raw_args)})
    safe_note = redact_text(note)
    args_json = json.dumps(safe_args, ensure_ascii=False)
    with closing(get_connection(target)) as conn:
        conn.execute(
            """
            INSERT INTO audit_log (timestamp, tool_name, decision, args_redacted, result_status, note)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (_utc_now_iso(), tool_name, decision, args_json, result_status, safe_note),
        )
        conn.commit()

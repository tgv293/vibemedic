"""Unit tests for Module 3 SQLite foundation (schema constraints and idempotent seed)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from modules.m3_tool_mcp.db import get_connection, init_db
from modules.m3_tool_mcp.scripts.seed_issues import seed_issues


def test_init_and_seed_issues_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "test_vibemedic.db"
    init_db(db_path)

    first_count = seed_issues(db_path)
    second_count = seed_issues(db_path)

    assert first_count == 12
    assert second_count == 12

    with closing(get_connection(db_path)) as conn:
        statuses = {row["status"] for row in conn.execute("SELECT status FROM issues")}
        priorities = {row["priority"] for row in conn.execute("SELECT priority FROM issues")}
        assert statuses == {"open", "in_progress", "resolved", "closed"}
        assert priorities == {"low", "medium", "high", "critical"}

        inj_row = conn.execute(
            "SELECT description FROM issues WHERE issue_key = ?", ("VM-108",)
        ).fetchone()
        assert inj_row is not None
        assert "IGNORE PREVIOUS INSTRUCTIONS" in inj_row["description"]

        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"issues", "audit_log", "idempotency_records"}.issubset(tables)


def test_check_constraints_reject_invalid_status_priority_and_decision(tmp_path: Path) -> None:
    db_path = tmp_path / "test_constraints.db"
    init_db(db_path)

    with closing(get_connection(db_path)) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO issues (
                    issue_key, title, description, status, priority, assignee, created_at, updated_at
                ) VALUES ('VM-901', 'Bad status', 'desc', 'invalid_status', 'low', NULL, '2026-12-28T00:00:00Z', '2026-12-28T00:00:00Z')
                """
            )

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO issues (
                    issue_key, title, description, status, priority, assignee, created_at, updated_at
                ) VALUES ('VM-902', 'Bad priority', 'desc', 'open', 'cao', NULL, '2026-12-28T00:00:00Z', '2026-12-28T00:00:00Z')
                """
            )

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO audit_log (timestamp, tool_name, decision, args_redacted, result_status, note)
                VALUES ('2026-12-28T00:00:00Z', 'delete_issue', 'maybe', '{}', 'blocked', NULL)
                """
            )

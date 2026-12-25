"""SQLite persistence layer for Module 1 (Bug Ticket Triage)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = ROOT_DIR / "vibemedic.db"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def connect_db(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode and foreign keys."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db(db_path: Path = DEFAULT_DB_PATH) -> None:
    """Apply schema.sql idempotently."""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with contextlib.closing(connect_db(db_path)) as conn, conn:
        conn.executescript(schema_sql)


def insert_ticket(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    raw_ticket: str,
    title: str,
    priority: str,
    team: str,
    repro_steps: list[str] | None,
    evidence_quote: str | None,
    extraction_status: str,
    template_id: str,
    template_version: str,
    prompt_sha256: str,
) -> dict[str, Any]:
    """Insert a validated ticket row and return the persisted record."""
    repro_json = json.dumps(repro_steps, ensure_ascii=False) if repro_steps is not None else None
    with contextlib.closing(connect_db(db_path)) as conn, conn:
        cur = conn.execute(
            """
            INSERT INTO tickets (
                raw_ticket, title, priority, team, repro_steps_json,
                evidence_quote, extraction_status, template_id,
                template_version, prompt_sha256
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                raw_ticket,
                title,
                priority,
                team,
                repro_json,
                evidence_quote,
                extraction_status,
                template_id,
                template_version,
                prompt_sha256,
            ),
        )
        row_id = cur.lastrowid
        row = conn.execute("SELECT * FROM tickets WHERE id = ?", (row_id,)).fetchone()
    return _row_to_ticket_dict(row)


def list_tickets(db_path: Path = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    """Return all tickets ordered by id ascending."""
    with contextlib.closing(connect_db(db_path)) as conn, conn:
        rows = conn.execute("SELECT * FROM tickets ORDER BY id ASC").fetchall()
    return [_row_to_ticket_dict(r) for r in rows]


def insert_llm_run(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    ticket_id: int | None,
    template_id: str,
    template_version: str,
    prompt_sha256: str,
    model: str,
    retries: int,
    stop_reason: str,
    latency_ms: int,
    status: str,
    error_message: str | None = None,
) -> int:
    """Record an LLM call audit entry in `llm_runs`."""
    with contextlib.closing(connect_db(db_path)) as conn, conn:
        cur = conn.execute(
            """
            INSERT INTO llm_runs (
                ticket_id, template_id, template_version, prompt_sha256,
                model, retries, stop_reason, latency_ms, status, error_message
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ticket_id,
                template_id,
                template_version,
                prompt_sha256,
                model,
                retries,
                stop_reason,
                latency_ms,
                status,
                error_message,
            ),
        )
        return int(cur.lastrowid)


def list_llm_runs(db_path: Path = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    """Return all LLM audit run records ordered by id ascending."""
    with contextlib.closing(connect_db(db_path)) as conn, conn:
        rows = conn.execute("SELECT * FROM llm_runs ORDER BY id ASC").fetchall()
    return [dict(r) for r in rows]


def _row_to_ticket_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    repro_raw = data.pop("repro_steps_json")
    data["repro_steps"] = json.loads(repro_raw) if repro_raw is not None else None
    return data

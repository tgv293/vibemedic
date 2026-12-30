"""SQLite database helpers for Module 4 (shared vibemedic.db, reuses M3 init_db)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from modules.m3_tool_mcp.db import get_connection as m3_get_connection
from modules.m3_tool_mcp.db import get_db_path as m3_get_db_path
from modules.m3_tool_mcp.db import init_db as m3_init_db

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def get_db_path() -> Path:
    """Return active SQLite path (respecting VIBEMEDIC_DB_PATH)."""
    return m3_get_db_path()


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Open SQLite connection with WAL mode, foreign keys, and Row factory."""
    return m3_get_connection(db_path)


def init_db(db_path: Path | None = None) -> Path:
    """Initialize M3 tables plus M4 agent tables idempotently."""
    target = m3_init_db(db_path)
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with closing(get_connection(target)) as conn:
        conn.executescript(schema_sql)
        conn.commit()
    return target

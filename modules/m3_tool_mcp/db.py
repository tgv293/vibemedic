"""SQLite database helpers for Module 3 (shared vibemedic.db)."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = ROOT_DIR / "vibemedic.db"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def get_db_path() -> Path:
    """Return active SQLite path, respecting VIBEMEDIC_DB_PATH when set."""
    env_path = os.getenv("VIBEMEDIC_DB_PATH", "").strip()
    return Path(env_path) if env_path else DEFAULT_DB_PATH


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Open SQLite connection with WAL mode, foreign keys, and Row factory."""
    target = db_path if db_path is not None else get_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db(db_path: Path | None = None) -> Path:
    """Create Module 3 tables idempotently without touching existing M1 tables."""
    target = db_path if db_path is not None else get_db_path()
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with closing(get_connection(target)) as conn:
        conn.executescript(schema_sql)
        conn.commit()
    return target

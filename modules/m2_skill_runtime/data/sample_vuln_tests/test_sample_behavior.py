"""Behavioral & safety tests for sample_vuln_repo (copied into tempfile during S06 loop)."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent / "sample_vuln_repo"
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

import app
import db_helper


def test_calculate_preserves_literal_behavior() -> None:
    assert app.calculate("[1, 2, 3]") == [1, 2, 3]
    assert app.calculate("{'a': 1}") == {"a": 1}


def test_public_functions_remain_present() -> None:
    assert callable(app.load_cache)
    assert callable(app.ping_host)


def test_get_user_by_name_normal_and_sqli_blocked() -> None:
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
        conn.execute("INSERT INTO users (id, username) VALUES (1, 'alice')")
        conn.commit()

        assert db_helper.get_user_by_name(conn, "alice") == [(1, "alice")]
        # SQL injection payload must return no rows (passes once parameterized).
        assert db_helper.get_user_by_name(conn, "' OR '1'='1") == []
    finally:
        conn.close()

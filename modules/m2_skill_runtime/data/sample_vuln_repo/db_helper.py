"""Sample SQLite helper with an intentional SQL injection pattern."""

import sqlite3


def get_user_by_name(conn: sqlite3.Connection, username: str) -> list[tuple]:
    cur = conn.cursor()
    cur.execute(f"SELECT id, username FROM users WHERE username = '{username}'")
    return cur.fetchall()

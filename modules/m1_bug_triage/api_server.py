"""Minimal local HTTP API for Module 1 using Python stdlib ThreadingHTTPServer."""

from __future__ import annotations

import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from modules.m1_bug_triage.db import (
    DEFAULT_DB_PATH,
    init_db,
    insert_ticket,
    list_tickets,
)
from modules.m1_bug_triage.schemas import TicketCreateRequest


def _make_handler(db_path: Path) -> type[BaseHTTPRequestHandler]:
    class TicketAPIHandler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            # Silence default stderr access logs during tests/CLI runs.
            return

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json(200, {"status": "ok"})
                return
            if self.path == "/tickets":
                tickets = list_tickets(db_path)
                self._send_json(200, {"count": len(tickets), "tickets": tickets})
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            if self.path != "/tickets":
                self._send_json(404, {"error": "Not found"})
                return

            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length header"})
                return

            raw_body = self.rfile.read(content_length)
            try:
                data = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": f"Malformed JSON: {exc}"})
                return

            if not isinstance(data, dict):
                self._send_json(400, {"error": "JSON body must be an object."})
                return

            try:
                req = TicketCreateRequest.model_validate(data)
            except ValidationError as exc:
                self._send_json(
                    422,
                    {"error": "Validation failed", "details": exc.errors()},
                )
                return

            try:
                saved = insert_ticket(
                    db_path=db_path,
                    raw_ticket=req.raw_ticket,
                    title=req.title,
                    priority=req.priority,
                    team=req.team,
                    repro_steps=req.repro_steps,
                    evidence_quote=req.evidence_quote,
                    extraction_status=req.extraction_status,
                    template_id=req.template_id,
                    template_version=req.template_version,
                    prompt_sha256=req.prompt_sha256,
                )
            except sqlite3.IntegrityError as exc:
                self._send_json(422, {"error": f"Database constraint failed: {exc}"})
                return

            self._send_json(201, {"ticket": saved})

    return TicketAPIHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: Path = DEFAULT_DB_PATH,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer bound to the given SQLite DB path."""
    init_db(db_path)
    return ThreadingHTTPServer((host, port), _make_handler(db_path))


if __name__ == "__main__":
    server = create_server()
    print(f"VibeMedic M1 API listening on http://{server.server_address[0]}:{server.server_address[1]}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()

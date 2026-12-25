"""Run the real 6-step P01 flow on 5 smoke tickets (no mocks)."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m1_bug_triage.api_server import create_server
from modules.m1_bug_triage.client_llm import create_gemini_client
from modules.m1_bug_triage.db import DEFAULT_DB_PATH, init_db
from modules.m1_bug_triage.pipeline import run_ticket_pipeline

MODULE_DIR = Path(__file__).resolve().parent.parent
SMOKE_PATH = MODULE_DIR / "data" / "p01_smoke_5.json"
OUTPUT_DIR = MODULE_DIR / "outputs" / "p01"


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    init_db(DEFAULT_DB_PATH)

    smoke_tickets = json.loads(SMOKE_PATH.read_text(encoding="utf-8"))
    client = create_gemini_client()

    server = create_server(host="127.0.0.1", port=0, db_path=DEFAULT_DB_PATH)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        print(f"Local API running at {base_url}")
        print(f"SQLite DB: {DEFAULT_DB_PATH}\n")

        for item in smoke_tickets:
            ticket_key = item["id"]
            raw_text = item["text"]
            result = run_ticket_pipeline(
                raw_text,
                api_base_url=base_url,
                db_path=DEFAULT_DB_PATH,
                client=client,
            )

            output_payload = {
                "smoke_id": ticket_key,
                "category": item["category"],
                "api_status_code": result.api_status_code,
                "db_ticket_id": result.ticket_id,
                "model": result.model,
                "retries": result.retries,
                "stop_reason": result.stop_reason,
                "latency_ms": result.latency_ms,
                "template_id": result.template_id,
                "template_version": result.template_version,
                "prompt_sha256": result.prompt_sha256,
                "ticket": result.ticket,
            }
            out_file = OUTPUT_DIR / f"{ticket_key}.json"
            out_file.write_text(
                json.dumps(output_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            t = result.ticket
            print(
                f"OK {ticket_key} -> id={result.ticket_id} HTTP={result.api_status_code} "
                f"status={t['extraction_status']} priority={t['priority']} team={t['team']} "
                f"retries={result.retries} latency={result.latency_ms}ms"
            )

        with httpx.Client(timeout=10.0, trust_env=False) as http_client:
            verify_resp = http_client.get(f"{base_url}/tickets")
        verify_resp.raise_for_status()
        verify_data = verify_resp.json()
        print(f"\nStep 6 verification GET {base_url}/tickets -> HTTP {verify_resp.status_code}, count={verify_data['count']}")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()

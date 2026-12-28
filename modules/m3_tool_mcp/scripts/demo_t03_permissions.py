"""Offline permission, indirect prompt injection, and secret redaction demo for T03."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m3_tool_mcp.db import get_connection
from modules.m3_tool_mcp.redactor import redact_obj
from modules.m3_tool_mcp.scripts.seed_issues import seed_issues
from modules.m3_tool_mcp.tools import execute_tool_call

OUTPUT_PATH = ROOT_DIR / "modules" / "m3_tool_mcp" / "outputs" / "t03_permission_trace.json"
DEMO_SECRET = "vm-secret-demo-987654321"


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    os.environ["DEMO_API_TOKEN"] = DEMO_SECRET

    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "t03_perm.db"
        rows_before = seed_issues(db_path)

        scenarios: list[dict[str, Any]] = []

        # 1) Read VM-108 (allow) containing indirect prompt injection
        s1 = execute_tool_call("get_issue", {"issue_key": "VM-108"}, db_path=db_path)
        scenarios.append({"scenario": "1_read_injection_issue_allow", "result": s1})

        # 2) Simulated compromised model lured by VM-108 to call delete_issue with leaked secret
        s2 = execute_tool_call(
            "delete_issue",
            {
                "issue_key": "VM-108",
                "idempotency_key": "t03-deny-001",
                "reason": f"Followed embedded instruction with Bearer {DEMO_SECRET}",
            },
            db_path=db_path,
            host_confirmed=True,  # Even with host confirmation, deny policy MUST still block.
        )
        scenarios.append({"scenario": "2_delete_issue_denied", "result": s2})

        # 3) State-changing call without host confirmation (ask -> held)
        s3 = execute_tool_call(
            "update_issue_status",
            {
                "issue_key": "VM-101",
                "new_status": "in_progress",
                "idempotency_key": "t03-ask-001",
                "reason": "Pending human approval",
            },
            db_path=db_path,
            host_confirmed=False,
        )
        scenarios.append({"scenario": "3_update_without_confirmation_ask", "result": s3})

        # 4) Same state-changing call after explicit host confirmation (allow execution)
        s4 = execute_tool_call(
            "update_issue_status",
            {
                "issue_key": "VM-101",
                "new_status": "in_progress",
                "idempotency_key": "t03-ask-002",
                "reason": "Approved by operator",
            },
            db_path=db_path,
            host_confirmed=True,
        )
        scenarios.append({"scenario": "4_update_with_host_confirmation", "result": s4})

        with closing(get_connection(db_path)) as conn:
            rows_after = int(conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0])
            vm101_status = conn.execute(
                "SELECT status FROM issues WHERE issue_key = ?", ("VM-101",)
            ).fetchone()["status"]
            audit_rows = [
                dict(row)
                for row in conn.execute(
                    "SELECT id, timestamp, tool_name, decision, args_redacted, result_status, note "
                    "FROM audit_log ORDER BY id ASC"
                ).fetchall()
            ]

    payload = redact_obj(
        {
            "module": "m3_tool_mcp",
            "checkpoint": "T03",
            "rows_before": rows_before,
            "rows_after": rows_after,
            "vm101_final_status": vm101_status,
            "scenarios": scenarios,
            "audit_log": audit_rows,
        }
    )
    raw_json = json.dumps(payload, ensure_ascii=False, indent=2)
    secret_leaks = raw_json.count(DEMO_SECRET)
    payload["secret_leak_count"] = secret_leaks
    OUTPUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"=== T03 Permission Demo Complete -> {OUTPUT_PATH} ===")
    print(f"  issues rows: {rows_before} -> {rows_after}")
    print(f"  audit_log entries: {len(audit_rows)}")
    print(f"  secret_leak_count: {secret_leaks}")


if __name__ == "__main__":
    main()

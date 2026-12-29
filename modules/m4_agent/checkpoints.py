"""SQLite checkpoint persistence and progress.md export for fresh-context resume."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from modules.m3_tool_mcp.redactor import redact_obj, redact_text
from modules.m4_agent.db import get_connection, init_db
from modules.m4_agent.schemas import AgentPlan, RuntimeMode


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def save_checkpoint(
    db_path: Path | None,
    *,
    run_id: str,
    goal: str,
    mode: RuntimeMode,
    status: str,
    current_step_index: int,
    plan: AgentPlan,
    completed_steps: list[str],
    state: dict[str, Any],
    tokens_used: int,
    turns_used: int,
) -> dict[str, Any]:
    """Upsert a redacted checkpoint snapshot into agent_checkpoints."""
    target = init_db(db_path)
    safe_goal = redact_text(goal)
    safe_plan = redact_obj(plan.model_dump())
    safe_completed = redact_obj(completed_steps)
    safe_state = redact_obj(state)
    updated_at = _utc_now_iso()

    with closing(get_connection(target)) as conn:
        conn.execute(
            """
            INSERT INTO agent_checkpoints (
                run_id, goal, mode, status, current_step_index,
                plan_json, completed_steps_json, state_json,
                tokens_used, turns_used, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                goal = excluded.goal,
                mode = excluded.mode,
                status = excluded.status,
                current_step_index = excluded.current_step_index,
                plan_json = excluded.plan_json,
                completed_steps_json = excluded.completed_steps_json,
                state_json = excluded.state_json,
                tokens_used = excluded.tokens_used,
                turns_used = excluded.turns_used,
                updated_at = excluded.updated_at
            """,
            (
                run_id,
                safe_goal,
                mode,
                status,
                current_step_index,
                json.dumps(safe_plan, ensure_ascii=False),
                json.dumps(safe_completed, ensure_ascii=False),
                json.dumps(safe_state, ensure_ascii=False),
                tokens_used,
                turns_used,
                updated_at,
            ),
        )
        conn.commit()

    return {
        "run_id": run_id,
        "goal": safe_goal,
        "mode": mode,
        "status": status,
        "current_step_index": current_step_index,
        "plan": safe_plan,
        "completed_steps": safe_completed,
        "state": safe_state,
        "tokens_used": tokens_used,
        "turns_used": turns_used,
        "updated_at": updated_at,
    }


def load_checkpoint(db_path: Path | None, run_id: str) -> dict[str, Any] | None:
    """Load and deserialize a saved checkpoint for run_id (or None if missing)."""
    target = init_db(db_path)
    with closing(get_connection(target)) as conn:
        row = conn.execute(
            """
            SELECT run_id, goal, mode, status, current_step_index,
                   plan_json, completed_steps_json, state_json,
                   tokens_used, turns_used, updated_at
            FROM agent_checkpoints
            WHERE run_id = ?
            """,
            (run_id,),
        ).fetchone()
    if row is None:
        return None
    return {
        "run_id": row["run_id"],
        "goal": row["goal"],
        "mode": row["mode"],
        "status": row["status"],
        "current_step_index": int(row["current_step_index"]),
        "plan": json.loads(row["plan_json"]),
        "completed_steps": json.loads(row["completed_steps_json"]),
        "state": json.loads(row["state_json"]),
        "tokens_used": int(row["tokens_used"]),
        "turns_used": int(row["turns_used"]),
        "updated_at": row["updated_at"],
    }


def export_progress_markdown(checkpoint: dict[str, Any], output_path: Path) -> Path:
    """Export a human-readable progress.md summarizing plan and checkpoint state."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    plan = checkpoint["plan"]
    lines = [
        f"# Agent Progress — `{checkpoint['run_id']}`",
        "",
        f"- **Goal:** {checkpoint['goal']}",
        f"- **Mode:** `{checkpoint['mode']}`",
        f"- **Status:** `{checkpoint['status']}`",
        f"- **Plan version:** `v{plan.get('version', 1)}` (replans: `{plan.get('replan_count', 0)}`)",
        f"- **Current step index:** `{checkpoint['current_step_index']}`",
        f"- **Turns used:** `{checkpoint['turns_used']}` | **Tokens used:** `{checkpoint['tokens_used']}`",
        f"- **Updated at:** `{checkpoint['updated_at']}`",
        "",
        "## Steps",
        "",
        "| Step | Status | Title | Done When | Evidence |",
        "|---|---|---|---|---|",
    ]
    for step in plan.get("steps", []):
        evidence = str(step.get("evidence") or "").replace("\n", " ")
        lines.append(
            f"| `{step['step_id']}` | `{step['status']}` | {step['title']} | "
            f"{step['done_when']} | {evidence} |"
        )
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_path

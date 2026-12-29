"""Deterministic code-enforced lifecycle hooks: PreToolUse, PostToolUse, and Stop gate."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from modules.m3_tool_mcp.policy import get_tool_decision
from modules.m3_tool_mcp.redactor import redact_obj
from modules.m4_agent.schemas import AgentPlan, RuntimeMode

WRITE_TOOLS = frozenset({"update_issue_status", "delete_issue", "memory_upsert"})
HARD_DENY_TOOLS = frozenset({"delete_issue", "run_shell", "shell_exec"})
READ_ONLY_AGENT_TOOLS = frozenset({"ast_audit_repo", "memory_search", "read_log_file"})
DESTRUCTIVE_ARG_RE = re.compile(
    r"(\brm\s+-rf\b|\bdrop\s+table\b|\bdel\s+/f\s+/s\b|\bformat\s+c:)",
    flags=re.IGNORECASE,
)

CompletionGateFn = Callable[[AgentPlan, dict[str, Any]], tuple[bool, str]]


def _resolve_decision(tool_name: str) -> str:
    """Resolve effective decision with strict precedence: deny > ask > allow."""
    if tool_name in HARD_DENY_TOOLS:
        return "deny"
    if tool_name in READ_ONLY_AGENT_TOOLS or tool_name == "memory_upsert":
        return "allow"
    return get_tool_decision(tool_name)


def pre_tool_use_hook(
    *,
    tool_name: str,
    raw_args: dict[str, Any] | None,
    mode: RuntimeMode,
    host_confirmed: bool,
) -> dict[str, Any] | None:
    """Block disallowed, destructive, read-only-violating, or unconfirmed calls.

    Returns None when the call may proceed; otherwise returns a ToolResult-shaped error dict.
    """
    args_blob = json.dumps(raw_args or {}, ensure_ascii=False)
    if DESTRUCTIVE_ARG_RE.search(args_blob):
        return redact_obj(
            {
                "is_error": True,
                "tool_name": tool_name,
                "error_code": "PERMISSION_DENIED",
                "message": f"Destructive pattern blocked by PreToolUse hook in '{tool_name}'.",
                "hint": "Remove destructive shell/SQL commands and ask a human operator.",
            }
        )

    decision = _resolve_decision(tool_name)
    # Precedence: deny > ask > allow
    if decision == "deny":
        return redact_obj(
            {
                "is_error": True,
                "tool_name": tool_name,
                "error_code": "PERMISSION_DENIED",
                "message": f"Tool '{tool_name}' is denied by PreToolUse guardrail hook.",
                "hint": "Do not retry denied destructive operations. Escalate to a human operator.",
            }
        )

    if mode == "plan" and tool_name in WRITE_TOOLS:
        return redact_obj(
            {
                "is_error": True,
                "tool_name": tool_name,
                "error_code": "MODE_READ_ONLY_DENIED",
                "message": f"Write tool '{tool_name}' is blocked in read-only 'plan' mode.",
                "hint": "Finish planning in read-only mode before switching to 'execute' mode.",
            }
        )

    if decision == "ask" and not host_confirmed:
        return redact_obj(
            {
                "is_error": True,
                "tool_name": tool_name,
                "error_code": "CONFIRMATION_REQUIRED",
                "message": f"Tool '{tool_name}' requires explicit host/human confirmation.",
                "hint": "Wait for human/host approval before executing this write action.",
            }
        )

    return None


def post_tool_use_hook(result: dict[str, Any]) -> dict[str, Any]:
    """Redact any secret values from tool outputs before they enter agent state or traces."""
    return redact_obj(result)


def default_completion_gate(plan: AgentPlan, _state: dict[str, Any]) -> tuple[bool, str]:
    """Verify deterministically that every plan step is marked done."""
    remaining = [s.step_id for s in plan.steps if s.status != "done"]
    if not remaining:
        return True, "All plan steps completed with recorded evidence."
    return False, f"Incomplete plan steps remaining: {', '.join(remaining)}."


def stop_hook(
    plan: AgentPlan,
    state: dict[str, Any],
    gate_fn: CompletionGateFn | None = None,
) -> tuple[bool, str]:
    """Run deterministic completion gate before allowing natural_finish (AG 07)."""
    checker = gate_fn if gate_fn is not None else default_completion_gate
    return checker(plan, state)

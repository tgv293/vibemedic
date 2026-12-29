"""Agent runtime tool belt (plan=read-only default, execute=with write tools) wrapping M2 & M3."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from modules.m3_tool_mcp.tools import execute_tool_call, get_tool_specs
from modules.m4_agent.memory import (
    MemorySearchInput,
    MemoryUpsertInput,
    memory_search,
    memory_upsert,
)
from modules.m4_agent.schemas import AstAuditRepoInput, RuntimeMode

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
AST_AUDIT_PATH = ROOT_DIR / "skills" / "vibemedic-security-audit" / "scripts" / "ast_audit.py"


def _load_ast_audit_scanner() -> Any:
    spec = importlib.util.spec_from_file_location("m2_ast_audit", AST_AUDIT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load M2 ast_audit.py at {AST_AUDIT_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.scan_repository


_SCAN_REPOSITORY = _load_ast_audit_scanner()


def run_ast_audit_repo(
    raw_args: dict[str, Any] | None,
    *,
    allowed_root: Path = ROOT_DIR,
) -> dict[str, Any]:
    """Wrap M2 read-only ast_audit.scan_repository with strict schema & ToolResult envelope."""
    if not isinstance(raw_args, dict):
        return {
            "is_error": True,
            "tool_name": "ast_audit_repo",
            "error_code": "VALIDATION_ERROR",
            "message": "Tool arguments must be a JSON object.",
            "hint": "Provide {'target_subdir': '<relative path inside repo>'}.",
        }
    try:
        parsed = AstAuditRepoInput.model_validate(raw_args)
    except ValidationError as exc:
        return {
            "is_error": True,
            "tool_name": "ast_audit_repo",
            "error_code": "VALIDATION_ERROR",
            "message": str(exc.errors()[0].get("msg", "Invalid target_subdir.")),
            "hint": "Provide a valid relative subdirectory inside the allowed workspace root.",
        }

    try:
        report = _SCAN_REPOSITORY(allowed_root, Path(parsed.target_subdir))
    except (ValueError, SyntaxError, OSError) as exc:
        return {
            "is_error": True,
            "tool_name": "ast_audit_repo",
            "error_code": "AUDIT_ERROR",
            "message": str(exc),
            "hint": "Ensure target_subdir exists inside the allowed root and has valid Python files.",
        }

    return {
        "is_error": False,
        "tool_name": "ast_audit_repo",
        "data": report,
    }


def get_runtime_tool_specs(mode: RuntimeMode = "plan") -> list[dict[str, Any]]:
    """Return least-privilege tool specs: plan=read-only, execute=+writes."""
    m3_scope = "read_only" if mode == "plan" else "triage"
    specs = list(get_tool_specs(scope=m3_scope))
    specs.append(
        {
            "name": "ast_audit_repo",
            "description": (
                "Run M2 read-only AST static security scan on a Python subdirectory inside the repo."
            ),
            "input_schema": AstAuditRepoInput.model_json_schema(),
        }
    )
    specs.append(
        {
            "name": "memory_search",
            "description": "Search durable long-term memory strictly inside one scope_key.",
            "input_schema": MemorySearchInput.model_json_schema(),
        }
    )
    if mode == "execute":
        specs.append(
            {
                "name": "memory_upsert",
                "description": "Insert or update scoped durable memory (credentials forbidden).",
                "input_schema": MemoryUpsertInput.model_json_schema(),
            }
        )
    return specs


def dispatch_runtime_tool(
    tool_name: str,
    raw_args: dict[str, Any] | None,
    *,
    db_path: Path | None = None,
    host_confirmed: bool = False,
    allowed_root: Path = ROOT_DIR,
) -> dict[str, Any]:
    """Execute M2 ast_audit_repo, M4 memory tools, or an M3 SQLite tool."""
    if tool_name == "ast_audit_repo":
        return run_ast_audit_repo(raw_args, allowed_root=allowed_root)
    if tool_name == "memory_search":
        return memory_search(raw_args, db_path=db_path)
    if tool_name == "memory_upsert":
        return memory_upsert(raw_args, db_path=db_path)
    return execute_tool_call(
        tool_name,
        raw_args,
        db_path=db_path,
        host_confirmed=host_confirmed,
    )

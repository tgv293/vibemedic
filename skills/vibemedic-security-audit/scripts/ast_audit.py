"""Read-only AST security auditor for Python mini-repositories (`vibemedic-security-audit`).

Detects:
  - VM001: eval(...)
  - VM002: exec(...)
  - VM003: pickle.load(...) / pickle.loads(...)
  - VM004: subprocess.*(..., shell=True)
  - VM005: Hardcoded secret string literals assigned to credential-like names
  - VM006: SQL string interpolation (f-string, .format, %) in execute/executemany calls
  - VM007: yaml.load(...) without SafeLoader/CSafeLoader

Fail-closed path checks:
  - Rejects missing targets, non-directories, `..` traversal components,
    and symlinks or resolved paths escaping `--root`.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Any

SECRET_NAME_RE = re.compile(r"(api_?key|secret|token|password|passwd)", flags=re.IGNORECASE)
SQL_KEYWORDS_RE = re.compile(r"\b(select|insert|update|delete|drop)\b", flags=re.IGNORECASE)
SAFE_YAML_LOADERS = frozenset({"SafeLoader", "CSafeLoader"})


def _is_safe_yaml_loader(expr: ast.AST) -> bool:
    if isinstance(expr, ast.Name):
        return expr.id in SAFE_YAML_LOADERS
    if isinstance(expr, ast.Attribute):
        return expr.attr in SAFE_YAML_LOADERS
    return False


def _validate_target_path(root: Path, target: Path) -> Path:
    """Resolve and verify target stays strictly inside root (fail-closed)."""
    if ".." in target.parts:
        raise ValueError(f"Path traversal ('..') is not allowed: {target}")

    resolved_root = root.resolve()
    candidate = target if target.is_absolute() else (resolved_root / target)
    if candidate.is_symlink():
        resolved_candidate = candidate.resolve()
        if not resolved_candidate.is_relative_to(resolved_root):
            raise ValueError(f"Symlink escapes allowed root: {target}")
    else:
        resolved_candidate = candidate.resolve()

    if not resolved_candidate.is_relative_to(resolved_root):
        raise ValueError(f"Target path escapes allowed root: {target}")
    if not resolved_candidate.exists():
        raise ValueError(f"Target path does not exist: {target}")
    if not resolved_candidate.is_dir():
        raise ValueError(f"Target path is not a directory: {target}")
    return resolved_candidate


def _is_dynamic_sql_expr(node: ast.AST) -> bool:
    if isinstance(node, ast.JoinedStr):
        static_parts = " ".join(
            part.value for part in node.values if isinstance(part, ast.Constant) and isinstance(part.value, str)
        )
        return bool(SQL_KEYWORDS_RE.search(static_parts))
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
        and isinstance(node.func.value, ast.Constant)
        and isinstance(node.func.value.value, str)
    ):
        return bool(SQL_KEYWORDS_RE.search(node.func.value.value))
    if (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, (ast.Mod, ast.Add))
        and isinstance(node.left, ast.Constant)
        and isinstance(node.left.value, str)
    ):
        return bool(SQL_KEYWORDS_RE.search(node.left.value))
    return False


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        owner = node.func.value.id if isinstance(node.func.value, ast.Name) else ""
        return f"{owner}.{node.func.attr}" if owner else node.func.attr
    return ""


def _scan_file(py_file: Path, rel_path: str) -> list[dict[str, Any]]:
    source = py_file.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=rel_path)
    findings: list[dict[str, Any]] = []

    def add(rule_id: str, severity: str, lineno: int, message: str) -> None:
        findings.append(
            {
                "rule_id": rule_id,
                "severity": severity,
                "file": rel_path,
                "line": lineno,
                "message": message,
            }
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name == "eval":
                add("VM001", "HIGH", node.lineno, "Use of eval() allows arbitrary expression execution.")
            elif name == "exec":
                add("VM002", "HIGH", node.lineno, "Use of exec() allows arbitrary code execution.")
            elif name in ("pickle.load", "pickle.loads"):
                add("VM003", "HIGH", node.lineno, f"Unsafe deserialization via {name}().")
            elif name.startswith("subprocess.") and any(
                kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True
                for kw in node.keywords
            ):
                add("VM004", "HIGH", node.lineno, f"Shell injection risk in {name}(..., shell=True).")
            elif (
                name.endswith((".execute", ".executemany"))
                and node.args
                and _is_dynamic_sql_expr(node.args[0])
            ):
                add("VM006", "HIGH", node.lineno, "Dynamic SQL string interpolation detected.")
            elif name == "yaml.load":
                loader_kw = next((kw.value for kw in node.keywords if kw.arg == "Loader"), None)
                loader_arg = node.args[1] if len(node.args) >= 2 else None
                loader_expr = loader_kw if loader_kw is not None else loader_arg
                if loader_expr is None or not _is_safe_yaml_loader(loader_expr):
                    add(
                        "VM007",
                        "HIGH",
                        node.lineno,
                        "Unsafe yaml.load() without SafeLoader/CSafeLoader allows arbitrary object construction.",
                    )

        elif (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            and node.value.value.strip()
        ):
            for target in node.targets:
                if isinstance(target, ast.Name) and SECRET_NAME_RE.search(target.id):
                    add(
                        "VM005",
                        "MEDIUM",
                        node.lineno,
                        f"Possible hardcoded secret assigned to '{target.id}'.",
                    )

    return findings


def scan_repository(root: Path, target: Path) -> dict[str, Any]:
    """Run read-only AST security audit on all `.py` files under target."""
    resolved_target = _validate_target_path(root, target)
    resolved_root = root.resolve()

    findings: list[dict[str, Any]] = []
    files_scanned = 0
    for py_file in sorted(resolved_target.rglob("*.py")):
        if py_file.is_symlink() and not py_file.resolve().is_relative_to(resolved_root):
            raise ValueError(f"Symlink file escapes allowed root: {py_file}")
        rel_path = py_file.relative_to(resolved_target).as_posix()
        files_scanned += 1
        findings.extend(_scan_file(py_file, rel_path))

    return {
        "is_error": False,
        "target": target.as_posix(),
        "files_scanned": files_scanned,
        "finding_count": len(findings),
        "findings": findings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only AST security scanner for Python repos.")
    parser.add_argument("--root", required=True, help="Allowed workspace root directory.")
    parser.add_argument("--target", required=True, help="Target repository directory inside root.")
    args = parser.parse_args(argv)

    try:
        report = scan_repository(Path(args.root), Path(args.target))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, SyntaxError, OSError) as exc:
        print(
            json.dumps({"is_error": True, "error": str(exc)}, ensure_ascii=False, indent=2)
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())

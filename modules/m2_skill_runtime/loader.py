"""Spec validator and three-tier loading tracer for Agent Skills (S01, S02)."""

from __future__ import annotations

import json
import math
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
MAX_SKILL_NAME_LEN = 64
MAX_DESCRIPTION_LEN = 1024
MAX_SKILL_MD_LINES = 250


@dataclass(frozen=True)
class SkillValidationResult:
    skill_dir: str
    name: str
    description_length: int
    skill_md_lines: int
    references_max_depth: int
    metadata: dict[str, Any]
    valid: bool
    errors: list[str]


@dataclass(frozen=True)
class TierMetrics:
    tier: str
    source: str
    lines: int
    chars: int
    est_tokens: int


def _estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / 4) if text else 0


def parse_skill_md(skill_md_path: Path) -> tuple[dict[str, Any], str, str]:
    """Return (frontmatter_dict, body_text, raw_frontmatter_text)."""
    content = skill_md_path.read_text(encoding="utf-8")
    if not content.startswith("---\n"):
        raise ValueError("SKILL.md must begin with YAML frontmatter delimited by '---'.")
    parts = content.split("\n---\n", 1)
    if len(parts) != 2:
        raise ValueError("SKILL.md frontmatter closing '---' delimiter not found.")
    raw_fm = parts[0].removeprefix("---\n")
    body = parts[1].strip()
    data = yaml.safe_load(raw_fm)
    if not isinstance(data, dict):
        raise TypeError("SKILL.md YAML frontmatter must parse into a mapping.")
    return data, body, raw_fm


def validate_skill_folder(skill_dir: Path) -> SkillValidationResult:
    """Validate an Agent Skill folder against S01/S02 portability specifications."""
    errors: list[str] = []
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return SkillValidationResult(
            skill_dir=skill_dir.as_posix(),
            name="",
            description_length=0,
            skill_md_lines=0,
            references_max_depth=0,
            metadata={},
            valid=False,
            errors=["Missing required SKILL.md file."],
        )

    full_text = skill_md.read_text(encoding="utf-8")
    line_count = len(full_text.splitlines())
    if line_count >= MAX_SKILL_MD_LINES:
        errors.append(f"SKILL.md has {line_count} lines (must be < {MAX_SKILL_MD_LINES}).")

    try:
        fm, _body, _raw_fm = parse_skill_md(skill_md)
    except (ValueError, TypeError, yaml.YAMLError) as exc:
        return SkillValidationResult(
            skill_dir=skill_dir.as_posix(),
            name="",
            description_length=0,
            skill_md_lines=line_count,
            references_max_depth=0,
            metadata={},
            valid=False,
            errors=[*errors, f"Invalid frontmatter: {exc}"],
        )

    name = str(fm.get("name", "")).strip()
    if not name or len(name) > MAX_SKILL_NAME_LEN or not SKILL_NAME_RE.match(name):
        errors.append(
            f"Invalid skill name {name!r}: must match ^[a-z0-9]+(-[a-z0-9]+)*$ and length 1..{MAX_SKILL_NAME_LEN}."
        )
    if name and name != skill_dir.name:
        errors.append(f"Skill name {name!r} does not match folder name {skill_dir.name!r}.")

    description = fm.get("description", "")
    desc_text = description.strip() if isinstance(description, str) else ""
    if not desc_text or len(desc_text) > MAX_DESCRIPTION_LEN:
        errors.append(
            f"Invalid description length ({len(desc_text)}): must be 1..{MAX_DESCRIPTION_LEN} chars."
        )

    refs_dir = skill_dir / "references"
    max_depth = 0
    if refs_dir.is_dir():
        for entry in refs_dir.rglob("*"):
            rel_parts = entry.relative_to(refs_dir).parts
            depth = len(rel_parts)
            max_depth = max(max_depth, depth)
            if entry.is_dir():
                errors.append(
                    f"references/ must stay one level deep; nested directory found: {entry.relative_to(refs_dir)}"
                )

    return SkillValidationResult(
        skill_dir=skill_dir.as_posix(),
        name=name,
        description_length=len(desc_text),
        skill_md_lines=line_count,
        references_max_depth=max_depth,
        metadata=fm.get("metadata") if isinstance(fm.get("metadata"), dict) else {},
        valid=len(errors) == 0,
        errors=errors,
    )


def trace_three_tier_loading(
    skill_dir: Path,
    *,
    allowed_root: Path,
    target_dir: Path,
) -> dict[str, Any]:
    """Simulate and measure the three-tier Agent Skill loading trace (S02)."""
    skill_md = skill_dir / "SKILL.md"
    fm, body, _raw_fm = parse_skill_md(skill_md)

    # Tier 1: Metadata only (always visible at agent startup)
    tier1_text = json.dumps(
        {
            "name": fm.get("name"),
            "description": fm.get("description"),
            "metadata": fm.get("metadata", {}),
        },
        ensure_ascii=False,
    )

    # Tier 2: Full SKILL.md body (loaded only when the skill activates)
    tier2_text = body

    # Tier 3a: On-demand reference doc (single level under references/)
    ref_path = skill_dir / "references" / "security_rules.md"
    ref_text = ref_path.read_text(encoding="utf-8") if ref_path.is_file() else ""

    # Tier 3b: Script stdout only (source code never enters LLM context)
    script_path = skill_dir / "scripts" / "ast_audit.py"
    proc = subprocess.run(
        [
            sys.executable,
            str(script_path),
            "--root",
            str(allowed_root),
            "--target",
            str(target_dir),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    script_stdout = proc.stdout.strip()

    tiers = [
        TierMetrics(
            tier="tier_1_metadata",
            source="SKILL.md (frontmatter name + description + metadata)",
            lines=len(tier1_text.splitlines()),
            chars=len(tier1_text),
            est_tokens=_estimate_tokens(tier1_text),
        ),
        TierMetrics(
            tier="tier_2_body",
            source="SKILL.md (instructions body)",
            lines=len(tier2_text.splitlines()),
            chars=len(tier2_text),
            est_tokens=_estimate_tokens(tier2_text),
        ),
        TierMetrics(
            tier="tier_3_reference",
            source="references/security_rules.md",
            lines=len(ref_text.splitlines()),
            chars=len(ref_text),
            est_tokens=_estimate_tokens(ref_text),
        ),
        TierMetrics(
            tier="tier_3_script_stdout",
            source="scripts/ast_audit.py (stdout JSON only)",
            lines=len(script_stdout.splitlines()),
            chars=len(script_stdout),
            est_tokens=_estimate_tokens(script_stdout),
        ),
    ]

    total_est_tokens = sum(t.est_tokens for t in tiers)
    script_report = json.loads(script_stdout) if script_stdout else {"is_error": True, "error": proc.stderr}
    return {
        "skill_name": fm.get("name"),
        "tiers": [asdict(t) for t in tiers],
        "total_est_tokens": total_est_tokens,
        "script_exit_code": proc.returncode,
        "script_report": script_report,
    }

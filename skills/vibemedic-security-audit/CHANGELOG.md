# Changelog — `vibemedic-security-audit`

All notable changes to this skill are documented in this file.

## [1.0.0] - 2026-12-25
### Added
- Spec-compliant `SKILL.md` (`name`, `description` ≤ 1,024 chars, `license`, `compatibility`, `metadata.owner`, `metadata.version`, `allowed-tools`).
- Default ordered workflow with decision points and bounded remediation loop (max 3 rounds).
- Read-only static AST scanner `scripts/ast_audit.py` detecting `VM001`–`VM006` with fail-closed path traversal and symlink containment checks.
- On-demand Tier 3 reference `references/security_rules.md` (single level deep) and output template `assets/report-template.md`.

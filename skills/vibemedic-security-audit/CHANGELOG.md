# Changelog — `vibemedic-security-audit`

All notable changes to this skill are documented in this file.

## [1.1.0] - 2026-12-25
### Owner
- `tgv293`

### Added
- Rule `VM007` (`HIGH`) in `scripts/ast_audit.py` and `references/security_rules.md` to detect unsafe `yaml.load(...)` calls missing `SafeLoader`/`CSafeLoader` (zero false positives on `yaml.safe_load`, `yaml.load(..., Loader=yaml.SafeLoader)`, and `Loader=CSafeLoader`).
- Concise Input → Output mini example inside `SKILL.md` (still well under 250 lines).

### Changed
- Bumped `metadata.version` to `"1.1.0"` and added `unsafe yaml.load` trigger terms to `description` (still ≤ 1,024 chars).
- Standardized `exit_reason` values (`findings_detected | clean | max_rounds_reached | no_progress`) in `assets/report-template.md`.

### Deprecation & Rollback Policy
- Version `1.0.0` remains noted for 30 days. If `1.1.0` regresses in trigger or outcome evaluations, revert directly to commit `365a122` (`v1.0.0`).

## [1.0.0] - 2026-12-25
### Added
- Spec-compliant `SKILL.md` (`name`, `description` ≤ 1,024 chars, `license`, `compatibility`, `metadata.owner`, `metadata.version`, `allowed-tools`).
- Default ordered workflow with decision points and bounded remediation loop (max 3 rounds).
- Read-only static AST scanner `scripts/ast_audit.py` detecting `VM001`–`VM006` with fail-closed path traversal and symlink containment checks.
- On-demand Tier 3 reference `references/security_rules.md` (single level deep) and output template `assets/report-template.md`.

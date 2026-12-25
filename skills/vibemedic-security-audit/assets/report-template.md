# Security Audit Report — {{ target }}

- **Skill:** `vibemedic-security-audit` (`v{{ version }}`)
- **Rounds executed:** `{{ rounds }}` / `3`
- **Exit reason:** `{{ exit_reason }}` *(one of: `findings_detected`, `clean`, `max_rounds_reached`, `no_progress`)*
- **Files scanned:** `{{ files_scanned }}`
- **Findings remaining:** `{{ finding_count }}`

## Findings

| Rule ID | Severity | File | Line | Message |
|---|---|---|---|---|
{{ findings_rows }}

## Next Steps

- Address remaining findings (if any) in code, then re-run `scripts/ast_audit.py`.
- Confirm changes pass `uv run ruff check .` and `uv run pytest -v`.

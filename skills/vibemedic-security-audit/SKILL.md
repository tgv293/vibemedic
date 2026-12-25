---
name: vibemedic-security-audit
description: Audits Python mini-repositories for static security and logic defects (eval, exec, pickle deserialization, shell=True subprocess calls, hardcoded secrets, unsafe SQL string interpolation, and unsafe yaml.load without SafeLoader) using read-only AST analysis and produces a structured Markdown report. Use when the user asks to scan, audit, or review Python (.py) source files or a local repository for security vulnerabilities. Do not use for general security theory questions, bug ticket triage, documentation edits, or non-Python codebases.
license: MIT
compatibility: python>=3.12 (stdlib ast, json, pathlib)
metadata:
  owner: tgv293
  version: "1.1.0"
  deprecation_policy: "Minor revisions bump semver; superseded versions remain noted in CHANGELOG.md for 30 days."
allowed-tools: read_file python
---

# VibeMedic Security Audit

Reusable read-only static security audit skill for Python mini-repositories. It combines deterministic AST scanning with a bounded remediation loop so agents report grounded line-level evidence rather than guesses.

## Default Workflow

Copy this checklist and tick each step in order:

- [ ] **1. Validate input scope.** Confirm the user supplied a concrete local directory containing at least one `.py` file. If the path is missing, points outside the allowed workspace, or contains no Python files, pause and ask the user for clarification instead of inventing paths.
- [ ] **2. Run deterministic AST scan.** Execute `scripts/ast_audit.py --root <allowed_root> --target <target_dir>` using the read-only Python runner. Consume only the structured JSON printed to `stdout`; avoid rewriting the scan logic inline.
- [ ] **3. Interpret findings against rules.** Load `references/security_rules.md` only when a finding code needs remediation guidance or severity justification. Cite the exact relative path, line number, and rule ID for every reported defect.
- [ ] **4. Bounded remediation loop (maximum 3 rounds).** When the user also asks to patch findings on a working copy:
  1. Apply minimal, targeted fixes for one round of reported rule IDs.
  2. Re-run `scripts/ast_audit.py` on the updated copy to verify whether the rule count decreases.
  3. Stop immediately when `finding_count == 0`, when the finding set stops shrinking, or when `round == 3`. Report remaining unfixed findings and ask for human review before continuing.
- [ ] **5. Render report.** Fill `assets/report-template.md` using verified JSON output from the latest scan and state clearly the `exit_reason` (`findings_detected`, `clean`, `max_rounds_reached`, or `no_progress`).

## Mini Example (Input → Output)

- **Input:** `"Audit cfg_loader.py containing yaml.load(raw) for security defects."`
- **Output row:** `| VM007 | HIGH | cfg_loader.py | 4 | Unsafe yaml.load() without SafeLoader/CSafeLoader allows arbitrary object construction. |`

## Decision Points

- **Missing or invalid target:** Ask the user for a valid directory path inside the workspace. Do not fabricate findings or file paths.
- **Script error (`is_error: true`):** Retry at most 2 times only after changing the input (for example, correcting a relative path). Never retry destructive actions or repeat identical failing arguments.
- **Non-Python repository or theory question:** Decline activation or hand back cleanly without running scripts.

## Resources (Loaded On Demand)

- `scripts/ast_audit.py` — Read-only AST scanner (low degree of freedom: run as shipped).
- `references/security_rules.md` — Remediation notes and severity mapping for rule IDs `VM001`–`VM007` (read only when needed; one level deep).
- `assets/report-template.md` — Fixed Markdown output layout for audit reports.

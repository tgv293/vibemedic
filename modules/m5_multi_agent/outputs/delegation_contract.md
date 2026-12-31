# Delegation Contracts — Module 5 (`M02`)

- **Topology:** `supervisor` (`integrator=supervisor_integrator`)
- **Bounds:** `MAX_FAN_OUT=3`, `MAX_DELEGATION_DEPTH=1`, `MAX_WORKER_RETRIES=1`
- **Expected token multiple:** `2.2x – 3.0x`

## `security_auditor` (`m5-brief-security-01`, branch `wt-security`)
1. **Goal:** Detect unsafe eval() and pickle.loads() calls cleanly in security_checks.py.
2. **Scope:** `security_checks.py` | **Out of scope:** `ticket_parser.py, report_formatter.py, test_shared_suite.py`
3. **Inputs:** `security_checks.py, test_shared_suite.py`
4. **Tools & Mode:** `read_file, edit_scoped_file, ast_audit` (`scoped_write`)
5. **Output Contract:** WorkerReport JSON (summary <= 600 chars, changed_files, evidence lines with git diff --name-only and targeted test output).
6. **Stop Condition & Budget:** Stop after fixing security_checks.py or exhausting 1 retry / budget. (`max_turns=4`, `max_tokens=2500`, `max_seconds=60`, `max_retries=1`)

## `triage_analyst` (`m5-brief-triage-02`, branch `wt-triage`)
1. **Goal:** Normalize ticket priority values strictly to P0/P1/P2/unknown in ticket_parser.py.
2. **Scope:** `ticket_parser.py` | **Out of scope:** `security_checks.py, report_formatter.py, test_shared_suite.py`
3. **Inputs:** `ticket_parser.py, test_shared_suite.py`
4. **Tools & Mode:** `read_file, edit_scoped_file` (`scoped_write`)
5. **Output Contract:** WorkerReport JSON (summary <= 600 chars, changed_files, evidence lines proving valid and invalid priority normalization).
6. **Stop Condition & Budget:** Stop after fixing ticket_parser.py or exhausting 1 retry / budget. (`max_turns=4`, `max_tokens=2500`, `max_seconds=60`, `max_retries=1`)

## `patch_verifier` (`m5-brief-formatter-03`, branch `wt-formatter`)
1. **Goal:** Include finding count and severity header deterministically in report_formatter.py.
2. **Scope:** `report_formatter.py` | **Out of scope:** `security_checks.py, ticket_parser.py, test_shared_suite.py`
3. **Inputs:** `report_formatter.py, test_shared_suite.py`
4. **Tools & Mode:** `read_file, edit_scoped_file` (`scoped_write`)
5. **Output Contract:** WorkerReport JSON (summary <= 600 chars, changed_files, evidence lines showing formatted summary output).
6. **Stop Condition & Budget:** Stop after fixing report_formatter.py or exhausting 1 retry / budget. (`max_turns=4`, `max_tokens=2500`, `max_seconds=60`, `max_retries=1`)

## Returned Worker Reports

- **`security_auditor`** (`wt-security`, `completed`, `tokens=420`): Added VM003:pickle detection alongside VM001:eval in security_checks.py. | evidence: `git diff --name-only main..wt-security -> ['security_checks.py']; commit 4a81d4e`
- **`triage_analyst`** (`wt-triage`, `completed`, `tokens=420`): Constrained normalize_priority() output to P0/P1/P2/unknown in ticket_parser.py. | evidence: `git diff --name-only main..wt-triage -> ['ticket_parser.py']; commit 8f298a1`
- **`patch_verifier`** (`wt-formatter`, `completed`, `tokens=420`): Added deterministic Findings count header and bullet list in report_formatter.py. | evidence: `git diff --name-only main..wt-formatter -> ['report_formatter.py']; commit 2df8602`

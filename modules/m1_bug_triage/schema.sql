-- VibeMedic Module 1 (Bug Ticket Triage) SQLite Schema
-- Enforces strict integrity rules at the database layer (Defense in Depth).

CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    raw_ticket TEXT NOT NULL,
    title TEXT NOT NULL CHECK (length(trim(title)) > 0 AND length(title) <= 120),
    priority TEXT NOT NULL CHECK (priority IN ('P0', 'P1', 'P2', 'unknown')),
    team TEXT NOT NULL CHECK (team IN ('auth', 'billing', 'ui', 'unknown')),
    repro_steps_json TEXT,
    evidence_quote TEXT,
    extraction_status TEXT NOT NULL CHECK (
        extraction_status IN ('extracted', 'insufficient_evidence', 'cannot_extract')
    ),
    template_id TEXT NOT NULL,
    template_version TEXT NOT NULL,
    prompt_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    CHECK (
        extraction_status = 'extracted'
        OR (priority = 'unknown' AND team = 'unknown' AND repro_steps_json IS NULL)
    )
);

CREATE TABLE IF NOT EXISTS llm_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER REFERENCES tickets(id) ON DELETE SET NULL,
    template_id TEXT NOT NULL,
    template_version TEXT NOT NULL,
    prompt_sha256 TEXT NOT NULL,
    model TEXT NOT NULL,
    retries INTEGER NOT NULL CHECK (retries >= 0 AND retries <= 2),
    stop_reason TEXT NOT NULL,
    latency_ms INTEGER NOT NULL CHECK (latency_ms >= 0),
    status TEXT NOT NULL CHECK (status IN ('ok', 'validation_failed', 'error')),
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Module 4 (Agent) schema extending shared vibemedic.db

CREATE TABLE IF NOT EXISTS agent_checkpoints (
    run_id TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('plan', 'execute')),
    status TEXT NOT NULL,
    current_step_index INTEGER NOT NULL DEFAULT 0,
    plan_json TEXT NOT NULL,
    completed_steps_json TEXT NOT NULL,
    state_json TEXT NOT NULL,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    turns_used INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope_key TEXT NOT NULL,
    memory_key TEXT NOT NULL,
    value_text TEXT NOT NULL,
    source TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(scope_key, memory_key)
);

CREATE TABLE IF NOT EXISTS agent_traces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    turn INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    model_id TEXT,
    prompt_version TEXT,
    tool_name TEXT,
    args_redacted TEXT,
    result_size INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    stop_reason TEXT,
    exit_reason TEXT,
    created_at TEXT NOT NULL
);

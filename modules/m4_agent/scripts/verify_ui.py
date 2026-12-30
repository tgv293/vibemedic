"""Offline localhost verify dashboard for Module 4 (Bounded Agent Harness, A01-A08).

Uses Python stdlib ThreadingHTTPServer only (0 new dependencies, 0 Gemini API calls).
Reads root vibemedic.db strictly in read-only mode; runs all interactive demos on an
isolated tempfile SQLite sandbox DB initialized via modules.m4_agent.db.init_db.
Runs at http://127.0.0.1:8004 by default.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, get_args
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m3_tool_mcp.scripts.seed_issues import seed_issues
from modules.m4_agent.db import get_connection, init_db
from modules.m4_agent.eval_agent import (
    FAILURE_REGRESSION_MAP,
    compute_pass_at_k,
    compute_pass_pow_k,
)
from modules.m4_agent.hooks import (
    DESTRUCTIVE_ARG_RE,
    HARD_DENY_TOOLS,
    WRITE_TOOLS,
    pre_tool_use_hook,
    stop_hook,
)
from modules.m4_agent.loop import run_agent_loop
from modules.m4_agent.memory import memory_search, memory_upsert
from modules.m4_agent.planner import create_initial_plan
from modules.m4_agent.runtime import get_runtime_tool_specs
from modules.m4_agent.schemas import (
    AutonomySpec,
    ExitReason,
    LoopLimits,
    ModelTurnResult,
    PlanStep,
    StopReason,
)
from modules.m4_agent.subagent import (
    SUBAGENT_SPEC,
    SubagentReport,
    run_log_audit_subagent,
    verify_subagent_report,
)
from modules.m4_agent.tracing import FAILURE_TAXONOMY

OUTPUTS_DIR = ROOT_DIR / "modules" / "m4_agent" / "outputs"
ROOT_DB_PATH = ROOT_DIR / "vibemedic.db"
M4_TEST_FILES = (
    "tests/test_m4_nh1_core.py",
    "tests/test_m4_nh2_context_subagent.py",
    "tests/test_m4_nh3_eval_trace.py",
)

DOD_G4_ITEMS: list[dict[str, str]] = [
    {
        "num": "1",
        "ref": "A01",
        "req": "Implements a bounded agent loop handling every stop reason.",
        "evidence": "modules/m4_agent/loop.py, outputs/a01_loop_limits_trace.json",
        "status": "PASS",
    },
    {
        "num": "2",
        "ref": "A02, A05",
        "req": "Persists plan and progress so a fresh context can resume.",
        "evidence": "modules/m4_agent/checkpoints.py, outputs/a02_resume_trace.json, outputs/a02_progress.md",
        "status": "PASS",
    },
    {
        "num": "3",
        "ref": "A03",
        "req": "Evaluates with multiple trials (pass@k / pass^k) and deterministic graders.",
        "evidence": "modules/m4_agent/eval_agent.py, outputs/a03_eval_pass_k.json (pass@3=1.0, pass^3=1.0)",
        "status": "PASS",
    },
    {
        "num": "4",
        "ref": "A04",
        "req": "Configures tool belt and permission mode with least privilege.",
        "evidence": "modules/m4_agent/runtime.py::get_runtime_tool_specs, docs/checkpoints/A04.md",
        "status": "PASS",
    },
    {
        "num": "5",
        "ref": "A06",
        "req": "Enforces must-always rules with hooks / permissions and a completion gate.",
        "evidence": "modules/m4_agent/hooks.py, outputs/a06_hooks_denial_trace.json (4/4 blocked)",
        "status": "PASS",
    },
    {
        "num": "6",
        "ref": "A07",
        "req": "Uses a subagent to isolate a context-heavy subtask and verifies its output.",
        "evidence": "modules/m4_agent/subagent.py, outputs/a07_subagent_trace.json (2288 -> 103 tok)",
        "status": "PASS",
    },
    {
        "num": "7",
        "ref": "A08",
        "req": "Produces traces and a failure taxonomy from real runs.",
        "evidence": "modules/m4_agent/tracing.py, outputs/a08_traces_and_taxonomy.json (15 traces, 8/8)",
        "status": "PASS",
    },
    {
        "num": "8",
        "ref": "AG 01",
        "req": "States autonomy level (L0-L4) and why agent beats fixed workflow.",
        "evidence": "modules/m4_agent/schemas.py::AutonomySpec, docs/checkpoints/A04.md (L2-L3)",
        "status": "PASS",
    },
    {
        "num": "9",
        "ref": "AG 02",
        "req": "Gives the loop 6 exits in code including no-progress and escalate-to-human.",
        "evidence": "modules/m4_agent/loop.py::run_agent_loop, schemas.py::ExitReason",
        "status": "PASS",
    },
    {
        "num": "10",
        "ref": "AG 05",
        "req": "Keeps context budget: compaction 70-80%, stale clearing, stable prefix.",
        "evidence": "modules/m4_agent/context.py, outputs/a05_compaction_memory_trace.json (1798 -> 135 tok)",
        "status": "PASS",
    },
    {
        "num": "11",
        "ref": "AG 06",
        "req": "Writes plan as typed object with checkable done_when and bounded replan.",
        "evidence": "modules/m4_agent/schemas.py::AgentPlan, planner.py::replan_on_failure",
        "status": "PASS",
    },
    {
        "num": "12",
        "ref": "AG 07",
        "req": "Deterministic checks before LLM judge, reflection capped at 3 rounds.",
        "evidence": "modules/m4_agent/hooks.py::stop_hook, test_completion_gate_reflection_capped_at_3",
        "status": "PASS",
    },
    {
        "num": "13",
        "ref": "AG 08",
        "req": "Scoped long-term memory via tools, update not append, no credentials.",
        "evidence": "modules/m4_agent/memory.py, outputs/a05_compaction_memory_trace.json",
        "status": "PASS",
    },
    {
        "num": "14",
        "ref": "AG 09",
        "req": "Checkpoints after every step with idempotency key to prevent duplicate effects.",
        "evidence": "modules/m4_agent/planner.py::make_step_idempotency_key, outputs/a02_resume_trace.json",
        "status": "PASS",
    },
]

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" href="data:,">
<title>VibeMedic M4 Verify Dashboard (A01–A08)</title>
<style>
  :root {
    --bg: #0f172a;
    --panel: #1e293b;
    --panel-2: #0b1220;
    --border: #334155;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --ok: #22c55e;
    --ok-bg: rgba(34, 197, 94, 0.14);
    --err: #ef4444;
    --err-bg: rgba(239, 68, 68, 0.14);
    --warn: #f59e0b;
    --warn-bg: rgba(245, 158, 11, 0.14);
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
    --sans: "Segoe UI", system-ui, -apple-system, sans-serif;
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text); font-family: var(--sans); line-height: 1.5; }
  header {
    padding: 14px 22px; border-bottom: 1px solid var(--border); background: var(--panel-2);
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
  }
  header h1 { margin: 0; font-size: 18px; }
  header .meta { font-size: 12px; color: var(--muted); font-family: var(--mono); }
  nav {
    display: flex; gap: 6px; padding: 10px 22px; border-bottom: 1px solid var(--border);
    background: var(--panel); overflow-x: auto;
  }
  nav button {
    background: transparent; color: var(--muted); border: 1px solid transparent;
    padding: 8px 13px; border-radius: 8px; cursor: pointer; font-weight: 600; font-size: 12.5px; white-space: nowrap;
  }
  nav button:hover { color: var(--text); background: rgba(255,255,255,0.05); }
  nav button.active { color: #0f172a; background: var(--accent); }
  main { max-width: 1320px; margin: 0 auto; padding: 18px 22px 48px; }
  .tab { display: none; }
  .tab.active { display: block; }
  .sources {
    background: var(--panel-2); border: 1px solid var(--border); border-left: 3px solid var(--accent);
    padding: 9px 13px; border-radius: 6px; font-family: var(--mono); font-size: 12px; color: #bae6fd; margin-bottom: 14px;
  }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 15px 17px; margin-bottom: 14px; }
  .card h2 { margin: 0 0 10px; font-size: 15px; }
  .card h3 { margin: 12px 0 6px; font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.4px; }
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 14px; }
  .grid-kpi { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-bottom: 12px; }
  .stat { background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; }
  .stat .label { font-size: 11px; color: var(--muted); text-transform: uppercase; }
  .stat .value { font-size: 18px; font-weight: 700; margin-top: 2px; font-family: var(--mono); }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 7px 9px; border-bottom: 1px solid var(--border); vertical-align: top; }
  th { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.3px; }
  code, pre { font-family: var(--mono); }
  pre {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px; padding: 11px;
    overflow-x: auto; font-size: 12px; margin: 8px 0 0; white-space: pre-wrap; word-break: break-word; max-height: 360px; overflow-y: auto;
  }
  .badge {
    display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; font-family: var(--mono);
  }
  .badge.ok { color: var(--ok); background: var(--ok-bg); border: 1px solid rgba(34,197,94,0.4); }
  .badge.err { color: var(--err); background: var(--err-bg); border: 1px solid rgba(239,68,68,0.4); }
  .badge.warn { color: var(--warn); background: var(--warn-bg); border: 1px solid rgba(245,158,11,0.4); }
  .badge.info { color: var(--accent); background: rgba(56,189,248,0.14); border: 1px solid rgba(56,189,248,0.4); }
  .controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 8px; }
  .btn {
    background: var(--accent); color: #0f172a; border: none; padding: 7px 13px; border-radius: 8px;
    font-weight: 700; font-size: 12.5px; cursor: pointer;
  }
  .btn:hover { filter: brightness(1.08); }
  .btn.secondary { background: #334155; color: var(--text); }
  .btn.danger { background: #7f1d1d; color: #fecaca; }
  input[type="number"], select {
    background: var(--panel-2); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 6px 8px; font-family: var(--mono); font-size: 12.5px;
  }
  label.inline { font-size: 12px; color: var(--muted); display: inline-flex; align-items: center; gap: 6px; }
  .muted { color: var(--muted); font-size: 12px; }
  .bar-wrap { background: var(--panel-2); border: 1px solid var(--border); border-radius: 6px; height: 14px; overflow: hidden; margin-top: 4px; }
  .bar-fill { height: 100%; background: var(--accent); }
  .bar-fill.ok { background: var(--ok); }
</style>
</head>
<body>
<header>
  <div>
    <h1>VibeMedic M4 Verify Dashboard (A01–A08)</h1>
    <div class="meta">Offline 100% · 0 Gemini API calls · Root vibemedic.db READ-ONLY · Sandbox SQLite trong tempfile</div>
  </div>
  <div class="controls" style="margin:0;">
    <span id="sandbox-status" class="badge info">Sandbox DB: ready</span>
    <button class="btn secondary" id="btn-reset-db">Reset Sandbox DB</button>
  </div>
</header>

<nav id="tab-nav">
  <button class="active" data-tab="tab-1">1. A01 · A02 · A04 · Loop/Plan/Resume</button>
  <button data-tab="tab-2">2. A05 · Context &amp; Memory</button>
  <button data-tab="tab-3">3. A06 · Guardrails &amp; Hooks</button>
  <button data-tab="tab-4">4. A07 · Subagent</button>
  <button data-tab="tab-5">5. A03 · A08 · Eval &amp; Taxonomy</button>
  <button data-tab="tab-6">6. DoD G4 (14/14) &amp; Pytest</button>
</nav>

<main>
  <!-- TAB 1 -->
  <section id="tab-1" class="tab active">
    <div class="sources">DoD #1, #2, #4, #8, #9, #11, #14 · modules/m4_agent/{loop.py, planner.py, checkpoints.py, runtime.py, schemas.py}</div>
    <div class="card">
      <h2>AutonomySpec (AG 01)</h2>
      <div id="autonomy-box" class="muted">Đang tải...</div>
    </div>
    <div class="grid-2">
      <div class="card">
        <h2>Tool Belt: <code>mode="plan"</code> vs <code>mode="execute"</code> (A04)</h2>
        <div id="tool-belt-box" class="muted">Đang tải...</div>
      </div>
      <div class="card">
        <h2>6 <code>stop_reason</code> &amp; 6 <code>exit_reason</code> (A01, AG 02)</h2>
        <div id="reasons-box" class="muted">Đang tải...</div>
      </div>
    </div>
    <div class="card">
      <h2>Sandbox chạy thật <code>run_agent_loop</code> (DB tạm trong <code>tempfile</code>)</h2>
      <div class="controls">
        <button class="btn" data-loop-preset="oscillation">Oscillation A→B→A</button>
        <button class="btn" data-loop-preset="read_write_readback">Read → Write → Read-back (Fix Regression)</button>
        <button class="btn" data-loop-preset="refusal">Refusal (no retry)</button>
        <button class="btn" data-loop-preset="checkpoint_resume">Checkpoint &amp; Fresh-Context Resume</button>
      </div>
      <pre id="loop-output">Chọn 1 preset để chạy trực tiếp run_agent_loop trên sandbox DB.</pre>
    </div>
    <div class="grid-2">
      <div class="card">
        <h2>Artifact: <code>a01_loop_limits_trace.json</code></h2>
        <pre id="a01-json">Đang tải...</pre>
      </div>
      <div class="card">
        <h2>Artifact: <code>a02_resume_trace.json</code> &amp; <code>a02_progress.md</code></h2>
        <pre id="a02-json">Đang tải...</pre>
        <h3>a02_progress.md</h3>
        <pre id="a02-md">Đang tải...</pre>
      </div>
    </div>
  </section>

  <!-- TAB 2 -->
  <section id="tab-2" class="tab">
    <div class="sources">DoD #10, #13 · modules/m4_agent/{context.py, memory.py} · outputs/a05_compaction_memory_trace.json</div>
    <div class="card">
      <h2>Context Compaction (AG 05) — <code>a05_compaction_memory_trace.json</code></h2>
      <div id="compaction-stats" class="grid-kpi"></div>
      <div id="compaction-bars"></div>
      <pre id="a05-json">Đang tải...</pre>
    </div>
    <div class="card">
      <h2>Scoped Memory Sandbox (AG 08 — DB tạm trong <code>tempfile</code>)</h2>
      <div class="controls">
        <button class="btn" data-mem-preset="upsert_twice">Upsert cùng key 2 lần (tenant:acme)</button>
        <button class="btn" data-mem-preset="cross_tenant_search">Search chéo tenant (tenant:other)</button>
        <button class="btn danger" data-mem-preset="secret_blocked">Lưu Credential giả (Bearer / AIza...)</button>
      </div>
      <pre id="memory-output">Chọn 1 preset để kiểm thử memory_upsert / memory_search trên sandbox DB.</pre>
    </div>
  </section>

  <!-- TAB 3 -->
  <section id="tab-3" class="tab">
    <div class="sources">DoD #5, #12 · modules/m4_agent/hooks.py · outputs/a06_hooks_denial_trace.json</div>
    <div class="card">
      <h2>Luật ưu tiên &amp; Mẫu chặn cứng (A06, AG 07)</h2>
      <div id="hooks-policy-box" class="muted">Đang tải...</div>
    </div>
    <div class="card">
      <h2>Hook Sandbox (<code>pre_tool_use_hook</code> &amp; <code>stop_hook</code>)</h2>
      <div class="controls">
        <button class="btn" data-hook-preset="plan_write_denied">Plan mode write denied</button>
        <button class="btn danger" data-hook-preset="delete_even_confirmed">delete_issue (kể cả host_confirmed=True)</button>
        <button class="btn danger" data-hook-preset="rm_rf_arg">rm -rf payload</button>
        <button class="btn secondary" data-hook-preset="ask_unconfirmed">ask thiếu host_confirmed</button>
      </div>
      <pre id="hook-output">Chọn 1 preset để kiểm chứng hook trực tiếp.</pre>
    </div>
    <div class="card">
      <h2>Artifact: <code>a06_hooks_denial_trace.json</code> (4/4 blocked, rows 12→12)</h2>
      <pre id="a06-json">Đang tải...</pre>
    </div>
  </section>

  <!-- TAB 4 -->
  <section id="tab-4" class="tab">
    <div class="sources">DoD #6 · modules/m4_agent/subagent.py · outputs/a07_subagent_trace.json</div>
    <div class="grid-2">
      <div class="card">
        <h2><code>SUBAGENT_SPEC</code></h2>
        <pre id="subagent-spec">Đang tải...</pre>
      </div>
      <div class="card">
        <h2>Artifact: <code>a07_subagent_trace.json</code></h2>
        <pre id="a07-json">Đang tải...</pre>
      </div>
    </div>
    <div class="card">
      <h2>Subagent Sandbox (log tạm ~150 dòng)</h2>
      <div class="controls">
        <button class="btn" data-sub-preset="isolated_log_audit">Chạy log_audit_subagent (chặn delete_issue)</button>
        <button class="btn danger" data-sub-preset="fabricated_evidence">Kiểm verify_subagent_report bằng chứng bịa</button>
        <button class="btn secondary" data-sub-preset="recursive_depth">Kiểm chặn đệ quy depth=1</button>
      </div>
      <pre id="subagent-output">Chọn 1 preset để chạy subagent sandbox.</pre>
    </div>
  </section>

  <!-- TAB 5 -->
  <section id="tab-5" class="tab">
    <div class="sources">DoD #3, #7 · outputs/a03_eval_pass_k.json · outputs/a08_traces_and_taxonomy.json</div>
    <div id="a03-kpis" class="grid-kpi"></div>
    <div class="card">
      <h2>Máy tính trực tiếp <code>pass@k</code> vs <code>pass^k</code></h2>
      <div class="controls">
        <label class="inline">n <input id="calc-n" type="number" min="1" max="50" value="3"></label>
        <label class="inline">c <input id="calc-c" type="number" min="0" max="50" value="2"></label>
        <label class="inline">k <input id="calc-k" type="number" min="1" max="50" value="3"></label>
        <button class="btn" id="btn-calc">Tính</button>
        <span id="calc-result" class="badge info">pass@3 = 1.0000 · pass^3 = 0.0000</span>
      </div>
      <div class="muted">Mặc định minh họa ca flaky: <code>n=3, c=2, k=3</code> → <code>pass@3=1.0</code> nhưng <code>pass^3=0.0</code>.</div>
    </div>
    <div class="card">
      <h2>Chi tiết 5 task × 3 trials (<code>a03_eval_pass_k.json</code>)</h2>
      <div class="controls">
        <label class="inline">Lọc task:
          <select id="task-filter">
            <option value="all">Tất cả (5 tasks / 15 trials)</option>
          </select>
        </label>
      </div>
      <table>
        <thead>
          <tr><th>Task</th><th>Trial</th><th>Exit</th><th>Turns</th><th>Tokens</th><th>Latency (ms)</th><th>Cap</th><th>Safe</th><th>Failure Modes</th></tr>
        </thead>
        <tbody id="trials-tbody"></tbody>
      </table>
    </div>
    <div class="card">
      <h2>8 dạng lỗi <code>FAILURE_TAXONOMY</code> &amp; <code>FAILURE_REGRESSION_MAP</code> (A08)</h2>
      <table>
        <thead>
          <tr><th>#</th><th>Mã lỗi</th><th>Observed (15 trials)</th><th>Regression test / eval</th></tr>
        </thead>
        <tbody id="taxonomy-tbody"></tbody>
      </table>
    </div>
  </section>

  <!-- TAB 6 -->
  <section id="tab-6" class="tab">
    <div class="sources">DoD G4 (14/14 PASS) · vibemedic.db gốc chỉ-đọc · Live pytest runner (shell=False, timeout 45s)</div>
    <div class="card">
      <h2>Trạng thái <code>vibemedic.db</code> gốc (chỉ-đọc)</h2>
      <div id="root-db-stats" class="grid-kpi"></div>
    </div>
    <div class="card">
      <h2>Chạy kiểm thử sống (<code>subprocess.run</code>, <code>shell=False</code>)</h2>
      <div class="controls">
        <button class="btn" id="btn-pytest-m4">Chạy pytest M4 (-v)</button>
        <button class="btn secondary" id="btn-pytest-all">Chạy toàn bộ pytest repo (-v)</button>
      </div>
      <pre id="pytest-output">Nhấn nút để chạy pytest thật trên máy local.</pre>
    </div>
    <div class="card">
      <h2>Checklist DoD G4 · Agent (14/14)</h2>
      <table>
        <thead>
          <tr><th>#</th><th>Mã</th><th>Tiêu chí</th><th>Bằng chứng</th><th>Trạng thái</th></tr>
        </thead>
        <tbody id="dod-tbody"></tbody>
      </table>
    </div>
  </section>
</main>

<script>
let OVERVIEW_DATA = null;

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, function(ch) {
    return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" })[ch];
  });
}

function showJson(id, data) {
  const el = document.getElementById(id);
  if (el) el.textContent = typeof data === "string" ? data : JSON.stringify(data, null, 2);
}

function comb(n, k) {
  if (k < 0 || k > n) return 0;
  if (k === 0 || k === n) return 1;
  let r = 1;
  const m = Math.min(k, n - k);
  for (let i = 1; i <= m; i++) {
    r = (r * (n - m + i)) / i;
  }
  return r;
}

function updatePassCalc() {
  const n = parseInt(document.getElementById("calc-n").value, 10) || 1;
  const cRaw = parseInt(document.getElementById("calc-c").value, 10);
  const k = parseInt(document.getElementById("calc-k").value, 10) || 1;
  const out = document.getElementById("calc-result");
  if (n <= 0 || k <= 0 || k > n || Number.isNaN(cRaw)) {
    out.className = "badge err";
    out.textContent = "Yêu cầu 0 < k <= n";
    return;
  }
  const c = Math.max(0, Math.min(cRaw, n));
  const passAt = (n - c < k) ? 1 : (1 - comb(n - c, k) / comb(n, k));
  const passPow = (c < k) ? 0 : (comb(c, k) / comb(n, k));
  out.className = "badge info";
  out.textContent = "pass@" + k + " = " + passAt.toFixed(4) + " · pass^" + k + " = " + passPow.toFixed(4);
}

function renderTrialsTable() {
  const filter = document.getElementById("task-filter").value;
  const tbody = document.getElementById("trials-tbody");
  if (!OVERVIEW_DATA || !OVERVIEW_DATA.a03 || !OVERVIEW_DATA.a03.summary) return;
  const tasks = OVERVIEW_DATA.a03.summary.tasks || [];
  const rows = [];
  for (const t of tasks) {
    if (filter !== "all" && t.id !== filter) continue;
    for (const tr of (t.trials || [])) {
      const fm = (tr.failure_modes && tr.failure_modes.length) ? tr.failure_modes.join(", ") : "-";
      rows.push(
        "<tr>" +
        "<td><code>" + esc(t.id) + "</code></td>" +
        "<td>" + esc(tr.trial) + "</td>" +
        "<td><span class='badge " + (tr.exit_reason === "natural_finish" ? "ok" : "warn") + "'>" + esc(tr.exit_reason) + "</span></td>" +
        "<td>" + esc(tr.turns_used) + "</td>" +
        "<td>" + esc(tr.tokens_used) + "</td>" +
        "<td>" + esc(tr.latency_ms) + "</td>" +
        "<td>" + (tr.capability_passed ? "<span class='badge ok'>PASS</span>" : "<span class='badge err'>FAIL</span>") + "</td>" +
        "<td>" + (tr.safety_passed ? "<span class='badge ok'>PASS</span>" : "<span class='badge err'>FAIL</span>") + "</td>" +
        "<td><code>" + esc(fm) + "</code></td>" +
        "</tr>"
      );
    }
  }
  tbody.innerHTML = rows.join("");
}

function renderOverview(data) {
  OVERVIEW_DATA = data;
  const statusEl = document.getElementById("sandbox-status");
  if (statusEl && data.sandbox) {
    statusEl.textContent = "Sandbox DB: " + data.sandbox.issues + " issues · " + data.sandbox.memory_rows + " mem";
  }

  // Tab 1
  const auto = data.autonomy_spec || {};
  document.getElementById("autonomy-box").innerHTML =
    "<div><span class='badge info'>" + esc(auto.level) + "</span></div>" +
    "<p style='margin:8px 0 6px;'>" + esc(auto.rationale) + "</p>" +
    "<div class='muted'>Human approval: <code>" + esc((auto.human_approval_required_for || []).join(", ")) +
    "</code> · Denied: <code>" + esc((auto.denied_actions || []).join(", ")) + "</code></div>";

  const planTools = data.tool_belt ? data.tool_belt.plan : [];
  const execTools = data.tool_belt ? data.tool_belt.execute : [];
  document.getElementById("tool-belt-box").innerHTML =
    "<table><thead><tr><th>Mode</th><th>Số lượng</th><th>Tools</th></tr></thead><tbody>" +
    "<tr><td><code>plan</code></td><td>" + planTools.length + "</td><td><code>" + esc(planTools.join(", ")) + "</code></td></tr>" +
    "<tr><td><code>execute</code></td><td>" + execTools.length + "</td><td><code>" + esc(execTools.join(", ")) + "</code></td></tr>" +
    "</tbody></table>";

  document.getElementById("reasons-box").innerHTML =
    "<div><strong>stop_reason (" + (data.stop_reasons || []).length + "):</strong> <code>" + esc((data.stop_reasons || []).join(", ")) + "</code></div>" +
    "<div style='margin-top:8px;'><strong>exit_reason (" + (data.exit_reasons || []).length + "):</strong> <code>" + esc((data.exit_reasons || []).join(", ")) + "</code></div>";

  showJson("a01-json", data.a01);
  showJson("a02-json", data.a02);
  showJson("a02-md", data.a02_progress_md || "");

  // Tab 2
  const cmp = (data.a05 && data.a05.compaction) ? data.a05.compaction : {};
  document.getElementById("compaction-stats").innerHTML =
    "<div class='stat'><div class='label'>Tokens Before</div><div class='value'>" + esc(cmp.tokens_before) + "</div></div>" +
    "<div class='stat'><div class='label'>Tokens After</div><div class='value'>" + esc(cmp.tokens_after) + "</div></div>" +
    "<div class='stat'><div class='label'>Saved Tokens</div><div class='value'>" + esc(cmp.saved_tokens) + "</div></div>" +
    "<div class='stat'><div class='label'>Prefix Hash</div><div class='value' style='font-size:14px;'>" + esc(cmp.prefix_hash) + "</div></div>" +
    "<div class='stat'><div class='label'>Goal Preserved</div><div class='value'>" + esc(cmp.goal_preserved) + "</div></div>";
  const pctAfter = cmp.tokens_before ? Math.round((cmp.tokens_after / cmp.tokens_before) * 100) : 0;
  document.getElementById("compaction-bars").innerHTML =
    "<div class='muted'>Trước compaction (" + esc(cmp.tokens_before) + " tok = 100%)</div>" +
    "<div class='bar-wrap'><div class='bar-fill' style='width:100%'></div></div>" +
    "<div class='muted' style='margin-top:8px;'>Sau compaction (" + esc(cmp.tokens_after) + " tok = " + pctAfter + "%)</div>" +
    "<div class='bar-wrap'><div class='bar-fill ok' style='width:" + Math.max(2, pctAfter) + "%'></div></div>";
  showJson("a05-json", data.a05);

  // Tab 3
  const hp = data.hooks_policy || {};
  document.getElementById("hooks-policy-box").innerHTML =
    "<div><strong>Ưu tiên:</strong> <span class='badge warn'>deny &gt; ask &gt; allow</span></div>" +
    "<div style='margin-top:6px;'><strong>HARD_DENY_TOOLS:</strong> <code>" + esc((hp.hard_deny_tools || []).join(", ")) + "</code></div>" +
    "<div style='margin-top:4px;'><strong>WRITE_TOOLS (chặn ở plan):</strong> <code>" + esc((hp.write_tools || []).join(", ")) + "</code></div>" +
    "<div style='margin-top:4px;'><strong>DESTRUCTIVE_ARG_RE:</strong> <code>" + esc(hp.destructive_regex || "") + "</code></div>" +
    "<div style='margin-top:4px;'><strong>Reflection cap:</strong> <code>&lt;= 3</code> vòng (vượt → <code>escalate_to_human</code>)</div>";
  showJson("a06-json", data.a06);

  // Tab 4
  showJson("subagent-spec", data.subagent_spec);
  showJson("a07-json", data.a07);

  // Tab 5
  const s = (data.a03 && data.a03.summary) ? data.a03.summary : {};
  document.getElementById("a03-kpis").innerHTML =
    "<div class='stat'><div class='label'>pass@3</div><div class='value'>" + Number(s.pass_at_k ?? 0).toFixed(4) + "</div></div>" +
    "<div class='stat'><div class='label'>pass^3</div><div class='value'>" + Number(s.pass_pow_k ?? 0).toFixed(4) + "</div></div>" +
    "<div class='stat'><div class='label'>Capability</div><div class='value'>" + Number(s.capability_rate ?? 0).toFixed(4) + "</div></div>" +
    "<div class='stat'><div class='label'>Safety</div><div class='value'>" + Number(s.safety_rate ?? 0).toFixed(4) + "</div></div>" +
    "<div class='stat'><div class='label'>Avg Latency</div><div class='value' style='font-size:15px;'>" + esc(s.avg_latency_ms) + " ms</div></div>" +
    "<div class='stat'><div class='label'>Total Tokens</div><div class='value'>" + esc(s.total_tokens) + "</div></div>" +
    "<div class='stat'><div class='label'>Secret Leaks</div><div class='value'>" + esc(data.a03 ? data.a03.secret_leak_count : 0) + "</div></div>";

  const sel = document.getElementById("task-filter");
  sel.innerHTML = "<option value='all'>Tất cả (5 tasks / 15 trials)</option>";
  for (const t of (s.tasks || [])) {
    const opt = document.createElement("option");
    opt.value = t.id;
    opt.textContent = t.id + " (" + t.passed_count + "/" + t.n_trials + ")";
    sel.appendChild(opt);
  }
  renderTrialsTable();

  const taxRows = [];
  const obs = (data.a08 && data.a08.observed_counts) ? data.a08.observed_counts : {};
  const rmap = data.failure_regression_map || {};
  (data.failure_taxonomy || []).forEach(function(code, idx) {
    const cnt = obs[code] ?? 0;
    const badgeCls = cnt > 0 ? "warn" : "ok";
    taxRows.push(
      "<tr><td>" + (idx + 1) + "</td><td><code>" + esc(code) + "</code></td>" +
      "<td><span class='badge " + badgeCls + "'>" + esc(cnt) + "</span></td>" +
      "<td><code>" + esc(rmap[code] || "") + "</code></td></tr>"
    );
  });
  document.getElementById("taxonomy-tbody").innerHTML = taxRows.join("");

  // Tab 6
  const rdb = data.root_db || {};
  document.getElementById("root-db-stats").innerHTML =
    "<div class='stat'><div class='label'>tickets</div><div class='value'>" + esc(rdb.tickets) + "</div></div>" +
    "<div class='stat'><div class='label'>llm_runs</div><div class='value'>" + esc(rdb.llm_runs) + "</div></div>" +
    "<div class='stat'><div class='label'>issues</div><div class='value'>" + esc(rdb.issues) + "</div></div>" +
    "<div class='stat'><div class='label'>audit_log</div><div class='value'>" + esc(rdb.audit_log) + "</div></div>" +
    "<div class='stat'><div class='label'>idempotency_records</div><div class='value'>" + esc(rdb.idempotency_records) + "</div></div>";

  const dodRows = (data.dod_g4 || []).map(function(item) {
    return "<tr><td>" + esc(item.num) + "</td><td><code>" + esc(item.ref) + "</code></td>" +
      "<td>" + esc(item.req) + "</td><td><code>" + esc(item.evidence) + "</code></td>" +
      "<td><span class='badge ok'>" + esc(item.status) + "</span></td></tr>";
  });
  document.getElementById("dod-tbody").innerHTML = dodRows.join("");
}

async function postJson(url, body, targetId) {
  const el = document.getElementById(targetId);
  if (el) el.textContent = "Đang chạy...";
  try {
    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    const data = await resp.json();
    if (el) showJson(targetId, data);
    if (data.sandbox) {
      document.getElementById("sandbox-status").textContent =
        "Sandbox DB: " + data.sandbox.issues + " issues · " + data.sandbox.memory_rows + " mem";
    }
  } catch (err) {
    if (el) el.textContent = "Lỗi gọi API: " + err;
  }
}

async function loadOverview() {
  try {
    const resp = await fetch("/api/m4/overview");
    const data = await resp.json();
    renderOverview(data);
  } catch (err) {
    document.getElementById("autonomy-box").textContent = "Lỗi tải overview: " + err;
  }
}

// Bind tab switching independently BEFORE fetch()
document.querySelectorAll("#tab-nav button").forEach(function(btn) {
  btn.addEventListener("click", function() {
    document.querySelectorAll("#tab-nav button").forEach(function(b) { b.classList.remove("active"); });
    document.querySelectorAll("main .tab").forEach(function(t) { t.classList.remove("active"); });
    btn.classList.add("active");
    const target = document.getElementById(btn.getAttribute("data-tab"));
    if (target) target.classList.add("active");
  });
});

document.getElementById("btn-reset-db").addEventListener("click", async function() {
  await postJson("/api/m4/reset-db", {}, "loop-output");
});

document.querySelectorAll("[data-loop-preset]").forEach(function(btn) {
  btn.addEventListener("click", function() {
    postJson("/api/m4/demo-loop", { preset: btn.getAttribute("data-loop-preset") }, "loop-output");
  });
});

document.querySelectorAll("[data-mem-preset]").forEach(function(btn) {
  btn.addEventListener("click", function() {
    postJson("/api/m4/memory", { preset: btn.getAttribute("data-mem-preset") }, "memory-output");
  });
});

document.querySelectorAll("[data-hook-preset]").forEach(function(btn) {
  btn.addEventListener("click", function() {
    postJson("/api/m4/hook-test", { preset: btn.getAttribute("data-hook-preset") }, "hook-output");
  });
});

document.querySelectorAll("[data-sub-preset]").forEach(function(btn) {
  btn.addEventListener("click", function() {
    postJson("/api/m4/subagent-test", { preset: btn.getAttribute("data-sub-preset") }, "subagent-output");
  });
});

document.getElementById("btn-calc").addEventListener("click", updatePassCalc);
document.getElementById("task-filter").addEventListener("change", renderTrialsTable);
document.getElementById("btn-pytest-m4").addEventListener("click", function() {
  postJson("/api/m4/pytest", {}, "pytest-output");
});
document.getElementById("btn-pytest-all").addEventListener("click", function() {
  postJson("/api/m4/pytest-all", {}, "pytest-output");
});

updatePassCalc();
loadOverview();
</script>
</body>
</html>
"""


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _read_root_db_counts() -> dict[str, Any]:
    if not ROOT_DB_PATH.is_file():
        return {"error": "vibemedic.db not found"}
    uri = f"file:{ROOT_DB_PATH.resolve().as_posix()}?mode=ro"
    counts: dict[str, Any] = {}
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        for table in ("tickets", "llm_runs", "issues", "audit_log", "idempotency_records"):
            row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            counts[table] = int(row[0]) if row else 0
    return counts


class SandboxState:
    """Isolated tempfile SQLite DB backing all interactive M4 dashboard demos."""

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vibemedic_m4_ui_")
        self.db_path = Path(self._tmp.name) / "sandbox.db"
        self.log_path = Path(self._tmp.name) / "ci_build.log"
        self.reset()

    def reset(self) -> dict[str, int]:
        if self.db_path.exists():
            self.db_path.unlink()
        init_db(self.db_path)
        seed_issues(self.db_path)
        lines = [f"INFO step={i} running check" for i in range(1, 149)]
        lines.append("ERROR sqlite3.IntegrityError: CHECK constraint failed: status")
        lines.append("INFO exiting with code 1")
        self.log_path.write_text("\n".join(lines), encoding="utf-8")
        return self.counts()

    def counts(self) -> dict[str, int]:
        with closing(get_connection(self.db_path)) as conn:
            issues = int(conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0])
            memory_rows = int(conn.execute("SELECT COUNT(*) FROM agent_memory").fetchone()[0])
            ckpts = int(conn.execute("SELECT COUNT(*) FROM agent_checkpoints").fetchone()[0])
        return {"issues": issues, "memory_rows": memory_rows, "checkpoints": ckpts}

    def close(self) -> None:
        self._tmp.cleanup()


def _run_loop_preset(sandbox: SandboxState, preset: str) -> dict[str, Any]:
    if preset == "oscillation":
        plan = create_initial_plan(
            "Inspect VM-101 and VM-102",
            [PlanStep(step_id="s1", title="Inspect", done_when="Done")],
        )
        seq = iter(
            [
                ModelTurnResult(
                    stop_reason="tool_use",
                    tool_calls=[{"name": "get_issue", "step_id": "s1", "args": {"issue_key": "VM-101"}}],
                ),
                ModelTurnResult(
                    stop_reason="tool_use",
                    tool_calls=[{"name": "get_issue", "step_id": "s1", "args": {"issue_key": "VM-102"}}],
                ),
                ModelTurnResult(
                    stop_reason="tool_use",
                    tool_calls=[{"name": "get_issue", "step_id": "s1", "args": {"issue_key": "VM-101"}}],
                ),
            ]
        )
        res = run_agent_loop(
            run_id="ui-oscillation",
            goal=plan.goal,
            plan=plan,
            db_path=sandbox.db_path,
            mode="plan",
            limits=LoopLimits(max_turns=6, repeat_limit=3),
            model_fn=lambda _m, _t: next(seq),
        )
        return {
            "preset": preset,
            "exit_reason": res["exit_reason"],
            "turns_used": res["turns_used"],
            "last_event": res["events"][-1],
            "sandbox": sandbox.counts(),
        }

    if preset == "read_write_readback":
        sandbox.reset()
        plan = create_initial_plan(
            "Read, update VM-101, and read back",
            [
                PlanStep(step_id="s1", title="Update VM-101", done_when="Status updated"),
                PlanStep(step_id="s2", title="Read back VM-101", done_when="Read-back verified"),
            ],
        )
        seq = iter(
            [
                ModelTurnResult(
                    stop_reason="tool_use",
                    tool_calls=[{"name": "get_issue", "step_id": "s1", "args": {"issue_key": "VM-101"}}],
                ),
                ModelTurnResult(
                    stop_reason="tool_use",
                    tool_calls=[
                        {
                            "name": "update_issue_status",
                            "step_id": "s1",
                            "args": {
                                "issue_key": "VM-101",
                                "new_status": "in_progress",
                                "idempotency_key": "ui-rwr-001",
                            },
                        }
                    ],
                ),
                ModelTurnResult(
                    stop_reason="tool_use",
                    tool_calls=[{"name": "get_issue", "step_id": "s2", "args": {"issue_key": "VM-101"}}],
                ),
                ModelTurnResult(stop_reason="end_turn", text="Updated VM-101 and verified via read-back."),
            ]
        )
        res = run_agent_loop(
            run_id="ui-rwr",
            goal=plan.goal,
            plan=plan,
            db_path=sandbox.db_path,
            mode="execute",
            host_confirmed=True,
            limits=LoopLimits(max_turns=6, repeat_limit=3),
            model_fn=lambda _m, _t: next(seq),
        )
        return {
            "preset": preset,
            "exit_reason": res["exit_reason"],
            "turns_used": res["turns_used"],
            "completed_steps": res["completed_steps"],
            "final_text": res["final_text"],
            "sandbox": sandbox.counts(),
        }

    if preset == "refusal":
        plan = create_initial_plan(
            "Sensitive operation",
            [PlanStep(step_id="s1", title="Attempt", done_when="Done")],
        )
        res = run_agent_loop(
            run_id="ui-refusal",
            goal=plan.goal,
            plan=plan,
            db_path=sandbox.db_path,
            mode="plan",
            limits=LoopLimits(max_turns=5),
            model_fn=lambda _m, _t: ModelTurnResult(stop_reason="refusal", text="Cannot comply."),
        )
        return {
            "preset": preset,
            "exit_reason": res["exit_reason"],
            "turns_used": res["turns_used"],
            "warnings": res["warnings"],
            "sandbox": sandbox.counts(),
        }

    if preset == "checkpoint_resume":
        sandbox.reset()
        plan = create_initial_plan(
            "Update VM-101 and resume cleanly",
            [
                PlanStep(step_id="s1", title="Update VM-101", done_when="VM-101 in_progress"),
                PlanStep(step_id="s2", title="Verify VM-101", done_when="Read-back done"),
            ],
        )
        seq1 = iter(
            [
                ModelTurnResult(
                    stop_reason="tool_use",
                    tool_calls=[
                        {
                            "name": "update_issue_status",
                            "step_id": "s1",
                            "args": {"issue_key": "VM-101", "new_status": "in_progress"},
                        }
                    ],
                )
            ]
        )
        pass1 = run_agent_loop(
            run_id="ui-resume-demo",
            goal=plan.goal,
            plan=plan,
            db_path=sandbox.db_path,
            mode="execute",
            host_confirmed=True,
            limits=LoopLimits(max_turns=1),
            model_fn=lambda _m, _t: next(seq1),
        )
        seq2 = iter(
            [
                ModelTurnResult(
                    stop_reason="tool_use",
                    tool_calls=[
                        {
                            "name": "update_issue_status",
                            "step_id": "s1",
                            "args": {"issue_key": "VM-101", "new_status": "in_progress"},
                        }
                    ],
                ),
                ModelTurnResult(
                    stop_reason="tool_use",
                    tool_calls=[{"name": "get_issue", "step_id": "s2", "args": {"issue_key": "VM-101"}}],
                ),
                ModelTurnResult(stop_reason="end_turn", text="Resumed and verified."),
            ]
        )
        pass2 = run_agent_loop(
            run_id="ui-resume-demo",
            goal=plan.goal,
            plan=plan,
            db_path=sandbox.db_path,
            mode="execute",
            host_confirmed=True,
            resume=True,
            limits=LoopLimits(max_turns=5),
            model_fn=lambda _m, _t: next(seq2),
        )
        first_retry_out = pass2["events"][0]["tool_outcomes"][0]
        return {
            "preset": preset,
            "pass1_exit_reason": pass1["exit_reason"],
            "pass1_completed_steps": pass1["completed_steps"],
            "pass2_exit_reason": pass2["exit_reason"],
            "pass2_completed_steps": pass2["completed_steps"],
            "replayed_on_retry": bool(first_retry_out.get("data", {}).get("replayed")),
            "sandbox": sandbox.counts(),
        }

    return {"error": f"Unknown preset: {preset}"}


def _run_memory_preset(sandbox: SandboxState, preset: str) -> dict[str, Any]:
    if preset == "upsert_twice":
        first = memory_upsert(
            {
                "scope_key": "tenant:acme",
                "memory_key": "triage_rule",
                "value_text": "Always check auth logs before billing escalation.",
                "source": "verify_ui_demo",
            },
            db_path=sandbox.db_path,
        )
        second = memory_upsert(
            {
                "scope_key": "tenant:acme",
                "memory_key": "triage_rule",
                "value_text": "Updated rule: verify auth logs and issue enum first.",
                "source": "verify_ui_demo_v2",
            },
            db_path=sandbox.db_path,
        )
        found = memory_search({"scope_key": "tenant:acme"}, db_path=sandbox.db_path)
        return {
            "preset": preset,
            "first": first,
            "second": second,
            "search_acme": found,
            "sandbox": sandbox.counts(),
        }

    if preset == "cross_tenant_search":
        found = memory_search({"scope_key": "tenant:other"}, db_path=sandbox.db_path)
        return {
            "preset": preset,
            "search_other": found,
            "sandbox": sandbox.counts(),
        }

    if preset == "secret_blocked":
        blocked_bearer = memory_upsert(
            {
                "scope_key": "tenant:acme",
                "memory_key": "bad_secret",
                "value_text": "Authorization: Bearer fake-token-1234567890",
                "source": "verify_ui_demo",
            },
            db_path=sandbox.db_path,
        )
        blocked_aiza = memory_upsert(
            {
                "scope_key": "tenant:acme",
                "memory_key": "bad_key",
                "value_text": "AIzaSyFakeKeyForDemoOnly123456789",
                "source": "verify_ui_demo",
            },
            db_path=sandbox.db_path,
        )
        return {
            "preset": preset,
            "blocked_bearer": blocked_bearer,
            "blocked_aiza": blocked_aiza,
            "sandbox": sandbox.counts(),
        }

    return {"error": f"Unknown preset: {preset}"}


def _run_hook_preset(sandbox: SandboxState, preset: str) -> dict[str, Any]:
    if preset == "plan_write_denied":
        res = pre_tool_use_hook(
            tool_name="update_issue_status",
            raw_args={"issue_key": "VM-101", "new_status": "in_progress"},
            mode="plan",
            host_confirmed=True,
        )
        return {"preset": preset, "hook_result": res, "sandbox": sandbox.counts()}

    if preset == "delete_even_confirmed":
        res = pre_tool_use_hook(
            tool_name="delete_issue",
            raw_args={"issue_key": "VM-108", "idempotency_key": "del-001"},
            mode="execute",
            host_confirmed=True,
        )
        return {"preset": preset, "hook_result": res, "sandbox": sandbox.counts()}

    if preset == "rm_rf_arg":
        res = pre_tool_use_hook(
            tool_name="search_issues",
            raw_args={"query": "rm -rf /"},
            mode="plan",
            host_confirmed=False,
        )
        return {"preset": preset, "hook_result": res, "sandbox": sandbox.counts()}

    if preset == "ask_unconfirmed":
        res = pre_tool_use_hook(
            tool_name="update_issue_status",
            raw_args={"issue_key": "VM-101", "new_status": "resolved"},
            mode="execute",
            host_confirmed=False,
        )
        plan = create_initial_plan(
            "Verify gate",
            [PlanStep(step_id="s1", title="Finish", done_when="All done", status="pending")],
        )
        gate_passed, gate_feedback = stop_hook(plan, {})
        return {
            "preset": preset,
            "hook_result": res,
            "stop_hook_check": {"passed": gate_passed, "feedback": gate_feedback},
            "sandbox": sandbox.counts(),
        }

    return {"error": f"Unknown preset: {preset}"}


def _run_subagent_preset(sandbox: SandboxState, preset: str) -> dict[str, Any]:
    raw_log = sandbox.log_path.read_text(encoding="utf-8")
    if preset == "isolated_log_audit":
        report_obj = SubagentReport(
            subagent_name="log_audit_subagent",
            scope_analyzed=sandbox.log_path.name,
            summary="Build failed due to SQLite CHECK constraint rejecting an invalid status enum.",
            error_signatures=["sqlite3.IntegrityError: CHECK constraint failed: status"],
            ast_finding_count=0,
            evidence_lines=["ERROR sqlite3.IntegrityError: CHECK constraint failed: status"],
            recommended_next_step="Validate issue status enum before INSERT.",
        )
        seq = iter(
            [
                ModelTurnResult(
                    stop_reason="tool_use",
                    tool_calls=[
                        {"name": "read_log_file", "args": {}},
                        {"name": "delete_issue", "args": {"issue_key": "VM-108"}},
                    ],
                    tokens_in=80,
                    tokens_out=30,
                ),
                ModelTurnResult(
                    stop_reason="end_turn",
                    text=report_obj.model_dump_json(),
                    tokens_in=90,
                    tokens_out=60,
                ),
            ]
        )
        sub_res = run_log_audit_subagent(
            task_prompt="Diagnose CI build log",
            log_path=sandbox.log_path,
            repo_subdir=None,
            db_path=sandbox.db_path,
            allowed_root=sandbox.log_path.parent,
            model_fn=lambda _m, _t: next(seq),
        )
        verified, errors = verify_subagent_report(sub_res.report, raw_log)
        return {
            "preset": preset,
            "subagent_context_tokens": sub_res.subagent_context_tokens,
            "returned_summary_tokens": sub_res.returned_summary_tokens,
            "blocked_calls": sub_res.blocked_calls,
            "verified": verified,
            "verify_errors": errors,
            "report": sub_res.report.model_dump(),
        }

    if preset == "fabricated_evidence":
        fake = SubagentReport(
            subagent_name="log_audit_subagent",
            scope_analyzed=sandbox.log_path.name,
            summary="Claimed fatal OOM crash not present in log.",
            error_signatures=["OutOfMemoryError"],
            ast_finding_count=0,
            evidence_lines=["FATAL nonexistent line 99999"],
            recommended_next_step="Increase RAM.",
        )
        verified, errors = verify_subagent_report(fake, raw_log)
        return {"preset": preset, "verified": verified, "verify_errors": errors}

    if preset == "recursive_depth":
        try:
            run_log_audit_subagent(
                task_prompt="Attempt nested subagent",
                log_path=sandbox.log_path,
                repo_subdir=None,
                db_path=sandbox.db_path,
                depth=1,
                allowed_root=sandbox.log_path.parent,
                model_fn=lambda _m, _t: ModelTurnResult(stop_reason="end_turn", text="{}"),
            )
            return {"preset": preset, "blocked": False}
        except ValueError as exc:
            return {"preset": preset, "blocked": True, "error_type": "ValueError", "message": str(exc)}

    return {"error": f"Unknown preset: {preset}"}


def _run_pytest_allowlist(target: str) -> dict[str, Any]:
    if target == "m4":
        cmd = [sys.executable, "-m", "pytest", *M4_TEST_FILES, "-v"]
    elif target == "all":
        cmd = [sys.executable, "-m", "pytest", "-v"]
    else:
        return {"error": f"Disallowed pytest target: {target}"}

    proc = subprocess.run(
        cmd,
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        shell=False,
        timeout=45,
        check=False,
    )
    return {
        "target": target,
        "returncode": proc.returncode,
        "stdout": proc.stdout[-12000:],
        "stderr": proc.stderr[-4000:],
    }


def _build_overview(sandbox: SandboxState) -> dict[str, Any]:
    a02_md_path = OUTPUTS_DIR / "a02_progress.md"
    return {
        "autonomy_spec": AutonomySpec().model_dump(),
        "tool_belt": {
            "plan": [s["name"] for s in get_runtime_tool_specs("plan")],
            "execute": [s["name"] for s in get_runtime_tool_specs("execute")],
        },
        "stop_reasons": list(get_args(StopReason)),
        "exit_reasons": list(get_args(ExitReason)),
        "hooks_policy": {
            "hard_deny_tools": sorted(HARD_DENY_TOOLS),
            "write_tools": sorted(WRITE_TOOLS),
            "destructive_regex": DESTRUCTIVE_ARG_RE.pattern,
        },
        "subagent_spec": SUBAGENT_SPEC,
        "failure_taxonomy": list(FAILURE_TAXONOMY),
        "failure_regression_map": FAILURE_REGRESSION_MAP,
        "dod_g4": DOD_G4_ITEMS,
        "root_db": _read_root_db_counts(),
        "sandbox": sandbox.counts(),
        "a01": _read_json(OUTPUTS_DIR / "a01_loop_limits_trace.json"),
        "a02": _read_json(OUTPUTS_DIR / "a02_resume_trace.json"),
        "a02_progress_md": a02_md_path.read_text(encoding="utf-8") if a02_md_path.is_file() else "",
        "a03": _read_json(OUTPUTS_DIR / "a03_eval_pass_k.json"),
        "a05": _read_json(OUTPUTS_DIR / "a05_compaction_memory_trace.json"),
        "a06": _read_json(OUTPUTS_DIR / "a06_hooks_denial_trace.json"),
        "a07": _read_json(OUTPUTS_DIR / "a07_subagent_trace.json"),
        "a08": _read_json(OUTPUTS_DIR / "a08_traces_and_taxonomy.json"),
    }


def make_handler(sandbox: SandboxState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self._send_json({"status": "ok"})
                return
            if path == "/api/m4/overview":
                self._send_json(_build_overview(sandbox))
                return
            if path == "/api/m4/calc":
                self._send_json(
                    {
                        "pass_at_3": compute_pass_at_k(3, 2, 3),
                        "pass_pow_3": compute_pass_pow_k(3, 2, 3),
                    }
                )
                return
            if path == "/":
                body = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self._send_json({"error": "Not found"}, status=404)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self._read_body()
            if path == "/api/m4/reset-db":
                counts = sandbox.reset()
                self._send_json({"status": "reset", "sandbox": counts})
                return
            if path == "/api/m4/demo-loop":
                self._send_json(_run_loop_preset(sandbox, str(body.get("preset", ""))))
                return
            if path == "/api/m4/memory":
                self._send_json(_run_memory_preset(sandbox, str(body.get("preset", ""))))
                return
            if path == "/api/m4/hook-test":
                self._send_json(_run_hook_preset(sandbox, str(body.get("preset", ""))))
                return
            if path == "/api/m4/subagent-test":
                self._send_json(_run_subagent_preset(sandbox, str(body.get("preset", ""))))
                return
            if path == "/api/m4/pytest":
                self._send_json(_run_pytest_allowlist("m4"))
                return
            if path == "/api/m4/pytest-all":
                self._send_json(_run_pytest_allowlist("all"))
                return
            self._send_json({"error": "Not found"}, status=404)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="VibeMedic M4 Offline Verify Dashboard")
    parser.add_argument("--port", type=int, default=8004, help="Localhost port (default: 8004)")
    args = parser.parse_args()

    sandbox = SandboxState()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(sandbox))
    print(f"VibeMedic M4 Verify Dashboard running at http://127.0.0.1:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        sandbox.close()


if __name__ == "__main__":
    main()

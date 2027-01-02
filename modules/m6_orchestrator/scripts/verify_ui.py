"""Offline localhost verify dashboard for Module 6 (Orchestrator, O01-O03, AG 11/AG 12).

Uses Python stdlib ThreadingHTTPServer only (0 new dependencies, 0 Gemini API calls).
Reads root vibemedic.db strictly in read-only mode; runs all interactive demos on
isolated temporary directories. Runs at http://127.0.0.1:8006 by default.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m6_orchestrator.budgets import BudgetTracker, GlobalBudget
from modules.m6_orchestrator.evaluator import run_evaluator_optimizer_loop
from modules.m6_orchestrator.orchestrator import OrchestratorRunner, WorkerTask
from modules.m6_orchestrator.resilience import (
    CircuitBreaker,
    IdempotentLedger,
    PermanentServiceError,
    TransientServiceError,
    call_with_resilience,
)
from modules.m6_orchestrator.router import IncidentCase

OUTPUTS_DIR = ROOT_DIR / "modules" / "m6_orchestrator" / "outputs"
ROOT_DB_PATH = ROOT_DIR / "vibemedic.db"
M6_TEST_FILES = (
    "tests/test_m6_nh1_resilience_orchestrator.py",
    "tests/test_m6_nh2_eval_aggregator.py",
)

DOD_G6_ITEMS: list[dict[str, str]] = [
    {
        "num": "1",
        "ref": "O01",
        "req": "Chooses routing vs orchestrator-workers with a written justification (O01).",
        "evidence": "eval_o01.py, outputs/o01_routing_vs_orchestrator_eval.json (0.6167 -> 1.0000)",
        "status": "PASS",
    },
    {
        "num": "2",
        "ref": "O02",
        "req": "Configures time, step, token, cost and concurrency budgets with fallbacks (O02).",
        "evidence": "budgets.py, resilience.py, outputs/o02_fault_injection_trace.json",
        "status": "PASS",
    },
    {
        "num": "3",
        "ref": "O03",
        "req": "Implements a rubric-based evaluator with a bounded revision loop (O03).",
        "evidence": "aggregator.py, evaluator.py, outputs/o03_evaluator_revision_trace.json (0.35 -> 1.00)",
        "status": "PASS",
    },
    {
        "num": "4",
        "ref": "DoD #4",
        "req": "Demonstrates graceful degradation when a worker fails.",
        "evidence": "orchestrator.py, outputs/o02_fault_injection_trace.json (status=partial)",
        "status": "PASS",
    },
    {
        "num": "5",
        "ref": "AG 11",
        "req": "Bounds fan-out with concurrency cap, per-worker timeout, step cap, compact summaries, failed subtasks named.",
        "evidence": "orchestrator.py::CompactWorkerResult, docs/checkpoints/O01.md",
        "status": "PASS",
    },
    {
        "num": "6",
        "ref": "AG 12",
        "req": "Calibrates evaluator against 30-50 ratings, separate prompt, ships best draft not last.",
        "evidence": "outputs/o03_calibration_report.json (n=40, kappa=1.0), test_evaluator_optimizer_ships_best_draft_not_last",
        "status": "PASS",
    },
]

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" href="data:,">
<title>VibeMedic M6 Verify Dashboard (Orchestrator)</title>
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
  select {
    background: var(--panel-2); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 6px 8px; font-family: var(--mono); font-size: 12.5px;
  }
  .muted { color: var(--muted); font-size: 12.5px; }
  .note-box {
    background: var(--panel-2); border: 1px solid var(--border); border-left: 3px solid var(--accent);
    padding: 10px 13px; border-radius: 6px; font-size: 13px; margin-top: 10px;
  }
</style>
</head>
<body>
<header>
  <div>
    <h1>VibeMedic M6 Verify Dashboard (Orchestrator)</h1>
    <div class="meta">Offline 100% · 0 Gemini API calls · Root vibemedic.db READ-ONLY · Temp SQLite ledger</div>
  </div>
  <span id="status-badge" class="badge ok">Ready</span>
</header>

<nav id="tab-nav">
  <button class="active" data-tab="tab-1">1. O01 · Routing vs Orchestrator (AG 11)</button>
  <button data-tab="tab-2">2. O02 · Budgets &amp; Fault Injection</button>
  <button data-tab="tab-3">3. O03 · Aggregator &amp; Evaluator</button>
  <button data-tab="tab-4">4. AG 12 · Calibration (40 mẫu)</button>
  <button data-tab="tab-5">5. DoD G6 (6/6) &amp; Pytest</button>
</nav>

<main>
  <!-- TAB 1 -->
  <section id="tab-1" class="tab active">
    <div class="sources">DoD #1, #5 · outputs/o01_routing_vs_orchestrator_eval.json · router.py · orchestrator.py</div>
    <div id="o01-kpis" class="grid-kpi"></div>
    <div class="card">
      <h2>So sánh 8 sự cố: Single-Step Router vs Orchestrator-Workers (cùng <code>GlobalBudget</code>)</h2>
      <table>
        <thead><tr><th>ID</th><th>Group</th><th>Router Acc</th><th>Router Tokens</th><th>Orch Status</th><th>Orch Acc</th><th>Orch Tokens</th></tr></thead>
        <tbody id="o01-tbody"></tbody>
      </table>
      <div class="note-box" id="o01-justification">Đang tải...</div>
    </div>
  </section>

  <!-- TAB 2 -->
  <section id="tab-2" class="tab">
    <div class="sources">DoD #2, #4 · budgets.py · resilience.py · outputs/o02_fault_injection_trace.json</div>
    <div class="card">
      <h2>5 chiều <code>GlobalBudget</code> + <code>max_retry_ratio = 0.20</code></h2>
      <div id="budget-box" class="muted">Đang tải...</div>
    </div>
    <div class="card">
      <h2>Chạy trực tiếp 3 ca Fault Injection (Offline, mô phỏng)</h2>
      <div class="controls">
        <button class="btn" id="btn-run-fi">Chạy live 3 ca Fault Injection (Offline)</button>
      </div>
      <pre id="fi-live-out">Nhấn nút để chạy 3 ca tiêm lỗi (429 retry, 400 fail-fast + CB open, timeout -> partial).</pre>
    </div>
    <div class="card">
      <h2>Trace đã lưu: <code>o02_fault_injection_trace.json</code></h2>
      <pre id="o02-json">Đang tải...</pre>
    </div>
  </section>

  <!-- TAB 3 -->
  <section id="tab-3" class="tab">
    <div class="sources">DoD #3, #6 · aggregator.py · evaluator.py · outputs/o03_evaluator_revision_trace.json</div>
    <div class="card">
      <h2>Ví dụ chạy thật trước &amp; sau sửa (<code>o03_evaluator_revision_trace.json</code>)</h2>
      <div id="o03-history" class="grid-2"></div>
    </div>
    <div class="card">
      <h2>Kiểm chứng trực tiếp <code>Best-Draft != Last</code> (AG 12)</h2>
      <div class="controls">
        <button class="btn" id="btn-run-best">Chạy live test Best-Draft != Last</button>
      </div>
      <pre id="best-out">Nhấn nút để chứng minh vòng lặp chọn draft_v1 (0.80) khi draft_v2 tụt điểm.</pre>
    </div>
  </section>

  <!-- TAB 4 -->
  <section id="tab-4" class="tab">
    <div class="sources">AG 12 · outputs/o03_calibration_report.json (40 mẫu tổng hợp)</div>
    <div id="cal-kpis" class="grid-kpi"></div>
    <div class="card">
      <h2>Danh sách 40 mẫu hiệu chuẩn</h2>
      <div class="controls">
        <label class="muted">Lọc verdict:
          <select id="cal-filter">
            <option value="all">Tất cả (40)</option>
            <option value="pass">pass (20)</option>
            <option value="revise">revise (20)</option>
          </select>
        </label>
      </div>
      <table>
        <thead><tr><th>ID</th><th>Category</th><th>Human</th><th>Evaluator</th><th>Match</th><th>Score</th></tr></thead>
        <tbody id="cal-tbody"></tbody>
      </table>
    </div>
  </section>

  <!-- TAB 5 -->
  <section id="tab-5" class="tab">
    <div class="sources">DoD G6 (6/6 PASS) · vibemedic.db gốc chỉ-đọc (mode=ro) · Live pytest (shell=False, timeout 45s)</div>
    <div class="card">
      <h2>Trạng thái <code>vibemedic.db</code> gốc (chỉ-đọc)</h2>
      <div id="root-db-stats" class="grid-kpi"></div>
    </div>
    <div class="card">
      <h2>Chạy kiểm thử sống (<code>shell=False</code>)</h2>
      <div class="controls">
        <button class="btn" id="btn-pytest-m6">Chạy pytest M6 (-v)</button>
        <button class="btn secondary" id="btn-pytest-all">Chạy toàn bộ pytest repo (-v)</button>
      </div>
      <pre id="pytest-out">Nhấn nút để chạy pytest thật trên máy local.</pre>
    </div>
    <div class="card">
      <h2>Checklist DoD G6 · Orchestrator (6/6)</h2>
      <table>
        <thead><tr><th>#</th><th>Mã</th><th>Tiêu chí</th><th>Bằng chứng</th><th>Trạng thái</th></tr></thead>
        <tbody id="dod-tbody"></tbody>
      </table>
    </div>
  </section>
</main>

<script>
let CAL_ITEMS = [];

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, function(ch) {
    return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" })[ch];
  });
}

function showJson(id, data) {
  const el = document.getElementById(id);
  if (el) el.textContent = typeof data === "string" ? data : JSON.stringify(data, null, 2);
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
    showJson(targetId, data);
  } catch (err) {
    if (el) el.textContent = "Lỗi gọi API: " + err;
  }
}

function renderCalTable() {
  const filter = document.getElementById("cal-filter").value;
  const rows = CAL_ITEMS.filter(function(r) { return filter === "all" || r.human_verdict === filter; });
  document.getElementById("cal-tbody").innerHTML = rows.map(function(r) {
    return "<tr><td><code>" + esc(r.id) + "</code></td><td>" + esc(r.category) + "</td>" +
      "<td><span class='badge " + (r.human_verdict === "pass" ? "ok" : "warn") + "'>" + esc(r.human_verdict) + "</span></td>" +
      "<td><span class='badge " + (r.evaluator_verdict === "pass" ? "ok" : "warn") + "'>" + esc(r.evaluator_verdict) + "</span></td>" +
      "<td><span class='badge " + (r.match ? "ok" : "err") + "'>" + esc(r.match) + "</span></td>" +
      "<td>" + Number(r.weighted_score ?? 0).toFixed(4) + "</td></tr>";
  }).join("");
}

function renderData(d) {
  // Tab 1
  const o01 = d.o01 || {};
  const ov = o01.overall || {};
  const bg = o01.by_group || {};
  document.getElementById("o01-kpis").innerHTML =
    "<div class='stat'><div class='label'>Router Overall Acc</div><div class='value'>" + Number((ov.router || {}).avg_accuracy ?? 0).toFixed(4) + "</div></div>" +
    "<div class='stat'><div class='label'>Orch Overall Acc</div><div class='value' style='color:var(--ok)'>" + Number((ov.orchestrator || {}).avg_accuracy ?? 0).toFixed(4) + "</div></div>" +
    "<div class='stat'><div class='label'>Single (Router / Orch)</div><div class='value' style='font-size:15px;'>" + Number(((bg.single_subsystem || {}).router || {}).avg_accuracy ?? 0).toFixed(2) + " / " + Number(((bg.single_subsystem || {}).orchestrator || {}).avg_accuracy ?? 0).toFixed(2) + "</div></div>" +
    "<div class='stat'><div class='label'>Multi (Router / Orch)</div><div class='value' style='font-size:15px;color:var(--ok)'>" + Number(((bg.multi_subsystem || {}).router || {}).avg_accuracy ?? 0).toFixed(2) + " / " + Number(((bg.multi_subsystem || {}).orchestrator || {}).avg_accuracy ?? 0).toFixed(2) + "</div></div>" +
    "<div class='stat'><div class='label'>Total Tokens (R / O)</div><div class='value' style='font-size:15px;'>" + esc((ov.router || {}).total_tokens) + " / " + esc((ov.orchestrator || {}).total_tokens) + "</div></div>";

  document.getElementById("o01-tbody").innerHTML = (o01.incidents || []).map(function(row) {
    return "<tr><td><code>" + esc(row.id) + "</code></td><td>" + esc(row.group) + "</td>" +
      "<td>" + Number(row.router.accuracy).toFixed(4) + "</td><td>" + esc(row.router.tokens) + "</td>" +
      "<td><span class='badge ok'>" + esc(row.orchestrator.status) + "</span></td>" +
      "<td>" + Number(row.orchestrator.accuracy).toFixed(4) + "</td><td>" + esc(row.orchestrator.tokens) + "</td></tr>";
  }).join("");
  document.getElementById("o01-justification").textContent = o01.written_justification || "";

  // Tab 2
  const b = d.default_budget || {};
  document.getElementById("budget-box").innerHTML =
    "<code>max_wall_clock_sec=" + esc(b.max_wall_clock_sec) + "</code> · " +
    "<code>max_total_steps=" + esc(b.max_total_steps) + "</code> · " +
    "<code>max_total_tokens=" + esc(b.max_total_tokens) + "</code> · " +
    "<code>max_cost_usd=$" + esc(b.max_cost_usd) + "</code> · " +
    "<code>max_concurrency=" + esc(b.max_concurrency) + "</code> · " +
    "<code>max_retry_ratio=" + esc(b.max_retry_ratio) + "</code>";
  showJson("o02-json", d.o02);

  // Tab 3
  const rev = d.o03_rev || {};
  document.getElementById("o03-history").innerHTML = (rev.history || []).map(function(h) {
    const sc = h.score || {};
    return "<div class='card' style='background:var(--panel-2);margin:0;'>" +
      "<h2><code>" + esc(h.version) + "</code> · <span class='badge " + (sc.verdict === "pass" ? "ok" : "warn") + "'>" + esc(sc.verdict) + " (" + Number(sc.weighted_score ?? 0).toFixed(2) + ")</span></h2>" +
      "<pre>" + esc(h.draft) + "</pre>" +
      "<div class='muted' style='margin-top:8px;'>Critiques: <code>" + esc((sc.critiques || []).join(" | ") || "none") + "</code></div></div>";
  }).join("");

  // Tab 4
  const cal = d.o03_cal || {};
  CAL_ITEMS = cal.items || [];
  document.getElementById("cal-kpis").innerHTML =
    "<div class='stat'><div class='label'>Samples</div><div class='value'>" + esc(cal.sample_count) + "</div></div>" +
    "<div class='stat'><div class='label'>TP / TN / FP / FN</div><div class='value' style='font-size:15px;'>" + esc(cal.tp) + "/" + esc(cal.tn) + "/" + esc(cal.fp) + "/" + esc(cal.fn) + "</div></div>" +
    "<div class='stat'><div class='label'>Agreement</div><div class='value' style='color:var(--ok)'>" + Number(cal.agreement ?? 0).toFixed(4) + "</div></div>" +
    "<div class='stat'><div class='label'>F1</div><div class='value' style='color:var(--ok)'>" + Number(cal.f1 ?? 0).toFixed(4) + "</div></div>" +
    "<div class='stat'><div class='label'>Cohen Kappa</div><div class='value' style='color:var(--ok)'>" + Number(cal.cohens_kappa ?? 0).toFixed(4) + "</div></div>";
  renderCalTable();

  // Tab 5
  const rdb = d.root_db || {};
  document.getElementById("root-db-stats").innerHTML =
    "<div class='stat'><div class='label'>tickets</div><div class='value'>" + esc(rdb.tickets) + "</div></div>" +
    "<div class='stat'><div class='label'>llm_runs</div><div class='value'>" + esc(rdb.llm_runs) + "</div></div>" +
    "<div class='stat'><div class='label'>issues</div><div class='value'>" + esc(rdb.issues) + "</div></div>" +
    "<div class='stat'><div class='label'>audit_log</div><div class='value'>" + esc(rdb.audit_log) + "</div></div>" +
    "<div class='stat'><div class='label'>idempotency_records</div><div class='value'>" + esc(rdb.idempotency_records) + "</div></div>";

  document.getElementById("dod-tbody").innerHTML = (d.dod_g6 || []).map(function(item) {
    return "<tr><td>" + esc(item.num) + "</td><td><code>" + esc(item.ref) + "</code></td>" +
      "<td>" + esc(item.req) + "</td><td><code>" + esc(item.evidence) + "</code></td>" +
      "<td><span class='badge ok'>" + esc(item.status) + "</span></td></tr>";
  }).join("");
}

async function loadData() {
  try {
    const resp = await fetch("/api/data");
    const data = await resp.json();
    renderData(data);
  } catch (err) {
    document.getElementById("status-badge").className = "badge err";
    document.getElementById("status-badge").textContent = "Error";
  }
}

document.getElementById("cal-filter").addEventListener("change", renderCalTable);
document.getElementById("btn-run-fi").addEventListener("click", function() {
  postJson("/api/m6/fault-injection", {}, "fi-live-out");
});
document.getElementById("btn-run-best").addEventListener("click", function() {
  postJson("/api/m6/best-draft", {}, "best-out");
});
document.getElementById("btn-pytest-m6").addEventListener("click", function() {
  postJson("/api/m6/pytest", { target: "m6" }, "pytest-out");
});
document.getElementById("btn-pytest-all").addEventListener("click", function() {
  postJson("/api/m6/pytest", { target: "all" }, "pytest-out");
});

loadData();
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


def _run_fault_injection_live() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="vibemedic_m6_ui_") as tmp:
        ledger = IdempotentLedger(Path(tmp) / "ledger.db")
        b1 = BudgetTracker(GlobalBudget(max_total_steps=15, max_retry_ratio=0.20))

        def _flaky(attempt: int) -> dict[str, Any]:
            if attempt < 2:
                raise TransientServiceError(f"429 #{attempt + 1}", status_code=429, retry_after=0.02)
            w1 = ledger.write_once(idempotency_key="ui-fi-001", worker_id="billing_worker", payload={"ok": True})
            w2 = ledger.write_once(idempotency_key="ui-fi-001", worker_id="billing_worker", payload={"dup": True})
            return {"first_write": w1, "replay_check": w2}

        _, fi1_meta = call_with_resilience(_flaky, budget=b1, max_retries=2, sleep_fn=lambda _s: None)

        b2 = BudgetTracker(GlobalBudget(max_total_steps=15))
        cb = CircuitBreaker(failure_threshold=2, cooldown_seconds=5.0)
        _, fi2_1 = call_with_resilience(
            lambda _a: (_ for _ in ()).throw(PermanentServiceError("400", status_code=400)),
            budget=b2,
            circuit_breaker=cb,
            sleep_fn=lambda _s: None,
        )
        call_with_resilience(
            lambda _a: (_ for _ in ()).throw(PermanentServiceError("400", status_code=400)),
            budget=b2,
            circuit_breaker=cb,
            sleep_fn=lambda _s: None,
        )
        _, fi2_3 = call_with_resilience(lambda _a: {"ok": True}, budget=b2, circuit_breaker=cb, sleep_fn=lambda _s: None)

        b3 = BudgetTracker(GlobalBudget(max_concurrency=3, per_worker_timeout_sec=0.2))
        orch = OrchestratorRunner(max_workers=3)
        fi3 = orch.run(
            case=IncidentCase(incident_id="ui-inc", title="Timeout demo", subsystems=["auth", "billing"]),
            workers=[
                (WorkerTask(worker_id="auth_worker", role="auth"), lambda _c, _a: {"summary": "auth ok", "evidence": ["auth.log:1"]}),
                (WorkerTask(worker_id="billing_worker", role="billing", max_retries=0), lambda _c, _a: (time.sleep(0.5), {"summary": "late"})[1]),
            ],
            budget=b3,
        )
        return {
            "simulated_fault_injection": True,
            "duplicate_db_writes": max(0, ledger.count() - 1),
            "fi1_ok": fi1_meta["ok"],
            "fi1_retries": fi1_meta["retries_used"],
            "fi2_retries": fi2_1["retries_used"],
            "fi2_third_error": fi2_3["error_class"],
            "fi3_status": fi3["status"],
            "fi3_failed": [w["worker_id"] for w in fi3["failed_workers"]],
        }


def _run_best_draft_live() -> dict[str, Any]:
    non_pass_drafts = {
        1: "- [worker: security_worker] Found VM001 eval().\n- Uncited bullet 1.\n- Uncited bullet 2.",
        2: "- [worker: ghost_worker] Hallucinated VM009.",
    }
    return run_evaluator_optimizer_loop(
        initial_draft="- Found VM001 eval().",
        worker_summaries={"security_worker": "Found VM001 eval()."},
        failed_workers=[],
        max_revisions=2,
        reviser_fn=lambda _prev, _crit, rnd: non_pass_drafts[rnd],
    )


def _run_pytest_allowlist(target: str) -> dict[str, Any]:
    if target == "m6":
        cmd = [sys.executable, "-m", "pytest", *M6_TEST_FILES, "-v"]
    elif target == "all":
        cmd = [sys.executable, "-m", "pytest", "-v"]
    else:
        return {"error": f"Disallowed target: {target}"}
    proc = subprocess.run(cmd, cwd=ROOT_DIR, capture_output=True, text=True, shell=False, timeout=45, check=False)
    return {
        "target": target,
        "returncode": proc.returncode,
        "stdout": proc.stdout[-12000:],
        "stderr": proc.stderr[-4000:],
    }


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
        if path == "/api/data":
            self._send_json(
                {
                    "default_budget": GlobalBudget().model_dump(),
                    "o01": _read_json(OUTPUTS_DIR / "o01_routing_vs_orchestrator_eval.json"),
                    "o02": _read_json(OUTPUTS_DIR / "o02_fault_injection_trace.json"),
                    "o03_rev": _read_json(OUTPUTS_DIR / "o03_evaluator_revision_trace.json"),
                    "o03_cal": _read_json(OUTPUTS_DIR / "o03_calibration_report.json"),
                    "dod_g6": DOD_G6_ITEMS,
                    "root_db": _read_root_db_counts(),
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
        if path == "/api/m6/fault-injection":
            self._send_json(_run_fault_injection_live())
            return
        if path == "/api/m6/best-draft":
            self._send_json(_run_best_draft_live())
            return
        if path == "/api/m6/pytest":
            self._send_json(_run_pytest_allowlist(str(body.get("target", "m6"))))
            return
        self._send_json({"error": "Not found"}, status=404)


def main() -> None:
    parser = argparse.ArgumentParser(description="VibeMedic M6 Offline Verify Dashboard")
    parser.add_argument("--port", type=int, default=8006, help="Localhost port (default: 8006)")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"VibeMedic M6 Verify Dashboard running at http://127.0.0.1:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

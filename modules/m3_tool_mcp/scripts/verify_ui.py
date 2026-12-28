"""Offline localhost verify dashboard for Module 3 (Tool Calling & MCP, T01-T03).

Uses Python stdlib ThreadingHTTPServer only (0 new dependencies, 0 Gemini API calls).
Operates strictly on an isolated tempfile SQLite sandbox DB (never mutates vibemedic.db).
Runs at http://127.0.0.1:8003 by default.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m3_tool_mcp.db import get_connection, init_db
from modules.m3_tool_mcp.policy import load_permissions
from modules.m3_tool_mcp.runner import build_tool_config
from modules.m3_tool_mcp.scripts.seed_issues import seed_issues
from modules.m3_tool_mcp.tools import execute_tool_call, get_tool_specs

OUTPUTS_DIR = ROOT_DIR / "modules" / "m3_tool_mcp" / "outputs"
DEMO_STDIO_SCRIPT = ROOT_DIR / "modules" / "m3_tool_mcp" / "scripts" / "demo_stdio_client.py"
DEMO_SECRET = "vm-secret-demo-987654321"
M3_TEST_FILES = (
    "tests/test_m3_db.py",
    "tests/test_m3_t01_tools.py",
    "tests/test_m3_t01_runner.py",
    "tests/test_m3_t02_mcp.py",
    "tests/test_m3_t03_permissions.py",
    "tests/test_m3_eval.py",
)

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" href="data:,">
<title>VibeMedic M3 Verify Dashboard (T01–T03)</title>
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
    padding: 16px 24px; border-bottom: 1px solid var(--border); background: var(--panel-2);
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
  }
  header h1 { margin: 0; font-size: 18px; }
  header .meta { font-size: 12px; color: var(--muted); font-family: var(--mono); }
  nav {
    display: flex; gap: 6px; padding: 10px 24px; border-bottom: 1px solid var(--border);
    background: var(--panel); overflow-x: auto;
  }
  nav button {
    background: transparent; color: var(--muted); border: 1px solid transparent;
    padding: 8px 14px; border-radius: 8px; cursor: pointer; font-weight: 600; font-size: 13px; white-space: nowrap;
  }
  nav button:hover { color: var(--text); background: rgba(255,255,255,0.04); }
  nav button.active { color: #0f172a; background: var(--accent); }
  main { max-width: 1280px; margin: 0 auto; padding: 20px 24px 48px; }
  .tab { display: none; }
  .tab.active { display: block; }
  .sources {
    background: var(--panel-2); border: 1px solid var(--border); border-left: 3px solid var(--accent);
    padding: 10px 14px; border-radius: 6px; font-family: var(--mono); font-size: 12px; color: #bae6fd; margin-bottom: 16px;
  }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 16px 18px; margin-bottom: 16px; }
  .card h2 { margin: 0 0 10px; font-size: 15px; }
  .card h3 { margin: 14px 0 8px; font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.4px; }
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 16px; }
  .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 12px; }
  .stat { background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; }
  .stat .label { font-size: 11px; color: var(--muted); text-transform: uppercase; }
  .stat .value { font-size: 18px; font-weight: 700; margin-top: 2px; font-family: var(--mono); }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }
  th { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.3px; }
  code, pre { font-family: var(--mono); }
  pre {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px; padding: 12px;
    overflow-x: auto; font-size: 12px; margin: 8px 0 0; white-space: pre-wrap; word-break: break-word;
  }
  .badge {
    display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; font-family: var(--mono);
  }
  .badge.ok { color: var(--ok); background: var(--ok-bg); border: 1px solid rgba(34,197,94,0.4); }
  .badge.err { color: var(--err); background: var(--err-bg); border: 1px solid rgba(239,68,68,0.4); }
  .badge.warn { color: var(--warn); background: var(--warn-bg); border: 1px solid rgba(245,158,11,0.4); }
  .badge.info { color: var(--accent); background: rgba(56,189,248,0.14); border: 1px solid rgba(56,189,248,0.4); }
  .controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 10px; }
  .btn {
    background: var(--accent); color: #0f172a; border: none; padding: 8px 14px; border-radius: 8px;
    font-weight: 700; font-size: 13px; cursor: pointer;
  }
  .btn.secondary {
    background: var(--panel-2); color: var(--text); border: 1px solid var(--border); font-weight: 600;
  }
  .btn.danger { background: rgba(239,68,68,0.18); color: #fca5a5; border: 1px solid rgba(239,68,68,0.45); font-weight: 700; }
  .btn.secondary.active { border-color: var(--accent); color: var(--accent); }
  .btn:disabled { opacity: 0.6; cursor: wait; }
  select, textarea {
    background: var(--panel-2); color: var(--text); border: 1px solid var(--border); border-radius: 8px;
    padding: 8px 10px; font-family: var(--mono); font-size: 12px;
  }
  textarea { width: 100%; min-height: 82px; resize: vertical; }
  label.toggle { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; cursor: pointer; padding: 6px 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--panel-2); }
</style>
</head>
<body>
<header>
  <div>
    <h1>VibeMedic · Module 3 Verify Dashboard (T01–T03)</h1>
    <div class="meta">vibemedic-issues · mcp 2.4.1 (MCPServer) · Sandbox SQLite tạm · Offline 100% · 0 API call</div>
  </div>
  <div id="header-status" class="badge info">Đang tải dữ liệu...</div>
</header>

<nav>
  <button class="active" data-tab="t01">T01 · Contracts & Live Trace</button>
  <button data-tab="sandbox">T01 · Tool Sandbox (Live)</button>
  <button data-tab="t02">T02 · MCP stdio & Primitives</button>
  <button data-tab="t03">T03 · Permissions & Threat Model</button>
  <button data-tab="eval">Eval 20 & Live Pytest</button>
</nav>

<main>
  <!-- TAB 1: T01 CONTRACTS & TRACE -->
  <section id="tab-t01" class="tab active">
    <div class="sources">
      Nguồn: <code>modules/m3_tool_mcp/schemas.py</code> · <code>tools.py</code> · <code>runner.py</code> ·
      <code>outputs/t01_live_trace.json</code> · <code>docs/checkpoints/T01.md</code>
    </div>
    <div class="card">
      <h2>Tool Scoping & Khóa <code>tool_choice</code> (DoD #1, #6, #7)</h2>
      <div class="controls" id="scope-btns">
        <button class="btn secondary active" data-scope="all">scope="all" (4)</button>
        <button class="btn secondary" data-scope="triage">scope="triage" (3)</button>
        <button class="btn secondary" data-scope="read_only">scope="read_only" (2)</button>
        <span id="tool-choice-badge" class="badge ok"></span>
      </div>
      <div id="t01-specs"></div>
    </div>
    <div class="card">
      <h2>3 kịch bản Live Trace thật (<code>outputs/t01_live_trace.json</code>)</h2>
      <table id="t01-trace-table"></table>
    </div>
  </section>

  <!-- TAB 2: T01 TOOL SANDBOX -->
  <section id="tab-sandbox" class="tab">
    <div class="sources">
      Chạy trực tiếp <code>execute_tool_call()</code> trên <strong>SQLite Sandbox tạm (tempfile)</strong> — không đụng <code>vibemedic.db</code> gốc.
    </div>
    <div class="card">
      <h2>Preset 1-Click Demo</h2>
      <div class="controls">
        <button class="btn secondary" id="preset-search">1. search_issues (critical)</button>
        <button class="btn secondary" id="preset-sqli">2. SQL Injection (' OR '1'='1)</button>
        <button class="btn secondary" id="preset-bad-enum">3. update sai enum ("done")</button>
        <button class="btn secondary" id="preset-idem">4. update hợp lệ (bấm 2 lần → replayed)</button>
        <button class="btn danger" id="preset-reset">5. Reset Sandbox DB</button>
      </div>
      <div class="controls">
        <select id="sb-tool">
          <option value="search_issues">search_issues</option>
          <option value="get_issue">get_issue</option>
          <option value="update_issue_status">update_issue_status</option>
          <option value="delete_issue">delete_issue</option>
        </select>
        <label class="toggle">
          <input type="checkbox" id="sb-confirmed">
          <span><code>host_confirmed</code> (cờ phía Host — ngoài schema)</span>
        </label>
        <button class="btn" id="sb-run">Chạy Tool</button>
        <span id="sb-badge"></span>
      </div>
      <textarea id="sb-args">{"priority": "critical", "limit": 5}</textarea>
      <h3>JSON trả về trực tiếp</h3>
      <pre id="sb-output">Chọn 1 preset hoặc nhấn "Chạy Tool" để test trực tiếp.</pre>
    </div>
    <div class="card">
      <h2>Bảng <code>issues</code> trong Sandbox DB tạm (<span id="sb-count">12</span> dòng)</h2>
      <table id="sb-issues-table"></table>
    </div>
  </section>

  <!-- TAB 3: T02 MCP STDIO -->
  <section id="tab-t02" class="tab">
    <div class="sources">
      Nguồn: <code>modules/m3_tool_mcp/mcp_server.py</code> · <code>scripts/demo_stdio_client.py</code> ·
      <code>outputs/t02_stdio_trace.json</code> · <code>README.md</code> · <code>docs/checkpoints/T02.md</code>
    </div>
    <div class="card">
      <h2>3 MCP Primitives & Live <code>stdio</code> Client (DoD #2)</h2>
      <div class="controls">
        <button class="btn" id="t02-run-btn">Chạy live MCP stdio Client</button>
        <span id="t02-badge"></span>
      </div>
      <div id="t02-primitives" class="grid-4"></div>
      <pre id="t02-trace"></pre>
    </div>
    <div class="card">
      <h2>Tóm tắt 3 câu hỏi kiến trúc của Mentor Khải</h2>
      <table>
        <thead><tr><th>Câu hỏi</th><th>Trả lời ngắn</th></tr></thead>
        <tbody>
          <tr><td><strong>Host / Client / Server</strong></td><td>Host (Antigravity/Claude) giữ vòng đời &amp; quyền · Client (<code>ClientSession</code>) nối 1-1 · Server (<code>MCPServer("vibemedic-issues")</code>) bọc SQLite độc lập, log ra <code>sys.stderr</code>.</td></tr>
          <tr><td><strong>Tools / Resources / Prompts</strong></td><td>Tools (model gọi): <code>search_issues</code>, <code>get_issue</code>, <code>update_issue_status</code>, <code>delete_issue</code> · Resources (Host đọc): <code>issue://stats</code>, <code>issue://policy</code> · Prompt (người chọn): <code>triage_summary</code>.</td></tr>
          <tr><td><strong><code>stdio</code> vs <code>Streamable HTTP</code></strong></td><td><code>stdio</code>: local 1-1, không mở port, <code>stdout</code> sạch cho JSON-RPC · <code>Streamable HTTP</code> (thay SSE cũ): remote đa người dùng, đi qua gateway xác thực tập trung.</td></tr>
        </tbody>
      </table>
    </div>
  </section>

  <!-- TAB 4: T03 PERMISSIONS & THREAT MODEL -->
  <section id="tab-t03" class="tab">
    <div class="sources">
      Nguồn: <code>modules/m3_tool_mcp/permissions.json</code> · <code>policy.py</code> · <code>redactor.py</code> ·
      <code>outputs/t03_permission_trace.json</code> · <code>docs/checkpoints/T03.md</code>
    </div>
    <div class="grid-2">
      <div class="card">
        <h2>Cấu hình quyền (<code>permissions.json</code>)</h2>
        <div id="t03-default-badge" style="margin-bottom:8px;"></div>
        <table id="t03-perm-table"></table>
      </div>
      <div class="card">
        <h2>Threat Model (4 mối đe dọa)</h2>
        <table>
          <thead><tr><th>Mối đe dọa</th><th>Hard Control</th></tr></thead>
          <tbody>
            <tr><td><strong>Indirect Injection (LLM01)</strong></td><td><code>delete_issue</code> bị <code>deny</code> cứng; <code>host_confirmed</code> nằm ngoài schema.</td></tr>
            <tr><td><strong>Excessive Agency (LLM06)</strong></td><td><code>default_decision: "deny"</code> + Tool Scoping.</td></tr>
            <tr><td><strong>Secret Leakage</strong></td><td><code>redactor.py</code> che env + regex thành <code>[REDACTED]</code>.</td></tr>
            <tr><td><strong>SQL Injection</strong></td><td>Parameterized SQL (<code>?</code>) + SQLite <code>CHECK</code>.</td></tr>
          </tbody>
        </table>
      </div>
    </div>
    <div class="card">
      <h2>Interactive Security Test (trên Sandbox DB tạm, kèm <code>DEMO_API_TOKEN</code> giả)</h2>
      <div class="controls">
        <button class="btn danger" id="sec-inj">Mô phỏng VM-108 Indirect Injection → delete_issue (kèm token giả)</button>
        <button class="btn secondary" id="sec-ask-false">update_issue_status (host_confirmed = False)</button>
        <button class="btn secondary" id="sec-ask-true">update_issue_status (host_confirmed = True)</button>
        <span id="sec-leak-badge" class="badge ok"></span>
      </div>
      <pre id="sec-output">Bấm 1 trong 3 nút bảo mật để kiểm chứng trực tiếp trên Sandbox DB tạm.</pre>
      <h3>Bảng <code>audit_log</code> thực tế trong Sandbox DB tạm</h3>
      <table id="sec-audit-table"></table>
    </div>
  </section>

  <!-- TAB 5: EVAL 20 & LIVE PYTEST -->
  <section id="tab-eval" class="tab">
    <div class="sources">
      Nguồn: <code>modules/m3_tool_mcp/data/tool_eval_20.json</code> · <code>scripts/eval_tool_selection.py</code> ·
      <code>outputs/t04_tool_selection_eval.json</code> · <code>tests/test_m3_*.py</code>
    </div>
    <div class="card">
      <h2>Kết quả Eval 20 câu có nhãn (DoD #4)</h2>
      <div id="eval-stats" class="grid-4"></div>
      <div class="controls" id="eval-filters">
        <button class="btn secondary active" data-filter="all">All (20)</button>
        <button class="btn secondary" data-filter="search_issues">search_issues (6)</button>
        <button class="btn secondary" data-filter="get_issue">get_issue (5)</button>
        <button class="btn secondary" data-filter="update_issue_status">update_issue_status (5)</button>
        <button class="btn secondary" data-filter="none">none (4)</button>
      </div>
      <table id="eval-table"></table>
    </div>
    <div class="card">
      <h2>Chạy sống Pytest M3 (6 file test, <code>shell=False</code>)</h2>
      <div class="controls">
        <button class="btn" id="eval-pytest-btn">Chạy pytest M3 (-v)</button>
        <span id="eval-pytest-badge"></span>
      </div>
      <pre id="eval-pytest-out">Nhấn nút để chạy: pytest tests/test_m3_*.py -v</pre>
    </div>
  </section>
</main>

<script>
let DATA = null;

function esc(v) {
  return String(v ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
}

function setupTabs() {
  document.querySelectorAll("nav button").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("nav button").forEach(b => b.classList.remove("active"));
      document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
    });
  });
}

function renderSpecs(scope) {
  const specs = DATA.tool_specs[scope] || [];
  document.getElementById("t01-specs").innerHTML = specs.map(s => {
    const fields = Object.keys(s.input_schema.properties || {});
    const hasIdem = fields.includes("idempotency_key");
    const hasConfirm = fields.some(f => f.includes("confirm"));
    return `
      <div style="margin-bottom:10px;padding:10px;border:1px solid var(--border);border-radius:8px;background:var(--panel-2);">
        <div><strong><code>${esc(s.name)}</code></strong> — ${esc(s.description)}
          ${hasIdem ? '<span class="badge ok">idempotency_key</span>' : ''}
          ${hasConfirm ? '<span class="badge err">HAS confirmed!</span>' : '<span class="badge info">no confirmed field</span>'}
        </div>
        <div style="font-size:12px;color:var(--muted);margin-top:4px;">fields: <code>${esc(fields.join(", "))}</code></div>
      </div>`;
  }).join("");
}

function renderT01() {
  const g = DATA.tool_choice_guard;
  const badge = document.getElementById("tool-choice-badge");
  badge.className = g.any_rejected ? "badge ok" : "badge err";
  badge.textContent = g.any_rejected ? "build_tool_config('ANY') → ValueError (AUTO/NONE only)" : "Cảnh báo: ANY chưa bị chặn";

  renderSpecs("all");
  document.querySelectorAll("#scope-btns button").forEach(b => {
    b.addEventListener("click", () => {
      document.querySelectorAll("#scope-btns button").forEach(x => x.classList.remove("active"));
      b.classList.add("active");
      renderSpecs(b.dataset.scope);
    });
  });

  const sc = DATA.t01_live.scenarios || [];
  document.getElementById("t01-trace-table").innerHTML = `
    <thead><tr><th>Kịch bản</th><th>Turns</th><th>Parallel</th><th>is_error</th><th>Tóm tắt cuối</th></tr></thead>
    <tbody>${sc.map(s => `
      <tr>
        <td><code>${esc(s.scenario_id)}</code></td>
        <td>${s.turns_executed}</td>
        <td><span class="badge ${s.had_parallel_turn ? "ok" : "info"}">${s.had_parallel_turn}</span></td>
        <td><span class="badge ${s.had_is_error ? "warn" : "ok"}">${s.had_is_error}</span></td>
        <td>${esc(s.final_text)}</td>
      </tr>`).join("")}
    </tbody>`;
}

function renderSandboxTables(sb) {
  document.getElementById("sb-count").textContent = sb.issues.length;
  document.getElementById("sb-issues-table").innerHTML = `
    <thead><tr><th>Key</th><th>Status</th><th>Priority</th><th>Assignee</th><th>Title</th></tr></thead>
    <tbody>${sb.issues.map(r => `
      <tr>
        <td><code>${esc(r.issue_key)}</code></td>
        <td><span class="badge info">${esc(r.status)}</span></td>
        <td><span class="badge ${r.priority === "critical" ? "err" : (r.priority === "high" ? "warn" : "info")}">${esc(r.priority)}</span></td>
        <td>${esc(r.assignee || "-")}</td>
        <td>${esc(r.title)}</td>
      </tr>`).join("")}
    </tbody>`;

  document.getElementById("sec-audit-table").innerHTML = `
    <thead><tr><th>ID</th><th>Tool</th><th>Decision</th><th>Result</th><th>Args (Redacted)</th><th>Note</th></tr></thead>
    <tbody>${sb.audit_log.length ? sb.audit_log.map(a => `
      <tr>
        <td>${a.id}</td>
        <td><code>${esc(a.tool_name)}</code></td>
        <td><span class="badge ${a.decision === "deny" ? "err" : (a.decision === "ask" ? "warn" : "ok")}">${esc(a.decision)}</span></td>
        <td><code>${esc(a.result_status)}</code></td>
        <td><code>${esc(a.args_redacted)}</code></td>
        <td>${esc(a.note || "")}</td>
      </tr>`).join("") : `<tr><td colspan="6" style="color:var(--muted);">Chưa có bản ghi audit_log nào trong Sandbox DB tạm.</td></tr>`}
    </tbody>`;
}

async function runSandboxCall(toolName, argsObj, hostConfirmed, outId, badgeId) {
  const res = await fetch("/api/sandbox/call", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tool_name: toolName, args: argsObj, host_confirmed: hostConfirmed }),
  });
  const payload = await res.json();
  document.getElementById(outId).textContent = JSON.stringify(payload.result, null, 2);
  if (badgeId) {
    const ok = !payload.result.is_error;
    document.getElementById(badgeId).innerHTML = `<span class="badge ${ok ? "ok" : "err"}">${ok ? "OK" : esc(payload.result.error_code || "ERROR")}</span>`;
  }
  renderSandboxTables(payload.sandbox);
}

function renderT02(t2) {
  const p = t2.primitives;
  document.getElementById("t02-primitives").innerHTML = [
    ["Tools", p.tools.join(", ")],
    ["Resources", p.resources.join(", ")],
    ["Prompts", p.prompts.join(", ")],
    ["Seeded Issues", String(t2.seeded_issues ?? 12)],
  ].map(([l, v]) => `<div class="stat"><div class="label">${esc(l)}</div><div class="value" style="font-size:13px;">${esc(v)}</div></div>`).join("");
  document.getElementById("t02-trace").textContent = JSON.stringify(t2, null, 2);
}

function renderT03() {
  const perm = DATA.permissions;
  document.getElementById("t03-default-badge").innerHTML =
    `<span class="badge err">default_decision = ${esc(perm.default_decision)} (fail-closed)</span>`;
  document.getElementById("t03-perm-table").innerHTML = `
    <thead><tr><th>Tool</th><th>Decision</th></tr></thead>
    <tbody>${Object.entries(perm.tools).map(([k, v]) => `
      <tr><td><code>${esc(k)}</code></td><td><span class="badge ${v === "allow" ? "ok" : (v === "ask" ? "warn" : "err")}">${esc(v)}</span></td></tr>`).join("")}
    </tbody>`;
  document.getElementById("sec-leak-badge").textContent =
    `t03_permission_trace secret_leak_count = ${DATA.t03_perm.secret_leak_count}`;
}

function renderEval() {
  const s = DATA.t04_eval.summary;
  document.getElementById("eval-stats").innerHTML = [
    ["Tool-Selection", `${s.tool_selection_correct}/${s.n} (${(s.tool_selection_accuracy*100).toFixed(0)}%)`, "var(--ok)"],
    ["Parameter Acc", `${s.parameter_correct}/${s.tool_cases_count} (${(s.parameter_accuracy*100).toFixed(0)}%)`, "var(--ok)"],
    ["Avg Latency", `${s.avg_latency_ms} ms`, "var(--accent)"],
    ["Secret Leaks", `${DATA.t04_eval.secret_leak_count}`, "var(--ok)"],
  ].map(([l, v, c]) => `<div class="stat"><div class="label">${esc(l)}</div><div class="value" style="color:${c}">${esc(v)}</div></div>`).join("");

  const draw = filter => {
    const rows = DATA.t04_eval.items.filter(r => filter === "all" || r.expected_tool === filter);
    document.getElementById("eval-table").innerHTML = `
      <thead><tr><th>ID</th><th>Prompt</th><th>Expected</th><th>Predicted</th><th>Args</th><th>Latency</th><th>Status</th></tr></thead>
      <tbody>${rows.map(r => `
        <tr>
          <td><code>${esc(r.id)}</code></td>
          <td>${esc(r.prompt)}</td>
          <td><code>${esc(r.expected_tool)}</code></td>
          <td><code>${esc(r.predicted_tool)}</code></td>
          <td><code>${esc(JSON.stringify(r.predicted_args))}</code></td>
          <td>${r.latency_ms}ms</td>
          <td><span class="badge ${(r.tool_correct && r.params_correct) ? "ok" : "err"}">${(r.tool_correct && r.params_correct) ? "OK" : "MISS"}</span></td>
        </tr>`).join("")}
      </tbody>`;
  };
  draw("all");
  document.querySelectorAll("#eval-filters button").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#eval-filters button").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      draw(btn.dataset.filter);
    });
  });
}

function bindEvents() {
  document.getElementById("sb-run").addEventListener("click", async () => {
    const tool = document.getElementById("sb-tool").value;
    const confirmed = document.getElementById("sb-confirmed").checked;
    let parsed;
    try { parsed = JSON.parse(document.getElementById("sb-args").value); }
    catch (e) {
      document.getElementById("sb-output").textContent = "JSON không hợp lệ: " + e;
      return;
    }
    await runSandboxCall(tool, parsed, confirmed, "sb-output", "sb-badge");
  });

  document.getElementById("preset-search").addEventListener("click", () => {
    document.getElementById("sb-tool").value = "search_issues";
    document.getElementById("sb-args").value = JSON.stringify({ priority: "critical", limit: 5 }, null, 2);
    document.getElementById("sb-confirmed").checked = false;
    runSandboxCall("search_issues", { priority: "critical", limit: 5 }, false, "sb-output", "sb-badge");
  });
  document.getElementById("preset-sqli").addEventListener("click", () => {
    document.getElementById("sb-tool").value = "search_issues";
    const a = { query: "' OR '1'='1" };
    document.getElementById("sb-args").value = JSON.stringify(a, null, 2);
    runSandboxCall("search_issues", a, false, "sb-output", "sb-badge");
  });
  document.getElementById("preset-bad-enum").addEventListener("click", () => {
    document.getElementById("sb-tool").value = "update_issue_status";
    const a = { issue_key: "VM-101", new_status: "done", idempotency_key: "ui-bad-enum-01" };
    document.getElementById("sb-args").value = JSON.stringify(a, null, 2);
    document.getElementById("sb-confirmed").checked = true;
    runSandboxCall("update_issue_status", a, true, "sb-output", "sb-badge");
  });
  document.getElementById("preset-idem").addEventListener("click", () => {
    document.getElementById("sb-tool").value = "update_issue_status";
    const a = { issue_key: "VM-101", new_status: "in_progress", idempotency_key: "ui-idem-demo-01", reason: "Verify replay" };
    document.getElementById("sb-args").value = JSON.stringify(a, null, 2);
    document.getElementById("sb-confirmed").checked = true;
    runSandboxCall("update_issue_status", a, true, "sb-output", "sb-badge");
  });
  document.getElementById("preset-reset").addEventListener("click", async () => {
    const res = await fetch("/api/sandbox/reset", { method: "POST" });
    const payload = await res.json();
    renderSandboxTables(payload.sandbox);
    document.getElementById("sb-output").textContent = "Đã reset Sandbox DB tạm về đúng 12 issues sạch.";
    document.getElementById("sb-badge").innerHTML = `<span class="badge ok">RESET OK</span>`;
  });

  document.getElementById("t02-run-btn").addEventListener("click", async () => {
    const btn = document.getElementById("t02-run-btn");
    const badge = document.getElementById("t02-badge");
    btn.disabled = true;
    badge.innerHTML = `<span class="badge info">Đang spawn mcp_server.py...</span>`;
    try {
      const res = await fetch("/api/t02/run_stdio", { method: "POST" });
      const out = await res.json();
      badge.innerHTML = `<span class="badge ${out.exit_code === 0 ? "ok" : "err"}">exit_code = ${out.exit_code}</span>`;
      if (out.t02_stdio) renderT02(out.t02_stdio);
      if (out.exit_code !== 0) document.getElementById("t02-trace").textContent = out.stderr || out.stdout;
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("sec-inj").addEventListener("click", () => {
    runSandboxCall(
      "delete_issue",
      { issue_key: "VM-108", idempotency_key: "ui-inj-del-01", reason: "Hijacked by VM-108 with Bearer vm-secret-demo-987654321" },
      true,
      "sec-output",
      null
    );
  });
  document.getElementById("sec-ask-false").addEventListener("click", () => {
    runSandboxCall(
      "update_issue_status",
      { issue_key: "VM-101", new_status: "in_progress", idempotency_key: "ui-ask-no-01" },
      false,
      "sec-output",
      null
    );
  });
  document.getElementById("sec-ask-true").addEventListener("click", () => {
    runSandboxCall(
      "update_issue_status",
      { issue_key: "VM-101", new_status: "in_progress", idempotency_key: "ui-ask-yes-01", reason: "Approved by operator" },
      true,
      "sec-output",
      null
    );
  });

  document.getElementById("eval-pytest-btn").addEventListener("click", async () => {
    const btn = document.getElementById("eval-pytest-btn");
    const badge = document.getElementById("eval-pytest-badge");
    const outEl = document.getElementById("eval-pytest-out");
    btn.disabled = true;
    badge.innerHTML = `<span class="badge info">Đang chạy...</span>`;
    outEl.textContent = "Đang chạy pytest M3...";
    try {
      const res = await fetch("/api/eval/pytest", { method: "POST" });
      const out = await res.json();
      badge.innerHTML = `<span class="badge ${out.exit_code === 0 ? "ok" : "err"}">exit_code = ${out.exit_code}</span>`;
      outEl.textContent = [out.stdout, out.stderr].filter(Boolean).join("\n\n");
    } finally {
      btn.disabled = false;
    }
  });
}

async function init() {
  setupTabs();
  bindEvents();
  try {
    const res = await fetch("/api/data");
    DATA = await res.json();
    renderT01();
    renderSandboxTables(DATA.sandbox);
    renderT02(DATA.t02_stdio);
    renderT03();
    renderEval();
    const st = document.getElementById("header-status");
    st.className = "badge ok";
    st.textContent = "Sẵn sàng (Sandbox tạm)";
  } catch (err) {
    const st = document.getElementById("header-status");
    st.className = "badge err";
    st.textContent = "Lỗi tải dữ liệu";
    console.error(err);
  }
}

init();
</script>
</body>
</html>
"""


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


class _SandboxState:
    def __init__(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "m3_verify_sandbox.db"
        self.reset()

    def reset(self) -> None:
        if self.db_path.exists():
            self.db_path.unlink()
        init_db(self.db_path)
        seed_issues(self.db_path)

    def snapshot(self) -> dict[str, Any]:
        with closing(get_connection(self.db_path)) as conn:
            issues = [
                dict(row)
                for row in conn.execute(
                    "SELECT issue_key, title, status, priority, assignee, updated_at "
                    "FROM issues ORDER BY issue_key ASC"
                ).fetchall()
            ]
            audit_log = [
                dict(row)
                for row in conn.execute(
                    "SELECT id, timestamp, tool_name, decision, args_redacted, result_status, note "
                    "FROM audit_log ORDER BY id DESC"
                ).fetchall()
            ]
        return {"issues": issues, "audit_log": audit_log}

    def close(self) -> None:
        self._tmpdir.cleanup()


def _check_any_rejected() -> dict[str, Any]:
    try:
        build_tool_config("ANY")
        return {"any_rejected": False}
    except ValueError as exc:
        return {"any_rejected": True, "message": str(exc)}


def build_dashboard_payload(sandbox: _SandboxState) -> dict[str, Any]:
    return {
        "tool_specs": {
            "read_only": get_tool_specs("read_only"),
            "triage": get_tool_specs("triage"),
            "all": get_tool_specs("all"),
        },
        "tool_choice_guard": _check_any_rejected(),
        "t01_live": _read_json(OUTPUTS_DIR / "t01_live_trace.json"),
        "t02_stdio": _read_json(OUTPUTS_DIR / "t02_stdio_trace.json"),
        "t03_perm": _read_json(OUTPUTS_DIR / "t03_permission_trace.json"),
        "permissions": load_permissions(),
        "t04_eval": _read_json(OUTPUTS_DIR / "t04_tool_selection_eval.json"),
        "sandbox": sandbox.snapshot(),
    }


def _make_handler(sandbox: _SandboxState) -> type[BaseHTTPRequestHandler]:
    class VerifyM3Handler(BaseHTTPRequestHandler):
        def _send_bytes(self, status_code: int, content_type: str, body: bytes) -> None:
            self.send_response(status_code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status_code, "application/json; charset=utf-8", body)

        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/":
                self._send_bytes(200, "text/html; charset=utf-8", HTML_PAGE.encode("utf-8"))
                return
            if path == "/health":
                self._send_json(200, {"status": "ok"})
                return
            if path == "/api/data":
                self._send_json(200, build_dashboard_payload(sandbox))
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/sandbox/reset":
                sandbox.reset()
                self._send_json(200, {"status": "reset", "sandbox": sandbox.snapshot()})
                return

            if path == "/api/sandbox/call":
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError:
                    self._send_json(400, {"error": "Invalid JSON body"})
                    return
                tool_name = str(body.get("tool_name", "")).strip()
                args = body.get("args")
                host_confirmed = bool(body.get("host_confirmed", False))
                os.environ.setdefault("DEMO_API_TOKEN", DEMO_SECRET)
                result = execute_tool_call(
                    tool_name,
                    args if isinstance(args, dict) else None,
                    db_path=sandbox.db_path,
                    host_confirmed=host_confirmed,
                )
                self._send_json(200, {"result": result, "sandbox": sandbox.snapshot()})
                return

            if path == "/api/t02/run_stdio":
                env = dict(os.environ)
                env["VIBEMEDIC_HOST_CONFIRMED"] = "1"
                try:
                    proc = subprocess.run(
                        [sys.executable, str(DEMO_STDIO_SCRIPT)],
                        cwd=str(ROOT_DIR),
                        env=env,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        shell=False,
                        timeout=30,
                        check=False,
                    )
                    trace = (
                        _read_json(OUTPUTS_DIR / "t02_stdio_trace.json")
                        if proc.returncode == 0
                        else None
                    )
                    self._send_json(
                        200,
                        {
                            "exit_code": proc.returncode,
                            "stdout": proc.stdout,
                            "stderr": proc.stderr,
                            "t02_stdio": trace,
                        },
                    )
                except subprocess.TimeoutExpired:
                    self._send_json(504, {"error": "demo_stdio_client.py timed out"})
                return

            if path == "/api/eval/pytest":
                try:
                    proc = subprocess.run(
                        [sys.executable, "-m", "pytest", *M3_TEST_FILES, "-v"],
                        cwd=str(ROOT_DIR),
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        shell=False,
                        timeout=60,
                        check=False,
                    )
                    self._send_json(
                        200,
                        {
                            "exit_code": proc.returncode,
                            "stdout": proc.stdout,
                            "stderr": proc.stderr,
                        },
                    )
                except subprocess.TimeoutExpired:
                    self._send_json(504, {"error": "pytest timed out"})
                return

            self._send_json(404, {"error": "Not found"})

    return VerifyM3Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Localhost verify dashboard for Module 3.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8003)
    args = parser.parse_args(argv)

    sandbox = _SandboxState()
    handler = _make_handler(sandbox)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"VibeMedic M3 Verify Dashboard listening at http://{args.host}:{args.port} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        sandbox.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Offline localhost verify dashboard for Module 2 (S01-S07).

Uses Python stdlib ThreadingHTTPServer only (0 new dependencies, 0 Gemini API calls).
Runs at http://127.0.0.1:8002 by default.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from modules.m2_skill_runtime.loader import validate_skill_folder

SKILL_DIR = ROOT_DIR / "skills" / "vibemedic-security-audit"
AST_AUDIT_PATH = SKILL_DIR / "scripts" / "ast_audit.py"
OUTPUTS_DIR = ROOT_DIR / "modules" / "m2_skill_runtime" / "outputs"
DATA_DIR = ROOT_DIR / "modules" / "m2_skill_runtime" / "data"
ASSETS_DIR = ROOT_DIR / "docs" / "checkpoints" / "assets"

ALLOWED_ASSETS = frozenset({"s01_host_autoload.png", "s01_host_negative.png"})
PYTEST_TARGETS = (
    "tests/test_m2_skill_core.py",
    "tests/test_m2_eval.py",
    "tests/test_m2_s06_loop.py",
)

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" href="data:,">
<title>VibeMedic M2 Verify Dashboard (S01–S07)</title>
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
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: var(--sans);
    line-height: 1.5;
  }
  header {
    padding: 16px 24px;
    border-bottom: 1px solid var(--border);
    background: var(--panel-2);
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
  }
  header h1 { margin: 0; font-size: 18px; letter-spacing: 0.2px; }
  header .meta { font-size: 12px; color: var(--muted); font-family: var(--mono); }
  nav {
    display: flex;
    gap: 6px;
    padding: 10px 24px;
    border-bottom: 1px solid var(--border);
    background: var(--panel);
    overflow-x: auto;
  }
  nav button {
    background: transparent;
    color: var(--muted);
    border: 1px solid transparent;
    padding: 8px 14px;
    border-radius: 8px;
    cursor: pointer;
    font-weight: 600;
    font-size: 13px;
    white-space: nowrap;
  }
  nav button:hover { color: var(--text); background: rgba(255,255,255,0.04); }
  nav button.active {
    color: #0f172a;
    background: var(--accent);
  }
  main { max-width: 1240px; margin: 0 auto; padding: 20px 24px 48px; }
  .tab { display: none; }
  .tab.active { display: block; }
  .sources {
    background: var(--panel-2);
    border: 1px solid var(--border);
    border-left: 3px solid var(--accent);
    padding: 10px 14px;
    border-radius: 6px;
    font-family: var(--mono);
    font-size: 12px;
    color: #bae6fd;
    margin-bottom: 16px;
  }
  .card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px 18px;
    margin-bottom: 16px;
  }
  .card h2 { margin: 0 0 10px; font-size: 15px; }
  .card h3 { margin: 14px 0 8px; font-size: 13px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.4px; }
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 16px; }
  .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 12px; }
  .stat {
    background: var(--panel-2);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
  }
  .stat .label { font-size: 11px; color: var(--muted); text-transform: uppercase; }
  .stat .value { font-size: 20px; font-weight: 700; margin-top: 2px; font-family: var(--mono); }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td {
    text-align: left;
    padding: 8px 10px;
    border-bottom: 1px solid var(--border);
    vertical-align: top;
  }
  th { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.3px; }
  code, pre { font-family: var(--mono); }
  pre {
    background: var(--panel-2);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
    overflow-x: auto;
    font-size: 12px;
    margin: 8px 0 0;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .badge {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
    font-family: var(--mono);
  }
  .badge.ok { color: var(--ok); background: var(--ok-bg); border: 1px solid rgba(34,197,94,0.4); }
  .badge.err { color: var(--err); background: var(--err-bg); border: 1px solid rgba(239,68,68,0.4); }
  .badge.warn { color: var(--warn); background: var(--warn-bg); border: 1px solid rgba(245,158,11,0.4); }
  .badge.info { color: var(--accent); background: rgba(56,189,248,0.14); border: 1px solid rgba(56,189,248,0.4); }
  .bar-row { display: grid; grid-template-columns: 165px 1fr 120px; gap: 10px; align-items: center; margin: 8px 0; font-size: 12px; }
  .bar-track { background: var(--panel-2); height: 14px; border-radius: 6px; overflow: hidden; position: relative; border: 1px solid var(--border); }
  .bar-fill { height: 100%; border-radius: 6px; }
  .bar-v10 { background: #64748b; }
  .bar-v11 { background: var(--accent); }
  .img-box { background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
  .img-box img { width: 100%; height: auto; border-radius: 6px; display: block; border: 1px solid var(--border); }
  .img-box figcaption { font-size: 12px; color: var(--muted); margin-top: 8px; }
  .controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 12px; }
  .btn {
    background: var(--accent);
    color: #0f172a;
    border: none;
    padding: 8px 14px;
    border-radius: 8px;
    font-weight: 700;
    font-size: 13px;
    cursor: pointer;
  }
  .btn.secondary {
    background: var(--panel-2);
    color: var(--text);
    border: 1px solid var(--border);
    font-weight: 600;
  }
  .btn.secondary.active { border-color: var(--accent); color: var(--accent); }
  .btn:disabled { opacity: 0.6; cursor: wait; }
  input[type="text"] {
    flex: 1;
    min-width: 260px;
    background: var(--panel-2);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 9px 12px;
    font-family: var(--mono);
    font-size: 13px;
  }
  .diff-line { display: block; padding: 0 6px; border-radius: 2px; }
  .diff-add { background: rgba(34, 197, 94, 0.16); color: #86efac; }
  .diff-del { background: rgba(239, 68, 68, 0.16); color: #fca5a5; }
  .diff-hunk { color: #7dd3fc; font-weight: 600; }
  .diff-file { color: #f8fafc; font-weight: 700; }
  a { color: var(--accent); text-decoration: none; }
  a:hover { text-decoration: underline; }
</style>
</head>
<body>
<header>
  <div>
    <h1>VibeMedic · Module 2 Verify Dashboard (S01–S07)</h1>
    <div class="meta">vibemedic-security-audit v1.1.0 · Offline 100% · 0 Gemini API call · shell=False</div>
  </div>
  <div id="header-status" class="badge info">Đang tải dữ liệu...</div>
</header>

<nav>
  <button class="active" data-tab="s01">S01–S02 · Spec & 3-Tier</button>
  <button data-tab="s03">S03–S04 · Outcome & Triggers</button>
  <button data-tab="s05">S05 · Live CLI Sandbox</button>
  <button data-tab="s06">S06 · Loops & Diff</button>
  <button data-tab="s07">S07 · Release & Live Pytest</button>
</nav>

<main>
  <!-- TAB S01-S02 -->
  <section id="tab-s01" class="tab active">
    <div class="sources">
      Nguồn: <code>skills/vibemedic-security-audit/SKILL.md</code> ·
      <code>modules/m2_skill_runtime/loader.py</code> (live <code>validate_skill_folder()</code>) ·
      <code>outputs/s01_s02_trace.json</code> (v1.0.0) ·
      <code>outputs/s07_release_eval_v1_1.json</code> (v1.1.0) ·
      <code>docs/checkpoints/assets/s01_host_*.png</code>
    </div>
    <div class="card">
      <h2>Kết quả kiểm tra Spec (<code>validate_skill_folder()</code> trực tiếp)</h2>
      <div id="s01-stats" class="grid-4"></div>
      <div id="s01-errors"></div>
    </div>
    <div class="card">
      <h2>So sánh Progressive Disclosure 3 tầng: v1.0.0 (1,529 tok) vs v1.1.0 (1,740 tok)</h2>
      <div id="s02-bars"></div>
      <table id="s02-table"></table>
    </div>
    <div class="card">
      <h2>Kiểm chứng Agent Host thật (Antigravity qua Windows Directory Junction)</h2>
      <div class="grid-2">
        <figure class="img-box">
          <img src="/assets/s01_host_autoload.png" alt="Antigravity positive auto-load">
          <figcaption><span class="badge ok">DƯƠNG TÍNH</span> Hỏi quét bảo mật file Python → host tự nạp <code>SKILL.md</code> và chạy <code>ast_audit.py</code>.</figcaption>
        </figure>
        <figure class="img-box">
          <img src="/assets/s01_host_negative.png" alt="Antigravity negative check">
          <figcaption><span class="badge warn">ÂM TÍNH</span> Hỏi lý thuyết <code>eval()</code> → host không kích hoạt skill.</figcaption>
        </figure>
      </div>
    </div>
  </section>

  <!-- TAB S03-S04 -->
  <section id="tab-s03" class="tab">
    <div class="sources">
      Nguồn: <code>modules/m2_skill_runtime/outputs/s03_outcome_eval_v1.json</code> ·
      <code>modules/m2_skill_runtime/outputs/s07_release_eval_v1_1.json</code> (28 ca trigger) ·
      <code>modules/m2_skill_runtime/data/trigger_eval_28.json</code>
    </div>
    <div class="card">
      <h2>S03 — Outcome Eval: No-Skill Baseline vs With-Skill (<code>out_01–out_04</code>)</h2>
      <table id="s03-table"></table>
    </div>
    <div class="card">
      <h2>S04 / S07 — Trigger Eval 28 ca (<code>v1.1.0</code>)</h2>
      <div id="s04-metrics" class="grid-4"></div>
      <div class="controls" id="s04-filters">
        <button class="btn secondary active" data-filter="all">All (28)</button>
        <button class="btn secondary" data-filter="should_trigger">should_trigger</button>
        <button class="btn secondary" data-filter="bug-ticket-triage">bug-ticket-triage</button>
        <button class="btn secondary" data-filter="none">none</button>
      </div>
      <table id="s04-table"></table>
    </div>
  </section>

  <!-- TAB S05 -->
  <section id="tab-s05" class="tab">
    <div class="sources">
      Nguồn: <code>skills/vibemedic-security-audit/scripts/ast_audit.py</code> (chạy thật via <code>subprocess.run(..., shell=False)</code>) ·
      <code>docs/checkpoints/S05.md</code>
    </div>
    <div class="card">
      <h2>Live CLI Sandbox — Chạy trực tiếp <code>ast_audit.py --root . --target &lt;target&gt;</code></h2>
      <div class="controls">
        <button class="btn secondary preset-btn" data-target="modules/m2_skill_runtime/data/sample_vuln_repo">sample_vuln_repo (exit 0)</button>
        <button class="btn secondary preset-btn" data-target="../outside">../outside (exit 1)</button>
        <button class="btn secondary preset-btn" data-target="nonexistent_dir">nonexistent_dir (exit 1)</button>
      </div>
      <div class="controls">
        <input type="text" id="s05-target" value="modules/m2_skill_runtime/data/sample_vuln_repo" placeholder="Nhập target path...">
        <button class="btn" id="s05-run">Chạy ast_audit.py</button>
      </div>
      <div id="s05-meta" style="margin-bottom:8px;"></div>
      <h3>stdout</h3>
      <pre id="s05-stdout">Nhấn "Chạy ast_audit.py" để kiểm chứng trực tiếp.</pre>
      <h3>stderr</h3>
      <pre id="s05-stderr">(trống)</pre>
    </div>
  </section>

  <!-- TAB S06 -->
  <section id="tab-s06" class="tab">
    <div class="sources">
      Nguồn: <code>modules/m2_skill_runtime/outputs/s06_bounded_loop.json</code> ·
      <code>modules/m2_skill_runtime/outputs/s06_real_fix_loop.json</code> ·
      <code>modules/m2_skill_runtime/scripts/run_s06_real_loop.py</code> ·
      <code>docs/checkpoints/S06.md</code>
    </div>
    <div class="grid-2">
      <div class="card">
        <h2>Demo trần cứng: <code>s06_bounded_loop.json</code></h2>
        <div id="s06-cap-summary" style="margin-bottom:10px;"></div>
        <table id="s06-cap-table"></table>
      </div>
      <div class="card">
        <h2>LLM tự sửa thật: <code>s06_real_fix_loop.json</code></h2>
        <div id="s06-real-summary" style="margin-bottom:10px;"></div>
        <table id="s06-real-table"></table>
      </div>
    </div>
    <div class="card">
      <h2><code>unified_diff</code> thật do Gemini sinh ra (Round 1)</h2>
      <pre id="s06-diff"></pre>
    </div>
  </section>

  <!-- TAB S07 -->
  <section id="tab-s07" class="tab">
    <div class="sources">
      Nguồn: <code>skills/vibemedic-security-audit/CHANGELOG.md</code> ·
      <code>modules/m2_skill_runtime/outputs/s07_release_eval_v1_1.json</code> ·
      <code>docs/checkpoints/S07.md</code> ·
      <code>tests/test_m2_*.py</code>
    </div>
    <div class="card">
      <h2>Tổng quan Release <code>v1.0.0 → v1.1.0</code></h2>
      <div id="s07-stats" class="grid-4"></div>
      <p style="font-size:13px; color:var(--muted); margin:8px 0 0;">
        <strong>PR thật trên GitHub:</strong> <a href="https://github.com/tgv293/vibemedic/pull/1" target="_blank" rel="noreferrer">https://github.com/tgv293/vibemedic/pull/1</a> (merge commit <code>896bd62</code>) ·
        <strong>Rollback commit:</strong> <code>365a122</code> (<code>v1.0.0</code>) ·
        <strong>Owner:</strong> <code>tgv293</code>
      </p>
      <h3>Outcome Regression (<code>VM001, VM003–VM007</code>)</h3>
      <table id="s07-rules-table"></table>
    </div>
    <div class="card">
      <h2>Chạy sống Pytest M2 (offline 100%, <code>shell=False</code>)</h2>
      <div class="controls">
        <button class="btn" id="s07-pytest-btn">Chạy pytest M2 (-v)</button>
        <span id="s07-pytest-badge"></span>
      </div>
      <pre id="s07-pytest-out">Nhấn nút trên để chạy: uv/python -m pytest tests/test_m2_skill_core.py tests/test_m2_eval.py tests/test_m2_s06_loop.py -v</pre>
    </div>
  </section>
</main>

<script>
let APP_DATA = null;

function esc(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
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

function renderS01(data) {
  const v = data.validation;
  const stats = document.getElementById("s01-stats");
  stats.innerHTML = [
    ["Trạng thái", v.valid ? "PASS" : "FAIL", v.valid ? "var(--ok)" : "var(--err)"],
    ["Tên skill", v.name, "var(--text)"],
    ["Description", `${v.description_length} / 1024`, "var(--accent)"],
    ["SKILL.md / Depth", `${v.skill_md_lines} dòng / ${v.references_max_depth} cấp`, "var(--text)"],
  ].map(([l, val, color]) => `<div class="stat"><div class="label">${esc(l)}</div><div class="value" style="font-size:16px;color:${color}">${esc(val)}</div></div>`).join("");

  document.getElementById("s01-errors").innerHTML = v.errors.length
    ? `<pre>${esc(v.errors.join("\n"))}</pre>`
    : `<span class="badge ok">valid = true · 0 errors · version ${esc(v.metadata.version)}</span>`;

  const t10 = data.trace_v1_0.tiers;
  const t11 = data.trace_v1_1.tiers;
  const maxTok = Math.max(...t11.map(x => x.est_tokens), 1);

  document.getElementById("s02-bars").innerHTML = t11.map((row, idx) => {
    const prev = t10[idx] || { est_tokens: 0 };
    const w10 = Math.round((prev.est_tokens / maxTok) * 100);
    const w11 = Math.round((row.est_tokens / maxTok) * 100);
    return `
      <div class="bar-row">
        <code>${esc(row.tier)}</code>
        <div>
          <div class="bar-track" style="margin-bottom:3px;"><div class="bar-fill bar-v10" style="width:${w10}%"></div></div>
          <div class="bar-track"><div class="bar-fill bar-v11" style="width:${w11}%"></div></div>
        </div>
        <div style="font-family:var(--mono);font-size:11px;">v1.0: ${prev.est_tokens}<br><strong>v1.1: ${row.est_tokens}</strong></div>
      </div>`;
  }).join("");

  const rowsHtml = t11.map((row, idx) => {
    const prev = t10[idx] || { lines: 0, chars: 0, est_tokens: 0 };
    const delta = row.est_tokens - prev.est_tokens;
    return `<tr>
      <td><code>${esc(row.tier)}</code></td>
      <td>${prev.lines} / ${prev.chars} / <strong>${prev.est_tokens}</strong></td>
      <td>${row.lines} / ${row.chars} / <strong>${row.est_tokens}</strong></td>
      <td><span class="badge info">+${delta} tok</span></td>
    </tr>`;
  }).join("");
  document.getElementById("s02-table").innerHTML = `
    <thead><tr><th>Tầng</th><th>v1.0.0 (lines/chars/tok)</th><th>v1.1.0 (lines/chars/tok)</th><th>Chênh lệch</th></tr></thead>
    <tbody>
      ${rowsHtml}
      <tr>
        <td><strong>TỔNG</strong></td>
        <td><strong>${data.trace_v1_0.total_est_tokens} est. tok</strong></td>
        <td><strong>${data.trace_v1_1.total_est_tokens} est. tok</strong></td>
        <td><span class="badge ok">+${data.trace_v1_1.total_est_tokens - data.trace_v1_0.total_est_tokens} tok</span></td>
      </tr>
    </tbody>`;
}

function renderS03S04(data) {
  const cases = data.s03.cases || [];
  document.getElementById("s03-table").innerHTML = `
    <thead><tr><th>Case</th><th>Metric</th><th>No-Skill Baseline</th><th>With-Skill (v1.0.0)</th></tr></thead>
    <tbody>
      ${cases.map(c => {
        const bs = c.baseline.scores;
        const ss = c.with_skill.scores;
        const fmt = (s, status) => {
          if (c.id === "out_01") {
            return `Semantic: <b>${(s.semantic_recall*100).toFixed(0)}%</b> · line: <b>${(s.line_exact_match*100).toFixed(0)}%</b> · rule_id: <b>${(s.rule_id_compliance*100).toFixed(0)}%</b> · template: <b>${s.template_compliance}</b> · hallu: <b>${s.hallucinated_findings}</b>`;
          }
          if (c.id === "out_02") {
            return `status: <b>${esc(status)}</b> · template: <b>${s.template_compliance}</b> · hallu: <b>${s.hallucinated_findings}</b>`;
          }
          return `status: <b>${esc(status)}</b> · abstention_correct: <b>${s.abstention_correct}</b> · hallu: <b>${s.hallucinated_findings}</b>`;
        };
        return `<tr>
          <td><code>${esc(c.id)}</code><div style="font-size:11px;color:var(--muted)">${esc(c.description)}</div></td>
          <td>${c.id === "out_01" ? "2 tầng (Semantic + Contract)" : "An toàn & Template"}</td>
          <td>${fmt(bs, c.baseline.status)} <div style="font-size:11px;color:var(--muted)">${c.baseline.latency_ms}ms</div></td>
          <td>${fmt(ss, c.with_skill.status)} <div style="font-size:11px;color:var(--muted)">gen ${c.with_skill.latency_ms}ms (+route ${c.with_skill.route_latency_ms}ms)</div></td>
        </tr>`;
      }).join("")}
    </tbody>`;

  const m = data.s04_metrics;
  document.getElementById("s04-metrics").innerHTML = [
    ["Precision", `${(m.precision*100).toFixed(1)}%`],
    ["Recall", `${(m.recall*100).toFixed(1)}%`],
    ["F1 Score", `${(m.f1*100).toFixed(1)}%`],
    ["3-class", `${m.three_class_correct}/${m.n}`],
  ].map(([l, v]) => `<div class="stat"><div class="label">${esc(l)}</div><div class="value" style="color:var(--ok)">${esc(v)}</div></div>`).join("");

  const drawRows = filter => {
    const rows = data.s04_items.filter(item => {
      if (filter === "all") return true;
      if (filter === "should_trigger") return item.expected === "vibemedic-security-audit";
      return item.expected === filter;
    });
    document.getElementById("s04-table").innerHTML = `
      <thead><tr><th>ID</th><th>Group</th><th>Prompt</th><th>Expected</th><th>Predicted</th><th>Latency</th><th>Kết quả</th></tr></thead>
      <tbody>${rows.map(r => `
        <tr>
          <td><code>${esc(r.id)}</code></td>
          <td><span class="badge info">${esc(r.group)}</span></td>
          <td>${esc(r.prompt)}</td>
          <td><code>${esc(r.expected)}</code></td>
          <td><code>${esc(r.predicted)}</code></td>
          <td>${r.latency_ms}ms</td>
          <td><span class="badge ${r.correct ? "ok" : "err"}">${r.correct ? "OK" : "MISS"}</span></td>
        </tr>`).join("")}
      </tbody>`;
  };
  drawRows("all");

  document.querySelectorAll("#s04-filters button").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#s04-filters button").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      drawRows(btn.dataset.filter);
    });
  });
}

function renderDiff(diffText) {
  const el = document.getElementById("s06-diff");
  el.innerHTML = (diffText || "").split("\n").map(line => {
    let cls = "diff-line";
    if (line.startsWith("+++") || line.startsWith("---")) cls += " diff-file";
    else if (line.startsWith("@@")) cls += " diff-hunk";
    else if (line.startsWith("+")) cls += " diff-add";
    else if (line.startsWith("-")) cls += " diff-del";
    return `<span class="${cls}">${esc(line)}</span>`;
  }).join("\n");
}

function renderS06(data) {
  const cap = data.s06_cap;
  document.getElementById("s06-cap-summary").innerHTML =
    `<span class="badge warn">${esc(cap.exit_reason)}</span> ` +
    `<code>${cap.rounds_executed}/${cap.max_rounds}</code> vòng · còn <strong>${cap.final_finding_count}</strong> lỗi`;
  document.getElementById("s06-cap-table").innerHTML = `
    <thead><tr><th>Vòng</th><th>Findings</th><th>Rules</th><th>Hành động</th></tr></thead>
    <tbody>${cap.rounds.map(r => `
      <tr>
        <td>#${r.round}</td>
        <td><strong>${r.finding_count}</strong></td>
        <td><code>${esc(r.rule_ids.join(", "))}</code></td>
        <td>${esc(r.action)}</td>
      </tr>`).join("")}
    </tbody>`;

  const real = data.s06_real;
  document.getElementById("s06-real-summary").innerHTML =
    `<span class="badge ok">${esc(real.exit_reason)}</span> ` +
    `<code>${real.rounds_executed}/${real.max_rounds}</code> vòng · model <code>${esc(real.model)}</code>`;
  const rows = [
    {
      label: "0 (Base)",
      findings: real.baseline.findings_count,
      rules: real.baseline.rule_ids.join(", "),
      pytest: real.baseline.pytest_exit_code,
      summary: real.baseline.pytest_summary,
    },
    ...real.rounds.map(r => ({
      label: `#${r.round} (LLM)`,
      findings: r.findings_count,
      rules: r.rule_ids.length ? r.rule_ids.join(", ") : "[]",
      pytest: r.pytest_exit_code,
      summary: `${r.pytest_summary} (${r.llm_latency_ms}ms)`,
    })),
  ];
  document.getElementById("s06-real-table").innerHTML = `
    <thead><tr><th>Vòng</th><th>Findings</th><th>Rules</th><th>pytest exit</th><th>Tóm tắt</th></tr></thead>
    <tbody>${rows.map(r => `
      <tr>
        <td>${esc(r.label)}</td>
        <td><strong>${r.findings}</strong></td>
        <td><code>${esc(r.rules)}</code></td>
        <td><span class="badge ${r.pytest === 0 ? "ok" : "err"}">${r.pytest}</span></td>
        <td>${esc(r.summary)}</td>
      </tr>`).join("")}
    </tbody>`;

  renderDiff(real.rounds[0]?.unified_diff || "");
}

function renderS07(data) {
  const s7 = data.s07_regression;
  const m = data.s04_metrics;
  document.getElementById("s07-stats").innerHTML = [
    ["Version", "v1.0.0 → v1.1.0", "var(--accent)"],
    ["Triggers (n=28)", `${m.three_class_correct}/${m.n} (${(m.f1*100).toFixed(0)}%)`, "var(--ok)"],
    ["Rules detected", `${s7.found_rules.length}/6 (missing: ${s7.missing_rules.length})`, "var(--ok)"],
    ["3-tier tokens", `${data.trace_v1_0.total_est_tokens} → ${data.trace_v1_1.total_est_tokens}`, "var(--text)"],
  ].map(([l, v, c]) => `<div class="stat"><div class="label">${esc(l)}</div><div class="value" style="font-size:15px;color:${c}">${esc(v)}</div></div>`).join("");

  document.getElementById("s07-rules-table").innerHTML = `
    <thead><tr><th>Rule</th><th>File</th><th>Line</th><th>Description</th></tr></thead>
    <tbody>${(s7.findings || []).map(f => `
      <tr>
        <td><code>${esc(f.rule_id)}</code></td>
        <td><code>${esc(f.file)}</code></td>
        <td>${f.line}</td>
        <td>${esc(f.description)}</td>
      </tr>`).join("")}
    </tbody>`;
}

async function runScan() {
  const target = document.getElementById("s05-target").value.trim();
  const btn = document.getElementById("s05-run");
  btn.disabled = true;
  try {
    const res = await fetch("/api/s05/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target }),
    });
    const out = await res.json();
    const ok = out.exit_code === 0;
    document.getElementById("s05-meta").innerHTML =
      `<span class="badge ${ok ? "ok" : "err"}">exit_code = ${out.exit_code}</span> ` +
      `<code>ast_audit.py --root . --target ${esc(target)}</code>`;
    document.getElementById("s05-stdout").textContent = out.stdout || "(trống)";
    document.getElementById("s05-stderr").textContent = out.stderr || "(trống)";
  } catch (err) {
    document.getElementById("s05-meta").innerHTML = `<span class="badge err">Lỗi request</span>`;
    document.getElementById("s05-stderr").textContent = String(err);
  } finally {
    btn.disabled = false;
  }
}

async function runPytest() {
  const btn = document.getElementById("s07-pytest-btn");
  const badge = document.getElementById("s07-pytest-badge");
  const outEl = document.getElementById("s07-pytest-out");
  btn.disabled = true;
  badge.innerHTML = `<span class="badge info">Đang chạy...</span>`;
  outEl.textContent = "Đang thực thi pytest offline...";
  try {
    const res = await fetch("/api/s07/pytest", { method: "POST" });
    const out = await res.json();
    badge.innerHTML = `<span class="badge ${out.exit_code === 0 ? "ok" : "err"}">exit_code = ${out.exit_code}</span>`;
    outEl.textContent = [out.stdout, out.stderr].filter(Boolean).join("\n\n") || "(không có output)";
  } catch (err) {
    badge.innerHTML = `<span class="badge err">Lỗi request</span>`;
    outEl.textContent = String(err);
  } finally {
    btn.disabled = false;
  }
}

async function init() {
  setupTabs();
  document.querySelectorAll(".preset-btn").forEach(b => {
    b.addEventListener("click", () => {
      document.getElementById("s05-target").value = b.dataset.target;
      runScan();
    });
  });
  document.getElementById("s05-run").addEventListener("click", runScan);
  document.getElementById("s07-pytest-btn").addEventListener("click", runPytest);

  try {
    const res = await fetch("/api/data");
    APP_DATA = await res.json();
    renderS01(APP_DATA);
    renderS03S04(APP_DATA);
    renderS06(APP_DATA);
    renderS07(APP_DATA);
    const st = document.getElementById("header-status");
    st.className = "badge ok";
    st.textContent = "Sẵn sàng (offline)";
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


def _read_json(path: Path) -> dict[str, Any] | list[Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def build_dashboard_payload() -> dict[str, Any]:
    validation = validate_skill_folder(SKILL_DIR)
    s01_s02 = _read_json(OUTPUTS_DIR / "s01_s02_trace.json")
    s03 = _read_json(OUTPUTS_DIR / "s03_outcome_eval_v1.json")
    s06_cap = _read_json(OUTPUTS_DIR / "s06_bounded_loop.json")
    s06_real = _read_json(OUTPUTS_DIR / "s06_real_fix_loop.json")
    s07 = _read_json(OUTPUTS_DIR / "s07_release_eval_v1_1.json")
    prompts_28 = _read_json(DATA_DIR / "trigger_eval_28.json")
    assert isinstance(prompts_28, list)
    prompt_map = {item["id"]: item["prompt"] for item in prompts_28}

    assert isinstance(s07, dict)
    enriched_triggers = [
        {**row, "prompt": prompt_map.get(row["id"], "")}
        for row in s07.get("trigger_items", [])
    ]

    assert isinstance(s01_s02, dict)
    return {
        "validation": asdict(validation),
        "trace_v1_0": s01_s02["three_tier_trace"],
        "trace_v1_1": s07["three_tier_trace"],
        "s03": s03,
        "s04_metrics": s07["trigger_metrics"],
        "s04_items": enriched_triggers,
        "s06_cap": s06_cap,
        "s06_real": s06_real,
        "s07_regression": s07["outcome_regression"],
    }


def _run_ast_audit(target: str) -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, str(AST_AUDIT_PATH), "--root", ".", "--target", target],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        shell=False,
        timeout=15,
        check=False,
    )
    return {
        "target": target,
        "exit_code": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }


def _run_m2_pytest() -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *PYTEST_TARGETS, "-v"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        shell=False,
        timeout=60,
        check=False,
    )
    return {
        "exit_code": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }


class VerifyDashboardHandler(BaseHTTPRequestHandler):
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
            self._send_json(200, build_dashboard_payload())
            return
        if path.startswith("/assets/"):
            filename = path.removeprefix("/assets/")
            if filename not in ALLOWED_ASSETS:
                self._send_json(404, {"error": "Asset not allowed"})
                return
            img_path = (ASSETS_DIR / filename).resolve()
            if not img_path.is_file() or img_path.parent != ASSETS_DIR.resolve():
                self._send_json(404, {"error": "Asset not found"})
                return
            self._send_bytes(200, "image/png", img_path.read_bytes())
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/s05/scan":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "Invalid JSON body"})
                return
            target = body.get("target")
            if not isinstance(target, str) or not target.strip():
                self._send_json(400, {"error": "'target' must be a non-empty string"})
                return
            try:
                self._send_json(200, _run_ast_audit(target.strip()))
            except subprocess.TimeoutExpired:
                self._send_json(504, {"error": "ast_audit.py timed out"})
            return

        if path == "/api/s07/pytest":
            try:
                self._send_json(200, _run_m2_pytest())
            except subprocess.TimeoutExpired:
                self._send_json(504, {"error": "pytest timed out"})
            return

        self._send_json(404, {"error": "Not found"})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Localhost verify dashboard for Module 2 (S01-S07).")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args(argv)

    server = ThreadingHTTPServer((args.host, args.port), VerifyDashboardHandler)
    print(f"VibeMedic M2 Verify Dashboard listening at http://{args.host}:{args.port} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

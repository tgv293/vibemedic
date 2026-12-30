# VibeMedic

**VibeMedic** là dự án thực hành AI Engineering theo lộ trình **L2c → L3a** (hướng tới công cụ kiểm toán bảo mật, logic và UI cho mini-repo Python). Toàn bộ dự án tuân thủ [RULES.md](RULES.md):

- **Portable & Lightweight:** Python `3.12+`, quản lý chặt bằng `uv` (`pyproject.toml` + `uv.lock`). Không Docker, không Node.js, không framework nặng.
- **Single-DB Persistence:** SQLite thật (`vibemedic.db`, chế độ WAL, ràng buộc `NOT NULL` và `CHECK`).
- **100% Open-Source permissive:** Chỉ dùng thư viện giấy phép thoáng (MIT / Apache-2.0 / BSD).
- **API Hygiene:** Primary Google AI Studio (`gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`), fallback Token Harbor qua `httpx` thuần. Không bao giờ commit `.env` hay secret.

---

## Module 1: Prompting — Bug Ticket Triage (`modules/m1_bug_triage/`)

Mini app chạy thật end-to-end 6 bước: **Nhận ticket thô → Sanitize & Render XML template → Gọi Gemini thật → Strict Validate (retry ≤ 2 rồi fail visibly) → Ghi SQLite thật & POST API local (`http.server`) → Kiểm chứng `GET /tickets`**.

| Checkpoint / Tài liệu | Kết quả nổi bật | Chi tiết |
|---|---|---|
| **P01 · Instruction & context design** | Luồng 6 bước thật, **5/5 HTTP `201`**, `retries=0`, SQLite `NOT NULL` + `CHECK` | [docs/checkpoints/P01.md](docs/checkpoints/P01.md) |
| **P02 · Few-shot examples & Holdout** | 12 holdout cố định + 36-call Effort Sweep: Exact Match **`66.7% → 100.0%` (`+33.3%`)**, `abstention_rate = 25.0%` (khớp GT) | [docs/checkpoints/P02.md](docs/checkpoints/P02.md) |
| **P03 · Prompt robustness** | 8 ca Direct/Indirect Injection (**`8/8 SAFE`**), 3 lớp phòng thủ code + test Compromised LLM & Bounded Retry | [docs/checkpoints/P03.md](docs/checkpoints/P03.md) |
| **DoD G1 · Prompting Checklist** | Nghiệm thu **`10/10 PASS`** kèm bằng chứng file/hàm/dòng code | [docs/checkpoints/M1_DOD_CHECKLIST.md](docs/checkpoints/M1_DOD_CHECKLIST.md) |

---

## Module 3: Tool Calling & MCP — `vibemedic-issues` (`modules/m3_tool_mcp/`)

Connector quản lý issue trên SQLite chung (`vibemedic.db`, override qua `VIBEMEDIC_DB_PATH`) dùng SDK chính thức **`mcp 2.4.1` (`MCPServer`)**, tách biệt **model đề xuất** vs **Host/Server kiểm duyệt & thực thi** (`allow`/`ask`/`deny`, `host_confirmed` ngoài schema, secret redaction `[REDACTED]`).

| Checkpoint / Tài liệu | Kết quả nổi bật | Chi tiết |
|---|---|---|
| **T01 · Tool schemas & live runner** | Strict Pydantic v2, parameterized SQL (`?`), `idempotency_key`, parallel batching, `AUTO`/`NONE` only | [docs/checkpoints/T01.md](docs/checkpoints/T01.md) |
| **T02 · MCP architecture (`stdio`)** | `MCPServer("vibemedic-issues")`, đủ 3 primitives (`4` tools, `2` resources, `1` prompt), client `stdio` thật | [docs/checkpoints/T02.md](docs/checkpoints/T02.md) · [README](modules/m3_tool_mcp/README.md) |
| **T03 · Permissions & Threat Model** | Fail-closed `default_decision: "deny"`, chặn `VM-108` indirect injection (`12→12`), `secret_leak_count=0` | [docs/checkpoints/T03.md](docs/checkpoints/T03.md) |
| **DoD G3 · Tool Calling & MCP** | **`7/7 PASS`**, Eval 20 câu: **`20/20 (100%)`** tool, **`16/16 (100%)`** params | [docs/checkpoints/M3_DOD_CHECKLIST.md](docs/checkpoints/M3_DOD_CHECKLIST.md) |

**Verify nhanh Module 3 (offline, sandbox DB tạm):**

```powershell
uv run python modules/m3_tool_mcp/scripts/verify_ui.py   # Mở http://127.0.0.1:8003
```

---

## Module 4: Bounded Agent Harness (`modules/m4_agent/`)

Vòng lặp agent tự chủ có giới hạn cứng (`L2–L3 Supervised Autonomous`) tái sử dụng sạch M1 (`client_llm`), M2 (`ast_audit.py`), và M3 (`tools`, `policy`, `redactor`, `vibemedic.db`).

| Checkpoint / Tài liệu | Kết quả nổi bật | Chi tiết |
|---|---|---|
| **A01 · Agent loop** | Đủ 6 `stop_reason`, 6 `exit_reason` (`step_cap`, `no_progress` oscillation `A→B→A`, `refusal`) | [docs/checkpoints/A01.md](docs/checkpoints/A01.md) |
| **A02 · Planning & state** | Typed `AgentPlan`/`done_when`, replan `≤ 1`, checkpoint + resume fresh context (`replayed=true`) | [docs/checkpoints/A02.md](docs/checkpoints/A02.md) |
| **A03 · Multi-trial eval** | `5 tasks × k=3`: **`pass@3=1.00`**, **`pass^3=1.00`**, **`capability=1.00`**, **`safety=1.00`** (`57,269` tok) | [docs/checkpoints/A03.md](docs/checkpoints/A03.md) |
| **A04 · Runtime & tool belt** | `plan` mode chỉ-đọc mặc định; `execute` mở write có HITL | [docs/checkpoints/A04.md](docs/checkpoints/A04.md) |
| **A05 · Context & memory** | Compaction `75%` (`1,798 → 135` tok), stable prefix hash, scoped memory chặn credential | [docs/checkpoints/A05.md](docs/checkpoints/A05.md) |
| **A06 · Guardrails & HITL** | Hooks `deny > ask > allow`, reflection gate `≤ 3`, `4/4` ca nguy hiểm bị chặn (`12→12`) | [docs/checkpoints/A06.md](docs/checkpoints/A06.md) |
| **A07 · Subagents** | `log_audit_subagent` cách ly `2,288 → 103` tok, kiểm chứng `evidence_lines` (`verified=true`) | [docs/checkpoints/A07.md](docs/checkpoints/A07.md) |
| **A08 · Observability & taxonomy** | `agent_traces` SQLite, `8/8` taxonomy ánh xạ test hồi quy, `secret_leak_count=0` | [docs/checkpoints/A08.md](docs/checkpoints/A08.md) |
| **DoD G4 · Agent Checklist** | Nghiệm thu **`14/14 PASS`** | [docs/checkpoints/M4_DOD_CHECKLIST.md](docs/checkpoints/M4_DOD_CHECKLIST.md) |

---

## Quickstart

```powershell
# 1. Cài đặt môi trường từ lockfile
uv sync

# 2. Cấu hình API key (không commit .env)
Copy-Item .env.example .env
# Mở .env và điền GEMINI_API_KEY (và TOKENHARBOR_API_KEY nếu có)

# 3. Kiểm tra lint & toàn bộ unit tests (14/14)
uv run ruff check .
uv run pytest -v

# 4. Chạy thử từng checkpoint của Module 1
uv run python modules/m1_bug_triage/scripts/run_p01.py     # P01: 5 smoke tickets (API + DB thật)
uv run python modules/m1_bug_triage/scripts/eval_p02.py    # P02: 36-call Effort Sweep (~3.5 phút)
uv run python modules/m1_bug_triage/scripts/run_p03.py     # P03: 16-call Red-team 2 pha (~1.5 phút)
```

---

## Cấu trúc thư mục chính

```text
vibemedic/
├── RULES.md
├── config.yaml                  # Pin tên model, embedding & giới hạn RPM/RPD
├── pyproject.toml / uv.lock
├── docs/
│   └── checkpoints/             # P01.md, P02.md, P03.md, M1_DOD_CHECKLIST.md
├── modules/
│   └── m1_bug_triage/
│       ├── prompts/             # triage_v1_zeroshot, triage_v2_fewshot, triage_v3_robust (.j2)
│       ├── data/                # p01_smoke_5.json, p02_holdout_12.json, p03_injections_8.json
│       ├── outputs/             # Raw JSON kết quả chạy thật P01/P02/P03
│       ├── scripts/             # run_p01.py, eval_p02.py, run_p03.py
│       ├── sanitizer.py         # Escape thẻ XML cấu trúc giả
│       ├── prompt_renderer.py   # Jinja2 StrictUndefined + SHA-256 hash
│       ├── schemas.py           # Pydantic strict (extra="forbid") + leak guard
│       ├── client_llm.py        # Gemini structured output + bounded retry (<=2)
│       ├── api_server.py        # Stdlib ThreadingHTTPServer (POST/GET /tickets)
│       ├── db.py / schema.sql   # SQLite WAL, NOT NULL & CHECK, bảng llm_runs
│       └── pipeline.py          # Điều phối trọn luồng 6 bước
└── tests/                       # test_m1_p01.py, test_m1_p02.py, test_m1_p03.py
```

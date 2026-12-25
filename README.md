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
| **Study Notes (Tự học & phản biện)** | Lý thuyết → Code thật, bài học thực chiến & câu hỏi tự vấn 1:1 | [P01](docs/study_notes/P01_learnings.md) · [P02](docs/study_notes/P02_learnings.md) · [P03](docs/study_notes/P03_learnings.md) |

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
│   ├── checkpoints/             # P01.md, P02.md, P03.md, M1_DOD_CHECKLIST.md
│   └── study_notes/             # P01_learnings.md → P03_learnings.md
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

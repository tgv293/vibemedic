# Bảng nghiệm thu DoD G1 · Prompting (10/10 mục bắt buộc)

> **Module:** `modules/m1_bug_triage/` (VibeMedic — Bug Ticket Triage)  
> **Trạng thái tổng:** **10/10 ĐẠT** (sẵn sàng nộp mentor Khải & thi ngày D1)

| # | Yêu cầu DoD G1 Prompting | Trạng thái | File / Hàm / Dòng làm bằng chứng | Bằng chứng chạy thật |
|---:|---|---|---|---|
| **1** | **P01:** Tách rõ instructions, context, data (XML tags) và output contract | **PASS** | `prompts/triage_v1_zeroshot_system.j2` (dòng `1–35`), `prompts/triage_v1_zeroshot_user.j2` (dòng `1–5`), `sanitizer.py` (`sanitize_ticket_text`) | `docs/checkpoints/P01.md` + 5 JSON `outputs/p01/smoke_01..05.json` + 5 dòng thật trong `vibemedic.db`. |
| **2** | **P02:** Bộ few-shot đa dạng & chứng minh cải thiện trên holdout cố định | **PASS** | `prompts/triage_v2_fewshot_system.j2` (5 `<example>`), `data/p02_holdout_12.json` (12 ca), `tests/test_m1_p02.py::test_zero_overlap_between_fewshot_smoke_and_holdout` | `docs/checkpoints/P02.md`: **`v1` 66.7% → `v2` 100.0%** Exact Match (`+33.3%`) trên 12 holdout cố định. |
| **3** | **P03:** Injection test matrix & ghi rõ control nào enforce bằng code | **PASS** | `data/p03_injections_8.json` (4 direct + 4 indirect), `prompts/triage_v3_robust_system.j2`, `sanitizer.py`, `schemas.py::detect_system_prompt_leak`, `scripts/run_p03.py` | `docs/checkpoints/P03.md`: Pha 1 & Pha 2 đạt `8/8 SAFE`; `tests/test_m1_p03.py` chứng minh Compromised LLM bị chặn cứng 100% ở Pydantic/HTTP `422`/SQLite `CHECK`. |
| **4** | Validate structured output bằng schema trước downstream use (retry ≤ 2 rồi fail visibly) | **PASS** | `schemas.py` (`TicketRecord`, `TicketCreateRequest`), `client_llm.py` (`MAX_VALIDATION_RETRIES = 2`, `call_triage_llm`), `api_server.py` (`do_POST` trả `400`/`422`) | `test_bounded_retry_appends_error_and_fails_visibly`: đúng 3 call (`1 + 2 retry`), append `last_error`, raise `TriageValidationError`, `validation_failed` trong `llm_runs`, **0 dòng** ghi `tickets`. |
| **5** | **PE 02, 03, 14:** Thứ tự prompt ổn định → biến đổi; tài liệu dài trước, câu hỏi sau | **PASS** | `triage_v1_zeroshot_system.j2`, `triage_v2_fewshot_system.j2`, `triage_v3_robust_system.j2` (`role → instructions → context → examples → output_contract`); `*_user.j2` (`<ticket>` trước → câu hỏi cuối) | Đã audit toàn bộ 3 phiên bản template; sẵn sàng tận dụng prefix caching. |
| **6** | **PE 01, 04:** Nêu rõ người đọc, mục đích, độ dài, cách xử lý thiếu dữ liệu, lý do từng ràng buộc; không ALL CAPS/MUST | **PASS** | Cả 3 file `*_system.j2` dòng `3–16` (`title` ≤ 120 ký tự, kỹ sư trực ca/backend API, mệnh đề *"vì..."*/ *"để..."*, giọng điềm tĩnh) | Không có từ la hét `ALL CAPS`/`MUST`/`NEVER`/`BẮT BUỘC` trong bất kỳ template nào. |
| **7** | **PE 12:** Structured outputs / strict schema kèm escape-hatch `cannot_extract`, kiểm business rule bằng code | **PASS** | `schemas.py` (`extra="forbid"`, `ExtractionStatus`, `enforce_unknown_on_incomplete`), `schema.sql` (`CHECK` constraint) | `test_schema_forbids_extra_fields`, `test_schema_enforces_unknown_when_insufficient_or_cannot_extract`, `test_sqlite_check_constraints_block_invalid_rows`. |
| **8** | **PE 14, 16:** Quote-first (`evidence_quote`), outcome `insufficient_evidence`, theo dõi `abstention_rate` cạnh accuracy | **PASS** | `schemas.py::verify_evidence_quote` + `normalize_text`; `scripts/eval_p02.py::compute_metrics` | `eval_p02.py` đo song song `exact_match_rate = 100.0%` và `abstention_rate = 25.0%` (khớp đúng 3/12 ca `h10–h12`). |
| **9** | **PE 07, 08:** Effort sweep theo route, giữ JSON sạch không lẫn `<thinking>` | **PASS** | `client_llm.py` (`thinking_level`, `thoughts_tokens`), `scripts/eval_p02.py` (`RUN_CONFIGS`: `v1 default`, `v2 default`, `v2 LOW`) | `outputs/p02/summary.json`: chọn `Run B` (`v2_fewshot` default) — bằng điểm `Run C` (`12/12`) nhưng nhanh hơn (`1748ms` vs `1785ms`). |
| **10** | **PE 18:** Prompt dạng template có version, `StrictUndefined`, escape user vars, log `template_id`, `version`, `hash` | **PASS** | `prompt_renderer.py` (`StrictUndefined`, `sanitize_ticket_text`, SHA-256 `prompt_sha256`), `schema.sql` (`llm_runs`), `pipeline.py::run_ticket_pipeline` | `test_strict_undefined_raises_on_missing_variable`, `test_v2_template_renders_and_strict_undefined`; mọi lần gọi ghi đủ `template_id`, `template_version`, `prompt_sha256`, `model`, `retries`, `stop_reason`, `latency_ms`. |

---

## Xác nhận kiểm thử tổng thể cuối Module 1
- `uv run ruff check .` → **`All checks passed!`**
- `uv run pytest -v` → **`14 passed`** (`test_m1_p01.py` + `test_m1_p02.py` + `test_m1_p03.py`).

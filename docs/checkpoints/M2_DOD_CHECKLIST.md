# Bảng nghiệm thu DoD G2 · Skill (6/6 mục bắt buộc)

> **Skill:** `skills/vibemedic-security-audit/` (`v1.1.0`, owner: `tgv293`)  
> **Trạng thái tổng:** **6/6 ĐẠT** (sẵn sàng nộp sau khi bạn tự mở PR `v1.1.0` & thi ngày D3)

| # | Yêu cầu DoD G2 · Skill | Trạng thái | File / Hàm / Dòng làm bằng chứng | Bằng chứng chạy thật |
|---:|---|---|---|---|
| **1** | **S01:** Spec-valid skill folder (`name` rules, `description ≤ 1,024` chars, folder name matches) | **PASS** | `skills/vibemedic-security-audit/SKILL.md`, `modules/m2_skill_runtime/loader.py::validate_skill_folder`, `tests/test_m2_skill_core.py::test_vibemedic_skill_passes_spec_validation` | `docs/checkpoints/S01.md`: `valid=True`, `name=vibemedic-security-audit`, `desc_len=542 ≤ 1,024`, `SKILL.md=45 < 250` + trace LLM kích hoạt thật `out_01`. |
| **2** | **S02:** Three-tier loading trace & `SKILL.md` dưới kích thước khuyến nghị | **PASS** | `modules/m2_skill_runtime/loader.py::trace_three_tier_loading`, `outputs/s01_s02_trace.json`, `outputs/s07_release_eval_v1_1.json` | `docs/checkpoints/S01.md` & `S07.md`: `T1=192`, `T2=718`, `T3 ref=513`, `T3 script stdout=317` (`total=1,740` est. tok); `references/` sâu `1` cấp. |
| **3** | **S03, S04:** Passes trigger tests (`should` / `should-not`) & beats no-skill baseline on outcome evaluations | **PASS** | `data/trigger_eval_24.json`, `data/trigger_eval_28.json`, `scripts/eval_triggers_s04.py`, `scripts/eval_outcome_s03.py` | `S04.md`: **`P=100% / R=100% / F1=100%`** (`24/24` ở `v1.0.0`, **`28/28`** ở `v1.1.0`). `S03.md`: `rule_id_compliance` **`0% → 100%`**, `template_compliance` **`False → True`**, `abstention_correct=True` (`out_03`, `out_04`). |
| **4** | **S05:** Documents permission scope and degree of freedom for every script | **PASS** | `skills/vibemedic-security-audit/scripts/ast_audit.py`, `docs/checkpoints/S05.md` (bảng High/Medium/Low, ghi chú `allowed-tools: read_file python`, retry policy, peer review checklist) | `test_ast_audit_rejects_path_traversal_and_missing_target`, `test_vm007_yaml_load_detects_unsafe_and_ignores_safe` (0 FP), `test_ast_audit_rejects_escaping_symlink` (`skipif` trên Windows). |
| **5** | **S06:** `SKILL.md` contains bounded feedback loops and a default workflow | **PASS** | `skills/vibemedic-security-audit/SKILL.md` (checklist 5 bước + loop cap ≤ 3), `assets/report-template.md`, `outputs/s06_bounded_loop.json` | `docs/checkpoints/S06.md`: `rounds_executed=3/3`, `exit_reason="max_rounds_reached"`, dừng sạch & báo cáo 2 finding còn lại (`VM003`, `VM005`). |
| **6** | **S07:** Skill has owner, version, changelog and release evaluation | **PASS** | `SKILL.md` (`owner: tgv293`, `version: "1.1.0"`), `CHANGELOG.md`, nhánh `feat/m2-skill-v1.1.0`, `scripts/eval_release_s07.py`, `outputs/s07_release_eval_v1_1.json` | [PR #1 (Merged `896bd62`)](https://github.com/tgv293/vibemedic/pull/1) & `docs/checkpoints/S07.md`: so sánh đầy đủ `v1.0.0` vs `v1.1.0` (eval + 3-tier token + rollback policy `365a122`). |

---

## Kiểm tra tự động cuối Module 2
- `uv run ruff check .` → **`All checks passed!`**
- `uv run pytest -v` → **`21 passed, 1 skipped`** (đủ toàn bộ M1 + M2).

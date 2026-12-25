# Ghi chú tự học chuyên sâu — Module 2: Skill (`S01`–`S07`)

> **Skill thực tế:** `skills/vibemedic-security-audit/` (`v1.0.0 → v1.1.0`)  
> **Mục tiêu:** Ôn chắc kiến thức G2 để tự tin thi ngày D3 và nối mạch lên Module 3 (`Tool Calling & MCP`).

---

## 1. Bản đồ Lý thuyết (`S01`–`S07`) → Code thật

| Checkpoint | Khái niệm cốt lõi | File / Hàm thật |
|---|---|---|
| **S01** | Agent Skill anatomy (`SKILL.md`, `name` khớp folder, `description ≤ 1,024` chars ngôi thứ 3) | `skills/vibemedic-security-audit/SKILL.md`, `modules/m2_skill_runtime/loader.py::validate_skill_folder` |
| **S02** | Three-tier loading (`metadata → body → references/ & script stdout`) | `modules/m2_skill_runtime/loader.py::trace_three_tier_loading` (`T1=192`, `T2=718`, `T3=513+317` tok) |
| **S03** | Evaluation-driven skill dev (No-skill baseline vs With-skill, safety checks) | `scripts/eval_outcome_s03.py`, `docs/checkpoints/S03.md` |
| **S04** | Description = routing signal (`what + when + when NOT`, ≥ 20 prompt có nhãn) | `data/trigger_eval_28.json`, `scripts/eval_triggers_s04.py` (`P=100% / R=100% / F1=100%`) |
| **S05** | Runtime privileges, Degree of Freedom (`High/Medium/Low`), fail-closed script | `scripts/ast_audit.py`, `docs/checkpoints/S05.md` (`VM001`–`VM007`, stdlib `ast`) |
| **S06** | Ordered workflow, decision points, template, bounded loop cap (`≤ 3`) | `SKILL.md`, `assets/report-template.md`, `outputs/s06_bounded_loop.json` |
| **S07** | Skill as governed code (owner, semver, changelog, rollback, release eval PR) | `CHANGELOG.md`, nhánh `feat/m2-skill-v1.1.0`, `scripts/eval_release_s07.py`, `S07.md` |

---

## 2. Bài học thực chiến đắt giá ở Module 2

1. **Skill không đánh bại baseline bằng "phép màu" mà bằng tính *tất định*:** Ở `S03`, cả Baseline lẫn With-skill đều có `semantic_recall = 100%` trên `sample_vuln_repo` nhỏ, nhưng Baseline đạt **`0%` `rule_id_compliance`** và **`False` `template_compliance`**, trong khi With-skill đạt **`100%` cả hai** và còn sinh báo cáo nhanh hơn (`1977ms` vs `2828ms`).
2. **Nạp 3 tầng tiết kiệm mạnh context:** Lúc startup agent chỉ cần nạp `tier_1_metadata` (`~192` est. tokens) cho mỗi skill thay vì cả `SKILL.md` + `references/` + source code của script.
3. **Transient retry (backoff + jitter) cứu mạng thật:** Ở cả `S04` lẫn `S07` đều gặp lỗi tạm thời `503 UNAVAILABLE` của Gemini free tier. Cơ chế retry có backoff + jitter đã tự phục hồi trơn tru đúng chuẩn `Gateway standard (x1)`.
4. **Test 2 chiều chống False Positive:** Khi thêm `VM007` (`yaml.load`), unit test phải kiểm tra cả ca **phải bắt** (`yaml.load(raw)`, `UnsafeLoader`, `Loader`) lẫn ca **không được báo oan** (`yaml.safe_load`, `SafeLoader`, `CSafeLoader`).

---

## 3. Sáu câu hỏi phản biện kiểu Mentor Khải (Ôn thi D3)

**Câu 1:** Sự khác biệt bản chất giữa **Skill**, **Tool/MCP** và **Hook** là gì?
<details><summary>Xem gợi ý đáp án</summary>

**Skill** là *kiến thức & quy trình* được nạp vào context (`SKILL.md`, `references/`). **Tool/MCP** là *thao tác kết nối hệ thống bên ngoài* mà host thực thi khi model đề xuất. **Hook** là *mã kiểm soát tất định* không nằm trong context, chạy ở các sự kiện vòng đời để chặn/validate/log bắt buộc.
</details>

**Câu 2:** Tại sao `tier_3_script_stdout` lại chỉ đưa `stdout` JSON (`~317` tokens) vào context mà không đưa toàn bộ file `ast_audit.py`?
<details><summary>Xem gợi ý đáp án</summary>

Để **tiết kiệm context window** và giữ agent tập trung vào **dữ liệu thật** (danh sách lỗ hổng, file, số dòng) thay vì bị phân tâm đọc hàng trăm dòng logic parser. Nếu cần kiểm tra an toàn code của script, đó là việc của **PR peer review**, không phải việc nhồi vào context mỗi lần chạy.
</details>

**Câu 3:** Nếu ở `S03`, baseline không skill cũng nhận diện đủ `5/5` lỗ hổng bảo mật trên `sample_vuln_repo`, vậy tại sao ta vẫn cần xây `vibemedic-security-audit`?
<details><summary>Xem gợi ý đáp án</summary>

Vì trong hệ thống production, backend và đồng đội cần **tính lặp lại & hợp đồng dữ liệu (contract)**: đúng mã `VM001`–`VM007` (`0% → 100%`), đúng format `assets/report-template.md` (`False → True`), quét tất định không bỏ sót khi repo phình lớn, và kiểm soát chặt giới hạn vòng lặp + quyền.
</details>

**Câu 4:** Vì sao `description` của `SKILL.md` bắt buộc phải viết ở ngôi thứ 3 và nêu thêm vế *"Do not use for..."*?
<details><summary>Xem gợi ý đáp án</summary>

Ở startup, router của agent chỉ thấy danh sách `name` + `description` (Tier 1). Viết ngôi thứ 3 nhất quán và nêu rõ **không dùng khi nào** (như *lý thuyết bảo mật chung, bug ticket triage, JS/SQL thuần*) giúp giảm mạnh **false positive** khi có nhiều skill gần nghĩa cùng cài đặt (đạt `28/28` ở `S07`).
</details>

**Câu 5:** Tại sao trong `ast_audit.py`, ta chọn **Degree of Freedom = Low** và chặn cứng `..` / symlink thoát root thay vì dặn trong prompt *"chỉ quét file trong thư mục dự án"*?
<details><summary>Xem gợi ý đáp án</summary>

Vì câu dặn trong prompt chỉ là xác suất, còn **path traversal** là rủi ro bảo mật. Các thao tác dễ hỏng hoặc nhạy cảm phải đóng gói thành **script cố định (Low freedom)** với chốt chặn fail-closed bằng code (`_validate_target_path`), và **không retry** khi gặp lỗi bảo mật.
</details>

**Câu 6:** Khi nâng cấp từ `v1.0.0` lên `v1.1.0` ở `S07`, những bằng chứng tối thiểu nào cần gắn vào PR trước khi merge?
<details><summary>Xem gợi ý đáp án</summary>

1. Thông tin `owner`, semver mới (`1.1.0`), `CHANGELOG.md` và **rollback plan** (`365a122`).
2. Kết quả **spec validation + 3-tier token trace** trước/sau (chứng minh không phình context).
3. Kết quả **unit test 2 chiều** (bắt lỗi mới + 0 false positive).
4. Kết quả **release regression eval** (`trigger 28/28` + `outcome VM001–VM007`) chứng minh **0% regression** so với `v1.0.0`.
</details>

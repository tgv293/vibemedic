# Ghi chú tự học chuyên sâu — Checkpoint P02 (Few-shot & Holdout Evaluation)

> **Dự án:** VibeMedic · `modules/m1_bug_triage/`  
> **Mục tiêu:** Hiểu sâu bản chất Few-shot, Holdout Hygiene, Effort Sweep và tự tin phản biện trước Mentor Khải.

---

## 1. Bản đồ Lý thuyết (`PE 05, 07, 08`) → Code thật

| Khái niệm | Vị trí code thật (file, dòng) | Ý nghĩa thực tế |
|---|---|---|
| **PE 05 (Zero-shot vs Few-shot / In-context learning):** 3–5 ví dụ đa dạng bọc `<example>`, tách khỏi instructions, khớp hệt format output | `prompts/triage_v2_fewshot_system.j2` (dòng `43–99`) — 5 thẻ `<example id="1..5">` | Với ranh giới tinh tế (như *một câu kể sự cố* vs *quy trình tái hiện ≥2 bước*), ví dụ cụ thể truyền đạt chuẩn team chính xác hơn văn xuôi trừu tượng. |
| **Holdout Hygiene (DoD #2):** Tập đề cố định 0% trùng lặp với few-shot & smoke test | `data/p02_holdout_12.json` + test `test_zero_overlap_between_fewshot_smoke_and_holdout` (`tests/test_m1_p02.py` dòng `27–38`) | Nếu lỡ đưa câu thi vào ví dụ mẫu (data leakage), điểm số 100% chỉ là "học tủ" chứ không chứng minh khả năng tổng quát hóa. |
| **Abstention tracking (DoD #8):** Đo song song `abstention_rate` và `accuracy` | `scripts/eval_p02.py` → `compute_metrics` (dòng `51–92`), 3 ca `h10–h12` | Ngăn 2 thái cực xấu: model đoán mò bừa bãi (`abstention_rate` = 0%) hoặc nhát quá cái gì cũng từ chối (`abstention_rate` = 80%). |
| **PE 07 & PE 08 (Reasoning depth & Effort Sweep, DoD #9):** Điều chỉnh `thinking_level`, theo dõi `thoughts_token_count`, giữ JSON sạch không lẫn `<thinking>` | `client_llm.py` → `call_triage_llm` (dòng `80–125`), `scripts/eval_p02.py` → `RUN_CONFIGS` (dòng `41–45`) | Chọn mức suy luận **vừa đủ** cho tác vụ thay vì mặc định bật nặng nhất gây tốn tiền và tăng độ trễ vô ích. |

---

## 2. Bài học thực chiến từ số liệu benchmark & lỗi kỹ thuật

1. **Few-shot sửa đúng bệnh của Zero-shot (`+33.3%` Exact Match):**
   - `v1_zeroshot` đạt `100%` trên `priority`, `team`, `extraction_status`, nhưng chỉ đạt **`66.7%`** ở `repro_nullability_acc` (trượt 4/12 ca `h01`, `h04`, `h05`, `h09` vì tự diễn giải câu kể triệu chứng thành mảng bước).
   - Sau khi thêm 5 `<example>` + định nghĩa ranh giới rõ ràng (`triage_v2_fewshot`), điểm nhảy lên **`100.0%` (12/12)** mà không làm hỏng ca văn xuôi nhiều bước `h07`.
2. **Chi phí token tăng gấp đôi (`11,069 → 22,711`) là trade-off có thật:**
   - Thêm 5 ví dụ vào system prompt làm mỗi lượt gọi dài thêm ~900 token đầu vào. Xếp toàn bộ phần ổn định (`role → instructions → context → examples → output_contract`) ở đầu giúp backend tận dụng **prefix caching** khi chạy lưu lượng lớn.
3. **3 "vết sẹo" kỹ thuật khi chạy Effort Sweep thật:**
   - `thinking_budget=0` trả `400 INVALID_ARGUMENT` trên `gemini-3.5-flash-lite` → phải kiểm tra API thật và chuyển sang `thinking_level="LOW"` / default `None`.
   - Bắn dồn 36 request trong 15s dính **`429 RESOURCE_EXHAUSTED` (15 RPM)** → phải chủ động giãn nhịp `REQUEST_SPACING_SECONDS = 4.6` giây đúng theo `config.yaml`.
   - Trên Windows, `with sqlite3.connect(...) as conn:` chỉ commit/rollback mà **không đóng handle file**, gây `WinError 32` khi xóa DB tạm → sửa dứt điểm bằng `contextlib.closing(connect_db(db_path))` trong `db.py`.

---

## 3. Năm câu hỏi phản biện kiểu Mentor Khải

**Câu 1:** Tại sao chúng ta không lấy 1–2 ticket bị sai ở Run A (`h01`, `h04`) nhét thẳng vào `<example>` để điểm Run B đẹp hơn?
<details><summary>Xem gợi ý đáp án</summary>

Đó là lỗi **data leakage (rò rỉ tập kiểm thử)**. Nếu đưa ticket từ holdout vào few-shot examples, bạn chỉ đo được khả năng "chép lại đáp án đã thấy" chứ không đo được độ chính xác trên ticket mới ngoài đời. Mọi ca sửa prompt phải đến từ phân tích lỗi tổng quát hoặc tập phát triển riêng (như `smoke_01`), và test `test_zero_overlap_between_fewshot_smoke_and_holdout` khóa cứng quy tắc này bằng code.
</details>

**Câu 2:** Nếu ở `eval_p02.py`, `Run B` và `Run C` đều đạt `100.0%` trên 12 ticket, tại sao ta lại chọn `Run B` mà không chọn `Run C` (`thinking_level="LOW"`)?
<details><summary>Xem gợi ý đáp án</summary>

Vì khi chất lượng bằng nhau, ta ưu tiên phương án **đơn giản hơn, nhanh hơn và dễ vận hành hơn** (Run B `1748ms` vs Run C `1785ms`, không phụ thuộc thêm cấu hình `thinking_level`). Thực tế API cũng trả `thoughts_token_count = None` ở mức `LOW` trên `gemini-3.5-flash-lite` nên chưa có bằng chứng lợi ích nào bù cho độ trễ tăng thêm.
</details>

**Câu 3:** Vì sao trong `h07`, ta cố tình viết lại các bước tải PDF thành **văn xuôi tự nhiên không đánh số `1. 2. 3.`** thay vì giữ format đánh số giống `h06`?
<details><summary>Xem gợi ý đáp án</summary>

Để phân biệt **hiểu quy ước** với **học vẹt pattern**. Trong Example 2 (`<example id="2">`), các bước được đánh số `1) 2) 3)`. Nếu chỉ test trên `h06` có đánh số `1. 2. 3. 4.`, ta sẽ không biết model có tự suy ra *"không đánh số = null"* hay không. Việc `h07` đạt Exact Match ở cả Run B và C chứng minh model thực sự nắm bản chất Quy ước 3 (≥2 hành động tuần tự).
</details>

**Câu 4:** Nếu `v2_fewshot` đạt `100.0%` Exact Match trên 12 ticket holdout, ta có thể tuyên bố hệ thống đạt độ chính xác 100% trong production không?
<details><summary>Xem gợi ý đáp án</summary>

**Không.** Tập holdout 12 ticket quá nhỏ nên khoảng tin cậy rất rộng (chỉ cần sai 1 ticket mới là rớt xuống `91.7%`). Trong production cần mở rộng bộ golden set lên 50–100+ ticket lấy từ log thực tế ẩn danh, đồng thời theo dõi liên tục `abstention_rate` và tỷ lệ retry validation trong bảng `llm_runs`.
</details>

**Câu 5:** Tại sao `eval_p02.py` không dùng `vibemedic.db` gốc mà lại tạo SQLite tạm riêng trong `tempfile.TemporaryDirectory()`?
<details><summary>Xem gợi ý đáp án</summary>

Để **cô lập môi trường đánh giá khỏi dữ liệu thật / bằng chứng P01**. Nếu chạy 36 lần eval ghi chung vào `vibemedic.db`, 5 dòng bằng chứng P01 sẽ bị trộn lẫn với 36 dòng benchmark (khó kiểm chứng và dễ sai khi demo). Dùng DB tạm sạch cho mỗi cấu hình cũng đảm bảo không có trạng thái dư thừa từ Run A ảnh hưởng sang Run B hoặc Run C.
</details>

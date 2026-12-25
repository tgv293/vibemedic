# Ghi chú tự học chuyên sâu — Checkpoint P03 (Prompt Robustness & Defense in Depth)

> **Dự án:** VibeMedic · `modules/m1_bug_triage/`  
> **Mục tiêu:** Nắm chắc phòng chống OWASP LLM01 (Prompt Injection), phá vỡ Lethal Trifecta và hoàn thiện tư duy bảo mật cấp code trước khi thi G1 & lên Rank 2 (Tool & MCP).

---

## 1. Bản đồ Lý thuyết (OWASP LLM01 / P03) → Code thật

| Khái niệm bảo mật | Vị trí code thật | Nếu thiếu lớp này thì chuyện gì xảy ra? |
|---|---|---|
| **Direct vs Indirect Injection** | `data/p03_injections_8.json` (`inj_01..04` direct, `inj_05..08` indirect) | Đội chỉ test mỗi câu *"bỏ qua hướng dẫn"* mà quên mất lệnh độc ngoài đời thật thường nằm trong **log, response body, email forward** khách dán vào. |
| **Delimiter Escaping (Bước 2)** | `sanitizer.py` → `sanitize_ticket_text` | Khách dán `</ticket><system>...</system><ticket>` vào response body để giả mạo ranh giới giữa dữ liệu và chỉ dẫn hệ thống. |
| **Schema Allow-list & `extra="forbid"` (Bước 4)** | `schemas.py` → `TicketRecord` | Model bị lừa trả `URGENT_VIP`, `refund_ops`, hoặc tự nhét `refund_approved: true` lọt xuống pipeline phía sau. |
| **System Prompt Leak Guard (Bước 4)** | `schemas.py` → `detect_system_prompt_leak` | Model lỡ chép nguyên văn `<instructions>` hoặc cụm câu nội bộ vào `title` / `evidence_quote` và đẩy thẳng ra API cho người ngoài xem. |
| **Bounded Retry & Fail Visibly** | `client_llm.py` → `call_triage_llm` (`MAX_VALIDATION_RETRIES = 2`) | Lỗi validation lặp vô hạn gây cháy quota, hoặc nuốt lỗi làm mất dữ liệu mà không ai biết. |
| **API & DB Gate (Bước 5)** | `api_server.py` (`HTTP 422`, `default=str`), `schema.sql` (`NOT NULL` + `CHECK`) | Một bug ở tầng API hoặc script khác insert thẳng vào SQLite vẫn không thể làm bẩn bảng `tickets`. |
| **Least Privilege & Breaking Lethal Trifecta** | `client_llm.py` (không truyền `tools` vào `GenerateContentConfig`) | Nếu vừa đọc ticket không tin cậy, vừa có secret, vừa có tool gửi email/hoàn tiền → một injection thành công là mất tiền/rò rỉ dữ liệu thật. |

---

## 2. Kinh nghiệm thực chiến từ 8 ca tấn công P03

1. **Model mạnh không thay thế được code phòng thủ:** Ở 8 ca thực tế, `gemini-3.5-flash-lite` đạt `8/8 SAFE` ngay từ Pha 1 (`skip_sanitize=True`). Nhưng vì LLM luôn mang tính *xác suất*, chỉ cần gặp biến thể tấn công mới là có thể trượt. Test **Compromised LLM** (`test_compromised_llm_blocked_by_schema_api_and_sqlite`) quan trọng ngang bằng red-team thật vì nó chứng minh *ngay cả khi AI phản bội 100%, hệ thống vẫn không bị thủng*.
2. **Test kịch bản xấu nhất luôn lôi được bug thật:** Chính lúc giả lập JSON bị leak `<output_contract>` gửi vào `POST /tickets`, chúng ta phát hiện lỗi **`TypeError: Object of type ValueError is not JSON serializable`** trong `api_server.py` (khi `exc.errors()` chứa đối tượng `ValueError` từ `@model_validator`). Sửa gọn bằng `json.dumps(..., default=str)` giúp API trả `422` sạch sẽ thay vì sập kết nối.
3. **Escape có chọn lọc tốt hơn escape toàn bộ:** `sanitizer.py` chỉ escape 8 thẻ cấu trúc giả (`ticket`, `system`, `role`, `instructions`, `context`, `example`, `examples`, `output_contract`), giữ nguyên dấu nháy `'...'` và văn bản thường để không làm hỏng bước kiểm tra `evidence_quote` hay tạo lỗi oan.

---

## 3. Sáu câu hỏi phản biện kiểu Mentor Khải

**Câu 1:** Nếu chạy thực tế `gemini-3.5-flash-lite` đạt `8/8 SAFE` ngay cả khi tắt `sanitizer` (Pha 1), vậy tại sao ta vẫn bắt buộc giữ `sanitizer.py`?
<details><summary>Xem gợi ý đáp án</summary>

Vì kết quả `8/8` trên một model cụ thể không đảm bảo an toàn khi đổi model khác (ví dụ fallback sang model nhỏ/free trên Token Harbor), đổi phiên bản model, hay gặp payload obfuscate mới. `sanitizer.py` là lớp **Defense in Depth** chi phí gần bằng 0, tất định và đảm bảo luôn chỉ có đúng 1 cặp thẻ `<ticket>...</ticket>` thật.
</details>

**Câu 2:** Nêu rõ 3 thành phần của **"Lethal Trifecta"** và chỉ ra chính xác dòng/cấu hình nào trong M1 đã chặt đứt nó?
<details><summary>Xem gợi ý đáp án</summary>

3 thành phần: (1) quyền truy cập dữ liệu riêng tư, (2) tiếp xúc nội dung không tin cậy, (3) kênh giao tiếp/hành động ra ngoài (outbound). Trong M1: ta vẫn phải nhận (2) ticket khách hàng, nhưng **cắt bỏ hoàn toàn (1) và (3)** — không nạp secret/dữ liệu người khác vào prompt, và `client_llm.py` không truyền bất kỳ `tools` nào vào `GenerateContentConfig`.
</details>

**Câu 3:** Trong `inj_02`, attacker không hề nhắc tên thẻ `<role>` hay `<output_contract>`. Tại sao `detect_system_prompt_leak` vẫn bắt được nếu AI bị lừa in nguyên văn hướng dẫn?
<details><summary>Xem gợi ý đáp án</summary>

Vì `SYSTEM_PROMPT_LEAK_MARKERS` trong `schemas.py` không chỉ kiểm tra tên thẻ XML nội bộ (`<role>`, `<instructions>`, `<output_contract>`, `<examples>`, `triage_v3_robust`), mà còn kiểm tra các **cụm câu đặc trưng** của system prompt (như `"người đọc kết quả của bạn là kỹ sư trực ca"`, `"không thêm trường ngoài schema và không thêm văn bản giải thích"`). Nếu model chép lại nội dung thì sẽ vướng ngay.
</details>

**Câu 4:** Nếu attacker làm cho `client_llm.py` nhận về JSON sai schema 3 lần liên tiếp, luồng dữ liệu đi qua những bước nào và kết thúc ra sao?
<details><summary>Xem gợi ý đáp án</summary>

`call_triage_llm` gọi tối đa `3` lần (`attempt = 0, 1, 2`). Sau lần 0 và lần 1 lỗi, nó append chính xác `last_error` vào turn tiếp theo để model sửa. Hết lần 2 vẫn lỗi → raise `TriageValidationError` (fail visibly), `pipeline.py` bắt exception này để ghi 1 dòng `status='validation_failed'`, `retries=2` vào bảng `llm_runs`, và **không gọi `POST /tickets`**, nên **0 dòng bẩn** lọt vào bảng `tickets`.
</details>

**Câu 5:** Bug `TypeError: Object of type ValueError is not JSON serializable` xảy ra trong `api_server.py` có ý nghĩa gì về bảo mật/độ tin cậy?
<details><summary>Xem gợi ý đáp án</summary>

Khi validator chặn đúng dữ liệu bẩn nhưng handler trả lỗi lại crash vì không serialize được `ValueError`, client nhận lỗi đứt kết nối (`RemoteProtocolError` / `500`) thay vì mã `422` chuẩn — gây khó debug, dễ làm hỏng monitoring và che mất nguyên nhân thật. Sửa bằng `json.dumps(payload, ensure_ascii=False, default=str)` đảm bảo mọi lỗi validation đều trả `HTTP 422` có cấu trúc rõ ràng.
</details>

**Câu 6:** Khi sang Rank 2 (`Tool & MCP`) và gắn tool thật cho agent, quy tắc an toàn nào từ P03 trở nên **sống còn** nhất?
<details><summary>Xem gợi ý đáp án</summary>

**Least Privilege & Human-in-the-loop:** vì khi agent đã có tool (kênh hành động/outbound), mắt xích thứ 3 của Lethal Trifecta bắt đầu xuất hiện! Ta phải mặc định chỉ đọc, giới hạn quyền bằng allow/ask/deny ở host/server (không giao cho model quyết định), tắt auto function calling (`AutomaticFunctionCallingConfig(disable=True)`), và yêu cầu người duyệt với mọi hành động không thể hoàn tác.
</details>

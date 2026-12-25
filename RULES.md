# VibeMedic — Engineering Rules & Constraints

> File này khóa toàn bộ nguyên tắc bắt buộc cho mọi phiên làm việc (human & AI agent) trong dự án **VibeMedic** theo lộ trình L2c → L3a.

## 1. Portable & Lightweight (Ưu tiên hàng đầu)
- Thư mục dự án: `D:\BTLT\L3Training\vibemedic` (Windows PowerShell).
- Runtime: **Python 3.12+**, quản lý chặt bằng `uv` (`pyproject.toml` + `uv.lock`). Copy thư mục sang máy khác chạy được ngay bằng `uv run`.
- **Cấm tuyệt đối:** Docker, Node.js, LangChain, LangGraph, LlamaIndex, LiteLLM, PyTorch, SentenceTransformers.
- Lưu trữ dữ liệu (RAG, cache, checkpoint, memory) về sau gom vào **1 file SQLite duy nhất** (`vibemedic.db`).
- Chỉ cài đúng thư viện tối thiểu cần cho từng Rank; không cài trước thư viện của các Rank sau.

## 2. 100% Open-Source giấy phép thoáng
- Chỉ sử dụng thư viện có giấy phép thoáng: **MIT / Apache-2.0 / BSD** (hoặc tương đương permissive).
- **Cấm dùng** thư viện dính **AGPL / GPL** (ví dụ: cấm `pymupdf`).

## 3. Bảo mật & API Hygiene
- **Primary API:** Google AI Studio (`GEMINI_API_KEY`).
  - Ưu tiên `gemini-3.5-flash-lite` và `gemini-3.1-flash-lite` (budget 500 RPD).
  - Tiết kiệm `gemini-4-helium` và `gemini-3-flash-preview` (budget 20 RPD).
- **Fallback API:** Token Harbor (`TOKENHARBOR_API_KEY`, endpoint `https://tokenharbor.ai/v1`), model `deepseek-v4.1-flash:free` và `mimo-v2.6-flash:free`, gọi qua `httpx` thuần.
- **Không bao giờ:** hardcode API key, commit `.env`, in credential/token vào log/trace, hoặc xoay vòng nhiều tài khoản miễn phí.
- Mọi tên model phải được **pin** trong `config.yaml`, không dùng alias mơ hồ.

## 4. Nguyên tắc Harness & Safety (Áp dụng xuyên suốt)
- Luật bắt buộc nằm trong **code/hook/quyền**, không chỉ nằm trong prompt.
- Tách rõ **system prompt / chỉ dẫn / dữ liệu không tin cậy** (ví dụ bằng thẻ XML) để chống prompt injection.
- Mọi vòng lặp agent, retry và gọi tool đều phải có **giới hạn cứng** (max turns, timeout, token/cost budget, backoff).
- Không tự thực thi hành động phá hủy/không thể hoàn tác nếu chưa có người duyệt.
- Khi gọi tool trên Gemini, luôn tắt auto function calling (`AutomaticFunctionCallingConfig(disable=True)`) để host kiểm soát validation và quyền trước khi thực thi.
- **Human-in-the-loop:** tuyệt đối không tự bấm Submit/Gửi/Publish trên trình duyệt, không tự gọi API tốn quota và không tự `git push`/mở PR khi chưa có lệnh xác nhận trực tiếp từ người dùng.

## 5. Quy trình làm việc "Vừa học vừa làm"
- Đi đúng từng checkpoint của lộ trình L2c → L3a (`P01` → `P02` → ...).
- Không tự ý code trước các checkpoint sau khi chưa được xác nhận.
- Trước khi tạo file quan trọng: nêu kế hoạch ngắn gọn. Sau khi xong: giải thích bản chất từng phần.

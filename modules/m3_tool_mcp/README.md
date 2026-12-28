# Module 3 — Tool Calling & MCP (`vibemedic-issues`)

Local SQLite-backed MCP Server built with the official Python **`mcp 2.4.1`** SDK (`MCPServer`).  
Reuses shared `vibemedic.db` (overridable via `VIBEMEDIC_DB_PATH`) and `modules/m3_tool_mcp/tools.py`.

## Quickstart

```powershell
# 1. Seed 12 sample issues idempotently into vibemedic.db (M1 tickets stay intact)
uv run python modules/m3_tool_mcp/scripts/seed_issues.py

# 2. Run real stdio MCP client demo (uses a tempfile DB copy, 0 API calls)
uv run python modules/m3_tool_mcp/scripts/demo_stdio_client.py

# 3. Run M3 tests
uv run pytest tests/test_m3_db.py tests/test_m3_t01_tools.py tests/test_m3_t01_runner.py tests/test_m3_t02_mcp.py -v
```

## MCP Host Configuration (`stdio`)

Add to Antigravity / Claude Desktop MCP config:

```json
{
  "mcpServers": {
    "vibemedic-issues": {
      "command": "uv",
      "args": ["run", "python", "-m", "modules.m3_tool_mcp.mcp_server"],
      "cwd": "D:\\BTLT\\L3Training\\vibemedic",
      "env": {
        "VIBEMEDIC_DB_PATH": "D:\\BTLT\\L3Training\\vibemedic\\vibemedic.db"
      }
    }
  }
}
```

## Architecture Notes (`T02`)

### 1. Vai trò Host / Client / Server trong MCP
- **Host** *(ví dụ: Antigravity, Claude Desktop, Cursor hoặc script điều phối)*: quản lý giao diện, vòng đời tiến trình, quyền người dùng (`allow`/`ask`/`deny`) và quyết định ngữ cảnh gửi cho LLM.
- **Client** *(nằm bên trong Host — hoặc `ClientSession` trong `demo_stdio_client.py`)*: giữ kết nối 1-1 với đúng một MCP Server, gửi request JSON-RPC (`list_tools`, `call_tool`, `read_resource`, `get_prompt`) và nhận response.
- **Server** *(`modules/m3_tool_mcp/mcp_server.py` — `MCPServer("vibemedic-issues")`)*: tiến trình độc lập bọc dữ liệu/chức năng thật (SQLite `vibemedic.db`), validate schema cứng và trả kết quả chuẩn hóa mà không giữ hội thoại LLM.

### 2. Phân biệt Tools / Resources / Prompts
| Primitive | Ai chủ động gọi | Mục đích | Ví dụ trong `vibemedic-issues` |
|---|---|---|---|
| **Tools** | Model đề xuất (Host duyệt/chạy) | Thực thi hành động có input schema chặt (truy vấn có tham số, cập nhật trạng thái). | `search_issues`, `get_issue`, `update_issue_status` |
| **Resources** | Host / Client nạp | Ngữ cảnh **chỉ đọc** được định danh bằng URI (dữ liệu tĩnh hoặc thống kê). | `issue://stats`, `issue://policy` |
| **Prompts** | Người dùng / Host chọn | Mẫu chỉ dẫn có tham số để tái sử dụng quy trình chuẩn. | `triage_summary(priority="critical")` |

### 3. Khi nào dùng `stdio` vs `Streamable HTTP`
- **`stdio`:** dùng cho MCP Server chạy **local trên máy người dùng** (1-1 với Host, không mở cổng mạng, khởi động/tắt cùng Host). Bắt buộc giữ `stdout` sạch cho JSON-RPC; mọi log phải ghi ra `stderr`.
- **`Streamable HTTP`** *(thay thế cơ chế SSE cũ trong chuẩn MCP hiện đại)*: dùng cho MCP Server **remote / dùng chung nhiều người dùng**, chạy sau gateway xác thực (OAuth/token), cân bằng tải và kiểm soát truy cập tập trung qua HTTP.

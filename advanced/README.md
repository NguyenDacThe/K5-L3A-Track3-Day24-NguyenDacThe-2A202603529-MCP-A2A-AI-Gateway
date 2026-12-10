# Bonus Day 24

Chạy các lệnh từ thư mục gốc repo. Dùng Python 3.11+ và bộ dữ liệu đã tải ở CP0.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,advanced]"
.\.venv\Scripts\python.exe -m pytest -q tests advanced --import-mode=importlib
```

## MCP Apps · Duyệt hồ sơ

Host cục bộ đăng ký server `case-review` bằng client MCP in-process và hiển thị resource
`ui://case-review/review.html` trong iframe sandbox. Chọn một hồ sơ để xem kết luận, dòng hoàn,
xung đột và liên kết evidence với agent. Nút **Đánh dấu** ghi lý do vào `review/flags.jsonl`.
Bảng review lấy từ `outputs/` và `traces/trace.jsonl` của lượt chạy chính.

```powershell
.\.venv\Scripts\python.exe -m advanced.mcp_apps.host
```

Mở [host review](http://127.0.0.1:8101/). Khi dùng host MCP Apps bên ngoài, cấu hình stdio
với lệnh `python -m advanced.mcp_apps.server` và thư mục làm việc là gốc repo.

## AG-UI · Điều tra và hỏi đáp

Mở terminal riêng cho gateway demo. Lệnh dùng cổng và audit riêng với lượt chạy chính.

```powershell
.\.venv\Scripts\day24.exe mock-server --port 8103 --fault-rate 0.05 --audit traces/agui-audit.jsonl
```

Trong terminal thứ hai, đặt endpoint cho web app rồi chạy app.

```powershell
$env:MCP_ENDPOINT = "http://127.0.0.1:8103/mcp"
.\.venv\Scripts\python.exe -m advanced.ag_ui.app
```

Mở [AG-UI](http://127.0.0.1:8102/), điều tra một case rồi hỏi **Hoàn bao nhiêu?**.
Retry hiện bên cạnh tool call khi gateway phát lỗi tạm thời. Mức lỗi 5% có thể cần vài lượt
demo để quan sát retry. Trace điều tra ghi vào `traces/agui-trace.jsonl`. Chat sử dụng kết quả
đã kiểm schema của cùng thread trong bộ nhớ backend.

## Đặc tả

- [MCP Apps 2026-01-26](https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx)
- [AG-UI Events](https://docs.ag-ui.com/concepts/events)

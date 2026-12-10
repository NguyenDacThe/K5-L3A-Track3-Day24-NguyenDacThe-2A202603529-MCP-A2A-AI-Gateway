# Báo cáo Day 24 · Track 3 · NguyenDacThe · 2A202603529

Fork hiện tại. [NguyenDacThe/K5-L3A-Track3-Day24-NguyenDacThe-2A202603529-MCP-A2A-AI-Gateway](https://github.com/NguyenDacThe/K5-L3A-Track3-Day24-NguyenDacThe-2A202603529-MCP-A2A-AI-Gateway)

## 0. Dự đoán trước thí nghiệm

Lượt `day24 run --note "dev"` kiểm tra CP3 ở mức lỗi 0 dùng 342 yêu cầu MCP cho 100 case.
Gateway thử tối đa 3 lần cho mỗi yêu cầu. Với mô hình lỗi độc lập theo xác suất `p` trên
mỗi lần gọi, số retry kỳ vọng xấp xỉ `342 × (p + p²)` và số yêu cầu cạn retry xấp xỉ
`342 × p³`. Nếu một yêu cầu cạn retry, CLI chuyển case sang `insufficient_evidence`
và đi tiếp. Vì vậy, số yêu cầu thực tế có thể giảm khi lỗi xảy ra ở đầu case.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Cơ chế |
| --- | ---: | ---: | --- |
| `fault=0` | 0 | 0 | Gateway trả evidence bình thường ở lần gọi đầu. |
| `fault=0.05` | Khoảng 18 | 0 | Xác suất cạn 3 lượt thử là 0,000125 mỗi yêu cầu. |
| `fault=0.2` | Khoảng 82 | Khoảng 3 | Xác suất cạn 3 lượt thử là 0,008 mỗi yêu cầu. |

## 1. Thí nghiệm độ bền

Chạy workflow Day 24 trên 100 case, không tiêm độ trễ, với tối đa 3 lần thử mỗi yêu cầu.
Khởi động lại gateway trước mỗi mức lỗi theo thứ tự 0, 0,05, 0,2.

## 2. Naive so với resilient (`day24 simulate`)

## 3. Phân tích 3 case

### 3.1 Case thiếu evidence

### 3.2 Case có xung đột nguồn

### 3.3 Case có kết luận chưa chắc chắn

## 4. Giới hạn của mô phỏng

## 5. Ghi nhận hỗ trợ

ChatGPT (Codex) hỗ trợ đọc repo, triển khai workflow, kiểm tra evidence qua MCP và soạn phần thí
nghiệm. Tài liệu sử dụng gồm README, `CHECKPOINTS.md`, `docs/GUIDE.md` và `docs/resilience.md`.

## 6. Bonus

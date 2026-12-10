# Báo cáo Day 26 · Track 3 · NguyenDacThe · 2A202603529

Fork hiện tại. [NguyenDacThe/K5-L3A-Track3-Day24-NguyenDacThe-2A202603529-MCP-A2A-AI-Gateway](https://github.com/NguyenDacThe/K5-L3A-Track3-Day24-NguyenDacThe-2A202603529-MCP-A2A-AI-Gateway)

## 0. Dự đoán trước thí nghiệm

Ước tính khoảng 340 yêu cầu MCP cho 100 case. Gateway thử tối đa 3 lần cho mỗi yêu cầu.
Với xác suất lỗi độc lập `p` trên mỗi lần gọi, số retry kỳ vọng xấp xỉ `340 × (p + p²)`.
Số yêu cầu cạn retry xấp xỉ `340 × p³`. Khi một yêu cầu cạn retry, CLI dừng xử lý case đó
và tiếp tục với case kế tiếp, nên số yêu cầu còn phụ thuộc vào vị trí lỗi.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Cơ chế |
| --- | ---: | ---: | --- |
| `fault=0` | 0 | 0 | Gateway trả evidence bình thường ở lần gọi đầu. |
| `fault=0.05` | Khoảng 18 | 0 | Phần lớn lỗi 503 sẽ được phục hồi trong 2 lần retry. |
| `fault=0.2` | Khoảng 82 | Khoảng 3 | Xác suất 3 lỗi liên tiếp là 0,008 trên mỗi yêu cầu. |

## 1. Thí nghiệm độ bền

## 2. Naive so với resilient (`day26 simulate`)

## 3. Phân tích 3 case

### 3.1 Case thiếu evidence

### 3.2 Case có xung đột nguồn

### 3.3 Case có kết luận chưa chắc chắn

## 4. Giới hạn của mô phỏng

## 5. Ghi nhận hỗ trợ

ChatGPT (Codex) hỗ trợ đọc repo, triển khai workflow, kiểm tra evidence qua MCP và soạn phần thí
nghiệm. Tài liệu sử dụng gồm README, `CHECKPOINTS.md`, `docs/GUIDE.md` và `docs/resilience.md`.

## 6. Bonus

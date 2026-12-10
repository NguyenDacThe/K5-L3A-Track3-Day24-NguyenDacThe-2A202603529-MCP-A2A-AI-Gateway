# Báo cáo Day 24 · Track 3 · NguyenDacThe · 2A202603529

Fork hiện tại. [NguyenDacThe/K5-L3A-Track3-Day24-NguyenDacThe-2A202603529-MCP-A2A-AI-Gateway](https://github.com/NguyenDacThe/K5-L3A-Track3-Day24-NguyenDacThe-2A202603529-MCP-A2A-AI-Gateway)

## 0. Dự đoán trước thí nghiệm

Commit dự đoán `7245e63`, lúc 11:31:13 ngày 10/12/2026 (UTC+7), trước ba lượt đo Day 24.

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

Ở `fault=0`, cả hai chỉ số khớp dự đoán. Ở `fault=0.05`, đo được 23 retry, cao hơn khoảng 5
so với dự đoán, với 0 fallback. Ở `fault=0.2`, đo được 94 retry và 7 fallback, cao hơn số kỳ
vọng lần lượt khoảng 12 và 4. Mỗi mức dùng một lần khởi động gateway với chuỗi lỗi ngẫu nhiên.
Dự đoán là kỳ vọng qua nhiều lần đo. Trong lượt `fault=0.2`, một số lần gọi thất bại liên tiếp
đã làm dừng xử lý case sớm, giảm số yêu cầu logic từ 342 xuống 332.

## 1. Thí nghiệm độ bền

Chạy workflow Day 24 trên 100 case, không tiêm độ trễ, với tối đa 3 lần thử mỗi yêu cầu.
Khởi động lại gateway trước mỗi mức lỗi theo thứ tự 0, 0,05, 0,2. Ba dòng bên dưới lấy từ
các lượt Day 24 sau commit dự đoán. Các lượt thử Day 26 và lượt `dev` kiểm tra CP3 vẫn nằm
trong lịch sử. [results/runs.csv](../../results/runs.csv)

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `fault=0` | `5193e583e6fb` | 342 | 342 | 0 | 0 | 0 |
| `fault=0.05` | `5193e583e6fb` | 342 | 365 | 23 | 0 | 0 |
| `fault=0.2` | `5193e583e6fb` | 332 | 426 | 94 | 7 | 7 |

- Ở `fault=0.05`, gateway phục hồi đủ để cả 342 yêu cầu hoàn tất. Ở `fault=0.2`, 325 trong
  332 yêu cầu thành công và 7 yêu cầu cạn lượt thử, dẫn tới fallback ở 7 trong 100 case.
- `cache_hits` bằng 0 ở cả ba mức. `server_calls` vượt `requests` đúng bằng số lần retry,
  chênh 23 ở `fault=0.05` và 94 ở `fault=0.2`.
- Các case fallback ở `fault=0.2` gồm `L3A_MOCK_054` và `L3A_MOCK_100` ở `get_order`,
  `L3A_MOCK_015` ở `get_shipment`, `L3A_MOCK_030` ở `get_order_items`, và
  `L3A_MOCK_009`, `L3A_MOCK_076`, `L3A_MOCK_094` ở `get_policy`. Mỗi tool lỗi trả 503
  trong cả 3 lần gọi. CLI đặt các case này là `insufficient_evidence`, chuyển sang
  `needs_investigation` với confidence 0,2 và số tiền hoàn đề xuất 0 BRL.

Ở CP5, lượt `final` được chạy lại với gateway mới ở mức lỗi 0 để đóng gói output, trace
và audit cùng phiên. Lượt này có 342 yêu cầu MCP, 0 retry và 0 fallback do gateway.

## 2. Naive so với resilient (`day24 simulate`)

| Kịch bản | Naive | Calls naive | Resilient | Calls resilient | Retry | Dedup | LLM resilient |
| --- | --- | ---: | --- | ---: | ---: | ---: | --- |
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 | — |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 | — |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 | — |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 | — |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 | — |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | — |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 | — |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 | — |
| `llm_primary_down` | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| `llm_bad_json` | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| `llm_all_down` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | rule_fallback |

Trong `server_503_twice`, naive dừng ở lỗi 503 đầu tiên. `ResilientGateway` nhận diện lỗi
tạm thời, thử lại 2 lần và hoàn tất kịch bản. Ở `full_outage`, request lỗi vẫn hỏng sau 3
lượt thử, nên resilient trả `insufficient_evidence`. Trong `duplicate_calls`, dùng chung
khóa idempotency `(case_id, tool, args)` để dùng lại kết quả hoặc nối vào lần gọi đang chờ
giúp giảm từ 5 xuống 2 lượt gọi server. Các kịch bản LLM dùng provider giả lập của lệnh
`day24 simulate`.

## 3. Phân tích 3 case

### 3.1 Case thiếu evidence

Trong `L3A_MOCK_007`, khách khai đã trả tiền và hỏi về đơn. Order agent gọi `get_order`
và nhận `found=false` với ref `ev_MOCK_yNWcN-gKgDuVGqj6iJ_ROw3fCr2KKPLQ`. Ref xác nhận
nguồn dữ liệu trong lab không có bản ghi của đơn được hỏi. Workflow kết luận
`insufficient_evidence`, trạng thái `needs_investigation`, confidence 0,20 và hoàn 0 BRL.
Hành động được đề xuất là kiểm tra thủ công.

### 3.2 Case có xung đột nguồn

Trong `L3A_MOCK_046`, khách nói đơn giao trễ 18 ngày và yêu cầu bồi hoàn. Order ghi giao
ngày 17/04/2018, carrier ghi ngày 18/04/2018 và ngày hẹn là 05/04/2018. Theo chính sách
`data_sources`, tracker của carrier là nguồn ưu tiên. Chênh lệch theo ngày lịch là 13 ngày.
Seller bàn giao lúc 16:54:30 ngày 19/03/2018, sau hạn item lúc 04:27:59 cùng ngày.
Kết luận là `late_delivery_seller`, confidence 0,95, trạng thái `action_required`
và hoàn 18,23 BRL phí ship theo chính sách.

| Agent và tool | Evidence ref trong lượt cuối |
| --- | --- |
| Order · `get_order` | `ev_MOCK_ngiT8JE4v6MjoF5nY8FUbgX3kU0PVzc_` |
| Shipment · `get_shipment` | `ev_MOCK_WHGtAPGO7GQ4WdHqzAI-7QUoaYGmnl0X` |
| Policy · `get_policy(data_sources)` | `ev_MOCK_kZL2vi7m3vI5HUzAAaU7_6-5GoP7BANc` |
| Policy · `get_policy(late_delivery)` | `ev_MOCK_ec7iq1V0HECe7_h4ObXyAiyiVBud92Az` |
| Order · `get_order_items` | `ev_MOCK_Rqil9rGD67PcDEqoT4FsiHbGYhvTLbis` |

### 3.3 Case có kết luận chưa chắc chắn

Trong `L3A_MOCK_045`, khách nói chưa nhận được đơn và yêu cầu hoàn tiền. Order agent
gọi `get_order` (`ev_MOCK_wIdVbaIEsQb5NeRIEvAvcGZWbQz9Oy-K`), Shipment agent gọi
`get_shipment` (`ev_MOCK_ibUlZ-TJE2lfPX-nkr5qae2xpF2wMN5n`) và Policy agent gọi
`get_policy(late_delivery)` (`ev_MOCK_f9ces4ypTk53gjZ02Yxpzk8DAkxISiuj`).
Cả order và tracker ghi giao lúc 18:56:35 ngày 16/03/2018, trước hạn 11/04/2018.
Output của lab là `unsupported_claim`, `no_action`, confidence 0,95 và hoàn 0 BRL.
Điểm chưa chắc chắn là ai đã nhận kiện hàng. Với quy trình thực tế, tranh chấp này
cần đối chiếu bằng chứng bàn giao hoặc chuyển kiểm tra thủ công khi bằng chứng đó thiếu.

## 4. Giới hạn của mô phỏng

| Phần mô phỏng | Hệ quả cho kết luận |
| --- | --- |
| Đơn và giao dịch Olist 2016–2018, có tình huống lỗi và hoàn tiền được thêm vào | Tỷ lệ từng nhóm trong 100 case phản ánh thiết kế tập bài, nên không ước lượng được tần suất sự cố ở một sàn đang vận hành. |
| Lời khiếu nại tiếng Anh được sinh từ mẫu câu | Độ bao phủ từ khóa đo trên tập này dễ cao hơn khi khách viết tắt, trộn ngôn ngữ hoặc nêu nhiều vấn đề trong một tin. |
| Gateway chạy local và tiêm lỗi 503 ngẫu nhiên theo `--fault-rate` | 7 fallback ở mức 0,2 là kết quả của một lượt đo. Mạng thật có thể lỗi theo cụm và có độ trễ thay đổi theo thời gian. |
| Scorer đối chiếu với bộ đáp án của lab | Điểm scorer phản ánh mức khớp với case và hợp đồng của bài. Kết quả này chưa đo chất lượng xử lý tranh chấp thực tế hay sự hài lòng của khách. |

## 5. Ghi nhận hỗ trợ

ChatGPT (Codex) hỗ trợ đọc repo, triển khai workflow, kiểm thử các nhánh nghiệp vụ,
đối chiếu evidence qua MCP, triển khai và kiểm thử hai bài bonus, soạn báo cáo và kiểm tra ZIP.
Tài liệu sử dụng gồm README,
`CHECKPOINTS.md`, `SUBMISSION.md`, `docs/GUIDE.md` và `docs/resilience.md`.

## 6. Bonus

Lệnh chạy và test nằm trong [hướng dẫn bonus](../../advanced/README.md).

**MCP Apps.** Host cục bộ đọc resource qua client MCP, render trong iframe sandbox và
gọi `flag_case` qua JSON-RPC. Demo duyệt `L3A_MOCK_001`, `L3A_MOCK_007` và
`L3A_MOCK_046`, rồi lưu một đánh dấu `VERIFY_SOURCE` cho case 046. Test in-process kiểm tra
MIME, metadata, evidence thiếu liên kết, ID sai và việc gọi flag lặp chỉ ghi một dòng.

![Host MCP Apps hiển thị hồ sơ 046 và xác nhận lưu đánh dấu](../../advanced/screenshots/mcp-apps.png)

**AG-UI.** Trình duyệt nhận SSE và tự áp dụng JSON Patch để cập nhật timeline. Demo ở
`--fault-rate 0.05` cho thấy `get_order_items` retry một lần trong `L3A_MOCK_002`
và điều tra vẫn hoàn tất. Câu hỏi tiếp theo nhận khoản hoàn 23,70 BRL từ output của
cùng thread. Test kiểm thứ tự event, trạng thái cuối, chat và nhánh `RUN_ERROR`.

![Timeline AG-UI hiển thị một retry và chat về khoản hoàn](../../advanced/screenshots/ag-ui.png)

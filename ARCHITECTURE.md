# Architecture Record · Day 24 · Track 3

## 1. System overview

`day24 run` đọc 100 case từ `case-set.json` và `inputs/`, mở phiên MCP rồi xử lý tuần tự.
`solve_case` điều phối tra cứu đơn, chọn nhánh theo khiếu nại và chuyển đề xuất cho
`verify_output`. Dữ liệu đơn, giao dịch, giao hàng và chính sách đều đến từ Evidence Gateway.

```mermaid
flowchart LR
    I["Case input"] --> C["Coordinator"]
    C --> A["Order, Payment, Shipment, Refund, Policy"]
    A --> G["ResilientGateway"]
    G --> M["MCP Evidence Gateway"]
    M --> G
    A --> V["Verifier"]
    V --> O["Output JSON"]
    C --> T["Trace JSONL"]
    A --> T
    V --> T
```

## 2. Agent ownership

| Actor | Input | Trách nhiệm và tool | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | Case và order ID được tham chiếu | Phân tuyến theo lời khai, giao việc, tổng hợp đề xuất | `task_assigned` và output nháp cho verifier |
| Order/item | `case_id`, `order_id`, seller ID từ item | `get_order`, `get_order_items`, `get_seller` khi item xác định được seller | Trạng thái đơn, item, phí ship và hạn bàn giao |
| Payment | Order, item và `case_id` | `get_payments`. Đối soát capture theo authorization và số tiền, so tổng capture với tiền hàng và phí ship. | Nhóm thanh toán, giao dịch liên quan và đề xuất hoàn |
| Shipment | Order và lời khai giao hàng | `get_shipment`. Đối chiếu bản ghi carrier. Khi giao trễ, dùng hạn bàn giao và phí ship do Order agent cung cấp. | Ngày giao đã xác nhận, trách nhiệm và khoản hoàn phí ship |
| Refund | `order_id`, `received_at` | `get_refunds`. Đối chiếu trạng thái hoàn tiền với SLA ở thời điểm nhận khiếu nại. | Kết luận đang chờ hoặc đề xuất cấp lại refund thất bại |
| Policy | Chủ đề theo nhánh | `get_policy` cho `payments`, `refund`, `late_delivery`, `refund_sla` hoặc `data_sources` | Quy tắc hoàn, SLA hoặc nguồn ưu tiên |
| Verifier | Output nháp và evidence của case | Kiểm schema và invariant trong bộ nhớ | `verification_completed` và output đã kiểm hoặc đã hạ cấp |

## 3. Giao tiếp giữa các agent

Coordinator và các agent chạy trong cùng tiến trình. Mỗi case có một `CaseEvidence` giữ
`case_id` và evidence nhận được. `lookup` gắn `case_id` vào arguments của mọi lời gọi MCP.
Chuyên trách nhận các trường cần thiết qua đối số Python và trả dữ liệu hoặc đề xuất.
`task_assigned` ghi agent đích và mã công việc, `handoff` ghi mã kết quả trả về coordinator.

Luồng gồm tra đơn, chọn một nhánh nghiệp vụ, lấy chính sách cần thiết và kiểm output.
Nhánh giao trễ có thể giao thêm một việc tra item để lấy hạn bàn giao. Mỗi bước có điểm
kết thúc hoặc chuyển sang kiểm tra thủ công. Gateway áp timeout 60 giây cho mỗi lượt gọi.
Trace chỉ lưu metadata của sự kiện, decision code, tên tool và evidence ref.

## 4. Evidence lifecycle

`EvidenceGateway.call` kiểm envelope `day24-mcp-evidence-v1` theo schema. `CaseEvidence`
lưu ref cùng payload của tool, rồi ghi `tool_result_consumed` với actor và ref. Output trích
các ref của case và chỉ đưa vào `affected_entities` những ID có trong evidence. Khi carrier
và order báo ngày giao khác nhau, Policy agent lấy quy tắc nguồn trước khi chọn dữ liệu.

Khóa idempotency gồm `case_id`, tool và arguments chuẩn hóa. Các yêu cầu giống nhau dùng
kết quả cache hoặc dùng chung lời gọi đang chạy. CLI gọi `forget_case` sau mỗi case.
`day24 package` chọn bản ghi audit đã được trích dẫn để kèm ZIP. `day24 verify` kiểm các
ref tồn tại trong audit và thuộc team key của bài nộp. Các ref trong lượt cuối được đối
chiếu thêm với case và phiên gateway tạo chúng.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Tối đa 3 lần gọi mỗi yêu cầu, gồm 2 retry, với exponential backoff, jitter và timeout 60 giây mỗi lần | Hết lượt thử thì `GatewayError(transient)`, case ra `insufficient_evidence` | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Tool báo not found | Không retry, lưu lỗi theo khóa idempotency | CLI trả `insufficient_evidence` | `FALLBACK_TOOL_NOT_FOUND` |
| Envelope có `found=false` | Kết quả tra cứu hợp lệ | Agent trích ref và chuyển kiểm tra thủ công nếu thiếu dữ liệu cần thiết | Ví dụ `ORDER_NOT_FOUND`, sau đó verifier kiểm output |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| Request hoặc entity scope bị từ chối | Không retry, lưu lỗi theo khóa idempotency | CLI trả `insufficient_evidence` | `FALLBACK_TOOL_INVALID_REQUEST` |
| Xung đột ngày giao giữa order và shipment | Gọi `get_policy(topic="data_sources")` theo chính sách retry của gateway | Dùng ngày giao trong shipment theo chính sách. Hạ xuống `insufficient_evidence` nếu quy tắc nguồn chưa xác nhận được. | `data_conflicts` ghi `CARRIER_TRACKING_AUTHORITATIVE` và nguồn `shipment` |
| Kết quả chuyên trách vi phạm invariant | Verifier kiểm schema, evidence và trường liên quan trong cùng case | Giữ evidence đã nhận, hạ xuống `insufficient_evidence` và chuyển kiểm tra thủ công | `verification_completed` với mã lỗi như `FALLBACK_REFUND_TOTAL_MISMATCH` hoặc `FALLBACK_CARRIER_SCOPE_MISMATCH` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

Mock gateway Day 24 phát lỗi `503 service unavailable, try again`. Marker `503` và
`try again` đã có trong `TRANSIENT_MARKERS`, nên lỗi này được phân loại `transient`.
Kết quả MCP `found=false` đi kèm evidence hợp lệ để agent ghi nhận bản ghi vắng mặt.

Retry phải có giới hạn và idempotent. Không chuyển missing evidence thành dữ liệu phỏng đoán.

## 6. Verification invariants

- Output phải đúng schema Day 24 và cùng `case_id` với evidence thu trong lần xử lý. Claim
  assessment, nếu có, chỉ trích các ref có mặt ở cấp output.
- ID đơn, item, seller, shipment, giao dịch, refund và carrier được đối chiếu với tool
  tương ứng khi các ID đó xuất hiện ở kết luận. Nguồn được chọn trong `data_conflicts`
  phải nằm trong danh sách nguồn của xung đột.
- Số tiền được xử lý bằng `Decimal` đến cent BRL. Tổng các dòng hoàn phải khớp
  `recommended_refund_brl`. Khoản hoàn dương cần trạng thái `action_required` và có
  hành động. `refund_pending` có thể ghi hành động thông báo mà số tiền hoàn vẫn là 0.
- Schema giới hạn confidence trong [0, 1]. `insufficient_evidence` cần
  `needs_investigation` và confidence tối đa 0,4. Khi verifier phát hiện vi phạm,
  output được hạ cấp và trace ghi mã lỗi trước `case_finalized`.

## 7. Reproducibility

Workflow chạy bằng luật xác định, xử lý tuần tự từng case và từng tool. Môi trường đo
dùng Windows, Python 3.11.9, cài editable với nhóm `[dev]`. Phiên bản thực tế gồm
`mcp 2.3.0`, `httpx2 2.18.1`, `jsonschema 4.26.0`, `python-dotenv 1.2.4`,
`uvicorn 0.56.0` và `pytest 8.4.2`. Dải phiên bản nằm trong `pyproject.toml`.

Gateway nghe tại `http://127.0.0.1:8001/mcp`. Mặc định mỗi yêu cầu có tối đa 3 lần gọi,
backoff cơ sở 0,5 giây, giới hạn backoff 8 giây và jitter ±25%. Mỗi mức lỗi CP4 dùng một
tiến trình gateway mới với độ trễ tiêm 0 ms. Server lấy seed ngẫu nhiên cho chuỗi lỗi.

Để dựng dữ liệu và kiểm chứng, chạy script `scripts/download_data.ps1`, `pytest -q` và
`day24 simulate`. Chạy `day24 mock-server` trong terminal riêng, rồi dùng
`day24 run --note "final"`, `day24 validate`, `day24 package` và `day24 verify --mssv 2A202603529`.
Số đo từng lượt và hash workflow nằm trong `results/runs.csv`.

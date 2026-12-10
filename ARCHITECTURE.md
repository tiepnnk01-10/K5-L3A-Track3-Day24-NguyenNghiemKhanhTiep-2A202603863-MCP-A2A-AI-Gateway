# Architecture Record · Day 24 · Track 3

Thiết kế của `solve_case` (Nguyen Nghiem Khanh Tiep · 2A202603863). Tài liệu chỉ mô tả quyết
định kiểm chứng được trong code và trace; không có prompt hay nội dung suy luận.

## 1. System overview

```text
inputs/<case_id>.json
   │  (CLI ghi case_received)
   ▼
Coordinator (workflow.py) ── read_claim() (claims.py, regex, không LLM)
   │  task_assigned
   ├─► Order agent ──── get_order, get_order_items, get_seller ─┐
   ├─► Payment agent ── get_payments ───────────────────────────┤
   ├─► Shipment agent ─ get_shipment ───────────────────────────┤   ResilientGateway
   ├─► Refund agent ─── get_refunds ────────────────────────────┼─► (idempotency, retry,
   └─► Policy agent ─── get_policy(topic) ──────────────────────┘    timeout) ─► MCP server
   │  handoff (+ evidence_refs)
   ▼
Business rules (rules.py, hàm thuần) → Finding nháp
   ▼
Verifier (verifier.py, không gọi tool) → PASS hoặc DOWNGRADED_<lý do>
   ▼
to_output() → outputs/<case_id>.json   (CLI ghi case_finalized)
Mọi bước ghi traces/trace.jsonl qua CaseContext.emit()
```

| Module | Nội dung |
| --- | --- |
| `workflow.py` | Coordinator: định tuyến case tới agent, ghép Finding, gọi verifier |
| `claims.py` | Đọc lời khách bằng regex thành `ClaimType` (chỉ để định tuyến, không làm bằng chứng) |
| `agents.py` | `CaseContext` (evidence của case, trace), quyền gọi tool, 5 specialist agent |
| `rules.py` | Luật nghiệp vụ thuần: payment / delivery / refund facts và Finding cho 11 loại vấn đề |
| `verifier.py` | Invariant trước khi chốt, hạ cấp khi sai, dựng output theo schema |

Định tuyến (hàm `_investigate`):

1. Order agent luôn chạy trước. `found=false` → `insufficient_evidence`, trích dẫn chính evidence
   vắng mặt đó.
2. Đơn `canceled`/`unavailable` → refund agent. Có bản ghi refund → policy `refund_sla` →
   `refund_failed` / `refund_pending`. Không có → payment agent (+ order agent lấy item với đơn
   unavailable) → policy `refund` → `canceled_order_paid` / `unavailable_order_paid`.
3. Đơn đã giao + claim giao hàng (`LATE_DELIVERY`, `NOT_RECEIVED`) → order agent (item), shipment
   agent, policy `late_delivery` (+ `data_sources` khi hai nguồn lệch) → `late_delivery_seller` /
   `late_delivery_logistics` / `unsupported_claim`.
4. Đơn đã giao + claim thanh toán → order agent (item), payment agent, policy `payments` →
   `duplicate_charge` / `payment_mismatch` / `valid_split_payment` / `unsupported_claim`.
5. Đơn đã giao nhưng khách nói huỷ/hết hàng → refund agent; không có refund → `unsupported_claim`.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (input), handoff của agent | Đọc claim, giao việc, áp luật trong `rules.py`, gọi verifier. **Không gọi tool** | `task_assigned` (`target`, `decision_code`, `attributes.claim_type`) |
| Order/item | `order_id`, `seller_id` | `get_order`, `get_order_items`, `get_seller` (được phép thêm `get_product`, `get_customer`, hiện không dùng) | `ORDER_<STATUS>` / `ORDER_NOT_FOUND`, `ITEMS_FOUND_<n>` / `NO_ITEMS` |
| Payment | `order_id` | `get_payments`: danh sách capture | `CAPTURES_FOUND_<n>` / `NO_CAPTURES` |
| Shipment | `order_id` | `get_shipment`: hãng vận chuyển, ngày bàn giao, ngày giao | `SHIPMENT_<STATUS>` / `SHIPMENT_NOT_FOUND` |
| Refund | `order_id` | `get_refunds`: trạng thái, hạn xử lý | `REFUND_<STATUS>` / `NO_REFUND` |
| Policy | `topic` | `get_policy(topic)`, kiểm tra policy có đủ luật cần dùng (`REQUIRED_POLICY_KEYS`) | `policy_decided` + handoff `POLICY_<TOPIC>_APPLIED` / `_INCOMPLETE` |
| Verifier | Finding nháp + evidence của case | Kiểm invariant (mục 6). **Không gọi tool** | `verification_completed`: `PASS` / `DOWNGRADED_<lý do>` |

Quyền gọi tool được ép trong code: `TOOL_PERMISSIONS` trong `agents.py`; `CaseContext.fetch`
raise `PermissionDenied` nếu một agent gọi tool ngoài miền của mình.

## 3. Giao tiếp giữa các agent

- **Envelope**: coordinator giao việc bằng lời gọi hàm `xxx_agent(ctx, order_id | topic)`; agent
  trả dữ liệu đã đọc (dict/list từ `data`) và ghi `handoff` có `decision_code` + `evidence_refs`.
  Evidence đầy đủ nằm trong `CaseContext.evidence`, khoá theo tool (`get_policy:<topic>`,
  `get_seller:<id>`), nên verifier chỉ thấy evidence của **đúng case đó**.
- **Correlation**: mọi event mang `case_id`; `CaseContext` tạo mới cho từng case; CLI gọi
  `gateway.forget_case()` sau mỗi case nên cache idempotency không bao giờ dùng chéo case.
- **Điều kiện handoff**: agent handoff ngay sau khi đọc xong tool của mình (kể cả khi
  `found=false`: đó là kết quả hợp lệ). Policy agent chỉ trả `APPLIED` khi policy có đủ khoá luật.
- **Timeout / vòng lặp**: luồng là một DAG cố định, mỗi agent được giao tối đa một lần cho mỗi
  tool+tham số (riêng `get_seller` một lần cho mỗi seller), không có vòng lặp hay hỏi lại. Timeout
  60 giây mỗi lời gọi do `RetryPolicy.call_timeout`.
- Trace chỉ ghi sự kiện quan sát được và decision code; không ghi lời khách, prompt hay dữ liệu cá
  nhân.

## 4. Evidence lifecycle

1. `CaseContext.fetch` gọi `gateway.call(tool, case_id=<case hiện tại>, ...)`. `mcp_gateway.py`
   đã kiểm envelope theo `mcp-evidence-response-v1.schema.json`; `fetch` kiểm thêm `domain` khớp
   tool (`EXPECTED_DOMAIN`) và `data` là object, sai thì raise `InvalidEvidence`.
2. Evidence được lưu vào `ctx.evidence[key]` và ngay lập tức emit `tool_result_consumed` (actor =
   agent, `tool_name`, `evidence_refs=[ref]`).
3. Mỗi Finding khai báo `cited_tools`: các khoá evidence thật sự hỗ trợ kết luận (ví dụ
   `duplicate_charge` → order, items, payments, policy `payments`). Evidence đã đọc nhưng không hỗ
   trợ kết luận (ví dụ `get_refunds` rỗng của một đơn huỷ) không được trích dẫn.
4. `to_output` chuyển khoá thành `evidence_ref` từ chính `ctx.evidence`, nên không thể có ref bịa
   hay ref của case khác. Mỗi ref trong output đã có một `tool_result_consumed` trong trace.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `try_call` để agent hạ cấp kết luận, hoặc fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Rule fallback bắt buộc. Bài này **không dùng LLM** (`LLM_PROVIDER` rỗng): `claims.py` là luật thuần | Không trace prompt; ghi `provider` vào attributes nếu cần |
| Source conflict | Không (không phải lỗi tạm thời) | Hỏi `get_policy(data_sources)`; dùng nguồn được tin (shipment / carrier tracking), ghi `data_conflicts` (`field`, `sources`, `selected_source`, `resolution_code=CARRIER_TRACKING_AUTHORITATIVE`), confidence 0,85 thay vì 0,9. Policy thiếu luật → `insufficient_evidence` | `policy_decided` `POLICY_DATA_SOURCES_APPLIED` |
| Invalid specialist result | Không | Agent gọi tool ngoài quyền → `PermissionDenied`; evidence sai domain → `InvalidEvidence`; Finding vi phạm invariant → verifier hạ cấp về `insufficient_evidence` / `needs_investigation`, confidence 0,2, không hoàn tiền | `verification_completed`, `DOWNGRADED_<lý do>` |

Kiểm thử offline: `day24 simulate`, `pytest` (bộ test của khoá) và `pytest student_tests` (19
test của phần tự viết: luật, claim, coordinator với evidence source giả).

Retry có giới hạn và idempotent. Missing evidence không bao giờ thành dữ liệu phỏng đoán: số tiền
khách nói (`claimed_amount_brl`) chỉ được đọc, không bao giờ dùng làm số tiền hoàn.

## 6. Verification invariants

Hàm `verifier.check` kiểm theo thứ tự; vi phạm đầu tiên là `decision_code`:

| Nhóm | Invariant | Code khi sai |
| --- | --- | --- |
| Confidence bounds | `0 ≤ confidence ≤ 1` | `CONFIDENCE_OUT_OF_RANGE` |
| Evidence ownership | Mọi khoá được trích dẫn có evidence nhận **trong case này** | `CITED_EVIDENCE_NOT_RECEIVED` |
| Money totals | Không dòng hoàn tiền âm; `recommended_refund_brl` = tổng `refund_lines` (làm tròn 2 số, tính từ chính các dòng) | `NEGATIVE_REFUND_LINE` |
| Status/refund/action | `no_action` không có tiền hoàn; có tiền hoàn thì phải `action_required`; `action_required` phải có hành động | `NO_ACTION_WITH_REFUND`, `REFUND_WITHOUT_ACTION_STATUS`, `ACTION_REQUIRED_WITHOUT_ACTION` |
| Calibration | `insufficient_evidence` không hoàn tiền, confidence ≤ 0,5 | `INSUFFICIENT_EVIDENCE_TOO_CONFIDENT` |
| Entity scope | Mọi id trong `affected_entities` và `refund_lines[].entity_id` xuất hiện trong evidence của case | `UNKNOWN_ENTITY_<FIELD>`, `REFUND_LINE_ENTITY_UNKNOWN` |
| Responsibility | Bên chịu trách nhiệm `seller` phải có `party_id` nằm trong `seller_ids` | `SELLER_PARTY_NOT_IN_ENTITIES` |
| Schema | CLI kiểm output bằng `l3a-output-v2.schema.json` trước khi ghi; trace event được kiểm khi emit | (CLI dừng) |

Lần chạy `final`: 100/100 case `PASS`, 0 case bị hạ cấp.

## 7. Reproducibility

- Python 3.12.13 trong `.venv`; `pip install -e ".[dev]"` theo `pyproject.toml` (khoảng phiên bản
  được ghim: `mcp>=2,<3`, `httpx2>=2,<3`, `jsonschema>=4.25,<5`).
- Không dùng LLM, không có random trong `solve_case`: cùng dữ liệu cho cùng kết luận. Random chỉ
  có ở jitter của retry và ở lỗi tiêm của server (`--fault-rate`).
- Concurrency: CLI chạy tuần tự 100 case; trong một case các lời gọi cũng tuần tự (trace dễ đọc).
  370 lời gọi MCP cho 100 case, khoảng 10 giây với server local.
- Lệnh: `day24 mock-server` (terminal riêng) → `day24 run --note "final"` → `day24 validate` →
  `day24 package` → `day24 verify --mssv 2A202603863`. Kiểm thử: `pytest -q`, `pytest student_tests -q`.
- `MCP_API_KEY` chỉ nằm trong `.env` (không commit).

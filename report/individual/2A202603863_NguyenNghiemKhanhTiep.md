# Báo cáo Day 24 · Track 3 · Nguyen Nghiem Khanh Tiep · 2A202603863

Fork: https://github.com/tiepnnk01-10/K5-L3A-Track3-Day24-NguyenNghiemKhanhTiep-2A202603863-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `3fa2a37` (2026-12-10T04:37:02Z). Lần chạy thí nghiệm đầu tiên (`fault=0`) trong
`results/runs.csv` có `at` = 2026-12-10T04:37:10Z, tức là sau commit dự đoán. Hai lần chạy
`dev: ...` trước đó chỉ để kiểm code chạy đúng (không lỗi tiêm), không thuộc thí nghiệm.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm. Hai lần chạy thử (`dev`) cho 370 `requests` = 370 `server_calls`: mỗi case gọi 1–6 tool, mỗi lời gọi chỉ tới server một lần. |
| `fault=0.05` | ≈ 19 (khoảng 10–30) | 0 | Mỗi lần gọi lỗi với p = 0,05, nên số retry kỳ vọng ≈ 370 × (0,05 + 0,05²) ≈ 19. Một lời gọi chỉ fallback khi cả 3 lần đều lỗi: 0,05³ = 1,25·10⁻⁴, × 370 ≈ 0,05 case, nên gần như chắc chắn 0. |
| `fault=0.2` | ≈ 89 (khoảng 70–110) | ≈ 3 (khoảng 1–6) | Retry kỳ vọng ≈ 370 × (0,2 + 0,2²) ≈ 89. Xác suất hết cả 3 lần = 0,2³ = 0,008, × 370 lời gọi ≈ 3 lời gọi hỏng, mỗi lời gọi hỏng làm cả case rơi về fallback (`gateway.call` raise `GatewayError`). Vì case fallback dừng sớm nên `requests` sẽ hơi thấp hơn 370. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- `fault=0`: đúng hoàn toàn (0 retry, 0 fallback, `server_calls` = `requests` = 370).
- `fault=0.05`: đúng. Đo được 17 retry (dự đoán ≈ 19), 0 fallback.
- `fault=0.2`: đúng chiều nhưng số hơi thấp hơn. Đo được 73 retry (dự đoán ≈ 89) và 2 fallback
  (dự đoán ≈ 3). Có hai nguyên nhân:
  1. Lỗi tiêm là ngẫu nhiên. Số lần lỗi xấp xỉ phân phối nhị thức với độ lệch chuẩn
     ≈ √(370 × 0,2 × 0,8) ≈ 7,7, nên 73 nằm khoảng 2 độ lệch chuẩn dưới kỳ vọng. Đây là dao
     động của một lần chạy, không phải sai cơ chế.
  2. Hai case fallback (`L3A_MOCK_010`, `L3A_MOCK_037`) đều hỏng ngay ở `get_order`, lời gọi đầu
     tiên, nên các lời gọi sau của hai case đó không xảy ra. `requests` giảm từ 370 xuống 363
     (−7: case 010 bỏ 4 lời gọi, case 037 bỏ 3), kéo theo ít cơ hội retry hơn.

  Dự đoán `requests` giảm nhẹ ở `fault=0.2` là đúng.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `a914eb4e0d97` | 370 | 370 | 0 | 0 | 0 |
| `fault=0.05` | `a914eb4e0d97` | 370 | 387 | 17 | 0 | 0 |
| `fault=0.2` | `a914eb4e0d97` | 363 | 436 | 73 | 2 | 2 |
| `final` (fault 0, lần chấm) | `a914eb4e0d97` | 370 | 370 | 0 | 0 | 0 |

Cả 4 lần chạy dùng cùng `workflow_sha`, nên khác biệt chỉ đến từ `--fault-rate` của server.
`cache_hits` = 0 ở mọi điều kiện: trong một case mỗi tool+tham số chỉ được gọi một lần.

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?**
  - Ở `fault=0.05`, retry che hết lỗi: 17 lần gọi lỗi đều thành công ở lần thử sau, nên
    `failures` = 0, `fallback_cases` = 0, và 100/100 case vẫn được kết luận từ evidence.
  - Ở `fault=0.2`, retry che được 73 lỗi nhưng không che hết: 2 lời gọi hỏng cả 3 lần
    (`failures` = 2), thành 2 `fallback_cases`.
  - Fallback bắt đầu xuất hiện ở `fault=0.2`, không có ở `fault=0.05`, đúng với xác suất hỏng
    một lời gọi là p³: 0,000125 ở `fault=0.05` so với 0,008 ở `fault=0.2` (gấp 64 lần).
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?**
  - `requests` đếm lời gọi logic của agent; `server_calls` đếm mọi lần thật sự gửi tới server,
    kể cả lần thử lại.
  - Mỗi retry là một server call nữa cho cùng một request, nên `server_calls − requests` =
    `retries`: 387 − 370 = 17 ở `fault=0.05` và 436 − 363 = 73 ở `fault=0.2`. Chênh lệch là
    +4,6 % và +20,1 %, xấp xỉ fault-rate.
  - Idempotency không làm giảm con số này: `cache_hits` = 0, và cache chỉ lưu kết quả thành
    công, không lưu lỗi tạm thời.
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?**
  - `L3A_MOCK_010` (đơn unavailable; lần `final` kết luận `unavailable_order_paid`, hoàn
    1528,99 BRL) và `L3A_MOCK_037` (đơn huỷ; lần `final` kết luận `canceled_order_paid`, hoàn
    242,67 BRL). Cả hai hỏng ở `get_order [transient] after 3 attempt(s)`.
  - Output của chúng ở `fault=0.2` là `insufficient_evidence` / `needs_investigation`,
    confidence 0,2, hoàn 0 BRL, không có evidence. Hệ thống không đoán sai, nhưng mất kết luận
    đúng và khách không được hoàn 1771,66 BRL.
  - Vì vậy bài được chấm theo lần `final` ở fault 0, có 0 fallback.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Trên 11 kịch bản: naive crash 8 kịch bản, resilient không crash kịch bản nào (7 OK, 4 FALLBACK có
kiểm soát).

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- **`server_503_twice` (crash)**: naive dừng ngay sau 1 lời gọi vì lỗi `503 service unavailable`
  ở `get_order`. Resilient dùng 4 lời gọi với 2 retry và kết thúc OK. Cơ chế:
  1. `classify()` thấy marker `"503"` / `"unavailable"` trong `TRANSIENT_MARKERS` nên xếp lỗi vào
     `ErrorKind.TRANSIENT`.
  2. `_call_with_retry()` thử lại tối đa `RetryPolicy.max_attempts = 3` lần, chờ exponential
     backoff + jitter (`RetryPolicy.delay`: 0,5 s, 1 s, ±25 %).
  3. Chỉ khi hết lần thử mới raise `GatewayError`, và CLI biến nó thành fallback
     `insufficient_evidence` thay vì làm sập cả 100 case.
- **`duplicate_calls` (gọi trùng)**: naive gửi 5 lời gọi tới server; resilient chỉ gửi 2, có 3
  lần dedup. Cơ chế: `idempotency_key(case_id, tool, args)` cache kết quả thành công
  (`_results`), và các lời gọi trùng đang chạy song song cùng chờ một future (`_inflight`).
  Server không bị gọi thừa và không cấp thêm `evidence_ref` mới cho cùng một yêu cầu logic.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence (số
từ lần chạy `final`).

### 3.1 Một case `insufficient_evidence`

**`L3A_MOCK_007`**: "I paid for order 17730abf... and never heard back. What happened?"

- Coordinator đọc claim là `NOT_RECEIVED` và giao `LOOKUP_ORDER` cho order-agent.
- Order-agent gọi `get_order` và nhận `data.found = false` (ref
  `ev_MOCK_yq7f-n_Ps0z3y8a7oXhE2UfBhnSEHFxQ`, warning "entity not found in source system"), rồi
  handoff `ORDER_NOT_FOUND`.
- Kết luận: `insufficient_evidence`, `needs_investigation`, confidence 0,3, hoàn 0 BRL, hành động
  `REQUEST_ORDER_VERIFICATION` và `ESCALATE_TO_MANUAL_REVIEW`. Output chỉ trích dẫn đúng ref vắng
  mặt đó. Verifier kiểm (không hoàn tiền, confidence ≤ 0,5) rồi trả `PASS`.
- Vì sao không phải `unsupported_claim`: không có evidence nào **nói ngược** lời khách. Không có
  đơn, nên cũng không có thanh toán hay giao hàng để so. Lời khách không bị bác bỏ, chỉ không thể
  kiểm chứng. Gọi thêm `get_payments` cho một đơn không tồn tại không thêm thông tin, nên luồng
  dừng sau 1 lời gọi MCP.

### 3.2 Một case có `data_conflicts`

**`L3A_MOCK_022`**: "Order e6b23db7... arrived 11 days late. I want compensation."

- Order-agent gọi `get_order` (`ev_MOCK_0zly87WX...`) và `get_order_items`
  (`ev_MOCK_ndxtYksu...`, 2 item, 2 seller). Shipment-agent gọi `get_shipment`
  (`ev_MOCK_tpMyuB5L...`). Policy-agent gọi `get_policy("late_delivery")`
  (`ev_MOCK_GZR_tCvi...`) và `get_policy("data_sources")` (`ev_MOCK_xZ3F2Lvr...`).
- Xung đột: order ghi giao lúc `2017-05-17 09:30:02`, shipment ghi `2017-05-18 18:30:02`. Policy
  `data_sources` nói "Carrier tracking (shipment) is authoritative", nên chọn shipment. Output
  ghi `data_conflicts = [{field: delivery_date, sources: [order, shipment], selected_source:
  shipment, resolution_code: CARRIER_TRACKING_AUTHORITATIVE}]`.
- Trễ theo ngày lịch: giao 2017-05-18 so với hẹn 2017-05-12 là **6 ngày**. Khách nói 11 ngày;
  con số của khách bị bỏ qua.
- Trách nhiệm: bàn giao cho hãng lúc `2017-05-04 11:36:47`, sau `shipping_limit_date` muộn nhất
  `2017-04-26 21:01:54`, nên lỗi ở **seller**. Cả 2 seller đều trễ hạn bàn giao, nên cả hai vào
  `responsible_parties` và `seller_ids`.
- Kết luận: `late_delivery_seller`, `action_required`, hoàn tổng phí ship 32,65 BRL theo policy
  "Refund the total freight_value of the order". Confidence 0,85: thấp hơn mức 0,9 của case
  không xung đột vì kết luận phụ thuộc vào việc chọn nguồn. Verifier `PASS` với 5 ref.
- Nếu tin nhầm order record thì kết luận ở case này vẫn là trễ (5 ngày), nhưng ở case khác việc
  chọn nguồn có thể đổi trễ/đúng hạn. Vì vậy luôn hỏi policy `data_sources` trước khi chọn.

### 3.3 Một case bạn làm sai hoặc không chắc

**`L3A_MOCK_020`**: "My package for order 556a8546... came way after the promised date."

- Shipment cho thấy giao 2018-04-18, hẹn 2018-04-13, tức trễ 5 ngày. Chắc chắn là
  `late_delivery_*`.
- Phần không chắc là **bên chịu trách nhiệm**. Bàn giao lúc `2018-04-03 21:32:21`,
  `shipping_limit_date` là `2018-04-03 02:47:45`: **cùng ngày lịch**, chỉ muộn hơn 18 giờ 45
  phút.
  - So theo timestamp đầy đủ (cách tôi làm, đúng chữ "handed to the carrier **after** the latest
    shipping_limit_date" của policy), kết luận là `late_delivery_seller`, hoàn 13,70 BRL, trách
    nhiệm seller `70a12e78...`.
  - So theo ngày lịch (đề có nhắc "trễ tính theo ngày lịch"), seller không trễ, kết luận sẽ là
    `late_delivery_logistics`.
  - Cùng tình huống xảy ra ở `L3A_MOCK_046`, `L3A_MOCK_094` (và `L3A_MOCK_033`, nhưng case đó
    giao đúng hạn nên không ảnh hưởng).
- Tôi chọn timestamp vì quy tắc "ngày lịch" trong GUIDE nói về **độ trễ giao hàng**, còn policy
  trách nhiệm so mốc thời gian. Kết quả cũng cho phân bố 9 seller / 9 logistics, cân đối như các
  loại khác (mỗi loại 9 case, `canceled_order_paid` 10 case). Nhưng đây là suy luận, không phải
  bằng chứng.
- Nếu sai, cách sửa: đổi `handed > latest_limit` thành `handed.date() > latest_limit.date()` trong
  `rules.delivery_facts`. Đây là một dòng code, và test
  `test_handoff_after_shipping_limit_blames_the_seller` sẽ cần một ca cùng ngày để ghim hành vi.
- Hai điểm khác tôi cũng không chắc:
  1. Đơn `unavailable` không có item nào trong evidence nên không biết seller; tôi ghi bên chịu
     trách nhiệm là `platform` (id null) thay vì đoán seller.
  2. Với `payment_mismatch`, `entity_id` của dòng hoàn là `order_id` (vì chênh lệch tính ở mức
     tổng đơn), trong khi `duplicate_charge` dùng `payment_reference` của lần capture trùng.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Mọi trường hợp bất thường (trừ trùng, thu thừa, refund, xung đột) đều là một thao tác "sạch" trong `supplement.json`. Ví dụ capture trùng luôn có cùng `authorization_id` và cùng số tiền, nên luật so khớp chính xác của tôi đạt phân bố 9 case cho mỗi loại. Với dữ liệu thật (trùng lệch vài cent, khác authorization, refund từng phần), luật này sẽ bỏ sót hoặc nhầm, nên không thể suy ra độ chính xác cho hệ thống thật. |
| Lời khiếu nại sinh từ mẫu câu | Bộ đọc claim chỉ là 8 regex và khớp được cả 100 câu, vì cả bộ chỉ có khoảng 20 mẫu câu tiếng Anh. Tin nhắn thật (tiếng Bồ Đào Nha, nhiều ý, nhắc nhiều đơn, viết sai) sẽ rơi vào `UNKNOWN` hoặc sai nhánh. Kết luận "100/100 case được định tuyến" chỉ đúng với bộ mẫu này. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi tiêm độc lập, đồng đều theo từng lời gọi và luôn là 503, nên retry 3 lần là đủ: 0 fallback ở `fault=0.05`, 2 fallback ở `fault=0.2`. Sự cố thật thường kéo dài theo cụm (cả dịch vụ sập vài phút) và có độ trễ mạng; khi đó 3 lần thử trong khoảng 1,5 giây sẽ hỏng hàng loạt, và số đo ở đây đánh giá quá cao độ bền. |
| Chấm bằng scorer so với đáp án có sẵn | Tôi không thấy đáp án hay điểm từng case, nên những lựa chọn mơ hồ (timestamp hay ngày lịch ở mục 3.3, `entity_id` của dòng hoàn thu thừa, bên chịu trách nhiệm cho đơn unavailable) chưa được kiểm chứng. Điểm cao nghĩa là "khớp cách người ra đề đọc policy", chưa phải "đúng với nhân viên chăm sóc khách hàng". |

## 5. Ghi nhận hỗ trợ

- **AI**: dùng Claude Code (model Claude Opus 5.5) trong VS Code để đọc đề và gợi ý đưa hướng dẫn viết hạ tầng, viết code
  `solve_case` cùng các module `claims.py`, `rules.py`, `agents.py`, `verifier.py`, test trong
  `student_tests/`, `ARCHITECTURE.md`, code và test bài bonus trong `advanced/` và bản nháp báo cáo này. Tôi đã đọc lại code, chạy test và
  kiểm tra số liệu trong báo cáo với `results/runs.csv` và `outputs/`.
- **Tài liệu**: README, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `RUBRIC.md`,
  `RULES.md`, schema trong `contracts/`, mã nguồn `resilience.py`, `cli.py`, `fallback.py`. Policy
  nghiệp vụ lấy từ `get_policy` qua MCP.
- **Người**: trao đổi với Nguyễn Trần Anh Khôi (2A202603422) về cách hiểu policy.

## 6. Bonus (nếu làm)

Tôi làm cả hai bài. Code ở `advanced/`, mỗi bài có README (cách chạy, test, câu hỏi thảo
luận). Chạy toàn bộ test bonus: `python -m pytest advanced -q`, kết quả 16 passed.

### 6.1 MCP Apps `case-review` ([advanced/mcp_apps/README.md](../../advanced/mcp_apps/README.md))

- Server MCP riêng với extension `Apps`:
  - `review_case` gắn UI `ui://case-review/review.html` (MIME `text/html;profile=mcp-app`)
  - `flag_case` có `visibility=["app"]`, idempotent, chỉ ghi `review/flags.jsonl`
  - `list_cases`, `list_flagged`
- Server chỉ đọc `outputs/` và `traces/`. `case_id` và `reason_code` được kiểm tra bằng regex
  (chặn `../`). UI nối mỗi `evidence_ref` với agent đã `tool_result_consumed` nó và đánh dấu
  ref không có ai dùng.
- View thực hiện `ui/initialize` → `initialized` → `tool-input` / `tool-result`, gọi `tools/call`
  và báo `size-changed`. Mini host (`host.py` + `host.html`) chạy view trong iframe
  `sandbox="allow-scripts"` và chỉ cho gọi tool có visibility `app`.
- Test (in-process `mcp.Client`): 9 passed.
- Demo: duyệt `L3A_MOCK_002`, `005`, `013`; đánh dấu `L3A_MOCK_013` là `NEEDS_SECOND_LOOK`.

![MCP Apps: review L3A_MOCK_002](../../advanced/screenshots/mcp_apps_review_002.png)

![MCP Apps: đánh dấu L3A_MOCK_013](../../advanced/screenshots/mcp_apps_flag_013.png)

### 6.2 AG-UI ([advanced/ag_ui/README.md](../../advanced/ag_ui/README.md))

- `solve_case` không bị sửa. `ObservingSource` nằm trong `ResilientGateway`, nên mỗi lần thử,
  kể cả retry, thành `TOOL_CALL_START/ARGS/END/RESULT`. RESULT chỉ mang `evidence_ref`, `domain`
  và `found`, không mang data.
- `ObservingTrace` ghi `traces/agui-trace.jsonl` và đẩy `STATE_DELTA add /timeline/-`,
  `STEP_STARTED` / `STEP_FINISHED`. Cuối run: `replace /output`, `/status done`, tin nhắn tóm
  tắt, rồi `RUN_FINISHED`. Lỗi solver thành `RUN_ERROR`.
- Chat trả lời theo `threadId` chỉ từ output đã có, bằng rule, không dùng LLM.
- Test: 7 passed, gồm:
  - thứ tự event
  - snapshot + delta ra `status=done`, đủ 5 event bắt buộc
  - câu hỏi tiếp theo cùng thread
  - `NotImplementedError` → `RUN_ERROR`
  - retry hiện trên stream
  - SSE qua HTTP
- Demo với `day24 mock-server --fault-rate 0.05`: ở `L3A_MOCK_018`, `get_policy` lần #1 trả
  503, lần #2 thành công, và case vẫn hoàn tất (`PASS`, hoàn 433.59 BRL).

![AG-UI: timeline có retry và chat](../../advanced/screenshots/ag_ui_retry_018.png)

# Bonus 2: AG-UI, timeline điều tra theo thời gian thực

Web app hai khung. Khung trái stream quá trình `solve_case` (code của tôi, không sửa) dưới dạng
event AG-UI. Khung phải là chat, trả lời câu hỏi tiếp theo chỉ từ output vừa có.

| File | Vai trò |
|---|---|
| `agent.py` | `ObservingSource` nằm **bên trong** `ResilientGateway`, nên mỗi lần thử (kể cả retry) thành `TOOL_CALL_START → ARGS → END → RESULT`. RESULT chỉ chứa `{attempt, evidence_ref, domain, found}` hoặc `{attempt, error}`, gửi trong `finally` nên không bao giờ thiếu. `ObservingTrace` ghi trace vào `traces/agui-trace.jsonl` (không trộn vào `trace.jsonl` nộp bài) và đẩy `STATE_DELTA add /timeline/-`, `STEP_STARTED` / `STEP_FINISHED` (`task_assigned` / `handoff`). `AgentRuntime.run` xử lý fallback `GatewayError` giống CLI và đổi mọi lỗi khác thành `RUN_ERROR` |
| `answers.py` | Trả lời chat bằng rule, đọc từ output đã lưu theo `threadId` (hoàn tiền, trách nhiệm, bằng chứng, xung đột, hành động). Không dùng LLM nên không cần `llm_gateway.py` |
| `app.py` | Starlette: `GET /`, `GET /api/cases`, `POST /agent` (SSE qua `ag_ui.encoder.EventEncoder`; input sai trả 422) |
| `index.html` | Tự parse SSE từ `fetch` + `ReadableStream`, tự áp JSON Patch, chỉ dùng `textContent` |

## Chạy

```bash
pip install -e ".[dev,advanced]"
day24 mock-server --fault-rate 0.05 --audit <file tạm>.jsonl   # tách audit của demo khỏi audit thật
python -m advanced.ag_ui.app                                  # http://127.0.0.1:8004
```

## Test

```bash
python -m pytest advanced/ag_ui -q      # 7 passed
```

Test chạy `solve_case` thật, gọi tới `EvidenceService` của mock qua `mcp.Client` in-process,
với một world nhỏ tự viết. Vì vậy test không cần server và không đọc dữ liệu khoá học.

| Tiêu chí | Test |
|---|---|
| Thứ tự event: RUN_STARTED đầu, đúng một RUN_FINISHED/RUN_ERROR ở cuối, TEXT_MESSAGE cùng `messageId`, mỗi `toolCallId` đủ 4 event, STEP khớp `stepName` | `test_investigation_follows_event_order_rules` (helper `assert_order_rules` dùng cho mọi test) |
| Snapshot + mọi delta cho ra `status="done"`, `output.case_id` đúng, timeline có đủ 5 event bắt buộc | `test_snapshot_plus_deltas_rebuild_final_state` |
| Câu hỏi tiếp theo cùng `threadId` được trả lời từ output (không gọi tool mới); thread khác thì không có output | `test_follow_up_question_answered_from_thread_output` |
| Solver ném `NotImplementedError` hoặc `KeyError` → `RUN_ERROR` có tên lỗi gốc (đã gỡ ExceptionGroup của MCP client) | `test_solver_error_ends_stream_with_run_error` |
| Lỗi 503 tạm thời hiện ra rồi được retry thành công | `test_transient_faults_are_retried_and_visible` |
| `POST /agent` trả SSE thật | `test_http_endpoint_streams_sse` |

## Demo (`--fault-rate 0.05`)

`../screenshots/ag_ui_retry_018.png`: case `L3A_MOCK_018` (canceled_order_paid, hoàn
433.59 BRL). Ở lần thử #1, `get_policy` trả `503 service unavailable` (dòng đỏ). Lần #2 thành
công, rồi luồng đi tiếp tới `verification_completed PASS` → `case_finalized` → `RUN_FINISHED`.
Khung chat trả lời "hoàn bao nhiêu / ai chịu trách nhiệm / bằng chứng nào" từ output đó.

## Câu hỏi thảo luận

1. **Vì sao `TOOL_CALL_RESULT` chỉ mang tóm tắt?** Frontend là vùng không tin cậy: dữ liệu ở
   đó có thể bị extension, log hay người khác nhìn thấy. Payload evidence chứa thông tin khách
   hàng (customer_id, địa chỉ, thanh toán), trong khi UI chỉ cần biết agent đã lấy bằng chứng
   nào. `evidence_ref` đủ để truy ngược trên server có kiểm soát quyền. Ngoài ra stream gọn
   hơn và không lộ dữ liệu ngoài phạm vi case.
2. **Khi nào gửi lại `STATE_SNAPSHOT`?** Khi bắt đầu một run hoặc case mới (như ở đây), khi
   client kết nối lại hay mất event (delta không áp được), khi state đổi cấu trúc lớn, hoặc
   khi tích nhiều delta tới mức một snapshot rẻ hơn. Các lúc còn lại dùng delta vì nhỏ và
   thứ tự rõ.
3. **Người dùng đóng tab giữa chừng?** Khi client ngắt kết nối, Starlette huỷ generator SSE.
   Khối `finally` trong `_investigate` khi đó `cancel()` task `solve_case`, nên không chạy tiếp
   các lời gọi MCP vô ích (tiết kiệm budget). Nếu muốn giữ kết quả cho lần quay lại, có thể
   cho task chạy hết rồi lưu output theo `threadId`, sau đó gửi `STATE_SNAPSHOT` khi client
   kết nối lại. Bản này chọn huỷ vì mỗi lần điều tra chỉ mất vài giây.

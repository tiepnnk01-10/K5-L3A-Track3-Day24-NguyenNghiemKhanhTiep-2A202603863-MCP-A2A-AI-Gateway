# Bonus 1: MCP Apps `case-review`

Server MCP riêng để người duyệt xem output của agent trước khi nộp. Server chỉ đọc
`outputs/` và `traces/`; thứ duy nhất nó ghi là `review/flags.jsonl`. Server không gọi Evidence
Gateway và không đọc dữ liệu mock.

| File | Vai trò |
|---|---|
| `server.py` | `MCPServer` + extension `Apps`. Tools: `review_case` (gắn UI `ui://case-review/review.html`), `flag_case` (`_meta.ui.visibility = ["app"]`, chỉ UI gọi được), `list_cases`, `list_flagged` |
| `store.py` | Đọc output và trace, kiểm tra `case_id` và `reason_code` theo regex (chặn path traversal), nối mỗi `evidence_ref` với agent đã `tool_result_consumed` nó, ghi flag idempotent |
| `review.html` | View tự chứa (không script ngoài, chỉ dùng `textContent`). Thực hiện `ui/initialize` → `ui/notifications/initialized`, nhận `tool-input` và `tool-result`, gọi `tools/call flag_case`, báo `size-changed` |
| `host.py` + `host.html` | Mini host để demo: iframe `sandbox="allow-scripts"` (không `allow-same-origin`), trả lời `ui/initialize`, chuyển `tools/call` chỉ cho tool có `visibility` chứa `"app"`, kiểm tra `event.source` |

## Chạy

```bash
pip install -e ".[dev,advanced]"
day24 run-all ...                                  # cần có outputs/ và traces/ trước
python -m advanced.mcp_apps.host                   # mở http://127.0.0.1:8003
python -m advanced.mcp_apps.server --port 8002     # hoặc chạy server riêng (Streamable HTTP, /mcp) cho host MCP Apps khác
```

Tôi tự viết mini host thay vì dùng `basic-host` của ext-apps để không phải cài npm. Host này
làm đúng phần host của giao thức postMessage: handshake, gửi tool-input và tool-result,
proxy `tools/call` có kiểm tra visibility, và chỉnh chiều cao iframe theo `size-changed`.

## Test

```bash
python -m pytest advanced/mcp_apps -q      # 9 passed
```

Các test kiểm tra:

- `_meta.ui.resourceUri` và `visibility`
- MIME `text/html;profile=mcp-app`
- HTML không dùng `.innerHTML` và không có script ngoài
- phát hiện evidence_ref không có agent nào consume
- `case_id` xấu (`../secrets`, `..\secrets`, chữ thường, rỗng) bị từ chối
- `flag_case` idempotent và không làm đổi `outputs/`
- `list_cases`

## Demo

Tôi duyệt 3 case: `L3A_MOCK_002` (late_delivery_logistics), `L3A_MOCK_005`
(unavailable_order_paid) và `L3A_MOCK_013` (duplicate_charge). Sau đó đánh dấu `L3A_MOCK_013`
là `NEEDS_SECOND_LOOK` bằng nút trong UI.

- `../screenshots/mcp_apps_review_002.png`: UI trong host, log postMessage ở dưới
- `../screenshots/mcp_apps_flag_013.png`: sau khi đánh dấu (`tools/call` → response #2)

## Câu hỏi thảo luận

1. **Vì sao tách server duyệt khỏi Evidence Gateway?** Hai server có quyền khác nhau. Gateway
   nắm dữ liệu khách hàng và có API key. Server duyệt chỉ cần output và trace đã ghi, và chỉ
   ghi vào một file flag riêng. Vì tách ra, UI không thể vô tình kéo dữ liệu thô về hay làm
   tốn quota của gateway, còn người duyệt thấy đúng những gì agent đã nộp. Ngoài ra lỗi ở
   server duyệt không ảnh hưởng tới việc chạy case.
2. **Khi nào cần người duyệt trước khi hoàn tiền?** Khi có một trong các điều kiện:
   - `confidence` dưới khoảng 0.8, hoặc verifier đã hạ case xuống insufficient
   - số tiền hoàn lớn (ví dụ trên 500 BRL, như `L3A_MOCK_010` với 1528.99)
   - `data_conflicts` không rỗng (ví dụ thời điểm giao cho hãng vận chuyển khác nhau giữa các nguồn)
   - có evidence_ref không được agent nào dùng
   - trách nhiệm chia cho nhiều bên

   Các case hoàn 0 BRL, hoặc confidence cao mà không có xung đột, thì có thể tự động.
3. **Dữ liệu nào không được đi qua `postMessage`?** API key và token của gateway hay LLM,
   prompt và chain-of-thought, dữ liệu thô của khách hàng (địa chỉ, payload đầy đủ từ
   gateway), và đường dẫn file trên máy. View chỉ nhận `structuredContent` đã tóm tắt
   (mã quyết định, số tiền, evidence_ref) và chỉ gửi đi `case_id` cùng `reason_code`.
   Cả hai đều được server kiểm tra lại bằng regex.

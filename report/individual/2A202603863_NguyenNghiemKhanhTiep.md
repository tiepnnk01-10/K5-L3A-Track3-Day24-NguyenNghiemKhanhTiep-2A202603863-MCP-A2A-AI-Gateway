# Báo cáo Day 24 · Track 3 · Nguyen Nghiem Khanh Tiep · 2A202603863

Fork: https://github.com/tiepnnk01-10/K5-L3A-Track3-Day24-NguyenNghiemKhanhTiep-2A202603863-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: commit `docs: predictions before resilience experiment` (mã ghi ở mục cuối báo cáo sau khi chạy)

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm. Hai lần chạy thử (`dev`) cho 370 `requests` = 370 `server_calls`: mỗi case gọi 1–6 tool, mỗi lời gọi chỉ tới server một lần. |
| `fault=0.05` | ≈ 19 (khoảng 10–30) | 0 | Mỗi lần gọi lỗi với p = 0,05, nên số retry kỳ vọng ≈ 370 × (0,05 + 0,05²) ≈ 19. Một lời gọi chỉ fallback khi cả 3 lần đều lỗi: 0,05³ = 1,25·10⁻⁴, × 370 ≈ 0,05 case, nên gần như chắc chắn 0. |
| `fault=0.2` | ≈ 89 (khoảng 70–110) | ≈ 3 (khoảng 1–6) | Retry kỳ vọng ≈ 370 × (0,2 + 0,2²) ≈ 89. Xác suất hết cả 3 lần = 0,2³ = 0,008, × 370 lời gọi ≈ 3 lời gọi hỏng, mỗi lời gọi hỏng làm cả case rơi về fallback (`gateway.call` raise `GatewayError`). Vì case fallback dừng sớm nên `requests` sẽ hơi thấp hơn 370. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>

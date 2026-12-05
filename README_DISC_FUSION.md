# DISC Onboarding và Fusion Layer

Tài liệu này tóm tắt luồng từ bộ câu hỏi DISC đến kế hoạch du lịch trong dự án PTS Travel Planning, cùng ý nghĩa của các output và giới hạn của bản demo local.

## Luồng xử lý

```mermaid
flowchart LR
  A[Prompt chuyến đi] --> D[TravelQuery]
  B[7 câu hỏi DISC] --> C[DISC profile và Initial State]
  C --> E[Fusion Layer]
  D --> E
  E --> F[Fused IR và kiểm tra handoff]
  F --> G{Legacy compatibility gate}
  G -->|Được hỗ trợ| H[Tìm ứng viên, xếp hạng, lập kế hoạch]
  G -->|Ràng buộc chưa được hỗ trợ| I[Trả trạng thái blocked và giữ IR]
  H --> J[Kế hoạch, đánh giá và trip session]
```

Giao diện demo gọi `GET /api/disc-questionnaire`, `POST /api/disc-onboarding`, rồi `POST /api/plan` với `mode: "disc_fusion"`. Chế độ này tách biệt với luồng lập kế hoạch mặc định.

## DISC Onboarding

- Người dùng trả lời **đúng 7 câu hỏi**. Ba câu đầu cung cấp bằng chứng cho bốn nhóm DISC `D`, `I`, `S`, `C`; bốn câu sau bổ sung sở thích du lịch. Đáp án phải khớp các option ID của bộ câu hỏi.
- `disc_profile` là tỉ lệ chuẩn hóa từ các lựa chọn DISC, **không phải chẩn đoán tính cách**.
- `initial_state.category_weights` gồm năm mức ưu tiên chuẩn hóa: `accommodation`, `restaurants`, `flights`, `attractions`, `local_mobility`. Chúng là trọng số sở thích, **không phải tỉ lệ phân bổ ngân sách** hay quyền bỏ qua hạng mục.
- `initial_state.criterion_weights` mô tả mức ưu tiên cho `attribute_match`, `rating`, `budget`, `diversity`, `compactness`. `liked_attributes`, `disliked_attributes`, chủ đề điểm tham quan và nhịp độ hoạt động được suy ra từ đáp án và phần `preferences` người dùng nhập thêm. Giá trị mặc định hoặc suy diễn cần được đọc như bằng chứng của hệ thống, không mặc nhiên là phát biểu trực tiếp của người dùng.
- Onboarding cấp `user_id` dạng số cho PTS và lưu profile DISC dưới thư mục dữ liệu đang dùng, tại `disc_profiles/<user_id>.json`. `submission_id` là bắt buộc để gửi lại cùng một lần đăng ký mà không tạo hồ sơ trùng. Trong sandbox, hồ sơ nằm dưới `data/sandbox/`.

Ví dụ payload tối thiểu cho onboarding sau khi lấy các option ID hợp lệ từ API:

```json
{
  "submission_id": "demo-001",
  "answers": {"q1": "<option_id>", "q2": "<option_id>", "q3": "<option_id>", "q4": "<option_id>", "q5": "<option_id>", "q6": "<option_id>", "q7": "<option_id>"},
  "preferences": {}
}
```

## Fusion Layer

Fusion kết hợp prompt đã được dịch thành `TravelQuery` với hồ sơ DISC, sở thích hiện có và các yêu cầu chuyến đi. Kết quả là `FusedPreferenceConstraintIR` phiên bản 1.1: một cấu trúc lưu ngữ cảnh chuyến đi, sở thích đang có hiệu lực, trọng số, bằng chứng và các ràng buộc. Prompt gốc cùng ngân sách nội bộ của PTS được giữ trong `pts_extension.original_query`.

Phạm vi ngân sách (`per_group` hoặc `per_person`) cần có bằng chứng rõ từ prompt hoặc tham số `budget_scope`. Nếu thiếu, mâu thuẫn, hoặc có nhiều số tiền không thể phân giải, hệ thống yêu cầu làm rõ hoặc chặn bộ lập kế hoạch hiện tại. Một yêu cầu bắt buộc mà bộ lập kế hoạch hiện tại chưa xử lý được vẫn nằm trong IR nhưng cũng bị chặn. Bộ phân tích fallback không tự gán nhãn “bắt buộc” cho các câu trong prompt; yêu cầu do LLM trích xuất chỉ được chấp nhận khi có đoạn bằng chứng khớp chính xác với prompt.

Ví dụ gọi lập kế hoạch với ngân sách cho cả nhóm:

```json
{
  "query": "3 days from Ho Chi Minh City to Da Nang, total budget 8000000 VND for the whole group of 2",
  "user_id": 1,
  "mode": "disc_fusion",
  "budget_scope": "per_group"
}
```

`user_id` phải là ID trả về từ onboarding trong cùng môi trường dữ liệu. Không dùng ID ví dụ `1` nếu môi trường đã cấp ID khác.

### Đọc trạng thái output

| Trường | Ý nghĩa |
|---|---|
| `status` | Kết quả kiểm tra Fusion/handoff: có thể là `invalid_ir`, `requires_clarification`, `ready_with_pending_data_binding`, `ready_for_formalization` hoặc `unsupported_legacy_execution`. |
| `ir` | Biểu diễn sở thích và ràng buộc đã hợp nhất; dùng để xem điều gì được hiểu và giữ lại. |
| `handoff` | Kết quả kiểm tra cấu trúc trước bước formalization; trạng thái “ready” không đảm bảo có dữ liệu chuyến đi hay kế hoạch khả thi. |
| `compatibility` | Khả năng bộ lập kế hoạch PTS hiện tại thực thi các yêu cầu và sở thích trong IR. |
| `downstream_execution` | Kết quả chạy thực tế: `completed`, `constraint_violation`, `blocked` hoặc `blocked_missing_candidates`. |
| `plan` | Lịch trình, ứng viên, chi phí và các phép kiểm tra sau khi đã qua gate và chạy bộ lập kế hoạch. |

Ví dụ, `status: "invalid_ir"` nghĩa là Fusion chưa tạo được đầu vào hợp lệ; khi đó không có kế hoạch hoàn chỉnh để đánh giá. `status` ở dạng “ready” chỉ xác nhận tầng biểu diễn/handoff. Vẫn cần kiểm tra `downstream_execution`, số ứng viên và các cờ đánh giá trong `plan` trước khi coi lịch trình là đầy đủ.

### Mức độ áp dụng sở thích hiện tại

| Dữ liệu từ Fusion | Tác động trong PTS hiện tại |
|---|---|
| Thẻ điểm tham quan `visit_type` đang có hiệu lực | Đưa vào thích/không thích của PTS để xếp hạng và chấm điểm điểm tham quan, nếu thẻ khớp dữ liệu ứng viên. |
| Tiêu chí điểm tham quan `attribute_match`, `rating`, `budget` | Ánh xạ sang trọng số sở thích, đánh giá và chi phí của bộ xếp hạng. |
| Sở thích nhà hàng đơn giản/giá rẻ | Có thể chuyển cách chọn nhà hàng sang ưu tiên chi phí. |
| Năm category weights; phần lớn tiêu chí về khách sạn, chuyến bay, di chuyển, `diversity`, `compactness` | Được giữ trong IR và ngữ cảnh chọn kế hoạch; chưa có hàm mục tiêu tổng quát trong solver hiện tại. |
| Ràng buộc bắt buộc ngoài phạm vi solver hiện tại | Bị chặn tại compatibility gate thay vì được âm thầm bỏ qua. |

Vì vậy, trọng số DISC/Fusion xuất hiện trong JSON không đồng nghĩa mọi trọng số đã tác động đến lịch trình. Phần formalization ASTOR và biên dịch ràng buộc tổng quát vẫn là giai đoạn tiếp theo.

## Chạy demo local với dữ liệu sandbox

```powershell
py -3.12 -m pip install -r requirements.txt
.\run_sandbox_demo.ps1
```

Mở `http://127.0.0.1:8010/gemini_demo.html`, nhập prompt, hoàn thành DISC Onboarding và xem các phần DISC, Fusion, pipeline, kế hoạch. Sandbox dùng CSV trong `data/sandbox/`, tạo các chuyến bay **giả lập** TP.HCM ↔ Đà Nẵng cho 120 ngày tới và dùng dữ liệu dịch vụ Đà Nẵng tại máy. Giá chuyến bay ở đây phục vụ kiểm thử pipeline, không phải giá vé thật hay chỗ có thể đặt. Các tuyến và địa điểm khác cần dữ liệu ứng viên tương ứng.

Gemini API key là tùy chọn cho demo; khi thiếu key hoặc gọi model thất bại, hệ thống có thể dùng xử lý local fallback. Có key chưa chứng minh request text đã chạy bằng Gemini: kiểm tra `GET /api/llm-check` (`source: "gemini_api"`, `ok: true`) và nguồn xử lý trong pipeline. Claude CLI gốc vẫn là provider mặc định của ứng dụng ngoài launcher Gemini riêng.

## Tài liệu chi tiết

- [Kiến trúc tích hợp DISC–Fusion](docs/DISC_FUSION_INTEGRATION.md)
- [Hợp đồng truyền sở thích vào PTS](docs/PREFERENCE_PROPAGATION_CONTRACT.md)
- [Demo Gemini local](docs/GEMINI_LOCAL_DEMO.md)
- [Trip session và vòng đời kế hoạch](docs/TRIP_SESSION_STATE.md)

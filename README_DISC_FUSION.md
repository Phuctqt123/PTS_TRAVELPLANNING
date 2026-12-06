# DISC Onboarding và Fusion Layer

Tài liệu này tóm tắt luồng từ bộ câu hỏi DISC đến kế hoạch du lịch trong dự án PTS Travel Planning, cùng ý nghĩa của các output và giới hạn của bản demo local.

## Luồng xử lý

```mermaid
flowchart LR
  A[User request: prompt chuyến đi] --> D[Translator: TravelQuery]
  B[7 đáp án DISC và preferences bổ sung] --> C[DISC profile và Initial State]
  C --> E[Fusion Layer]
  D --> E
  E --> F[Fused IR 1.1]
  F --> J[prepare_astor_input: handoff 1.0]
  J -.-> K[ASTOR formalization và compilation: tương lai]
  F --> G{Legacy compatibility gate hiện tại}
  G -->|Được hỗ trợ| H[Tìm ứng viên, xếp hạng, lập kế hoạch]
  G -->|Ràng buộc chưa được hỗ trợ| I[Trả trạng thái blocked và giữ IR]
  H --> L[Kế hoạch, đánh giá và trip session]
```

Giao diện demo nhận prompt trước, sau đó gọi `GET /api/disc-questionnaire`, `POST /api/disc-onboarding`, rồi `POST /api/plan` với `mode: "disc_fusion"`. **Prompt và 7 đáp án là hai nhánh đầu vào riêng:** prompt không được dùng để tính điểm DISC trong luồng demo này. Chúng chỉ gặp nhau tại Fusion. Chế độ này tách biệt với luồng lập kế hoạch mặc định.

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

### Cơ chế tính điểm DISC Onboarding trong demo

1. **Tỉ lệ DISC:** chỉ ba câu `q1`–`q3` mang nhãn D/I/S/C. Mỗi đáp án cộng 1 cho một nhãn; `disc_profile[X] = số lần chọn X / 3`. Khi đồng hạng, code chọn nhãn đứng trước theo thứ tự D, I, S, C làm `dominant_disc` nội bộ. Tỉ lệ này không trực tiếp quyết định năm trọng số hạng mục.
2. **Category weights:** mỗi hạng mục bắt đầu từ điểm nền `1`. Mỗi đáp án trong **cả 7 câu** có vector `evidence` trong `app/disc_fusion/data/questions.json`; cộng vector đó vào điểm nền. Với hạng mục `c`: `raw[c] = 1 + Σ evidence[c]`, rồi `weight[c] = raw[c] / Σ raw[5 hạng mục]`. Các giá trị không âm và tổng trọng số bằng 1.
3. **Criterion weights:** đầu vào `preferences` có thể nêu chủ đề tham quan, phạm vi `general`/`specialized`, ưu tiên rating/ngân sách (mặc định 3/5), di chuyển `compact`/`balanced`/`flexible` và mật độ hoạt động. Mỗi tiêu chí bắt đầu từ `1`; các quy tắc trong `criterion_weights.py` cộng bằng chứng rồi chia cho tổng năm điểm. Nếu có `criterion_override`, vector hợp lệ do người dùng cung cấp được chuẩn hóa và thay công thức này. Bảy đáp án không tự tính trực tiếp năm criterion weights.

Với `preferences: {}`, điểm thô của năm tiêu chí theo thứ tự `attribute_match`, `rating`, `budget`, `diversity`, `compactness` là **`1, 4, 4, 4, 3`**. Tổng 16 cho ra **`0.0625, 0.25, 0.25, 0.25, 0.1875`**. Đây là các mức mặc định của quy tắc, không phải năm đánh giá người dùng đã trực tiếp nhập.

Ví dụ đáp án `q1=C, q2=B, q3=C, q4=D, q5=B, q6=B, q7=B` tạo `disc_profile = {D: 0, I: 1/3, S: 2/3, C: 0}`. Điểm hạng mục thô lần lượt là **`3, 12, 1, 7.5, 2`**, tổng **25.5**; trọng số nhà hàng là `12 / 25.5 ≈ 0.4706`. Bảng `evidence` của từng đáp án giải thích vì sao một lựa chọn có thể cộng điểm cho hơn một hạng mục.

## Fusion Layer

Fusion kết hợp prompt đã được dịch thành `TravelQuery` với hồ sơ DISC, sở thích hiện có và các yêu cầu chuyến đi. Kết quả là `FusedPreferenceConstraintIR` phiên bản 1.1: một cấu trúc lưu ngữ cảnh chuyến đi, sở thích đang có hiệu lực, trọng số, bằng chứng và các ràng buộc. Prompt gốc cùng ngân sách nội bộ của PTS được giữ trong `pts_extension.original_query`.

### Cơ chế trọng số và ưu tiên trong Fusion

Fusion **không chấm lại các đáp án DISC**. Nó kiểm tra các vector đầu vào không âm, hữu hạn và có tổng bằng 1; lưu bản gốc vào `initial_category_weights` và `global_criterion_weights`. Sau đó:

- Với mỗi hạng mục `c`, đặt `applicable[c] = 0` nếu hạng mục bị loại rõ trong ngữ cảnh chuyến đi; ngược lại bằng `1`. Công thức tổng quát là `raw_effective[c] = initial[c] × applicable[c] × multiplier[c]`, rồi chia cho tổng `raw_effective` để được `effective_category_weights`. Cấu hình demo dùng chiến lược `identity`, nên **không có multiplier điều chỉnh**; nếu không loại hạng mục nào thì vector giữ nguyên. Hệ số tùy chỉnh chỉ được chấp nhận khi có nguồn và lý do điều chỉnh.
- Criterion weights toàn cục của hồ sơ 7 câu được giữ trong `global_criterion_weights` và chiếu sang `effective_criterion_weights.attractions` với trạng thái `inherited_global`. Fusion **không tự tạo** vector riêng cho khách sạn, nhà hàng, chuyến bay hoặc di chuyển. Override hoặc multiplier tiêu chí theo hạng mục chỉ áp dụng khi được cấu hình tường minh, sau đó chuẩn hóa lại.
- Sở thích có cùng hạng mục, mục tiêu, giá trị và chiều thích/không thích sau chuẩn hóa được gộp cùng bằng chứng. Yêu cầu bắt buộc có thể ghi đè sở thích trái chiều; sở thích tường minh cho chuyến hiện tại có thể ghi đè sở thích dài hạn cùng mục tiêu. Xung đột chưa giải được được ghi vào `conflict_report`. Đây là quy tắc xử lý **ưu tiên và xung đột**, không phải phép cộng thêm vào category weights.

Vì vậy, `effective_category_weights` là **mức ưu tiên sau kiểm tra ngữ cảnh**, còn `priority_evidence` và `constraint_candidates` mô tả mức bắt buộc, nguồn và bằng chứng của yêu cầu. Không suy ra một yêu cầu “must” chỉ vì một hạng mục có trọng số cao.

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

### Từ user request đến input cho ASTOR

| Bước | Đầu vào → đầu ra | Vai trò và điểm cần kiểm tra |
|---|---|---|
| 1. Nhận request | Prompt, `budget_scope` nếu cần, 7 đáp án và `preferences` | Form nhận prompt trước nhưng chấm DISC độc lập; ngân sách cho cả nhóm/mỗi người phải rõ. |
| 2. DISC Onboarding | 7 đáp án → `user_id`, `disc_profile`, `initial_state` | Tính ba loại điểm ở trên, lưu hồ sơ JSON; dùng đúng `user_id` này ở bước lập kế hoạch. |
| 3. Dịch prompt | Prompt → `TravelQuery` | Xác định tuyến, số ngày, ngày khởi hành, số người, ngân sách và sở thích có thể trích xuất. Fallback giữ yêu cầu chưa rõ ở mức `unspecified`; không tự gán “must”. |
| 4. Tạo structured request | `TravelQuery` + tham số API → `StructuredTravelRequest` | Giữ prompt/giá trị PTS gốc trong `pts_extension`, xác định scope ngân sách và chuyển yêu cầu có bằng chứng thành các `requirements`. |
| 5. Fusion | Structured request + DISC profile + thẻ PTS đã học → `FusedPreferenceConstraintIR` **1.1** | Giữ trọng số gốc/hữu hiệu, sở thích đang hoạt động, constraint candidates, xung đột, bằng chứng và decision trace. Không ghi đè hồ sơ DISC lưu trên đĩa chỉ vì một chuyến đi. |
| 6. ASTOR handoff | Fused IR → `prepare_astor_input()` → `AstorInput` **1.0** | Kiểm tra schema, tham chiếu bằng chứng, nguồn/scope, đơn vị, giá trị bắt buộc, xung đột và trạng thái binding. Đóng gói dữ liệu cho formalizer sau này. |
| 7. Thực thi hiện tại | IR + handoff → compatibility gate → PTS planner hoặc blocked | Gate riêng chỉ cho các ràng buộc bắt buộc mà PTS hiện tại thực thi được. ASTOR formalization, typed AST và biên dịch ràng buộc tổng quát **chưa chạy** trong demo. |

`AstorInput` chứa `user_id`, `request_id`, `normalized_trip_context`, `effective_category_weights`, `global_criterion_weights`, `effective_category_criterion_weights`, `criterion_resolution`, `active_preferences`, `constraint_candidates`, `priority_evidence`, `conflict_report`, `unresolved_references`, `decision_trace`, `readiness_status` và `validation_errors`. Trong response `/api/plan`, object này nằm ở trường **`handoff`**, còn Fused IR đầy đủ nằm ở **`ir`**. IR được giữ trong trip session để giai đoạn ASTOR sau này có thể dùng lại mà không cần chấm DISC lần nữa.

`ready_with_pending_data_binding` nghĩa là cấu trúc handoff đã qua kiểm tra nhưng một số ràng buộc còn chờ gắn với dữ liệu ứng viên. `ready_for_formalization` chỉ là sẵn sàng đi vào bước formalization. Cả hai **không xác nhận ASTOR đã tạo AST, giải bài toán hoặc kế hoạch đã thỏa ràng buộc**.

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
- [Mức sẵn sàng tích hợp ASTOR](docs/M3_INTEGRATION_READINESS.md)

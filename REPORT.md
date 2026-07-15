# REPORT — Workflow hệ thống AI Travel Planning

Tài liệu mô tả **cụ thể quy trình hoạt động (workflow)** của hệ thống.
Hệ thống có **2 workflow**:

- **W1 — Lập kế hoạch** (pipeline 7 bước): yêu cầu tự nhiên → một lịch trình tối ưu.
- **W2 — Học sở thích** (tương tác 2 vòng): tạo 2 phương án → AI so sánh → người dùng chọn →
  suy ra từ khóa sở thích → ghi vĩnh viễn vào `users.csv`.

Cả hai dùng chung pipeline trong `app/planning_service.py`.

---

## Workflow W1 — Lập kế hoạch (pipeline 7 bước)

```mermaid
flowchart TD
    IN["Câu hỏi + user_id + top_k"] --> S0
    S0["0. ensure_data()<br/>đảm bảo CSV sẵn sàng"] --> S1
    S1["1. Translator.parse()<br/>text → TravelQuery"] --> S2
    S2["2. PreferenceEncoder.encode()<br/>→ PreferenceProfile (likes/dislikes)"] --> S3
    S3["3. SearchEngine.all_candidates()<br/>flights / hotels / restaurants / attractions"] --> S4
    S4["4. Reranker.rank_attractions()<br/>rank_score = similarity + tag_bonus + rating/10<br/>giữ top_k"] --> S5
    S5["5. PlannerSolver.solve()<br/>chọn + chia ngày + _validate() 9 ràng buộc"] --> S6
    S6["6. render() + evaluate()"] --> OUT["PlanningResult"]
```

**Chi tiết từng bước:**

| # | Bước | Hàm | Mô tả |
|---|---|---|---|
| 0 | Kiểm tra dữ liệu | `ensure_data()` | Thiếu `users.csv` → sinh dataset demo |
| 1 | Parse yêu cầu | `Translator.parse()` | Thử Gemini → JSON; lỗi/không key → regex local. Ra `TravelQuery` (origin, destination, days, budget, preferences, cuisine, room_type) |
| 2 | Mã hóa sở thích | `PreferenceEncoder.encode()` | Lọc `reviews.csv` theo user; LLM rút trích, fallback đếm tag; thiếu thì dùng cột `preferences`/`dislikes` trong `users.csv`. Ra `PreferenceProfile` |
| 3 | Tìm ứng viên | `SearchEngine.all_candidates()` | Lọc theo tuyến/thành phố/ngân sách/cuisine. Ra 4 DataFrame |
| 4 | Rerank | `Reranker.rank_attractions()` | Vector hóa POI (Gemini Embedding hoặc TF-IDF/hash), tính `similarity` + `tag_bonus` (+0.15 mỗi like, −0.25 mỗi dislike) + `rating/10`, giữ `top_k` |
| 5 | Tối ưu | `PlannerSolver.solve()` | `_pick_flight` (rẻ nhất), `_pick_hotel`, `_pick_restaurants` (3 bữa/ngày, ưu tiên cuisine), `_pick_attractions` (**OR-Tools CP-SAT**, fallback heuristic) trong ngân sách còn lại; chia POI luân phiên theo ngày; `_validate` 9 ràng buộc |
| 6 | Render + Đánh giá | `render()` + `evaluate()` | Văn bản lịch trình + 4 chỉ số |

**4 chỉ số đánh giá** (`evaluation.py`):

| Chỉ số | Công thức |
|---|---|
| `ty_le_dat_rang_buoc` | số ràng buộc đạt / tổng ràng buộc |
| `do_chinh_xac_ngan_sach` | min(1, budget / total_cost) |
| `do_phu_hop_so_thich` | số like khớp tag / tổng like |
| `diem_da_dang` | số tag độc nhất / tổng tag |

---

## Workflow W2 — Tournament + Partial Approval Learning

W2 nâng cấp: thay vì hiểu "chọn 1 plan = thích toàn bộ plan", hệ thống cho người dùng
**đấu loại nhiều phương án** rồi **duyệt/từ chối từng phần**, và **sửa lặp** phần bị từ chối.

```mermaid
sequenceDiagram
    participant U as Người dùng
    participant UI as Giao diện (Web/CLI)
    participant SV as planning_service
    participant SOL as PlannerSolver
    participant LRN as PreferenceLearner
    participant FH as feedback_history.csv
    participant USER as users.csv
    participant FP as final_plans.csv

    Note over U,FP: 1) Tạo 4 phương án theo 4 chiến lược
    U->>UI: Nhập yêu cầu + "Tạo phương án"
    UI->>SV: generate_tournament_options()
    SV->>SOL: solve(preference / discovery / cost_efficient / time_distance_efficient)
    SOL-->>SV: Plan A, B, C, D
    SV-->>UI: 4 plan + metrics + ưu(+++) / nhược(---)

    Note over U,FP: 2) Tournament k=2 (đấu từng cặp)
    UI-->>U: A vs B → winner vs C → winner vs D
    U->>UI: Chọn final plan

    Note over U,FP: 3) Partial Approval — duyệt từng category
    UI-->>U: Flight / Hotel / Restaurant / Attractions + Cost/Time/Distance
    U->>UI: Duyệt / Không duyệt từng category
    UI->>SV: submit_partial_approval(approved, rejected, exclude)
    SV->>LRN: learn_from_partial_approval()
    LRN-->>SV: new_likes (từ phần duyệt), new_dislikes (từ phần bỏ)
    SV->>FH: lưu lịch sử feedback

    Note over U,FP: 4) Iterative Plan Repair (tối đa 3 vòng)
    alt Có category bị từ chối
        SV->>SOL: repair_plan(exclude += id phần bị bỏ)
        SOL-->>SV: Repaired Plan
        SV-->>UI: plan đã sửa → duyệt lại
    end

    Note over U,FP: 5) Chốt plan
    U->>UI: Accept final plan
    UI->>SV: accept_final_plan(learned_likes, learned_dislikes, exclude)
    SV->>USER: update_user_preferences()
    SV->>FP: save final plan (cost, time, distance, tags)
    SV-->>UI: tóm tắt + sở thích đã lưu
```

**4 chiến lược tạo plan** (`planner_solver.py`, mỗi plan có toạ độ → tính quãng đường/thời gian):

| Nhãn | Strategy | Tối ưu cho |
|---|---|---|
| A | `preference` | Hợp sở thích (rank_score + tag) |
| B | `discovery` | Khám phá (rating, chủ đề khác) |
| C | `cost_efficient` | Chi phí thấp (phạt giá nặng) |
| D | `time_distance_efficient` | Đi lại ít (gom điểm gần nhau quanh khách sạn) |

**Metrics mỗi plan** (`plan_metrics.py`): chi phí · quãng đường (km) · thời gian di chuyển (phút) ·
preference match · constraint pass rate · đa dạng. Kèm **ưu điểm (+++) / nhược điểm (---)** so tương đối giữa 4 plan.

**Học từ Partial Approval** (`preference_learner.learn_from_partial_approval`):
tag ở category **được duyệt** → THÍCH; tag ở category **bị từ chối** → TRÁNH.

**Plan Repair** (`planner_solver.repair_plan`): loại id của category bị từ chối khỏi ứng viên rồi
giải lại cùng chiến lược — phần đã duyệt giữ nguyên (do pipeline tất định), phần bị bỏ được thay.

**Lưu trữ 3 nơi**: `users.csv` (sở thích dài hạn), `feedback_history.csv` (từng lần duyệt/bỏ),
`final_plans.csv` (plan đã chốt + cost/time/distance + tags).

**Khoảng cách & thời gian di chuyển** (`utils/geo.py`): toạ độ rải quanh tâm thành phố; lộ trình mỗi ngày
KS → các điểm (theo láng giềng gần nhất) → KS; ràng buộc "thời gian trong ngày" = giờ tham quan + giờ di chuyển ≤ 9h.

---

## Cơ chế AI ↔ Fallback (đảm bảo workflow luôn chạy)

```mermaid
flowchart LR
    Q{Có GOOGLE_API_KEY<br/>và gọi thành công?}
    Q -- Có --> G[Gemini LLM / Embedding]
    Q -- Không / lỗi SSL-API --> F[Fallback local]
    F --> F1[Parse: regex/rule]
    F --> F2[Sở thích: đếm tag]
    F --> F3[Embedding: TF-IDF / hash]
    F --> F4[So sánh & học: phân tích tag]
    G --> R[Kết quả]
    F1 --> R
    F2 --> R
    F3 --> R
    F4 --> R
    S[Solver] --> S1{OR-Tools khả dụng?}
    S1 -- Có --> S2[CP-SAT tối ưu]
    S1 -- Không/lỗi --> S3[Heuristic tham lam]
```

Mọi điểm gọi AI đều có nhánh dự phòng → workflow không chết vì thiếu key hay mạng.

---

## Hai cách kích hoạt workflow

| Workflow | CLI | Web |
|---|---|---|
| W1 — Lập kế hoạch | `python main.py plan -u 1 -q "..."` | `POST /api/plan` |
| W2 cũ — Chọn A/B | `python main.py learn -u 1 -q "..." [--choice A\|B]` | `POST /api/plan-options` → `POST /api/choose` |
| **W2 — Tournament** | `python main.py tournament -u 1 -q "..." [--auto]` | `POST /api/tournament` → `POST /api/partial-approval` → `POST /api/accept-plan` |

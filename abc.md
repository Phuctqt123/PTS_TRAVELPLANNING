# abc.md — Luồng hoạt động đầy đủ của hệ thống Travel AI (PTS)

> **Cập nhật gần đây** (xem `CAP-NHAT-MOI-NHAT.md` để tóm tắt): chuyến bay dùng **SerpApi Google Flights**
> (giá/giờ thật + vé khứ hồi + parse ngày từ câu hỏi); quãng đường/thời gian dùng **OSRM** (đường bộ thật);
> hiển thị **VND**; **re-rank động** theo trọng số khảo sát (đã vào cả solver); **Tournament Selection** —
> nút "🏆 AI chọn giúp" cho LLM đấu loại chọn phương án + nút "Chốt phương án".


Tài liệu mô tả toàn bộ luồng chạy của hệ thống lập kế hoạch du lịch AI: từ câu hỏi tiếng Việt của người dùng
đến lịch trình hoàn chỉnh, gồm cơ chế **LLM qua CLI (Claude Code)**, các **nguồn dữ liệu thật qua web search**
(chuyến bay, điểm tham quan + toạ độ, giá cước Grab), bộ tối ưu lịch trình, và giao diện web.

---

## 1. Tổng quan kiến trúc

Hệ thống theo kiến trúc **Personal Travel Solver (PTS)**: chia thành các module có ranh giới rõ ràng, ghép lại
thành một pipeline. Điểm khác biệt so với bản gốc:

- **LLM không dùng API key** mà **spawn `claude.exe` headless** (cơ chế CLI).
- **Dữ liệu thật** (vé máy bay, POI + toạ độ, giá Grab) lấy qua **web search của CLI**, có cache, fallback CSV.
- **Embedding** vẫn dùng Gemini (tuỳ chọn) + fallback TF-IDF/hash.

```
Người dùng (CLI hoặc Web)
        │  câu hỏi tiếng Việt + user_id + top_k
        ▼
┌─────────────────────── plan_trip() — pipeline dùng chung ───────────────────────┐
│ 1. ensure_data       → đảm bảo có dữ liệu                                        │
│ 2. Translator        → câu hỏi → TravelQuery (LLM CLI, fallback regex)           │
│ 3. PreferenceEncoder → review/user → PreferenceProfile (LLM CLI, fallback đếm)   │
│ 4. SearchEngine      → tìm flight/hotel/restaurant/attraction (REAL hoặc CSV)    │
│ 5. Reranker          → xếp hạng POI (embedding Gemini / TF-IDF) + tag bonus      │
│ 6. PlannerSolver     → chọn & tối ưu lịch trình (OR-Tools/heuristic) + Grab      │
│ 7. ItineraryGenerator→ render lịch trình thành văn bản                            │
│ 8. Evaluator         → chấm điểm ràng buộc / ngân sách / sở thích / đa dạng       │
└──────────────────────────────────────────────────────────────────────────────────┘
        │
        ▼
Kết quả: Itinerary + rendered text + metrics + process_steps (nguồn dữ liệu từng bước)
```

---

## 2. Điểm vào (entrypoints)

| Cách chạy | Lệnh | File |
|---|---|---|
| CLI lập kế hoạch | `python main.py plan -u 1 -q "..."` | `main.py` → `app/main.py` (Typer) |
| CLI sinh dữ liệu | `python main.py generate` | `app/modules/dataset_generator.py` |
| CLI học sở thích | `python main.py learn -u 1 -q "..."` | `app/planning_service.py` |
| Web UI | `python web_app.py --host 127.0.0.1 --port 8010` | `backend/server.py` |

Cả CLI lẫn Web đều gọi vào cùng một pipeline trong `app/planning_service.py` (`plan_trip`, `plan_options`,
`generate_tournament_options`, ...), nên logic không bị nhân đôi.

---

## 3. Pipeline chính — `plan_trip()` (app/planning_service.py)

Chia làm 2 phần: `_prepare()` (chuẩn bị) và phần tối ưu/hiển thị. Mỗi bước ghi một dòng `process_steps`
(để UI hiển thị tiến trình + **nguồn dữ liệu** đã dùng).

### Bước 1 — `ensure_data()`
Nếu chưa có `data/generated/users.csv` thì sinh bộ dữ liệu demo (users/attractions/restaurants/hotels/reviews).
Mục tiêu: tránh lỗi thiếu dữ liệu ở lần chạy đầu.

### Bước 2 — Translator (`app/modules/translator.py`)
Chuyển câu hỏi tự nhiên → `TravelQuery` (origin, destination, days, budget, preferences, dislikes, cuisine,
room_type, occupancy).

- **Đường chính:** `AIClient.invoke_json()` → **`claude.exe -p`** trả JSON → chuẩn hoá → `TravelQuery`.
  Nguồn ghi `claude_cli_json`.
- **Fallback:** nếu không có CLI / lỗi / JSON hỏng → `_fallback_parse()` dùng regex + từ điển thành phố/tag/cuisine.

### Bước 3 — PreferenceEncoder (`app/modules/preference_encoder.py`)
Đọc `reviews.csv` theo `user_id` → suy ra sở thích (`PreferenceProfile`: likes, dislikes, summary).

- **Đường chính:** LLM (CLI) trích sở thích ẩn từ text review.
- **Fallback:** đếm tag trong review; nếu thiếu thì lấy cột `preferences/dislikes` của user trong `users.csv`.

### Bước 4 — SearchEngine (`app/modules/search.py`) — tìm ứng viên
Trả về 4 DataFrame: `flights`, `hotels`, `restaurants`, `attractions`. **Đây là chỗ có dữ liệu thật:**

| Loại | Nguồn REAL | Fallback |
|---|---|---|
| **flights** | `FlightProvider` (web search vé thật) | `flights.csv` *(đã xoá → `flight=None`)* |
| **attractions** | `AttractionProvider` (POI + toạ độ thật) | `attractions.csv` *(hiện chỉ có Đà Nẵng)* |
| hotels | — | `hotels.csv` |
| restaurants | — | `restaurants.csv` |

`_safe_load()` đảm bảo thiếu file CSV không làm crash (trả DataFrame rỗng). Chi tiết provider ở [mục 5](#5-các-nguồn-dữ-liệu-thật-provider).

Bước này ghi `process_steps`: *"Nguồn chuyến bay: ..., Nguồn điểm tham quan: ..."* (`live_cli` / `cache` / `csv`).

### Bước 5 — Reranker (`app/modules/reranker.py`)
Xếp hạng điểm tham quan theo profile người dùng:

1. Mỗi POI → chuỗi text `name + description + tags + rating`.
2. `VectorStore.build()` tạo vector: **Gemini embedding** nếu có `GOOGLE_API_KEY`, ngược lại **TF-IDF** (sklearn)
   hoặc **hash vectorizer**.
3. `VectorStore.query(profile)` → độ tương đồng cosine.
4. `rank_score = similarity + preference_bonus (tag khớp likes/dislikes) + rating/10`.
5. Giữ lại `top_k` điểm tốt nhất đưa vào solver.

### Bước 6 — PlannerSolver (`app/solver/planner_solver.py`) — xem [mục 6](#6-bộ-tối-ưu-plannersolver).

### Bước 7 — ItineraryGenerator (`app/modules/itinerary_generator.py`)
Render `Itinerary` thành văn bản: tuyến bay + **link tra giá vé**, từng ngày (bữa ăn, điểm tham quan, **lộ trình
km/phút**, **phương tiện đề xuất + chi phí Grab**, khách sạn, chi phí ngày), tổng quãng đường (đường bộ ước tính),
tổng chi phí đi lại, và bảng kiểm tra ràng buộc ĐẠT/CẢNH BÁO.

### Bước 8 — Evaluator (`app/modules/evaluation.py`)
Tính 4 chỉ số: `ty_le_dat_rang_buoc`, `do_chinh_xac_ngan_sach`, `do_phu_hop_so_thich`, `diem_da_dang`.

---

## 4. Cơ chế LLM qua CLI (Claude Code)

**File `app/services/cli_llm.py` — `ClaudeCLIClient`**, dùng bởi `AIClient` (`app/services/llm.py`).

```
invoke_text(prompt, web=False)
   → subprocess: claude.exe -p "<prompt>" --output-format text [--allowedTools WebSearch,WebFetch nếu web]
       stdin = DEVNULL   (không chờ 3s)
       cwd   = thư mục tạm (tránh "workspace not trusted")
   → đọc stdout → text
   → invoke_json / invoke_json_list: bóc {…} hoặc […] từ text (chịu được ```json fences)
```

- **Tự dò `claude.exe`** (config `_detect_claude_cli`): env `AI_CLI_CMD` → PATH → app desktop
  (`%APPDATA%\Claude\claude-code\<ver>\claude.exe`) → gói Store → extension VS Code. Không cần đưa lên PATH.
- Mọi lỗi (thiếu binary, timeout, exit≠0, rỗng) → trả `None` → module gọi **tự fallback** (giữ chạy offline).
- **Embedding vẫn Gemini** (`AIClient.embed_documents/embed_query`) — CLI không sinh vector.
- Tác vụ web dùng dạng **scoped** `--allowedTools WebSearch,WebFetch` (an toàn, không bypass permission).

---

## 5. Các nguồn dữ liệu thật (provider)

Cả 3 provider dùng chung mẫu: **cache đĩa (data/cache) → web search qua CLI → fallback**. Quyết định real/fallback
theo TỪNG request, từng tuyến/thành phố.

### 5.1 FlightProvider (`app/modules/flight_provider.py`)
- `search_flights(query)`: cache `flights_<tuyến>.json` (TTL 12h) → nếu hết hạn thì web search vé thật → chuẩn hoá
  về schema `flights`, ép đúng tuyến, chặn giá vô lý (>20.000 USD), sắp theo giá.
- Nguồn kiểm chứng: trip.com, kayak.com. Không lấy được → rỗng → `SearchEngine` fallback.

### 5.2 AttractionProvider (`app/modules/attraction_provider.py`)
- `search_attractions(city)`: cache `attractions_<city>.json` (TTL 30 ngày) → web search POI thật + **toạ độ WGS84**
  (Google Maps/Wikipedia/OSM) → chuẩn hoá về schema `attractions`.
- Lọc rác: bỏ toạ độ ngoài Việt Nam hoặc cách tâm thành phố >45km; ép `tags` về đúng bộ từ vựng hệ thống.
- `collect(city, target)`: **gom tích luỹ nhiều lượt** (loại trừ điểm đã có, dedupe) để đạt số lượng lớn
  (đã dùng để lấy **50 POI Đà Nẵng**).
- Dưới `min_live_attractions` (6) → fallback CSV. Pre-warm: `python -m app.modules.attraction_provider`.

### 5.3 TransportProvider (`app/modules/transport_provider.py`)
- `rates_for_city(city)`: biểu giá cước Grab thật (base/per-km/per-min cho GrabBike & GrabCar) qua web search;
  cache `transport_<city>.json` (TTL 7 ngày) + cache RAM; fallback biểu giá mặc định VN.
- `estimate_day(...)`: tính chi phí + đề xuất phương tiện (xem [mục 6](#6-bộ-tối-ưu-plannersolver)).

---

## 6. Bộ tối ưu (PlannerSolver)

`solve(query, profile, candidates, strategy, exclude)` → `Itinerary`. Các bước:

1. **Chừa ngân sách đi lại:** ước tính trước chi phí Grab một ngày điển hình × số ngày → `transport_reserve`.
2. **`_pick_flight`**: chọn vé rẻ nhất; gắn `booking_url` (link Google Flights theo IATA + ngày).
3. **`_pick_hotel`**: rẻ + rating tốt, chặn khách sạn quá đắt (≤45% ngân sách/ngày) để còn tiền cho POI.
4. **`_pick_restaurants`**: 3 bữa/ngày, ưu tiên cuisine yêu cầu.
5. **`_pick_attractions`**: `budget_left = budget − (vé + KS×ngày + ăn + transport_reserve)`.
   - Có **OR-Tools CP-SAT** → tối đa hoá điểm phù hợp trong ngân sách; không thì heuristic tham lam.
   - **`_fill_days()`**: đảm bảo tối thiểu 1 điểm/ngày (bù điểm rẻ nhất) → **không còn ngày trống / 0km**.
6. **`_assign_days`**: chia điểm vào từng ngày theo **lộ trình láng giềng gần nhất** từ khách sạn (gom cụm gần nhau).
7. **`_day_travel`**: quãng đường + thời gian mỗi ngày dùng **`road_distance_km` = chim bay × 1.35** (đường bộ
   ước tính), thời gian = quãng đường ÷ 30 km/h.
8. **Chi phí Grab** (`TransportProvider.estimate_day`): mỗi chặng KS→điểm→KS là một cuốc; đề xuất **GrabCar** khi
   ≥2 người hoặc chặng dài, còn lại **GrabBike**, <0.8km → đi bộ; cộng vào `daily_cost`/`total_cost`.
9. **`_validate`**: kiểm 9 ràng buộc (ngân sách, đúng tuyến bay, loại phòng, cuisine, thời gian/ngày, số điểm/ngày,
   đủ bữa, không lặp POI, giờ mở cửa).

Các chiến lược (`strategy`): `preference` (đậm sở thích), `discovery` (khám phá), `cost_efficient` (tiết kiệm),
`time_distance_efficient` (đi lại tối ưu) — dùng cho Tournament.

---

## 7. Khoảng cách & thời gian

- Toạ độ điểm là **thật** (từ web/Maps).
- `haversine_km()` = đường chim bay; `road_distance_km() = haversine × 1.35` (env `ROAD_DISTANCE_FACTOR`) = **đường
  bộ ước tính**, dùng cho quãng đường/thời gian/chi phí Grab và hiển thị per-leg.
- Thời gian = quãng đường ÷ `URBAN_SPEED_KMH` (30 km/h).
- **Lưu ý:** vẫn là ước tính, chưa phải routing đường bộ thật (OSRM/Google Directions).

---

## 8. Luồng Web (backend/frontend)

```
Trình duyệt → GET / → backend/server.py serve frontend (index.html, app.js, styles.css)
app.js:
   GET  /api/key-status   → llm_provider, cli_available, cli_path, use_live_flights, embedding_model
   GET  /api/cli-check     → test LLM CLI (trả "OK")
   GET  /api/gemini-check  → test đường embedding (Gemini)
   POST /api/plan          → plan_trip()          (1 phương án)
   POST /api/plan-options  → plan_options()        (2 phương án A/B để học sở thích)
   POST /api/tournament    → generate_tournament_options() (4 phương án)
   POST /api/partial-approval / /api/accept-plan   (duyệt từng phần + chốt)
   POST /api/choose        → apply_choice()         (học từ lựa chọn, ghi users.csv)
```

Frontend hiển thị `rendered` (văn bản lịch trình) trong `<pre>`, và **`linkify()`** biến URL (link tra giá vé)
thành thẻ `<a>` bấm được. Timeline hiển thị `process_steps` (nguồn dữ liệu từng bước).

---

## 9. Các luồng nâng cao

- **Tournament (4 phương án):** 4 chiến lược, khử trùng phương án, tính ưu/nhược điểm.
- **Partial Approval + Plan Repair:** người dùng duyệt/từ chối từng category (flight/hotel/restaurants/attractions);
  loại phần bị từ chối rồi giải lại (deterministic).
- **Learn từ lựa chọn A/B:** so sánh 2 phương án (`PlanComparer`, dùng LLM CLI), suy từ khoá sở thích
  (`PreferenceLearner`), ghi vĩnh viễn vào `users.csv` (`update_user_preferences`).

---

## 10. Lưu trữ dữ liệu

```
travel_ai/data/
  generated/                # CSV — fallback offline
    attractions.csv         # 50 POI THẬT Đà Nẵng (đã thay dữ liệu tự sinh)
    hotels.csv, restaurants.csv, users.csv, reviews.csv,
    feedback_history.csv, final_plans.csv
    (flights.csv — ĐÃ XOÁ, dùng live)
  cache/                    # dữ liệu THẬT đã tra qua web (gitignored)
    attractions_<city>.json # POI + toạ độ thật
    flights_<tuyến>.json    # vé thật
    transport_<city>.json   # biểu giá Grab thật
  vectorstore/              # điểm embedding rerank (tạo khi chạy)
```

Đường dẫn cấu hình trong `app/config.py`: `data_dir`, `generated_dir`, `cache_dir`, `vectorstore_dir`.

---

## 11. Cơ chế REAL vs FALLBACK (tóm tắt)

```
Dùng REAL khi:  USE_LIVE_* BẬT  VÀ  có claude.exe  VÀ  (cache còn hạn  HOẶC  web trả dữ liệu hợp lệ)
Dùng FALLBACK khi:  tắt cờ  HOẶC  không có CLI  HOẶC  web lỗi/429/rỗng/quá ít
```
- flights: fallback = CSV (đã xoá → `flight=None`).
- attractions: fallback = CSV (hiện chỉ Đà Nẵng).
- Grab: fallback = biểu giá mặc định trong code.

Xem nguồn thực tế ở bước **"Tìm ứng viên"** trong `process_steps`.

---

## 12. Cấu hình (env chính)

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `AI_CLI_CMD` | tự dò `claude.exe` | Lệnh CLI cho LLM |
| `USE_LIVE_FLIGHTS` | `1` | Vé thật (web) hay CSV |
| `USE_LIVE_ATTRACTIONS` | `1` | POI thật hay CSV |
| `USE_LIVE_TRANSPORT` | `1` | Giá Grab thật hay ước tính |
| `ROAD_DISTANCE_FACTOR` | `1.35` | Hệ số chim bay → đường bộ |
| `MIN_LIVE_ATTRACTIONS` | `6` | Dưới ngưỡng → fallback CSV |
| `GOOGLE_API_KEY` | (trống) | Embedding Gemini (tuỳ chọn) |

TTL cache: vé 12h, giá Grab 7 ngày, POI 30 ngày.

---

## 13. Ghi chú quan trọng

- Giá vé/Grab **do model tổng hợp từ web search** — có thể là giá tìm thấy hoặc ước lượng, **không đảm bảo đặt
  được**. Có kèm **link Google Flights** để chốt giá vé chính xác.
- Toạ độ POI chính xác ~100–500m (đủ routing, không phải survey-grade).
- Khoảng cách là **đường bộ ước tính** (× 1.35), chưa phải routing thật.
- Tránh chạy `python main.py generate` nếu muốn giữ dữ liệu thật (nó ghi đè CSV bằng dữ liệu tự sinh).
- Test: 6/6 pass, tất định (conftest cô lập cache + generated_dir, tắt live).

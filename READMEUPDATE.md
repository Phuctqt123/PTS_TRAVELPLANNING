# READMEUPDATE — Nhật ký cập nhật

Tài liệu này tổng hợp toàn bộ thay đổi thực hiện trong đợt nâng cấp (cập nhật ngày 2026-07-04).
Mục tiêu chung: **chuyển LLM sang cơ chế CLI (Claude Code) thay cho API key**, và **đưa dữ liệu THẬT
(chuyến bay, điểm tham quan + toạ độ, giá cước Grab) vào pipeline qua web search** thay cho dữ liệu tự sinh.

---

## Mục lục

1. [LLM: từ Gemini API key → cơ chế CLI (Claude Code)](#1-llm-từ-gemini-api-key--cơ-chế-cli-claude-code)
2. [Dữ liệu chuyến bay thật (web search)](#2-dữ-liệu-chuyến-bay-thật-web-search)
3. [Link tra giá vé máy bay](#3-link-tra-giá-vé-máy-bay)
4. [Fix lỗi 0km + làm giàu dữ liệu](#4-fix-lỗi-0km--làm-giàu-dữ-liệu)
5. [Chi phí đi lại + phương tiện đề xuất (giá Grab thật)](#5-chi-phí-đi-lại--phương-tiện-đề-xuất-giá-grab-thật)
6. [Điểm tham quan THẬT + toạ độ thật (web/Google Maps)](#6-điểm-tham-quan-thật--toạ-độ-thật-webgoogle-maps)
7. [Thay CSV bằng dữ liệu thật + loader chịu lỗi](#7-thay-csv-bằng-dữ-liệu-thật--loader-chịu-lỗi)
8. [Tổng hợp file mới / file sửa](#8-tổng-hợp-file-mới--file-sửa)
9. [Biến môi trường (env) mới](#9-biến-môi-trường-env-mới)
10. [Trạng thái dữ liệu hiện tại](#10-trạng-thái-dữ-liệu-hiện-tại)
11. [Cơ chế real vs fallback](#11-cơ-chế-real-vs-fallback)
12. [Hạn chế & lưu ý](#12-hạn-chế--lưu-ý)

---

## 1. LLM: từ Gemini API key → cơ chế CLI (Claude Code)

Phần suy luận LLM (translator, mã hoá sở thích, so sánh phương án) **không còn gọi Gemini bằng
`GOOGLE_API_KEY`** mà **spawn `claude.exe` ở chế độ headless** như một subprocess và đọc kết quả từ stdout.

- **File mới `app/services/cli_llm.py`** — `ClaudeCLIClient`:
  - Chạy: `claude.exe -p "<prompt>" --output-format text` với `stdin=DEVNULL` (khỏi chờ 3s),
    `cwd = thư mục tạm` (tránh lỗi "workspace not trusted").
  - `invoke_text` / `invoke_json` / `invoke_json_list`; mọi lỗi (thiếu binary, timeout, exit≠0) → `None`
    để pipeline rơi về fallback local (giữ khả năng chạy offline).
- **`app/services/llm.py`** — đổi thành `AIClient` (giữ alias `GeminiClient` để tương thích): text/JSON đi
  qua CLI, **embedding vẫn dùng Gemini** (`GOOGLE_API_KEY`) + fallback TF-IDF/hash như cũ.
- **`app/config.py`** — tự dò `claude.exe` ở các vị trí cài sẵn của Windows (app desktop, gói Store,
  extension VS Code) nên **không cần đưa lên PATH**. Có thể override qua `AI_CLI_CMD`.
- **`backend/server.py`** — thêm endpoint `/api/cli-check` (test LLM CLI); `/api/gemini-check` giờ test riêng
  đường **embedding**; `/api/key-status` báo `llm_provider`, `cli_available`, `cli_path`, `use_live_flights`.
- Các nhãn nguồn `"gemini_json"` trong translator/preference/comparison đổi thành `"claude_cli_json"`.

**Kiểm chứng thật:** `claude.exe` (v2.1.197) trả `OK`; Translator parse tiếng Việt qua CLI đúng
origin/destination/days/budget/cuisine/room_type/occupancy.

> Ghi chú: `--permission-mode bypassPermissions` bị bộ lọc an toàn chặn (rủi ro). Các tác vụ cần web dùng
> dạng **scoped** `--allowedTools WebSearch,WebFetch` — an toàn hơn và hoạt động tốt.

---

## 2. Dữ liệu chuyến bay thật (web search)

- **File mới `app/modules/flight_provider.py`** — `FlightProvider.search_flights(query)`:
  - Nhờ CLI (bật `WebSearch`/`WebFetch`) tra chuyến bay thật cho tuyến `origin → destination`, chuẩn hoá về
    schema `flights` (`flight_id, origin, destination, departure_time, arrival_time, price, airline`).
  - **Cache đĩa** `data/cache/flights_<tuyến>.json` (TTL mặc định 12h); chặn giá vô lý (> 20.000 USD).
  - Không có CLI / lỗi / rỗng → trả rỗng để `SearchEngine` fallback.
- **`app/modules/search.py`** — `flights()` ưu tiên dữ liệu live, fallback CSV; lưu `last_flight_source`.
- **`app/planning_service.py`** — bước "Tìm ứng viên" hiển thị nguồn: `live_cli` / `cache` / `csv (...)`.

**Nguồn vé kiểm chứng:** trip.com, kayak.com (aggregator thật). Ví dụ SGN→DAD VietJet ~$28–32.

---

## 3. Link tra giá vé máy bay

- **`app/utils/geo.py`** — `flight_price_url(origin, destination, date)` dựng link **Google Flights** theo mã
  IATA (HAN/DAD/SGN/HUI/CXR/DLI/PQC) + ngày khởi hành.
- **`app/schemas/travel.py`** — `Flight.booking_url`.
- **`app/solver/planner_solver.py`** — gắn link tại `_pick_flight` (1 điểm, phủ cả vé live lẫn CSV).
- **`app/modules/itinerary_generator.py`** — hiện dòng `🔗 Tra giá vé: <url>`.
- **`frontend/app.js`** — `linkify()` biến URL trong lịch trình thành thẻ `<a>` bấm được (mở tab mới).

---

## 4. Fix lỗi 0km + làm giàu dữ liệu

**Triệu chứng:** ngân sách chặt → solver chọn 0 điểm tham quan → mọi ngày trống → quãng đường 0km.

- **`app/modules/dataset_generator.py`** — rải POI **round-robin** đều 8 thành phố + xoay vòng cuisine/room_type
  (mỗi thành phố đủ điểm tham quan, đủ mọi loại ẩm thực, đủ loại phòng).
- **`app/solver/planner_solver.py`** — thêm `_fill_days()`: **đảm bảo tối thiểu 1 điểm/ngày** khi còn ứng viên
  (bù điểm rẻ nhất), áp cho cả 3 nhánh chọn (OR-Tools / heuristic / geo). Khi ngân sách quá chặt vẫn hiện lịch
  trình đầy đủ và **cảnh báo ngân sách trung thực** thay vì trả lịch trống 0km.
- **`app/planning_service.py`** — `ensure_data()` sinh bộ dữ liệu dày hơn (200/128/72).

---

## 5. Chi phí đi lại + phương tiện đề xuất (giá Grab thật)

- **File mới `app/modules/transport_provider.py`** — `TransportProvider`:
  - `rates_for_city(city)`: tra **biểu giá cước Grab thật** (base / per-km / per-min cho GrabBike & GrabCar)
    qua web search; cache đĩa `data/cache/transport_<city>.json` (TTL 7 ngày) + cache RAM; fallback biểu giá
    mặt bằng Việt Nam khi offline.
  - `estimate_day(...)`: tính chi phí + **đề xuất phương tiện**. Mỗi chặng KS→điểm→KS là một cuốc riêng nên
    giá mở cửa tính theo số chặng. Đề xuất **GrabCar** khi ≥2 người (GrabBike chỉ chở 1 khách) hoặc chặng dài;
    còn lại **GrabBike**; <0.8km → **đi bộ**. Luôn kèm phương án thay thế để so sánh.
- **`app/schemas/travel.py`** — `ItineraryDay.transport_mode/transport_cost/transport_options`;
  `Itinerary.total_transport_cost/transport_note`.
- **`app/solver/planner_solver.py`** — tính chi phí Grab từng ngày, cộng vào `daily_cost`/`total_cost`; đồng thời
  **chừa sẵn ngân sách** cho đi lại (ước tính trước) để tổng chi phí vẫn tôn trọng ngân sách.
- **`app/modules/itinerary_generator.py`** — dòng tổng "Chi phí đi lại nội thành (Grab/taxi)" + mỗi ngày
  "Phương tiện đề xuất: GrabCar ~$X (hoặc GrabBike ~$Y)".

**Nguồn giá kiểm chứng:** fptshop.com.vn, top-driver.net (giá niêm yết tham khảo — không phải fare real-time app).

---

## 6. Điểm tham quan THẬT + toạ độ thật (web/Google Maps)

- **File mới `app/modules/attraction_provider.py`** — `AttractionProvider`:
  - `search_attractions(city)`: tra **điểm tham quan có thật + toạ độ WGS84 thật** (nguồn Google Maps/Wikipedia/
    OSM/trang du lịch), chuẩn hoá về schema `attractions` (name, lat, lon, tags, rating, phí vào cửa, thời lượng,
    giờ mở cửa, mô tả).
  - `collect(city, target)`: **gom tích lũy nhiều lượt** web search (loại trừ điểm đã có, dedupe) để đạt số lượng
    mong muốn — dùng để kéo Đà Nẵng lên 50 POI.
  - Lọc rác: bỏ toạ độ ngoài Việt Nam hoặc cách tâm thành phố > 45km; ép `tags` về đúng bộ từ vựng hệ thống.
  - Cache đĩa `data/cache/attractions_<city>.json` (TTL 30 ngày). Pre-warm: `python -m app.modules.attraction_provider`.
- **`app/modules/search.py`** — `attractions()` ưu tiên POI thật, fallback CSV; lưu `last_attraction_source`.
- **`app/config.py`** — `use_live_attractions`, `attraction_cache_ttl_hours`, `min_live_attractions`.

**Kiểm chứng:** Đà Nẵng có **50 POI thật** (Cầu Rồng, Bà Nà Hills, Golden Bridge, Ngũ Hành Sơn, Lady Buddha,
Hải Vân Quan, bảo tàng Chăm, chợ Hàn, làng đá Non Nước...) — sai số toạ độ ~100–500m, đủ để tính lộ trình.

---

## 7. Thay CSV bằng dữ liệu thật + loader chịu lỗi

Theo yêu cầu "xoá attractions.csv và flights.csv, thay bằng dữ liệu thật":

- **`data/generated/attractions.csv`** → ghi đè bằng **50 POI thật Đà Nẵng** (chỉ Đà Nẵng).
- **`data/generated/flights.csv`** → **đã xoá** (mọi chuyến bay đi qua live/cache).
- **`app/modules/search.py`** — thêm `_safe_load()`: thiếu file CSV → trả DataFrame rỗng (không `FileNotFoundError`).
  Thiếu flights → `flight=None`; thành phố không có trong CSV (offline) → trả rỗng gọn gàng, **không crash**.
- **`tests/conftest.py`** (file mới) — ép test tất định & offline: trỏ CLI tới lệnh không tồn tại, tắt cả 3 nguồn
  live, cô lập `cache_dir` và `generated_dir` sang thư mục tạm để **test không ghi đè data thật**.

---

## 7b. Khoảng cách đường bộ (hệ số 1.35)

Trước đây quãng đường là **đường chim bay (haversine)** — thấp hơn thực tế. Nay nhân **hệ số 1.35** để ước
lượng **quãng đường đường bộ** (đường không thẳng, một chiều, vòng cầu...).

- **`app/utils/geo.py`** — thêm `road_distance_km() = haversine_km() × ROAD_DISTANCE_FACTOR` (mặc định 1.35,
  chỉnh qua env `ROAD_DISTANCE_FACTOR`).
- **`app/solver/planner_solver.py`** `_day_travel()` và **`app/modules/itinerary_generator.py`** `_route_legs()`
  dùng `road_distance_km` → quãng đường / thời gian / **chi phí Grab** đều sát thực tế hơn.
- Dòng hiển thị đổi thành "Tổng quãng đường di chuyển **(đường bộ ước tính)**".
- Việc gom cụm/sắp thứ tự điểm vẫn dùng haversine (hệ số đồng nhất không ảnh hưởng thứ tự).

> Vẫn là **ước tính**, chưa phải routing đường bộ thật (OSRM/Google Directions). Muốn chính xác tuyệt đối cần
> thêm bước routing.

---

## 7c. Khảo sát onboarding cho NGƯỜI DÙNG MỚI (MCQ + weight)

User mới (null data) chưa có review → không suy được sở thích. Thêm **bộ 5 câu trắc nghiệm** để hiểu gu ngay
và tạo user mới.

- **File mới `app/modules/onboarding_survey.py`** — 5 câu MCQ; mỗi lựa chọn ánh xạ sẵn `likes`/`dislikes` (tag),
  `budget_level`, `strategy` (chiến lược solver), và `weights` (trọng số số học để chấm điểm candidate).
  - `register_new_user(answers)`: tạo `user_id` mới, ghi `users.csv` + `user_surveys.csv`.
  - `profile_from_survey()` / `preferred_strategy()`: pipeline đọc lại để dùng.
- **`app/modules/preference_encoder.py`** — ưu tiên hồ sơ từ khảo sát (source `survey`) khi user đã làm.
- **`app/planning_service.py`** — `plan_trip` tự dùng **chiến lược ưu tiên (Q2)** của user đã khảo sát.
- **`backend/server.py`** — `GET /api/survey` (câu hỏi), `POST /api/survey` (nộp đáp án → tạo user).
- **Frontend** (`index.html`, `app.js`, `styles.css`) — nút **"Người dùng mới → Làm khảo sát"**: hiện 5 câu,
  nộp → tạo user mới, tự điền mã vào ô "Mã người dùng", hiển thị likes/dislikes + weight.

Ánh xạ 5 câu: Q1→loại hình (likes), Q2→chiến lược (chi phí/đi lại/sở thích/đa dạng), Q3→ngân sách,
Q4→ưu tiên chỗ ở/ăn (weight rating/cost/central/quiet), Q5→điều cần tránh (dislikes/weight).

---

## 7d. Đợt cải tiến 2 (độ chính xác + chất lượng)

**Chuyến bay CHÍNH XÁC — SerpApi Google Flights**
- `app/modules/flight_provider.py` thêm `_fetch_via_serpapi`: gọi SerpApi (engine google_flights) trả **giá + giờ
  đúng Google Flights** (currency VND → quy USD nội bộ). Thứ tự nguồn: **SerpApi → web-search CLI → CSV**.
- Key lưu ở file gitignored `data/cache/serpapi_key.txt` (hoặc env `SERPAPI_KEY`). Free tier ~250 lượt/tháng.
- **Ngày bay parse từ câu hỏi** (`app/utils/dates.py`): "đi ngày 25/7", "tuần sau", "5 ngày nữa"... → tra đúng ngày.
- **Vé khứ hồi**: `SearchEngine.return_flights()` tra chiều về (đảo tuyến, ngày = đi + số ngày); solver cộng cả 2 vé
  vào tổng chi phí; render "Chuyến bay ĐI/VỀ".

**Quãng đường/thời gian THẬT — OSRM**
- `app/modules/routing_provider.py`: gọi OSRM (miễn phí, không key) lấy km + phút **đường bộ thật** cho cả lộ trình
  ngày (1 call, có từng chặng), cache trong tiến trình, fallback haversine×1.35. Sửa lỗi thời gian phóng đại ~2×.
- Env: `USE_OSRM`, `OSRM_BASE_URL` (đổi self-host được), `OSRM_TIMEOUT`.

**Tiền tệ VND** — `app/utils/money.py`: nội bộ tính USD, hiển thị/nhập bằng VND (env `USD_TO_VND`).

**Re-rank ĐỘNG theo khảo sát** — `rank_score = W_pref×(sim+tag) + W_rating×rating/10 − W_cost×price/100`, trọng số
lấy từ MCQ người dùng (mục 8/CONG-THUC).

**Tournament Selection (cảm hứng Agentar-Scale-SQL)** — `app/modules/plan_selector.py` + `smart_tournament()`:
trọng tài LLM (Claude CLI) đấu cặp round-robin (chạy **song song**), sinh thêm ứng viên khi cần, tinh chỉnh winner.
Endpoint `/api/smart-select`, nút "🏆 AI chọn giúp".

**Dữ liệu Đà Nẵng thật**: 50 điểm tham quan + **202 nhà hàng** + 50 khách sạn (toạ độ verify consensus 2 lượt).

**Chất lượng code**: gom helper provider vào `app/utils/providers.py` (num/slug/clamp_int/atomic_write/coord),
ghi cache **atomic** (temp+rename), đưa magic numbers vào config (max_hours_per_day, hotel_budget_ratio,
cost_weight), thêm **16 test** (`tests/test_new_features.py`), PreferenceEncoder chịu được thiếu `reviews.csv`.

---

## 8. Tổng hợp file mới / file sửa

**File mới**
- `app/services/cli_llm.py` — client LLM qua Claude CLI
- `app/modules/flight_provider.py` — chuyến bay thật (web search)
- `app/modules/transport_provider.py` — giá Grab thật + chi phí/phương tiện
- `app/modules/attraction_provider.py` — POI thật + toạ độ (web/Maps)
- `tests/conftest.py` — cô lập & tất định cho test
- `READMEUPDATE.md` — tài liệu này

**File sửa**
- `app/config.py` — dò CLI, cờ live, TTL cache, thư mục cache
- `app/services/llm.py` — `AIClient` (text→CLI, embedding→Gemini)
- `app/modules/search.py` — live-first + `_safe_load`
- `app/modules/translator.py`, `preference_encoder.py`, `comparison.py` — nhãn nguồn `claude_cli_json`
- `app/modules/dataset_generator.py` — rải POI round-robin
- `app/planning_service.py` — hiện nguồn flight/POI, `ensure_data` dày hơn
- `app/solver/planner_solver.py` — `_fill_days`, transport, booking_url
- `app/modules/itinerary_generator.py` — render transport + link vé
- `app/schemas/travel.py` — `Flight.booking_url`, các field transport
- `app/utils/geo.py` — IATA + `flight_price_url`
- `backend/server.py` — `/api/cli-check`, key-status mở rộng
- `frontend/app.js` — `linkify` link bấm được
- `README.md`, `.gitignore`

---

## 9. Biến môi trường (env) mới

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `AI_CLI_CMD` | tự dò `claude.exe` | Đường dẫn/lệnh CLI dùng cho LLM |
| `AI_CLI_TIMEOUT` | `90` | Timeout mỗi lần gọi text (giây) |
| `AI_CLI_WEB_ARGS` | `--output-format text --allowedTools WebSearch,WebFetch` | Tham số cho lần gọi có web |
| `USE_LIVE_FLIGHTS` | `1` | 1=vé thật (web), 0=chỉ CSV |
| `FLIGHT_CACHE_TTL_HOURS` | `12` | TTL cache vé |
| `USE_LIVE_TRANSPORT` | `1` | 1=giá Grab thật, 0=ước tính |
| `TRANSPORT_CACHE_TTL_HOURS` | `168` | TTL cache giá cước |
| `USE_LIVE_ATTRACTIONS` | `1` | 1=POI thật (web/Maps), 0=CSV |
| `ATTRACTION_CACHE_TTL_HOURS` | `720` | TTL cache POI (30 ngày) |
| `MIN_LIVE_ATTRACTIONS` | `6` | Dưới ngưỡng này thì fallback CSV |
| `ROAD_DISTANCE_FACTOR` | `1.35` | Hệ số chim bay → đường bộ ước tính |

Embedding vẫn dùng `GOOGLE_API_KEY` (tuỳ chọn; không có thì fallback TF-IDF/hash).

---

## 10. Trạng thái dữ liệu hiện tại

**`data/generated/` (CSV — fallback offline)**
- `attractions.csv` = **50 POI thật Đà Nẵng** (các thành phố khác không có trong CSV → chỉ có khi live).
- `flights.csv` = **đã xoá** (dùng live/cache).
- `hotels.csv`, `restaurants.csv`, `users.csv`, `reviews.csv`, `feedback_history.csv`, `final_plans.csv` — giữ nguyên.

**`data/cache/` (dữ liệu THẬT đã tra)**
- `attractions_da_nang.json` — 50 POI thật.
- `flights_*.json` — vé thật theo tuyến đã tra.
- `transport_da_nang.json` — biểu giá Grab thật.

> Cảnh báo: chạy `python main.py generate` sẽ tạo lại CSV **giả** (ghi đè cả attractions/flights). Tránh lệnh này
> nếu muốn giữ dữ liệu thật.

---

## 11. Cơ chế real vs fallback

Quyết định theo **từng request, từng tuyến/thành phố** (không phải bật/tắt toàn cục):

```
Dùng REAL khi:  USE_LIVE_* BẬT  VÀ  có claude.exe  VÀ  (cache còn hạn HOẶC web search trả dữ liệu hợp lệ)
Dùng FALLBACK khi:  tắt cờ  HOẶC  không có CLI  HOẶC  web lỗi/429/rỗng/quá ít
```

- Chuyến bay: fallback = CSV (nay đã xoá → `flight=None`).
- Điểm tham quan: fallback = CSV (nay chỉ có Đà Nẵng).
- Giá Grab: fallback = biểu giá mặc định trong code (không có CSV).

Xem nguồn thực tế ở bước **"Tìm ứng viên"**: `Nguồn chuyến bay: ...` và `Nguồn điểm tham quan: ...`.

---

## 12. Hạn chế & lưu ý

- Con số giá (vé, Grab) **do model tổng hợp từ web search** — có thể là giá tìm thấy hoặc ước lượng, **không phải
  giá đặt được bảo đảm**. Vì vậy có kèm **link Google Flights** để chốt giá vé chính xác; giá Grab là tham khảo.
- Toạ độ POI chính xác ~100–500m (đủ cho routing, không phải survey-grade).
- Hiện chỉ Đà Nẵng có POI thật trong CSV; thành phố khác cần bật live (offline sẽ trống).
- Kiểm thử: **6/6 test pass**, tất định (conftest cô lập cache + generated_dir, tắt live).
- Server web: `python web_app.py --host 127.0.0.1 --port 8010`.

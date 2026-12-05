# AI Travel Planning - phong cách Personal Travel Solver

Dự án này hiện thực một hệ thống lập kế hoạch du lịch AI lai, lấy cảm hứng từ paper **Personal Travel Solver: A Preference-Driven LLM-Solver System for Travel Planning**.

Xem [README ASTOR](README_ASTOR.md) để nắm quy tắc hard, strong soft và weak soft, cách PTS xếp lịch theo Lexicographic và cách chạy thử từ preprocessing đến sinh lịch.

Hệ thống xử lý bài toán bằng tiếng Việt và đi theo kiến trúc PTS:

1. **Translator Module** chuyển truy vấn du lịch từ ngôn ngữ tự nhiên thành JSON/Pydantic.
2. **Search Module** tìm ứng viên chuyến bay, khách sạn, nhà hàng và điểm tham quan.
3. **Preference Encode Module** rút trích sở thích từ lịch sử review của người dùng.
4. **Re-rank Module** xếp hạng POI bằng Gemini Embedding nếu có API key, kèm fallback TF-IDF/hash để chạy offline.
5. **Planning Module** dùng OR-Tools CP-SAT nếu khả dụng, kèm fallback heuristic, để tạo lịch trình thỏa ràng buộc.

## Cơ chế AI: CLI thay cho API key

Từ bản này, phần **suy luận LLM** (translator, mã hóa sở thích, so sánh phương án)
không còn gọi Gemini bằng `GOOGLE_API_KEY` mà chạy qua **cơ chế CLI của Claude Code**:
`app/services/cli_llm.py` shell-out lệnh `claude -p` như một subprocess và đọc kết quả
từ stdout. Nhờ vậy không phải quản lý API key trong tiến trình/giao diện.

- **Embedding** vẫn dùng Gemini (`GOOGLE_API_KEY`) nếu có, ngược lại fallback TF-IDF/hash.
- Nếu không tìm thấy binary CLI, mọi lời gọi LLM tự động rơi về parser/heuristic local
  (giữ nguyên khả năng chạy offline).

### Yêu cầu & cấu hình

Cần có Claude Code CLI đã đăng nhập. **Không cần đưa lên PATH**: hệ thống tự dò
`claude.exe` ở các vị trí cài sẵn phổ biến trên Windows (app desktop
`%APPDATA%\Claude\claude-code\<ver>\claude.exe`, gói Store, hoặc extension VS Code).
Có thể ép đường dẫn/tham số qua biến môi trường:

```powershell
$env:AI_CLI_CMD="C:\đường\dẫn\claude.exe"   # mặc định: tự dò, fallback "claude"
$env:AI_CLI_TIMEOUT="90"                       # timeout mỗi lần gọi text (giây)
```

Cơ chế spawn (đã kiểm chứng, khớp mẫu `spawn("claude.exe", ["-p", prompt, ...])`):
prompt truyền dạng tham số vị trí, `stdin` đóng để không chờ 3s, và chạy ở thư mục
trung tính để tránh vướng "workspace not trusted".

Kiểm tra nhanh (web UI): `GET /api/cli-check` (test LLM CLI) và `GET /api/gemini-check`
(test đường embedding Gemini). `GET /api/key-status` báo `cli_available`, `cli_path`,
`llm_provider`, `use_live_flights`.

## Dữ liệu chuyến bay thật (web search)

`app/modules/flight_provider.py` lấy **chuyến bay thực tế** bằng cách nhờ CLI (bật
`WebSearch`/`WebFetch`) tra cứu tuyến `origin -> destination`, rồi chuẩn hóa về đúng
schema `flights` cho solver. Có **cache đĩa** theo tuyến (`data/cache/`) + TTL để tránh
gọi lại CLI. Nếu không lấy được dữ liệu thật (offline/không có CLI), `SearchEngine.flights()`
tự **fallback về CSV** `data/generated/flights.csv`.

```powershell
$env:USE_LIVE_FLIGHTS="1"           # 1=bật (mặc định), 0=chỉ dùng CSV
$env:FLIGHT_CACHE_TTL_HOURS="12"    # thời gian sống của cache chuyến bay
$env:AI_CLI_WEB_ARGS="--output-format text --allowedTools WebSearch,WebFetch"
```

Bước "Tìm ứng viên" trong log/quy trình hiển thị nguồn chuyến bay: `live_cli`, `cache`
hoặc `csv (...)`.

## Chi phí đi lại + phương tiện đề xuất (giá Grab thật)

`app/modules/transport_provider.py` ước tính **chi phí di chuyển nội thành** cho mỗi
ngày và **đề xuất phương tiện** (GrabBike / GrabCar / đi bộ). Biểu giá cước Grab
(giá mở cửa, giá/km, giá/phút cho từng loại) được **tra thật qua web search bằng CLI**
theo từng thành phố, cache đĩa `data/cache/transport_<city>.json` (TTL mặc định 7 ngày),
fallback biểu giá mặt bằng Việt Nam khi offline.

- Mỗi chặng KS → điểm → KS là một cuốc xe riêng nên giá mở cửa tính theo số chặng.
- Đề xuất **GrabCar** khi đi từ 2 người trở lên (GrabBike chỉ chở 1 khách) hoặc chặng
  quá dài; còn lại đề xuất **GrabBike**. Luôn kèm phương án thay thế để so sánh giá.
- Solver **chừa sẵn ngân sách** cho chi phí Grab (ước tính trước) nên tổng chi phí
  cuối vẫn tôn trọng ngân sách người dùng.

```powershell
$env:USE_LIVE_TRANSPORT="1"              # 1=tra giá Grab thật (mặc định), 0=dùng ước tính
$env:TRANSPORT_CACHE_TTL_HOURS="168"     # thời gian sống của cache giá cước
```

Trong lịch trình: dòng "Chi phí đi lại nội thành (Grab/taxi)" (tổng) + mỗi ngày có
"Phương tiện đề xuất: GrabCar ~$X (hoặc GrabBike ~$Y)".

## Điểm tham quan THẬT + toạ độ thật (không tự sinh)

`app/modules/attraction_provider.py` lấy **điểm tham quan có thật + toạ độ WGS84 thật**
(nguồn Google Maps/Wikipedia/OSM/trang du lịch) qua web search bằng CLI, chuẩn hoá về
schema `attractions` (name, lat, lon, tags, rating, phí vào cửa, thời lượng, giờ mở cửa).
`SearchEngine.attractions()` ưu tiên nguồn thật, **fallback CSV** khi offline/thiếu.

- Lọc bỏ toạ độ ngoài Việt Nam hoặc cách tâm thành phố > 45km (chống rác).
- Nhãn `tags` được ép về đúng bộ từ vựng hệ thống để rerank/sở thích vẫn hoạt động.
- Cache đĩa `data/cache/attractions_<city>.json` (TTL 30 ngày, POI ít đổi).
- Nhờ toạ độ thật, quãng đường/thời gian di chuyển và cụm điểm theo ngày phản ánh
  đúng địa lý thực tế.

```powershell
$env:USE_LIVE_ATTRACTIONS="1"            # 1=POI thật (mặc định), 0=dùng CSV
$env:ATTRACTION_CACHE_TTL_HOURS="720"    # TTL cache POI
# Tra & cache trước cho cả 8 thành phố (để lần lập kế hoạch đầu không phải chờ):
.\.venv\Scripts\python.exe -m app.modules.attraction_provider
```

Bước "Tìm ứng viên" hiển thị "Nguồn điểm tham quan: `live_cli` / `cache` / `csv (...)`".

## Cài đặt

```powershell
cd E:\PTS_TRAVELPLANNING\travel_ai
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Gemini là tùy chọn. Nếu không có API key, project vẫn chạy bằng fallback local.

Nạp API key bằng PowerShell:

```powershell
$env:GOOGLE_API_KEY="your-key"
```

Hoặc nạp trực tiếp trong giao diện web bằng ô **Google API key**.

## Tạo dữ liệu

Bộ dữ liệu demo nhỏ:

```powershell
python main.py generate --small
```

Bộ dữ liệu đầy đủ:

```powershell
python main.py generate
```

CSV được lưu trong:

```text
data/generated/
```

Bao gồm:

- `users.csv`
- `attractions.csv`
- `restaurants.csv`
- `hotels.csv`
- `flights.csv`
- `reviews.csv`

## Chạy lập kế hoạch bằng CLI

Nên viết ngân sách dạng `1200 USD` trong PowerShell để tránh `$1200` bị hiểu là biến:

```powershell
python main.py plan -u 1 -q "Lập kế hoạch du lịch 4 ngày từ TP Hồ Chí Minh đến Đà Nẵng dưới 1200 USD. Tôi thích địa điểm lịch sử và hải sản."
```

Demo nhanh:

```powershell
python main.py demo
```

## Học sở thích từ lựa chọn (so sánh 2 phương án)

Ngoài luồng lập kế hoạch một phương án, hệ thống có một workflow học sở thích:

1. Tạo **2 phương án lịch trình** từ cùng tập ứng viên:
   - **A - Đậm sở thích**: tối ưu theo sở thích đã biết (rank_score + tag).
   - **B - Khám phá**: tránh trùng điểm tham quan với A, ưu tiên rating để gợi ý trải nghiệm mới.
2. **AI so sánh** 2 phương án và nêu điểm khác biệt (có fallback so tag local khi không có Gemini).
3. **Người dùng chọn** 1 phương án.
4. Hệ thống **suy ra từ khóa sở thích** từ lựa chọn (đặc trưng chỉ có ở phương án được chọn => thích; chỉ có ở phương án bị bỏ => tránh).
5. **Ghi vĩnh viễn** từ khóa vào cột `preferences`/`dislikes` của user trong `data/generated/users.csv`, để các lần lập kế hoạch sau dùng lại.

CLI (thêm `--choice A|B` để chạy không tương tác):

```powershell
python main.py learn -u 1 -q "Lập kế hoạch du lịch 4 ngày từ TP Hồ Chí Minh đến Đà Nẵng dưới 1200 USD. Tôi thích địa điểm lịch sử và hải sản."
```

Web: bấm **Tạo 2 phương án**, đọc phần so sánh, rồi bấm **Chọn phương án A/B**. Hệ thống hiện từ khóa đã học và lưu vào `users.csv`.

API mới:

- `POST /api/plan-options` — trả về 2 phương án + bản so sánh.
- `POST /api/choose` — nhận `{query, user_id, top_k, chosen_label: "A"|"B"}`, học và ghi `users.csv`.

File/hàm quan trọng của workflow này:

- `app/solver/planner_solver.py`: `solve(..., strategy, exclude_attraction_ids)` tạo phương án tương phản.
- `app/modules/comparison.py`: `PlanComparer.compare()` so sánh 2 lịch trình.
- `app/modules/preference_learner.py`: `PreferenceLearner.learn()` rút từ khóa từ lựa chọn.
- `app/database/repository.py`: `update_user_preferences()` ghi vĩnh viễn vào `users.csv`.
- `app/planning_service.py`: `plan_options()` (vòng 1), `apply_choice()` (vòng 2).

## Chạy giao diện web

```powershell
python web_app.py --host 127.0.0.1 --port 8010
```

Mở trình duyệt:

```text
http://127.0.0.1:8010
```

Nếu cần tắt port và chạy lại:

```powershell
Get-CimInstance Win32_Process |
  Where-Object { $_.CommandLine -like '*web_app.py*' -or $_.CommandLine -like '*backend.server*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

.\.venv\Scripts\python.exe web_app.py --host 127.0.0.1 --port 8010
```

## Quy trình hệ thống và vai trò các file

Phần này mô tả luồng chạy chính của project, gồm cả CLI và giao diện web. Ý tưởng tổng quát: người dùng nhập yêu cầu du lịch bằng ngôn ngữ tự nhiên, hệ thống chuyển yêu cầu thành cấu trúc dữ liệu, tìm ứng viên trong CSV, mã hóa sở thích người dùng, rerank điểm tham quan, tối ưu lịch trình, đánh giá ràng buộc và trả về câu trả lời.

### 1. Tạo dữ liệu demo

Lệnh:

```powershell
python main.py generate
```

Quy trình:

1. `main.py` gọi `app.main.app()`.
2. `app/main.py` nhận command `generate`.
3. `generate()` gọi `generate_dataset()` trong `app/modules/dataset_generator.py`.
4. `generate_dataset()` sinh các bảng CSV: `users`, `attractions`, `restaurants`, `hotels`, `flights`, `reviews`.
5. `TravelRepository.save()` trong `app/database/repository.py` lưu các bảng vào `data/generated/`.

File và hàm quan trọng:

- `main.py`: entrypoint mỏng, chỉ forward sang CLI trong `app/main.py`.
- `app/main.py`
  - `generate()`: command tạo dataset.
  - `plan()`: command lập kế hoạch từ CLI.
  - `demo()`: chạy nhanh một truy vấn mẫu.
- `app/modules/dataset_generator.py`
  - `generate_dataset()`: sinh dữ liệu giả lập có cấu trúc.
  - `_sample_tags()`: lấy tag ngẫu nhiên cho user/điểm tham quan.
  - `_company_name()`, `_last_name()`: tạo tên giả lập.
- `app/database/repository.py`
  - `TravelRepository.path()`: tạo đường dẫn CSV theo tên bảng.
  - `TravelRepository.load()`: đọc CSV thành DataFrame.
  - `TravelRepository.save()`: lưu danh sách dict thành CSV.

### 2. Lập kế hoạch bằng CLI

Lệnh:

```powershell
python main.py plan -u 1 -q "Lập kế hoạch du lịch 4 ngày từ TP Hồ Chí Minh đến Đà Nẵng dưới 1200 USD. Tôi thích địa điểm lịch sử và hải sản."
```

Quy trình:

1. `app/main.py.plan()` nhận `query`, `user_id`, `top_k`.
   - `query` là câu yêu cầu của người dùng, ví dụ muốn đi đâu, mấy ngày, ngân sách bao nhiêu, thích gì.
   - `user_id` dùng để lấy lịch sử review và profile người dùng trong CSV.
   - `top_k` giới hạn số điểm tham quan tốt nhất sau rerank để đưa vào solver, giúp bài toán tối ưu nhỏ và chạy nhanh hơn.

2. `plan()` gọi `plan_trip()` trong `app/planning_service.py`.
   - `plan()` chỉ là lớp CLI: nhận tham số từ terminal, gọi pipeline chính, rồi in kết quả.
   - Logic lập kế hoạch thật nằm trong `plan_trip()` để cả CLI và web có thể dùng chung.

3. `plan_trip()` đảm bảo có dữ liệu bằng `ensure_data()`.
   - Hàm kiểm tra `data/generated/users.csv` đã tồn tại chưa.
   - Nếu chưa có dữ liệu, hệ thống tự sinh một bộ demo nhỏ bằng `generate_dataset()`.
   - Mục tiêu là tránh lỗi thiếu CSV khi người dùng chạy plan lần đầu.

4. `Translator.parse()` chuyển câu hỏi tự nhiên thành `TravelQuery`.
   - Đầu vào là text tự nhiên của người dùng.
   - Nếu có Gemini API key, hệ thống thử nhờ LLM trích xuất JSON.
   - Nếu không có key hoặc LLM lỗi, `_fallback_parse()` dùng regex/rule local để tìm `origin`, `destination`, `days`, `budget`, `preferences`, `cuisine`, `room_type`.
   - Đầu ra là object `TravelQuery`, ví dụ: đi từ TP Hồ Chí Minh đến Đà Nẵng, 4 ngày, ngân sách 1200 USD, thích lịch sử và hải sản.

5. `PreferenceEncoder.encode()` đọc review/user CSV để tạo `PreferenceProfile`.
   - Hệ thống lọc `reviews.csv` theo `user_id`.
   - Nếu dùng được LLM, hệ thống nhờ LLM rút trích sở thích ẩn từ review.
   - Nếu không dùng LLM, `_fallback()` đếm các tag xuất hiện trong review như `lịch sử`, `bảo tàng`, `yên tĩnh`, đồng thời đếm các điều không thích như `đông đúc`, `xếp hàng lâu`.
   - Nếu user chưa có review đủ tốt, hệ thống fallback sang cột `preferences` và `dislikes` trong `users.csv`.
   - Đầu ra là `PreferenceProfile` gồm `likes`, `dislikes`, `summary`.

6. `SearchEngine.all_candidates()` tìm flight, hotel, restaurant, attraction phù hợp với query.
   - `flights()` lọc chuyến bay có `origin` và `destination` đúng với query, rồi ưu tiên giá rẻ.
   - `hotels()` lọc khách sạn ở thành phố đích, đúng loại phòng nếu có, đủ sức chứa, rồi ưu tiên giá thấp và rating cao.
   - `restaurants()` lọc nhà hàng ở thành phố đích; nếu query có cuisine như `Hải sản`, hệ thống ưu tiên nhà hàng đúng cuisine trước.
   - `attractions()` lọc điểm tham quan ở thành phố đích và loại bớt điểm quá đắt so với ngân sách/ngày.
   - Đầu ra là dict gồm 4 DataFrame: `flights`, `hotels`, `restaurants`, `attractions`.

7. `Reranker.rank_attractions()` xếp hạng điểm tham quan theo profile.
   - Mỗi điểm tham quan được chuyển thành text gồm tên, mô tả, tag và rating.
   - `VectorStore.build()` tạo vector cho các điểm tham quan bằng Gemini Embedding nếu có key; nếu không thì dùng TF-IDF/hash local.
   - `VectorStore.query()` so sánh profile người dùng với từng điểm tham quan để lấy điểm similarity.
   - `_tag_bonus()` cộng điểm nếu tag của điểm tham quan khớp `likes`, trừ điểm nếu khớp `dislikes`.
   - Công thức tổng quát: `rank_score = similarity + preference_bonus + rating / 10`.
   - Sau đó chỉ giữ lại `top_k` điểm tốt nhất để đưa vào solver.

8. `PlannerSolver.solve()` chọn flight/hotel/restaurant/attraction và chia lịch theo ngày.
   - `_pick_flight()` chọn chuyến bay rẻ nhất trong nhóm ứng viên.
   - `_pick_hotel()` chọn khách sạn rẻ, rating tốt, đúng sức chứa/loại phòng nếu query yêu cầu.
   - `_pick_restaurants()` chọn 3 bữa/ngày, ưu tiên cuisine người dùng yêu cầu.
   - `_pick_attractions()` tính phần ngân sách còn lại sau flight, hotel, restaurant rồi chọn điểm tham quan.
   - Nếu OR-Tools khả dụng, solver dùng CP-SAT để chọn tập điểm tham quan tối đa hóa điểm phù hợp và vẫn không vượt ngân sách.
   - Nếu OR-Tools lỗi hoặc không khả dụng, fallback heuristic sẽ sắp xếp theo điểm và chọn dần những điểm còn nằm trong ngân sách.
   - Sau khi có danh sách điểm tham quan, solver phân bổ luân phiên vào từng ngày và giới hạn số điểm/ngày theo config.
   - `_validate()` kiểm tra các ràng buộc: ngân sách, chuyến bay đúng tuyến, loại phòng, cuisine, thời gian trong ngày, số điểm/ngày, đủ bữa ăn, không lặp POI, giờ mở cửa.
   - Đầu ra là object `Itinerary`.

9. `ItineraryGenerator.render()` biến itinerary thành câu trả lời dạng text.
   - Hàm đọc `Itinerary` và dựng thành văn bản dễ đọc.
   - Nội dung gồm tuyến đi, ngân sách, tổng chi phí, chuyến bay, từng ngày, bữa ăn, điểm tham quan, khách sạn, chi phí ngày.
   - Cuối câu trả lời có phần kiểm tra ràng buộc: ràng buộc nào `ĐẠT`, ràng buộc nào `CẢNH BÁO`.

10. `Evaluator.evaluate()` tính điểm đánh giá và tỷ lệ đạt ràng buộc.
    - `ty_le_dat_rang_buoc`: số ràng buộc đạt chia cho tổng số ràng buộc.
    - `do_chinh_xac_ngan_sach`: itinerary có nằm trong budget không.
    - `do_phu_hop_so_thich`: các tag điểm tham quan có khớp `likes` của profile không.
    - `diem_da_dang`: mức độ đa dạng tag trong các điểm tham quan đã chọn.

11. CLI in kết quả bằng `rich.Panel`.
    - `result.rendered` được in trong panel để người dùng đọc lịch trình.
    - `profile.model_dump()` và `metrics` được in thêm để debug: hệ thống hiểu user thích gì và đánh giá itinerary ra sao.

File và hàm quan trọng:

- `app/planning_service.py`
  - `PlanningResult`: gói kết quả gồm query, profile, itinerary, rendered text, metrics, candidate counts.
  - `ensure_data()`: nếu chưa có CSV thì tạo dataset demo nhỏ.
  - `plan_trip()`: pipeline trung tâm dùng chung cho CLI và web.
- `app/schemas/travel.py`
  - `TravelQuery`: yêu cầu đã parse từ câu hỏi.
  - `PreferenceProfile`: sở thích và điều không thích của user.
  - `Flight`, `Hotel`, `Restaurant`, `Attraction`: model dữ liệu ứng viên.
  - `Itinerary`, `ItineraryDay`: kết quả lịch trình.
- `app/modules/translator.py`
  - `Translator.parse()`: thử gọi Gemini để parse JSON, nếu không có key/lỗi thì fallback.
  - `Translator._fallback_parse()`: parse bằng regex/rule local.
  - `_find_cities()`, `_canonical_city()`: nhận diện thành phố.
  - `_find_tags()`: nhận diện sở thích/tag.
- `app/modules/preference_encoder.py`
  - `PreferenceEncoder.encode()`: tạo profile sở thích từ reviews.
  - `_fallback()`: đếm tag/negative term từ review hoặc bảng users nếu không dùng LLM.
- `app/modules/search.py`
  - `flights()`: lọc chuyến bay theo origin/destination.
  - `hotels()`: lọc khách sạn theo destination, room type, occupancy.
  - `restaurants()`: lọc nhà hàng theo destination và ưu tiên cuisine nếu có.
  - `attractions()`: lọc điểm tham quan theo destination và giới hạn chi phí mỗi điểm.
  - `all_candidates()`: gom tất cả ứng viên vào một dict.
- `app/modules/reranker.py`
  - `rank_attractions()`: tạo text của từng điểm tham quan, tính similarity, cộng preference bonus và rating.
  - `_tag_bonus()`: cộng/trừ điểm dựa trên likes/dislikes.
- `app/embeddings/vector_store.py`
  - `VectorStore.build()`: tạo vector bằng Gemini Embedding nếu có key, fallback TF-IDF/hash nếu offline.
  - `VectorStore.query()`: tính similarity giữa profile và điểm tham quan.
- `app/solver/planner_solver.py`
  - `solve()`: hàm chính tạo itinerary.
  - `_pick_flight()`: chọn flight rẻ nhất.
  - `_pick_hotel()`: chọn hotel rẻ, rating cao.
  - `_pick_restaurants()`: chọn nhà hàng cho 3 bữa/ngày, ưu tiên cuisine.
  - `_pick_attractions()`: dùng OR-Tools CP-SAT nếu có, fallback heuristic nếu lỗi.
  - `_validate()`: kiểm tra budget, flight, room_type, cuisine, time, meal scheduling, no duplicate POI.
- `app/modules/itinerary_generator.py`
  - `render()`: render itinerary thành văn bản hiển thị.
- `app/modules/evaluation.py`
  - `evaluate()`: tính `ty_le_dat_rang_buoc`, `do_chinh_xac_ngan_sach`, `do_phu_hop_so_thich`, `diem_da_dang`.
- `app/services/llm.py`
  - `GeminiClient.llm`: khởi tạo ChatGoogleGenerativeAI nếu có key.
  - `GeminiClient.embedding_model`: khởi tạo GoogleGenerativeAIEmbeddings nếu có key.
  - `invoke_text()`, `invoke_json()`: gọi LLM và parse JSON, có fallback khi lỗi.
  - `embed_documents()`, `embed_query()`: gọi embedding, fallback local khi lỗi.
  - `_content_to_text()`: chuẩn hóa response Gemini về string.
- `app/utils/ssl.py`
  - `configure_ssl_certificates()`: cấu hình certifi CA bundle cho HTTPS/Google API.

### 3. Lập kế hoạch bằng giao diện web

Lệnh:

```powershell
python web_app.py --host 127.0.0.1 --port 8010
```

Quy trình:

1. `web_app.py` gọi `backend.server.main()`.
2. `backend/server.py.run()` tạo `ThreadingHTTPServer`.
3. Trình duyệt vào `/`, backend serve `frontend/index.html`.
4. HTML load `frontend/styles.css` và `frontend/app.js`.
5. `app.js` gọi `GET /api/key-status` để hiển thị trạng thái API key.
6. Nếu người dùng nhập key và bấm `Nap key`, `app.js` gọi `POST /api/key-status`.
7. Khi người dùng bấm `Lap ke hoach`, `app.js` gọi `POST /api/plan`.
8. `backend/server.py` nhận request, gọi `plan_trip()`.
9. Kết quả JSON trả về frontend.
10. `app.js.renderResult()` hiển thị tuyến, ngày, ngân sách, tổng chi phí, ràng buộc và câu trả lời.

File và hàm quan trọng:

- `web_app.py`
  - `main()`: entrypoint giữ lệnh chạy ngắn gọn.
- `backend/server.py`
  - `TravelPlanHandler.do_GET()`: route `/`, file tĩnh frontend, và `/api/key-status`.
  - `TravelPlanHandler.do_POST()`: route `/api/key-status` và `/api/plan`.
  - `TravelPlanHandler.do_DELETE()`: xóa API key trong RAM server.
  - `_handle_set_api_key()`: nạp API key từ giao diện vào process server.
  - `_handle_plan()`: đọc payload và gọi `plan_trip()`.
  - `_serve_frontend()`: serve `index.html`, `styles.css`, `app.js`.
  - `_read_json()`: đọc request JSON.
  - `_send_json()`: trả JSON về frontend.
  - `_result_to_dict()`: chuyển `PlanningResult` thành JSON serializable.
  - `_key_status()`: trả trạng thái key/model/cert.
  - `_set_api_key()`, `_clear_api_key()`: nạp/xóa key trong RAM.
  - `run()`: khởi động HTTP server.
  - `main()`: parse `--host`, `--port`.
- `frontend/index.html`
  - Khung giao diện: form nhập yêu cầu, API key, user id, top K, khu vực kết quả.
- `frontend/styles.css`
  - Style layout, panel, form, badge API key, result cards, responsive mobile.
- `frontend/app.js`
  - `loadKeyStatus()`: gọi API kiểm tra key.
  - `saveApiKey()`: nạp key vào backend.
  - `clearApiKey()`: xóa key khỏi process backend.
  - `renderResult()`: render JSON itinerary ra giao diện.
  - `escapeHtml()`: tránh chèn HTML không mong muốn khi hiển thị text.
  - Form submit handler: gọi `/api/plan`.

### 4. Luồng fallback khi không có API key hoặc lỗi SSL

Project được thiết kế để demo được cả khi không có mạng:

1. Nếu chưa nạp `GOOGLE_API_KEY`, `GeminiClient.llm` và `embedding_model` trả `None`.
2. `Translator.parse()` dùng `_fallback_parse()`.
3. `PreferenceEncoder.encode()` dùng `_fallback()`.
4. `VectorStore.build()` dùng TF-IDF nếu có scikit-learn, nếu không có thì dùng hash vectorizer.
5. Nếu đã nạp key nhưng lỗi SSL/API, `GeminiClient` ghi warning và trả `None`, pipeline tiếp tục fallback local.

### 5. Dữ liệu vào và dữ liệu ra

Dữ liệu vào:

- Câu hỏi người dùng: ví dụ "Lập kế hoạch du lịch 4 ngày từ TP Hồ Chí Minh đến Đà Nẵng dưới 1200 USD..."
- `user_id`: dùng để đọc reviews/users.
- `top_k`: số điểm tham quan sau rerank đưa vào solver.
- CSV trong `data/generated/`.

Dữ liệu trung gian:

- `TravelQuery`: origin, destination, days, budget, preferences, cuisine.
- `PreferenceProfile`: likes, dislikes, summary.
- Candidate DataFrames: flights, hotels, restaurants, attractions.
- Ranked attractions: attractions có `similarity`, `preference_bonus`, `rank_score`.

Dữ liệu ra:

- `Itinerary`: flight, từng ngày, bữa ăn, điểm tham quan, hotel, total_cost, constraints.
- `rendered`: câu trả lời text.
- `metrics`: chỉ số đánh giá.
- JSON response cho web.

## Cấu trúc thư mục chính

```text
travel_ai/
  main.py                    # CLI entrypoint
  web_app.py                 # Web entrypoint
  backend/
    server.py                # Backend HTTP/API/static server
  frontend/
    index.html               # HTML UI
    styles.css               # CSS UI
    app.js                   # Frontend JS
  app/
    main.py                  # Typer CLI commands
    planning_service.py      # Pipeline dùng chung CLI/web
    config.py                # Settings
    database/repository.py   # CSV repository
    modules/                 # Translator/search/rerank/solver helpers
    solver/planner_solver.py # Planning solver
    schemas/travel.py        # Pydantic schemas
    services/llm.py          # Gemini wrapper + fallback
    utils/ssl.py             # SSL/certifi setup
  data/generated/            # CSV generated data
  tests/                     # Pytest tests
```

## Chỉ số đánh giá

- `ty_le_dat_rang_buoc`: tỷ lệ constraint đạt.
- `do_chinh_xac_ngan_sach`: mức độ nằm trong ngân sách.
- `do_phu_hop_so_thich`: mức độ khớp profile user.
- `diem_da_dang`: mức độ đa dạng tag điểm tham quan.

## Chạy test

```powershell
.\.venv\Scripts\python.exe -m pytest
```

## Ghi chú

Hệ thống gốc trong paper dùng Google Local/RealTravel và SCIP. Bản hiện thực này dùng dữ liệu sinh giả lập và OR-Tools CP-SAT để có thể chạy từ đầu trong workspace, đồng thời vẫn giữ ranh giới module và cơ chế tối ưu theo sở thích của PTS.
# DISC–Fusion integration

The optional `disc_fusion` execution mode, onboarding endpoint, supported mappings, and current limitations are documented in [docs/DISC_FUSION_INTEGRATION.md](docs/DISC_FUSION_INTEGRATION.md). Legacy execution remains the default.
Trip session, tournament, repair, and M3 handoff contracts are documented in [docs/TRIP_SESSION_STATE.md](docs/TRIP_SESSION_STATE.md), [docs/PREFERENCE_PROPAGATION_CONTRACT.md](docs/PREFERENCE_PROPAGATION_CONTRACT.md), and [docs/M3_INTEGRATION_READINESS.md](docs/M3_INTEGRATION_READINESS.md).


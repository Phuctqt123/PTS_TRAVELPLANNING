# Báo cáo tiến độ PTS Travel Planning theo module

**Trạng thái đối chiếu:** 06/12/2026 · **Nhánh:** `feat/DISC-weights-and-Fusion-Layer` · **Commit đã có khi rà soát:** `39d4686`

## 1. Phạm vi và cách đọc báo cáo

Báo cáo này tổng hợp tiến độ theo **module đang có trong repository**, theo đúng đường đi của dữ liệu từ request đến kế hoạch, phản hồi và các hướng nghiên cứu. Với mỗi module, tài liệu nêu vai trò trong pipeline, phần đã triển khai, bằng chứng hiện có, giới hạn và việc nên làm tiếp. Nội dung phản ánh checkout hiện tại; các tài liệu cũ được dùng làm bối cảnh khi không mâu thuẫn với code.

Ba mức tiến độ cần phân biệt:

| Mức | Ý nghĩa | Ví dụ hiện tại |
|---|---|---|
| Đã biểu diễn | Có schema, lưu hoặc truyền được thông tin | Năm category weights trong Fusion IR |
| Đã thực thi | Thông tin ảnh hưởng đến xếp hạng, lựa chọn hoặc kiểm tra kế hoạch | Active `visit_type` của attractions được đưa vào PTS reranker |
| Đã đánh giá độc lập | Có giao thức, dữ liệu và kết quả cho phép kết luận về chất lượng | Chưa có kết quả nghiên cứu người dùng thật trong checkout |

Code, test chạy được và artifact đầu ra được ưu tiên hơn mô tả trong Markdown khi có khác biệt. Lệnh `py -3.12 -m pytest -q -p no:cacheprovider` đã chạy tại thời điểm rà soát và cho kết quả **129 passed trong 21,43 giây**. Hai JSON trong `outputs/` là kiểm tra tích hợp offline trên dữ liệu synthetic; không phải bằng chứng về chất lượng du lịch ngoài thực tế. Không chạy lại benchmark nhiều seed hoặc live provider để viết tài liệu này.

## 2. Tiến trình phát triển và bản đồ module

Lịch sử Git cho thấy `dda721f` là nền PTS của `origin/main`. Commit `57a1fb6` bổ sung hạ tầng đánh giá, dữ liệu nhiều thành phố, DQN và hướng dẫn nhóm. Commit `a6466d6` đưa DISC Onboarding, Fusion Layer và ASTOR handoff vào ứng dụng PTS. Hai hướng được hợp nhất ở `ce91042` và `d0073c5`. Commit `39d4686` giải thích kỹ hơn cách tính trọng số và ranh giới thực thi. Đây là trình tự commit quan sát được, không tự động đồng nghĩa tất cả tính năng đã đi vào production.

Pipeline hiện tại có một đường PTS chung và một bước chuẩn bị riêng cho `mode: disc_fusion`:

```mermaid
flowchart LR
  A[Prompt] --> B[Translator / TravelQuery]
  U[Review, survey, PTS memory] --> C[PreferenceEncoder]
  Q[7 đáp án DISC] --> D[DISC profile / Initial State]
  B --> E{Mode}
  C --> E
  D --> F[Fusion IR 1.1]
  E -->|disc_fusion| F
  F --> G[ASTOR handoff 1.0]
  G --> H{Legacy compatibility gate}
  E -->|legacy| I[Search / Reranker]
  H -->|supported| I
  H -->|unsupported mandatory| X[Blocked, giữ IR]
  I --> J[PlannerSolver]
  J --> K[Check, render, evaluate]
  K --> L[PTS tournament / feedback / repair]
  K --> M[DISC trip session / tournament / repair]
```

Nhánh DISC–Fusion chỉ quay về PTS sau khi qua gate. ASTOR formalization/compilation chưa nằm trên đường chạy này; DQN hiện ở tuyến offline riêng. Các mục dưới đây theo thứ tự các module xuất hiện trong pipeline, rồi đến module tương tác và đánh giá.

| Nhóm module | Trạng thái hiện tại | Đầu ra chính | Vấn đề còn lại |
|---|---|---|---|
| Cấu hình, schema, kho dữ liệu | Đã có cho demo và test | `TravelQuery`, `Itinerary`, CSV/JSON | Version dữ liệu, transaction, xác thực |
| Translator và dịch vụ AI | Chạy với LLM hoặc fallback | Request cấu trúc, nguồn parse, bằng chứng ngân sách | Độ phủ ngôn ngữ tự nhiên và benchmark parser |
| Mã hóa sở thích PTS | Đã có | Likes/dislikes và trọng số khảo sát | Truy nguồn và kiểm định tính ổn định |
| Search, provider, routing | Đã có nhiều nguồn/fallback | Candidate DataFrame, nguồn dữ liệu | Giá/tồn kho live, flight fixture trong checkout |
| Reranker | Đã dùng trong pipeline | Top-k attractions | Đồng bộ từ vựng, mục tiêu xuyên category |
| Planner, render, evaluator | Đã chạy | Itinerary, chín check, metrics | Hard constraints tổng quát và lịch thời gian thực |
| Tournament, feedback, repair | Đã chạy ở baseline và session | Options, lựa chọn, kế hoạch sửa | Judge theo priority, phản hồi có lý do |
| DISC Onboarding | Đã nối API | DISC profile, Initial State, user ID | Hiệu chuẩn bộ hỏi và version profile |
| Fusion và ASTOR handoff | Đã có tầng biểu diễn/kiểm tra | IR 1.1, AstorInput 1.0, compatibility report | Formalizer, binder, compiler chưa có |
| Trip session, HTTP, frontend | Đã có cho demo local | Lịch sử revision, UI và JSON API | Multi-worker, auth, UX giải thích lỗi |
| Simulator và DQN | Prototype offline, có test | Môi trường repair, policy, train/eval script | Chưa nối endpoint repair thật |
| Evaluation | Có hạ tầng script và smoke artifact | Test suite, snapshot, JSON tích hợp | Thiếu benchmark kết quả trong checkout và user study |

Một số tài liệu cũ chưa được sửa sau khi merge. Chẳng hạn `HUONG-DAN-NHOM.md` nói DISC chưa có trong code, nhưng `app/disc_fusion/` đã hiện diện và có API/test. Khi thuyết trình hoặc giao việc, nên dùng trạng thái module trong bảng trên và đối chiếu code thay vì trích câu lịch sử đó như trạng thái hiện nay.

## 3. Module cấu hình, schema và lưu trữ

**Vai trò trong pipeline.** `app/config.py` tập trung đường dẫn dữ liệu, provider AI, cache, live data, OSRM, tỷ giá, seed và tham số solver. `app/schemas/travel.py` đặt hợp đồng chung cho request, hồ sơ PTS, ứng viên và itinerary. `app/database/repository.py` cung cấp thao tác CSV. `PTS_DATA_DIR` cho phép chuyển giữa `data/generated/` và sandbox mà không đổi code. Đây là nền để CLI, HTTP, DISC–Fusion và RL cùng hiểu một chuyến đi theo cấu trúc tương thích.

**Đã triển khai.** `TravelQuery` chứa tuyến, thời lượng, ngân sách USD nội bộ, sở thích/điều tránh, ẩm thực, phòng, số người và ngày khởi hành; phần mở rộng giữ budget evidence và requirements từ translator. `Itinerary` lưu chuyến bay đi/về, từng ngày, tổng chi phí, điểm sở thích, quãng đường, thời gian di chuyển, nguồn định tuyến và các cờ ràng buộc. Dữ liệu ứng dụng dùng CSV, profile DISC dùng JSON riêng, trip session dùng JSON riêng. `data/cache/` và `data/sandbox/` được gitignore.

**Tình trạng dữ liệu ở checkout.** `data/generated/` hiện có 200 attractions, 200 hotels, 402 restaurants, 26 users, 120 reviews và 5 survey rows. Dữ liệu attractions/hotels phân đều Đà Nẵng và Hà Nội 100/100; restaurants là 202/200. `data/raw/PTS_Multi_2026-11/` có sáu file CSV/JSON nguồn. **Không có `data/generated/flights.csv` hiện tại**, vì vậy chỉ dùng local CSV không tạo được chuyến bay khứ hồi liên thành phố hoàn chỉnh. Các snapshot trong `eval/` và chuyến bay giả lập của sandbox phục vụ mục đích khác nhau, cần ghi rõ khi so sánh kết quả.

**Giới hạn và việc tiếp theo.** CSV/JSON phù hợp demo một process nhưng chưa đủ cho ghi đồng thời nhiều worker. Một số profile và session đã được commit như fixture, nhưng dữ liệu người dùng thật cần chính sách lưu trữ, quyền truy cập, xóa và ẩn danh. Nên bổ sung schema version, migration, dataset hash, provenance giá và transactional store trước khi triển khai rộng. Các metric cần ghi dataset/snapshot cụ thể để không so lẫn dữ liệu Đà Nẵng cũ với bộ nhiều thành phố.

## 4. Translator và dịch vụ LLM

**Vai trò trong pipeline.** `app/modules/translator.py` nhận prompt và tạo `TravelQuery`. `app/services/llm.py`, `cli_llm.py` và `gemini_api_llm.py` cung cấp đường suy luận text; mặc định cấu hình là `claude_cli`, còn launcher demo có thể đặt `LLM_PROVIDER=gemini_api`. Các thành phần còn lại của PTS dùng `TravelQuery` thay vì đọc lại văn bản tự do.

**Đã triển khai.** Translator thử lấy JSON cấu trúc từ LLM; khi CLI/API không khả dụng hoặc trả dữ liệu không hợp lệ, parser local dùng quy tắc để nhận tuyến, ngày, ngân sách, ẩm thực và một số sở thích. `last_source` được ghi trong `process_steps` để thấy đường thực thi. Đối với luồng Fusion, requirement có modality do LLM trích chỉ được chấp nhận khi có `evidence_span` khớp nguyên văn prompt. Fallback giữ modality `unspecified`; nó không tự biến mọi lời nói thành `must`. Budget parser giữ amount, currency, scope và period nếu có bằng chứng; nhiều số tiền hoặc scope mâu thuẫn dẫn đến yêu cầu làm rõ.

**Tác động và bằng chứng.** Cùng `TravelQuery`, SearchEngine có thể lọc ứng viên và solver tính budget. `tests/test_translator.py`, `tests/test_llm.py` và các test DISC liên quan kiểm tra parser, bằng chứng và fallback. `/api/llm-check` giúp kiểm tra một request text thực sự đi qua provider Gemini trong demo; việc chỉ có API key không xác nhận model đã trả lời. Embedding là đường riêng: Gemini khi có key/khả dụng, TF-IDF hoặc hash khi fallback.

**Giới hạn và việc tiếp theo.** Parser không bao phủ mọi diễn đạt tiếng Việt/Anh, điều kiện phủ định, ngân sách theo người/ngày hoặc tham chiếu địa điểm. Nên tạo tập prompt có nhãn thủ công cho slot extraction, modality, span evidence và mức cần làm rõ; so từng provider với fallback trên cùng tập. Mỗi kết quả cần báo nguồn parse, tỷ lệ lỗi, tỷ lệ clarification và trường hợp LLM tạo thông tin không có trong prompt. Đối với các câu không đủ chứng cứ, giữ trạng thái chưa rõ là hành vi tốt hơn tự suy luận mạnh rồi tạo kế hoạch sai.

## 5. Module sở thích PTS và khảo sát onboarding cũ

**Vai trò trong pipeline.** `app/modules/preference_encoder.py` biến review, khảo sát và memory thành `PreferenceProfile` với likes/dislikes/summary. `app/modules/onboarding_survey.py` phục vụ cold start PTS trước khi bổ sung DISC: nó lưu survey và cho trọng số rerank/chiến lược mặc định. `app/modules/preference_learner.py` ghi những tag học được từ lựa chọn và phản hồi từng phần. `app/modules/preference_updater.py` cung cấp mô hình ước lượng sở thích trong nghiên cứu tương tác/RL.

**Đã triển khai.** Encoder ưu tiên profile survey khi có. Nếu không, nó đọc review của user và thử LLM trích likes/dislikes; fallback đếm tag trong lexicon hoặc lấy cột `preferences`/`dislikes` từ `users.csv`. `_prepare()` nạp survey weights theo user; vector PTS có các khoá như `preference`, `rating`, `cost`, được chuyển vào reranker và một số quy tắc solver. `preferred_strategy()` có thể chọn chiến lược cho `plan_trip()`. Flow chọn phương án hoặc partial approval có thể ghi feedback và cập nhật likes/dislikes dài hạn.

**Ranh giới với DISC.** Survey PTS cũ không phải bộ hỏi DISC 7 câu. DISC tạo category weights và criterion weights theo schema riêng; Fusion phải map có chọn lọc sang các khoá PTS. Không nên nhìn thấy hai vector đều gọi “trọng số” rồi kết luận chúng đã dùng chung một hàm mục tiêu. Trong session DISC–Fusion, profile PTS được tạo tạm từ active IR preferences; yêu cầu của một chuyến không tự ghi đè DISC JSON hoặc `users.csv`.

**Giới hạn và việc tiếp theo.** Review có thể ít, cũ hoặc không đại diện cho chuyến hiện tại. Lexicon fallback chỉ bao phủ một số chủ đề. Phản hồi approve/reject chưa giải thích nguyên nhân; một lần từ chối nhà hàng có thể do giờ hoặc giá, không phải ghét món ăn. Nên lưu provenance và confidence của từng tag, bổ sung lý do phản hồi có cấu trúc, chỉ học sở thích lâu dài khi người dùng xác nhận, và đánh giá cold start trên người dùng không trùng train/test.

## 6. SearchEngine, provider dữ liệu và routing

**Vai trò trong pipeline.** `app/modules/search.py` tạo tập ứng viên cho chuyến bay đi/về, khách sạn, nhà hàng và điểm tham quan. Các provider chuyên biệt trong `app/modules/` thu dữ liệu live/cache/CSV. `routing_provider.py`, `transport_provider.py` cùng `app/utils/geo.py` ước tính tuyến, quãng đường, thời gian và chi phí đi lại. Đây là tầng cung cấp đầu vào cho reranker và solver; dữ liệu sai ở đây có thể làm mọi tối ưu sau đó vô nghĩa.

**Đã triển khai.** SearchEngine lọc theo tuyến, thành phố và thuộc tính liên quan, ghi `candidate_counts` và nguồn từng nhóm trong `process_steps`. Live provider có fallback khi không truy xuất được. Routing thử OSRM rồi dùng xấp xỉ toạ độ. Transport tính phương tiện/chi phí theo quãng đường và số người; solver chừa một khoản ước lượng trước khi phân bổ chi phí cho điểm tham quan. Settings có cờ bật/tắt live flights, attractions, restaurants, hotels, transport và OSRM; TTL cache khác nhau theo loại dữ liệu.

**Tình trạng thực tế.** Có danh sách dịch vụ Đà Nẵng và Hà Nội trong CSV hiện tại, nhưng không có flight CSV. `docs/GEMINI_LOCAL_DEMO.md` ghi rõ một lịch liên thành phố chỉ dùng local CSV có thể thiếu vé, nên phần cost chưa là báo giá đầy đủ. `run_sandbox_demo.ps1` giải quyết cho mục tiêu demo bằng flight fixture TP.HCM ↔ Đà Nẵng trong `data/sandbox/`; giá này **giả lập**, không đặt được. Tương tự, địa điểm có tên/toạ độ trong CSV không chứng minh giá và giờ mở cửa đang đúng.

**Giới hạn và việc tiếp theo.** Cần contract thống nhất cho candidate: nguồn, thời điểm thu thập/kiểm tra, tiền tệ, cơ sở tính giá, availability, confidence và bản snapshot. Thêm kiểm tra trùng địa điểm, sai thành phố, toạ độ ngoài vùng, giá vô lý và lỗi route. Benchmark cần đóng băng flight snapshot/candidate pool. Với production, nguồn live phải có quyền sử dụng dữ liệu rõ ràng, TTL hợp lý, kiểm tra tồn kho và phản hồi khi dữ liệu không đủ thay vì tạo cảm giác chuyến đi đã đặt được.

## 7. Reranker và ánh xạ sở thích vào ứng viên

**Vai trò trong pipeline.** `app/modules/reranker.py` xếp hạng điểm tham quan trước khi đưa tối đa `top_k` ứng viên vào solver. `app/embeddings/vector_store.py` hỗ trợ đường embedding Gemini hoặc vectorizer local. Reranker dùng sự giống ngữ nghĩa, tag likes/dislikes, rating và cost với trọng số từ survey PTS hoặc adapter Fusion. Đây là một trong những nơi sở thích thực sự thay đổi quyết định downstream.

**Đã triển khai.** `_prepare()` lấy profile, survey weights hoặc override, gọi `rank_attractions()` rồi ghi số ứng viên giữ lại và nguồn vector vào pipeline trace. Trong DISC–Fusion, `effective_pts_profile()` lấy active attraction `visit_type` từ IR làm PTS likes/dislikes; tiêu chí attraction `attribute_match`, `rating`, `budget` được map sang `preference`, `rating`, `cost`. Test frozen-candidate trong `tests/disc_fusion/test_pts_integration.py` giữ rating/giá/pool cố định và cho thấy thay tag lịch sử/thiên nhiên có thể đổi ranking thật. Một preference nhà hàng `simple`/giá rẻ còn có thể đổi quy tắc picker sang ưu tiên chi phí.

**Giới hạn quan trọng.** Category weight `attractions` nằm trong Fusion IR nhưng **không điều khiển thứ tự bên trong hạng mục attractions**. Tài liệu `docs/PREFERENCE_PROPAGATION_CONTRACT.md` ghi test thay weight này từ 0,2 lên 0,6 mà ranking nội bộ không đổi. `diversity`, `compactness` và phần lớn preference hotel/flight/mobility chưa có mapping tới một objective chung. Thẻ chuyên biệt cũng chỉ hiệu quả khi vocabulary trùng tag candidate.

**Việc tiếp theo.** Thiết kế từ vựng/ontology dùng chung cho profile và candidate, kiểm tra độ phủ tag theo category, định nghĩa utility xuyên category có chuẩn hóa thang điểm, rồi chạy sensitivity tests trên pool cố định. Khi thêm weight mới, cần test thay riêng một tín hiệu và ghi tác động vào candidate ranking, phương án cuối cùng và metric — tránh tình trạng JSON thay đổi nhưng kế hoạch không đổi mà không giải thích được.

## 8. PlannerSolver, kiểm tra kế hoạch và trình bày

**Vai trò trong pipeline.** `app/solver/planner_solver.py` nhận `TravelQuery`, `PreferenceProfile` và các DataFrame ứng viên để tạo `Itinerary`. `app/modules/itinerary_generator.py` render lịch, `app/modules/evaluation.py` tính metric. `app/modules/plan_checks.py` đặt thêm hard/common-sense checks dùng cho đánh giá và môi trường nghiên cứu. Planner là điểm quyết định cuối của pipeline PTS, nhưng chưa phải trình biên dịch tổng quát cho mọi requirement ngôn ngữ tự nhiên.

**Đã triển khai.** Solver chọn chuyến bay đi/về, khách sạn, nhà hàng, điểm tham quan; phân bổ điểm theo ngày; thêm chi phí đi lại; cộng tổng chi phí, khoảng cách, thời gian và điểm sở thích. Bốn strategy hiện có là `preference`, `discovery`, `cost_efficient`, `time_distance_efficient`. Phần chọn attractions có đường OR-Tools CP-SAT, nhánh địa lý và heuristic fallback. `last_solver_info`/`SOLVE_TRACE` có thể ghi đường giải, trạng thái và thời gian; do đó kết quả benchmark nên nói rõ đã chạy CP-SAT hay fallback. `locked` theo ID giúp giữ thành phần đã duyệt qua vòng repair.

**Kiểm tra baseline.** `_validate()` trả chín cờ: `budget`, `flight`, `room_type`, `cuisine`, `time`, `daily_attraction_count`, `meal_scheduling`, `no_duplicate_poi`, `opening_hours`. `budget` chỉ true khi flight path đầy đủ và tổng cost không quá budget. `time` xét giờ tham quan cộng thời gian di chuyển. `opening_hours` hiện chủ yếu kiểm tra chuỗi giờ có định dạng chứa dấu `-`; nó **chưa xác minh lịch đến từng điểm nằm trong giờ mở cửa**. `Evaluator` tính tỷ lệ cờ đạt, độ chính xác ngân sách, likes khớp tag và độ đa dạng tag. Đây là metric mô tả trong phạm vi code, không phải độ hài lòng thực tế.

**Giới hạn.** Toàn bộ itinerary không nằm trong một bài toán CP-SAT end-to-end. Một số nhóm ứng viên được chọn bằng quy tắc, sau đó mới chọn/tổ chức attractions. Thời gian ăn, traffic, giờ mở cửa chính xác, ngày nghỉ và khả năng đặt dịch vụ chưa được model đầy đủ. `constraints_passed = 9/9` chỉ chứng minh chín phép kiểm tra hiện có, không chứng minh mọi câu trong prompt. Phương án thiếu giá vé có thể trông rẻ; cần đọc cờ `flight` cùng `budget` và provenance giá.

**Việc tiếp theo.** Ở M4, biên dịch hard constraints từ ASTOR sang solver, kiểm tra hậu nghiệm từng requirement, thêm time windows và unsat explanation. Solver timeout hoặc fallback phải được ghi như trạng thái chưa chứng minh tối ưu. Metric nên tách hard feasibility, soft utility, data confidence, coverage yêu cầu và latency. Khi so phương pháp, dùng cùng ứng viên, seed và thời hạn giải.

## 9. Tournament, selector, phản hồi và repair PTS

**Vai trò trong tiến trình.** Sau pipeline một kế hoạch, dự án thêm khả năng tạo nhiều phương án để người dùng so sánh và phản hồi. `app/planning_service.py` có flow A/B cũ và tournament bốn phương án. `app/modules/plan_selector.py` so cặp; `preference_learner.py` học tag; `PlannerSolver.repair_plan()` giải lại khi người dùng từ chối thành phần. Đây là mốc phát triển từ lập kế hoạch một chiều sang vòng tương tác.

**Đã triển khai.** Flow A/B chạy qua CLI `learn` và web `/api/plan-options` → `/api/choose`. Tournament tạo A/B/C/D theo bốn strategy, summary và ưu/nhược tương đối. `PlanSelector.round_robin()` có thể dùng LLM judge và fallback composite score từ summary; source và lý do nên được đọc cùng kết quả. Partial approval nhận các category `flight`, `return_flight`, `hotel`, `restaurants`, `attractions`. Người dùng có thể chọn không duyệt một phần; solver loại ID liên quan rồi tìm lựa chọn thay thế. `feedback_history.csv` giữ lịch sử; `final_plans.csv` lưu kế hoạch chốt; `users.csv` giữ sở thích dài hạn.

**Tác động thực và giới hạn.** Một lựa chọn A/B không cho biết người dùng thích toàn bộ thành phần của plan thắng. Partial approval cho tín hiệu chi tiết hơn, nhưng approve/reject cũng chưa chỉ rõ lý do. Tournament có thể sinh phương án gần trùng nếu pool nhỏ. Fallback judge không phải bộ suy luận priority ASTOR; các category weights ở context chưa chắc ảnh hưởng điểm chọn. Nếu chỉ xét tổng chi phí hoặc likes, các điều kiện bắt buộc chưa được compiler hỗ trợ vẫn phải bị chặn từ trước.

**Việc tiếp theo.** M5 nên so phương án theo thứ tự: hard feasibility, priority tiers, utility mềm và sự đa dạng của tập lựa chọn. Trường hợp user từ chối cần ghi lý do có cấu trúc như giá, thời gian, loại dịch vụ hoặc không hợp sở thích. Chỉ cập nhật memory dài hạn khi có xác nhận; rejection của một candidate cụ thể trong chuyến hiện tại không nên tự thành dislike vĩnh viễn. Cần đo số vòng repair, tỷ lệ đổi phần đã duyệt, thời gian phản hồi và mức hài lòng sau chốt.

## 10. DISC Onboarding và Initial State

**Vai trò trong pipeline.** `app/disc_fusion/core/questionnaire.py`, `disc_scoring.py`, `category_weights.py`, `criterion_weights.py`, `initial_state.py` và dữ liệu trong `app/disc_fusion/data/` tạo hồ sơ sở thích ban đầu khi user chưa có lịch sử. API `GET /api/disc-questionnaire` trả câu hỏi; `POST /api/disc-onboarding` chấm và cấp/lưu profile. Prompt chuyến đi là nhánh đầu vào riêng: nó được dịch thành request, không dùng để cộng điểm DISC trong flow demo.

**Đã triển khai — ba loại điểm khác nhau.** Bộ hỏi có **đúng bảy câu**. Ba câu đầu gắn nhãn D/I/S/C: mỗi đáp án cộng một cho một nhãn; `disc_profile[X]` là số lần chọn X chia ba; khi hòa, `dominant_disc` theo thứ tự D, I, S, C. Đây là tỉ lệ lựa chọn trong bộ hỏi, **không phải chẩn đoán tính cách**. Category vector gồm `accommodation`, `restaurants`, `flights`, `attractions`, `local_mobility`: mỗi category bắt đầu bằng 1 rồi cộng `evidence` của đáp án ở **cả bảy câu**, sau đó chuẩn hóa tổng bằng 1. Criterion vector gồm `attribute_match`, `rating`, `budget`, `diversity`, `compactness`: bắt đầu mỗi tiêu chí bằng 1, cộng bằng chứng từ `preferences` bổ sung hoặc dùng `criterion_override` hợp lệ, rồi chuẩn hóa. Bảy đáp án không chấm trực tiếp vector criterion này.

**Giải thích và lưu trữ.** `ScoreResult.explanations` giữ đóng góp từng đáp án. Với `preferences: {}`, criterion raw scores là `1, 4, 4, 4, 3`, tương ứng `0.0625, 0.25, 0.25, 0.25, 0.1875` — các mức mặc định của quy tắc, không phải năm đánh giá được user nhập trực tiếp. `build_user_profile()` lưu answers, DISC profile, Initial State và metadata. Adapter cấp `user_id` số ở PTS, lưu DISC JSON dưới `disc_profiles/<user_id>.json`; `submission_id` bắt buộc giúp retry không tạo user trùng trong một môi trường dữ liệu. Code có process lock cho việc cấp hồ sơ.

**Mức trưởng thành và việc tiếp theo.** Code và test cho flow bảy câu đã có, nhưng tính dự báo của bộ hỏi chưa được hiệu chuẩn trên người dùng thật. Category weights là mức ưu tiên tương đối, **không phải tỷ lệ phân chia tiền** hay quyền bỏ qua hạng mục. `PTSOnboardingProfile` v2 trong module nguồn là hợp đồng khác với profile của endpoint demo; nên thống nhất schema/version trước khi mở rộng. Cần version questionnaire, ghi nguồn của prior/override, kiểm tra độ ổn định khi đổi câu chữ và so cold-start với baseline không dùng DISC.

## 11. Fusion Layer, ASTOR handoff và cổng tương thích

**Vai trò trong pipeline.** `app/disc_fusion/integration.py` chuyển `TravelQuery` và profile PTS/DISC thành `StructuredTravelRequest`, gọi `PreferenceConstraintFusion`, kiểm tra `AstorInput` và xác định legacy planner hiện có thể thực thi đến đâu. Đây là module trung tâm của mốc DISC–ASTOR: nó không lập lịch thay solver, mà giữ sở thích, requirement và bằng chứng trong một IR có thể kiểm tra.

**Structured request và ngân sách.** `adapt_request()` giữ toàn bộ `TravelQuery` trong `pts_extension.original_query`, gồm budget USD nội bộ. Context giữ destination, duration, party size, category loại trừ và budget khi scope có chứng cứ. Requirement từ prompt chỉ mang modality khi có exact evidence span từ LLM; requirement caller gửi có source, unit và modality tường minh. Số tiền gốc/currency/scope/period được giữ để tránh quy đổi hai lần. Thiếu hoặc mâu thuẫn scope dẫn đến clarification; compatibility gate hiện chỉ công nhận trần tổng chi phí **cho cả nhóm, cả chuyến** ở dạng baseline xử lý được.

**Fused IR 1.1.** `PreferenceConstraintFusion.fuse()` kiểm tra profile/request cùng user ID, vector hợp lệ; tạo `initial_category_weights`, `effective_category_weights`, `global_criterion_weights`, `effective_criterion_weights`, active/inactive/overridden preferences, constraint candidates, priority evidence, conflict report và decision trace. Fusion **không chấm lại DISC**. Category applicability có thể bỏ flight khi trip không bay hoặc accommodation khi không qua đêm; mặc định `identity` giữ nguyên vector nếu mọi category vẫn áp dụng. Multipliers chỉ hợp lệ khi có nguồn và lý do. Criterion toàn cục được chiếu sang attractions khi thiếu vector chuyên biệt; Fusion không tự bịa vector cho flight, hotel, restaurant hay mobility. Equivalent preferences được gộp; requirement bắt buộc có thể ghi đè sở thích trái chiều; xung đột còn lại đòi clarification. `fusion_numeric.py` xử lý unit, tiền, khoảng số và mâu thuẫn miền.

**ASTOR handoff 1.0.** `prepare_astor_input()` kiểm tra schema, evidence references, source/scope, giá trị bắt buộc, unit và semantic objective trùng; sau đó tạo `AstorInput` với readiness `invalid_ir`, `requires_clarification`, `ready_with_pending_data_binding` hoặc `ready_for_formalization`. **Đây là validation và đóng gói đầu vào; chưa có ASTOR formalizer, typed AST, priority graph, candidate binder hay compiler CP-SAT tổng quát.** Readiness không chứng minh plan khả thi.

**Legacy compatibility.** `legacy_compatibility()` xem các candidate `must`/`must_not`. `CTX_BUDGET` theo nhóm/cả chuyến là mapping chính được cho phép; yêu cầu bắt buộc khác và no-flight được liệt kê là unsupported rồi block. `status = unsupported_legacy_execution` nghĩa IR có thể hợp lệ nhưng PTS baseline không đủ sức thực thi. Preference mềm chưa map được được giữ trong IR/report mà không tự nâng thành hard constraint. Đây là tiến độ chính xác: tầng biểu diễn và chặn an toàn đã có; thực thi ASTOR vẫn là mốc tiếp theo.

**Việc tiếp theo.** M3 nên tạo typed AST và phân cấp Hard/Strong Soft/Weak Soft có evidence, kiểm tra priority graph/mâu thuẫn ngữ nghĩa. M4 cần binding tên POI/đơn vị/scope vào candidate, biên dịch hard/soft constraints vào solver, tối ưu có thứ tự và kiểm tra hậu nghiệm. Mỗi requirement bắt buộc phải được compiled hoặc bị block có lý do; không được báo `completed` chỉ vì IR “ready”.

## 12. Tích hợp DISC–Fusion vào pipeline PTS

**Đường chạy hiện tại.** `plan_trip_disc_fusion()` trong `app/planning_service.py` parse prompt, encode hồ sơ PTS, nạp DISC JSON, gọi `prepare_fusion()`, đọc handoff và compatibility. Nếu `invalid_ir`, `requires_clarification` hoặc `unsupported_legacy_execution`, API trả `downstream_execution = blocked` mà không gọi retrieval/solver. Nếu qua gate, `effective_pts_profile()` tạo profile PTS transient từ **active** IR preferences và attraction criterion weights; `_prepare()` dùng query/profile/weights override để tìm, rerank và giải bằng PTS nền. Kết quả trả `ir`, `handoff`, `compatibility`, `downstream_execution`, `plan` và session khi có plan.

**Các tín hiệu đã tác động.** Active attraction `visit_type` đi vào likes/dislikes, ảnh hưởng reranker và tag score khi candidate tags khớp. `attribute_match`, `rating`, `budget` ở attractions ánh xạ sang `preference`, `rating`, `cost` của reranker. Active restaurant `dining_style` ở nhóm giá rẻ/đơn giản có thể bật sắp xếp ưu tiên chi phí. Test frozen-candidate trong `tests/disc_fusion/test_pts_integration.py` chứng minh các thay đổi này có thể đổi ranking hoặc lựa chọn restaurant trong điều kiện kiểm soát.

**Các tín hiệu chưa tác động đầy đủ.** Năm category weights được truyền trong IR và selector context nhưng PTS chưa có utility toàn chuyến dùng trực tiếp chúng. Global criterion vector chưa thành objective chung; `diversity`, `compactness`, nhiều preference hotel/flight/mobility và specialty không khớp tag còn là metadata hoặc unsupported. `docs/PREFERENCE_PROPAGATION_CONTRACT.md` là ma trận mapping chi tiết. Vì vậy “Fusion đã nối vào PTS” là đúng ở mức đường chạy và một số sở thích, còn “mọi trọng số DISC đã tối ưu lịch trình” là sai theo code hiện tại.

**Đọc response đúng.** `status` là trạng thái Fusion/handoff/gate; `downstream_execution` là kết quả chạy PTS (`completed`, `constraint_violation`, `blocked`, `blocked_missing_candidates`). Sau `completed`, vẫn phải xem nguồn/candidate counts và chín cờ trong `plan.itinerary.constraints_passed`. `ready_with_pending_data_binding` chỉ nói còn tham chiếu chờ gắn dữ liệu; `ready_for_formalization` chỉ nói cấu trúc sẵn cho formalizer tương lai. Không trạng thái nào xác nhận đặt được dịch vụ du lịch thật.

## 13. Trip session và lifecycle

**Vai trò trong pipeline.** `app/disc_fusion/session.py` giữ trạng thái chuyến đi giữa plan, tournament, partial approval, đổi requirement và finalize. `app/disc_fusion/lifecycle.py` nối session với các thuật toán PTS hiện có. Session tránh chấm lại DISC sau mỗi thao tác và cho phép kiểm soát revision.

**Đã triển khai.** `TripSessionState` giữ session/user/request ID, query gốc, profile snapshot/reference, structured request, toàn bộ Fused IR, handoff/gate status, requirements, category loại trừ, budget scope, top-k, current plan, options, tournament result, approved component locks, feedback history, revision và status. File JSON được ghi bằng atomic replace; lock trong process bảo vệ ghi. Tạo plan DISC–Fusion hợp lệ sẽ tạo session với revision 0. Các endpoint session nhận `session_id`, `user_id`, expected `revision`; revision cũ hoặc sai user bị từ chối.

**Vòng tương tác.** Session tournament dựng bốn strategy trên active IR profile, chỉ dùng phương án đạt baseline checks rồi lưu winner/options. Partial approval nhận label, approved/rejected categories và rejected candidate IDs; approved IDs được khóa, repair dùng lại IR và kiểm tra khóa sau giải. Nếu thành phần đã duyệt thay đổi, current plan cũ được giữ, status yêu cầu unlock clarification. `change_requirements()` re-fuse từ persistent profile; request mới hợp lệ làm plan/options cũ mất hiệu lực. Requirement bắt buộc chạm phần đã khóa được báo conflict. `finalize()` chốt plan; chỉ tag học dài hạn được chỉ định tường minh mới ghi vào PTS memory. Artifact `outputs/disc_fusion_lifecycle_evaluation.json` kiểm tra chuỗi revision `0→1→2→3`, repair giữ IR, profile không bị đổi do trip override và chuyến thứ hai tách session.

**Giới hạn và việc tiếp theo.** `user_id` chỉ là khóa dữ liệu, chưa là xác thực. Lock chỉ trong một process; chạy nhiều worker có thể gây race trên CSV/JSON. Session chưa có transactional event log, expire policy hoặc migration đầy đủ. Nên chuyển sang shared database có optimistic locking, lưu audit event bất biến và xác nhận danh tính trước khi mở Internet. UI cần diễn giải category nào bị lock, vì sao conflict, và cách user cho phép mở khóa.

## 14. HTTP API, giao diện và demo local

**Bề mặt ứng dụng.** `backend/server.py` cung cấp `/api/plan`, `/api/plan-options`, `/api/choose`, `/api/tournament`, `/api/partial-approval`, `/api/accept-plan`, survey, DISC questionnaire/onboarding, trip session, đổi requirements và các endpoint kiểm tra CLI/Gemini/LLM. `frontend/` có giao diện PTS gốc; `frontend/gemini_demo.html` cùng script riêng hiển thị prompt, bộ hỏi DISC, profile, Fusion IR, handoff, pipeline và kế hoạch. `app/main.py` có CLI `generate`, `plan`, `learn`, `tournament`, `demo`; `plan --mode disc_fusion` dùng cùng adapter Fusion.

**Demo sandbox.** `run_sandbox_demo.ps1` dùng `data/sandbox/`, tắt live providers, sao chép dịch vụ Đà Nẵng và tạo chuyến bay TP.HCM ↔ Đà Nẵng giả lập cho 120 ngày. Profile/session/feedback của demo không ghi vào `data/generated/`. Gemini key là tùy chọn; khi không có hoặc gọi model thất bại, pipeline có fallback local. `run_gemini_demo.ps1` chọn Gemini API text provider cho demo; bên ngoài launcher này, Claude CLI là provider mặc định. `/api/llm-check` phải báo `ok: true`, `source: gemini_api` nếu muốn chứng minh một lượt text đã qua Gemini; `/api/gemini-check` kiểm tra embedding riêng.

**Giới hạn và việc tiếp theo.** Flight sandbox là fixture, không phải giá hoặc vé đặt được. Local CSV hiện thiếu flight nên demo khác tuyến có thể ra plan không hoàn chỉnh. Backend là HTTP server local, chưa có authentication, rate limiting, queue cho provider chậm hoặc quan sát production. UI nên đưa `blocked`, `requires_clarification`, `constraint_violation` và thiếu candidate thành trạng thái người dùng hiểu được; đừng dùng wording khiến “plan generated” bị hiểu thành booking đã xác nhận.

## 15. Simulator, môi trường RL và DQN

**Vai trò trong tiến trình.** `app/simulator/` tạo hidden user profile, utility và phản hồi thành phần; `app/rl/` mô hình hóa bước sửa kế hoạch như MDP. Đây là tuyến nghiên cứu nhằm chọn hành động repair tốt hơn vòng quy tắc cố định. Nó **chưa được nối làm policy mặc định** của `/api/partial-approval` hoặc lifecycle web.

**Đã triển khai.** `PlanRepairEnv` giữ task, plan, feedback, state, action mask và reward. Simulator duyệt/từ chối flight/hotel/restaurant/attraction theo tiêu chí quan trọng của hồ sơ ẩn, ngưỡng hài lòng, chi phí và điều kiện bắt buộc. Lý do từ chối có thể chỉ được tiết lộ một phần; profile ẩn không đưa cho agent. `app/rl/action_space.py` có 13 hành động cấp cao: giữ/chốt plan, sửa từng category, giảm chi phí, giảm quãng đường/thời gian, mở rộng candidate pool, tăng ưu tiên sở thích/giá. Action mask ngăn sửa phần đã duyệt hoặc hành động không hợp lệ. DQN gồm Q-network, Adam, replay buffer, target update và script train; `eval/rl_harness.py` so với các policy quy tắc/random và `eval/rl_ablation.py` hỗ trợ ablation.

**Ranh giới kết quả.** DQN chọn **sửa cái gì**, còn reranker và solver quyết định ứng viên thay thế. Test cho module và script đánh giá có, nhưng checkout không có `eval/results/rl/` hay checkpoint/kết quả nhiều seed được commit để kết luận DQN hơn baseline. Simulator do nhóm thiết kế có thể tạo distribution rất khác phản hồi người thật; điểm cao trên cùng simulator có nguy cơ chỉ phản ánh việc học giả định của mô hình mô phỏng.

**Việc tiếp theo.** M6 nên bắt đầu ở shadow mode: policy đề xuất hành động trong session, baseline vẫn thực thi; log so hard violations, broken locks, latency, số vòng và chất lượng sửa. Chỉ sau khi vượt baseline trên holdout nhiều seed và nhiều giả định simulator mới canary có fallback. Mọi action cần reason, action mask cứng và rollback; đánh giá người thật phải tách khỏi dữ liệu train.

## 16. Test, benchmark và mức bằng chứng hiện có

**Hạ tầng.** `tests/` có 18 module test trong checkout, bao gồm PTS pipeline, translator, evaluation protocol, RL, DISC scoring/Fusion/normalization, integration và HTTP lifecycle. `eval/` có static benchmark, scalability, personalization, ablation, multi-city, RL harness, thống kê bootstrap/McNemar/Wilcoxon và flight snapshot. Các script tạo khả năng đánh giá; bản thân sự có mặt của script không phải kết quả benchmark.

**Kết quả đã kiểm tra.** Bộ test chạy bằng Python 3.12 đạt **129/129**. `outputs/disc_fusion_integration_evaluation.json` là một request offline synthetic seed 7, kiểm tra legacy và DISC–Fusion cùng đi qua pipeline; handoff `ready_with_pending_data_binding`, compatibility `ready` trong fixture đó. `outputs/disc_fusion_lifecycle_evaluation.json` ghi onboarding, plan, tournament, repair, finalize, returning user và chuyến thứ hai trên fixture riêng. Các artifact này chứng minh tích hợp phần mềm và trạng thái session, không đo live accuracy hoặc mức hài lòng.

**Chưa có bằng chứng trong checkout.** Không có thư mục `eval/results/` tại thời điểm rà soát, nên báo cáo không gán tỷ lệ thắng, p-value hoặc độ tăng utility cho các benchmark tĩnh, nhiều thành phố hay DQN. Live provider chưa được kiểm chứng bằng bộ dữ liệu chuẩn trong lượt rà soát này. Các số liệu về “nhiều thành phố” cần gắn đúng dataset; `data/generated/` hiện chứa dịch vụ cho Đà Nẵng và Hà Nội, không nên lặp lại mô tả cũ về tám thành phố như trạng thái của chính CSV đang checkout.

**Giao thức cần cho mốc tiếp theo.** Đánh giá bốn biến thể trên cùng request, ứng viên, seed và snapshot: PTS baseline; PTS + DISC; PTS + ASTOR; PTS + DISC + ASTOR. Tách train/validation/test theo user. Chọn model trên validation; dùng test cho đánh giá cuối. Ghi commit, dataset hash, flight snapshot, provider source, seed, timeout, CP-SAT/fallback path và các ca thất bại. Chỉ số nên gồm hard feasibility, coverage requirement, preference utility, repair success, số vòng tương tác, chi phí, quãng đường, latency và kiểm định paired với khoảng tin cậy. Nghiên cứu người dùng thật cần đánh giá cặp plan mù nguồn để tránh hiệu ứng kỳ vọng.

## 17. Các mốc phát triển tiếp theo

| Mốc | Sản phẩm cần có | Điều kiện nghiệm thu đề xuất |
|---|---|---|
| Gần hạn: ổn định nền | Dataset/snapshot có version, flight fixture rõ, status UI, CI | Reproduce 129 test; không có plan “completed” khi thiếu dữ liệu bắt buộc; log đầy đủ nguồn |
| M3: formalization ASTOR | Typed AST, priority graph, trace từ prompt/profile, conflict report | Không tự nâng modality; schema migration; test phủ budget scope, phủ định, khoảng số và semantic conflict |
| M4: binding và compiler | Map AST sang ứng viên, ràng buộc CP-SAT, post-solve check | Mỗi hard requirement được compile hoặc block; có unsat explanation; không che timeout/fallback |
| M5: chọn phương án theo priority | Judge/selector xét hard trước soft, utility xuyên category | Sensitivity tests; giải thích trade-off; cùng pool cho so sánh baseline |
| M6: RL repair | Policy interface, shadow mode, action log, fallback | Không tăng hard violation/broken lock; nhiều seed/holdout; canary có rollback |
| M7: đánh giá độc lập | Benchmark paired và user study | Dataset/split khóa trước, khoảng tin cậy, báo cả thất bại, kiểm tra live data mẫu |

Thứ tự trên đi theo rủi ro kỹ thuật. Trước khi tối ưu sự hài lòng, hệ thống cần biết dữ liệu nào đáng tin, requirement nào đã được thực thi và plan nào thực sự thỏa hard constraints. Trước khi dùng DQN trong vòng phản hồi thật, cần một môi trường repair có kiểm tra ràng buộc và nguồn dữ liệu ổn định. Năm category weights chỉ nên được tuyên bố có tác động toàn chuyến sau khi objective xuyên category và các sensitivity tests được triển khai.

## 18. Kết luận

PTS hiện có pipeline lập kế hoạch, web/CLI, fallback dữ liệu/AI, tournament và repair hoạt động trong phạm vi demo. DISC Onboarding đã tạo hồ sơ có giải thích từ bảy câu; Fusion IR 1.1 hợp nhất hồ sơ, request và requirement có provenance; ASTOR handoff 1.0 kiểm tra đầu vào; compatibility gate tránh giả vờ rằng legacy planner hiểu mọi yêu cầu bắt buộc. Trip session giữ IR qua các vòng tương tác. RL/DQN đã có nguyên mẫu offline, chưa được đưa vào luồng web. Test hiện qua 129 trường hợp, nhưng artifact đánh giá mới ở mức tích hợp synthetic.

Đóng góp tiếp theo quan trọng nhất là biến ý nghĩa đang được giữ trong IR thành constraint và objective **được solver thực thi, kiểm tra hậu nghiệm và đánh giá độc lập**. Khi cập nhật báo cáo này, nên ghi rõ mỗi thay đổi thuộc mức biểu diễn, thực thi hay đánh giá để tiến độ kỹ thuật không bị đánh đồng với chất lượng sản phẩm.

**Nguồn đối chiếu chính trong repo:** `app/planning_service.py`, `app/config.py`, `app/schemas/travel.py`, `app/modules/`, `app/solver/planner_solver.py`, `app/disc_fusion/`, `app/rl/`, `app/simulator/`, `backend/server.py`, `frontend/`, `tests/`, `eval/`, `outputs/`, `README_DISC_FUSION.md`, `docs/DISC_FUSION_INTEGRATION.md`, `docs/PREFERENCE_PROPAGATION_CONTRACT.md`, `docs/TRIP_SESSION_STATE.md`, `docs/M3_INTEGRATION_READINESS.md`.

# ASTOR trong PTS Travel Planning

PTS nhận câu yêu cầu tiếng Anh tự do. Người dùng có thể viết theo cách tự nhiên, còn hệ thống phải giữ được điều kiện bắt buộc, điều mong muốn và thứ tự ưu tiên có căn cứ trong câu. Bản thử nghiệm áp dụng các quy tắc dưới đây cho tập lịch do PTS sinh trong sandbox.

## 1. Quy tắc gán hard, strong soft và weak soft

| Mức | Khi nào dùng | Ví dụ tiếng Anh | PTS xử lý |
| --- | --- | --- | --- |
| **Hard** | Người dùng đặt trần, yêu cầu bắt buộc hoặc cấm rõ ràng | `The total cost cannot exceed VND 8.5 million.` | Lịch phải qua điều kiện trước khi được xếp hạng. `must` và `must_not` biểu diễn yêu cầu và điều cấm trong phạm vi được hỗ trợ. |
| **Strong soft** | Sở thích có căn cứ cho thấy được ưu tiên hơn điều khác | `Seafood matters more than staying within my target.` | Đặt hải sản ở tầng cao hơn mốc chi mong muốn. Lịch vẫn có thể hợp lệ dù thiếu hải sản. |
| **Weak soft** | Sở thích linh hoạt, được xếp thấp rõ ràng hoặc chưa có căn cứ để đặt lên tầng cao | `Seafood is optional.` | Đưa vào tầng thấp. Nếu mọi sở thích đều chưa có thứ tự, đưa tất cả vào cùng một tầng. |

- **Thứ tự xuất hiện.** Vị trí của một sở thích trong câu không tạo ưu tiên. Ví dụ `Staying within 40 km matters more to us than visiting an architectural site. Seafood is optional.` cho quan hệ *trong 40 km > kiến trúc*. Theo quy tắc đang dùng, hải sản vào tầng yếu nhất cùng kiến trúc nếu chưa có căn cứ xếp riêng.
- **Căn cứ và phạm vi.** Ghi lại đoạn câu, đối tượng, phép so sánh, đơn vị và phạm vi. Ưu tiên rõ ở chuyến hiện tại được xét trước sở thích hồ sơ xung đột. DISC và Fusion vẫn cung cấp ngữ cảnh cá nhân hóa, còn điểm hồ sơ không tự nâng một sở thích thành hard.
- **Chưa rõ hard hay soft.** Với điều kiện thuộc nhóm điểm tham quan hoặc món ăn mà preview hỗ trợ, PTS có thể giữ nhãn tạm `hard_or_soft` hoặc `avoid_hard_or_soft`. Nếu trong nhóm lịch đồng hạng tốt nhất có lịch thỏa cả cách hiểu bắt buộc thì chọn lịch đó. Nếu nhóm này đều vi phạm cách hiểu bắt buộc, preview hỏi lại. Câu ngoài phạm vi, có mâu thuẫn hoặc có điều kiện chưa xác minh có thể bị chặn ngay ở preprocessing để rà lại.

### Ngân sách và khoảng cách

| Câu hoặc thông số | Cách hiểu trong bản thử nghiệm |
| --- | --- |
| `I'm thinking around VND 8 million.` | `budget_target` là soft, đang được biểu diễn bằng ngưỡng `chi phí ≤ 8.000.000 VND`. Lịch đắt hơn có thể vẫn được xét. |
| `The total cost cannot exceed VND 8.5 million. Ideally, I'd keep it within VND 7.5 million.` | Giữ hai điều kiện riêng. `budget_cap` 8,5 triệu là hard. `budget_target` 7,5 triệu là soft, thuộc tầng nào tùy căn cứ ưu tiên. Bộ đọc giữ khác biệt giữa `under` (`<`) và `at most` (`≤`) khi nhận diện được câu. |
| `Keep the cost as low as possible.` | Ngữ nghĩa là tối thiểu hóa giá. Preview có `price_first` khi người dùng nêu rõ giá được ưu tiên trước các soft khác và adapter xác minh được căn cứ. Với một mốc mềm, hai lịch cùng đạt hoặc cùng vượt mốc có cùng điểm vi phạm cho mốc đó. |
| Trần 8 triệu, có thể lên 9 triệu nếu khách sạn cách trung tâm tối đa 2 km | Đây là một hard có ngoại lệ. Chỉ lịch trong khoảng trên 8 tới 9 triệu cần số đo để xác nhận ngoại lệ. Cụm `near the city center` tự nó chưa đủ để suy ra ngưỡng 2 km. |
| `search_budget_vnd` | Giới hạn dùng để **sinh ứng viên**, bắt buộc khi câu chưa có trần hard. Giữ cùng giá trị khi so hai selector. Thay đổi giới hạn này có thể thay đổi tập lịch tìm được. |

Bộ đọc ngân sách đang hỗ trợ các mẫu tiếng Anh có số tiền VND cho **cả nhóm, toàn chuyến**. Trần cá nhân, các cách diễn đạt chưa được hỗ trợ và đơn vị tiền khác cần được kiểm tra riêng. Giới hạn di chuyển dạng soft cần có số km và chọn `distance_metric: "pts_sightseeing_route_estimate"` cho tuyến tham quan PTS ước tính. Ngoại lệ khách sạn cần chọn `hotel_center_metric: "pts_straight_line"` để dùng khoảng cách đường chim bay đến tọa độ trung tâm của PTS. Nếu thiếu dữ liệu cần thiết để xác minh, ứng viên được ghi lý do `missing:<id>`.

## 2. Từ câu người dùng đến lịch được chọn

1. **Preprocessing.** Bộ đọc VND xử lý các câu ngân sách được hỗ trợ. Nhãn tay hoặc LLM trích xuất điều kiện tham quan, ẩm thực, mốc km và ưu tiên. Bộ kiểm tra đối chiếu đoạn trích với câu gốc và kiểm tra một số mẫu hard được hỗ trợ. Chuyến đi gồm tuyến, ngày, số ngày và số người hiện được truyền riêng trong `trip`.
2. **Fusion và bàn giao.** Fusion ghép thông tin chuyến này với hồ sơ. `prepare_astor_input()` kiểm tra và bàn giao các điều kiện có cấu trúc, lưu căn cứ và báo dữ liệu còn thiếu. Bản thử nghiệm dùng schema gọn và chưa cần cây AST JSON đầy đủ.
3. **Sinh, lọc rồi xếp hạng.** Preview sinh các phương án từ bốn chiến lược PTS, lọc lịch thiếu hoặc vi phạm kiểm tra bắt buộc, rồi tính vector `(số vi phạm tầng cao, số vi phạm tầng thấp, tổng chi phí)` nếu có hai tầng. So từ trái sang phải. Nếu có yêu cầu ưu tiên giá rõ ràng, `price_first` đưa chi phí lên đầu sau khi lọc hard. Nếu hết lịch xác minh được, trả `no_verified_candidate` kèm lý do.

Ví dụ, cả A và B đều dưới trần 8,5 triệu. Người dùng ưu tiên mốc 7,5 triệu trước hải sản. A giá 7,4 triệu, thiếu hải sản, nên có vector `(0, 1, 7.400.000)`. B giá 7,8 triệu, có hải sản, nên có vector `(1, 0, 7.800.000)`. A thắng ở tầng đầu. Hai lịch cùng đạt 7,5 triệu sẽ được xét tiếp bằng tiêu chí hải sản.

### Phạm vi của bản bàn giao

Lexicographic đang **chọn trên tập lịch đã sinh**. Endpoint trả `legacy_score_winner` từ bộ điểm tổng hợp chạy trên cùng lần sinh ứng viên. Đây là đối chứng cho bước chọn trong preview. Tournament PTS đầy đủ còn có các bước khác. Tối ưu từng tầng bên trong CP-SAT, tự sinh thêm lịch khi tập hợp lệ rỗng và áp dụng Lexicographic vào luồng sửa/chốt trên web vẫn là phần tiếp theo.

## 3. Leader chạy preprocessing

Các lệnh dưới đây dùng PowerShell và Python 3.12. Nhánh `feat/astor` là tên nhánh bàn giao dự kiến. Chạy lệnh clone sau khi nhánh được push. Nếu đã có repo, chạy `git fetch origin` rồi `git switch feat/astor` để lấy nhánh lần đầu.

```powershell
git clone --branch feat/astor https://github.com/Phuctqt123/PTS_TRAVELPLANNING.git
Set-Location PTS_TRAVELPLANNING
py -3.12 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt
& $python -B -X utf8 -m scripts.check_astor_preprocessing
```

Đường offline dùng nhãn có sẵn và kiểm tra năm ca gồm một mốc mềm, hai mốc ngân sách, hải sản tùy chọn, hải sản bắt buộc và ngoại lệ khách sạn. Đầu ra mong đợi có `passed: 5` và `total: 5`. Script in kết quả ra màn hình và dùng mã thoát khác 0 nếu có ca sai. Bước này chạy độc lập với dữ liệu vé.

Để đo đường đọc câu bằng model thật, dùng tài khoản hoặc key có sẵn của team. Với Claude CLI đã đăng nhập, đặt `$env:LLM_PROVIDER = 'claude_cli'`. Với Gemini, đặt `$env:LLM_PROVIDER = 'gemini_api'`, nạp `GOOGLE_API_KEY` vào phiên PowerShell và đặt `GEMINI_LLM_MODEL` nếu team dùng model riêng. Giữ key ngoài Git. Chạy một ca để kiểm tra kết nối trước, rồi chạy đủ năm ca. Mỗi ca dùng một yêu cầu text.

```powershell
& $python -B -X utf8 -m scripts.check_astor_preprocessing --use-model --case seafood_optional
& $python -B -X utf8 -m scripts.check_astor_preprocessing --use-model
```

## 4. Leader chạy từ câu yêu cầu đến lịch PTS

### Chạy thử offline với tuyến TP.HCM – Đà Nẵng

Tại thư mục repo, mở một cửa sổ PowerShell để chạy server. Cấu hình sau dùng CSV dịch vụ có sẵn và vé giả lập trong `data/sandbox/`. Đặt provider Gemini với key bỏ trống để chạy đường offline, kể cả khi máy đã cài Claude CLI.

```powershell
$python = '.\.venv\Scripts\python.exe'
$env:LLM_PROVIDER = 'gemini_api'
Remove-Item Env:GOOGLE_API_KEY -ErrorAction SilentlyContinue
$env:PTS_SANDBOX_MODE = '1'
$env:PTS_DATA_DIR = Join-Path $PWD.Path 'data\sandbox'
$env:USE_LIVE_FLIGHTS = '0'
$env:USE_LIVE_TRANSPORT = '0'
$env:USE_LIVE_ATTRACTIONS = '0'
$env:USE_LIVE_RESTAURANTS = '0'
$env:USE_LIVE_HOTELS = '0'
$env:USE_OSRM = '0'
& $python -B -X utf8 -m scripts.init_local_sandbox
& $python -B -X utf8 web_app.py --host 127.0.0.1 --port 8010
```

Trong cửa sổ PowerShell khác, gọi API preview. Ví dụ có nhãn tay để kiểm tra luồng từ yêu cầu tới lịch và đối chiếu điểm của hai selector.

```powershell
$body = @{
    query = "The total cost cannot exceed VND 20 million. I'd like a seafood meal."
    trip = @{
        origin = 'Ho Chi Minh City'
        destination = 'Da Nang'
        days = 3
        occupancy = 2
        depart_date = (Get-Date).AddDays(10).ToString('yyyy-MM-dd')
    }
    user_id = 2147483647
    annotations = @{
        conditions = @(@{
            id = 'seafood'
            target = 'cuisine'
            operator = 'contains'
            value = 'seafood'
            modality = 'prefer'
            evidence_span = "I'd like a seafood meal."
        })
    }
}
$previewUrl = 'http://127.0.0.1:8010/api/astor-preview'
$preview = Invoke-RestMethod -Uri $previewUrl -Method Post `
    -ContentType 'application/json; charset=utf-8' -Body ($body | ConvertTo-Json -Depth 8)
$preview | Select-Object status, winner, legacy_score_winner, soft_tiers, scores, rejected
```

Để chạy **English → LLM → Fusion → sinh lịch → chọn lịch**, cấu hình provider thật ở cửa sổ server và khởi động lại server với cờ sandbox. Trong cửa sổ gửi yêu cầu, dùng lại `$body` và `$previewUrl` từ ví dụ trên.

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:8010/api/llm-check'
$body.Remove('annotations')
$body['use_model'] = $true
$preview = Invoke-RestMethod -Uri $previewUrl -Method Post `
    -ContentType 'application/json; charset=utf-8' -Body ($body | ConvertTo-Json -Depth 8)
$preview.handoff.constraint_candidates
$preview | Select-Object annotation_source, status, winner, soft_tiers, scores, rejected
```

Kiểm tra `ok` và `source` trong phản hồi `/api/llm-check`, sau đó xem điều kiện đã trích xuất, tầng ưu tiên, lý do loại và lịch thắng. Trang web demo DISC có luồng riêng. Gọi `/api/astor-preview` để xác nhận đường ASTOR.

### Chạy trên dữ liệu Hà Nội của team

1. Chuẩn bị một thư mục CSV snapshot riêng theo schema PTS, có `users.csv`, `reviews.csv`, `hotels.csv`, `restaurants.csv`, `attractions.csv` và `flights.csv`. Bản clone có dữ liệu dịch vụ mẫu Đà Nẵng. Bộ ca Hà Nội và snapshot dùng để đánh giá cần lấy từ bộ dữ liệu nghiên cứu của team.
2. Dùng cấu hình server ở trên nhưng trỏ `PTS_DATA_DIR` tới thư mục Hà Nội và bỏ lệnh `scripts.init_local_sandbox`. Giữ các cờ live tắt khi đo trên snapshot cố định. Sửa `trip` theo ca thử, kể cả số người và ngày đi. Dữ liệu cần đủ chuyến đi và về đúng tuyến, đúng ngày. Nhánh hiện tại tìm vé về vào **ngày đi + `days - 1`**. Script kiểm tra preprocessing vẫn chạy được khi chưa có vé. Preview kiểm tra lịch hoàn chỉnh và sẽ báo lý do loại ứng viên nếu thiếu vé.
3. Khi làm benchmark, cố định snapshot, danh sách ca, phiên bản code/model, tỷ giá `USD_TO_VND`, đầu vào hồ sơ và giới hạn sinh ứng viên. Tách **độ đúng của preprocessing** khỏi **tỷ lệ có ứng viên qua hard** và **tỷ lệ chọn đúng thứ tự ưu tiên khi có ứng viên phù hợp**. Dùng tập câu tiếng Anh đã được rà nhãn độc lập để đo khả năng hiểu câu mới. Hai số 71/120 và 85/120 thuộc phép thử trên checkout cũ, chưa phải kết quả của nhánh này trên Hà Nội.

Với mỗi lần chạy, chỉ cần giữ commit, provider/model hoặc nguồn nhãn, định danh snapshot, cấu hình chạy, các số tổng hợp và một vài ca lỗi kèm lý do. Các file phản hồi đầy đủ và cache có thể để ngoài repo. Xem thêm [chi tiết kỹ thuật và cách kiểm tra](docs/M3_INTEGRATION_READINESS.md) và [hướng dẫn DISC/Fusion](README_DISC_FUSION.md).

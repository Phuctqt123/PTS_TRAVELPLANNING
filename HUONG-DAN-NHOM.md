# Hướng dẫn cho nhóm PTS

## 1. Cài đặt (Windows, Python 3.12)

Chạy từng lệnh trong thư mục gốc của repo:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -c "import ortools; print(ortools.__version__)"
.venv\Scripts\python.exe -m pytest -q
```

- Luôn chạy bằng Python trong `.venv`. Nếu thiếu OR-Tools, code **không báo lỗi** mà tự chuyển sang heuristic, nên kết quả sẽ khác.
- Không cần API key để chạy test. Nếu cần lấy dữ liệu thật, đặt biến môi trường `SERPAPI_KEY`. Không commit key, và không đưa `data/cache/` lên git.

## 2. Mỗi hướng một nhánh

Tạo nhánh từ nhánh chung mà nhóm thống nhất, rồi mở pull request khi xong.

| Hướng | Tên nhánh gợi ý | Nên đọc trước |
|---|---|---|
| DISC | `feature/disc-weights` | `app/modules/onboarding_survey.py`, `preference_encoder.py`, `preference_updater.py` |
| ASTOR (ràng buộc cứng và mềm) | `feature/astor` | `app/modules/translator.py`, `app/solver/planner_solver.py` |
| DQN | `feature/dqn-improve` | `app/rl/`, `app/simulator/`, `eval/rl_harness.py` |
| Trọng tài | `feature/judge` | `app/modules/plan_selector.py`, `comparison.py` |

Nhánh kết hợp DISC và ASTOR nên tạo sau khi hai nhánh riêng đã qua test.

## 3. Cần thống nhất trước khi ghép DISC với ASTOR

- **DISC chưa có trong code.** Các file ở bảng trên là nơi dự kiến ghép vào.
- DISC cho 5 trọng số theo **hạng mục**: chuyến bay, chỗ ở, nhà hàng, điểm tham quan, di chuyển.
- Hệ thống hiện dùng 5 trọng số theo **tiêu chí**. Cách đổi từ hạng mục sang tiêu chí vẫn chưa chốt.
- Để biết phần nào làm kết quả thay đổi, chạy bốn bản: hiện tại, chỉ DISC, chỉ ASTOR, DISC + ASTOR. Giữ nguyên dữ liệu, seed và danh sách yêu cầu.
- Lưu trọng số trước và sau khi ASTOR xử lý cho từng yêu cầu, để so được chúng khác nhau ở đâu.

## 4. Dữ liệu: rất dễ nhầm

| Thư mục | Nội dung | Dùng khi |
|---|---|---|
| `data/generated/` | Dữ liệu nhiều thành phố (bản mới) | Thử nghiệm mới |
| `data/generated/_backup_truoc-PTS_Multi_2026-11-06/` | 3 file CSV Đà Nẵng cũ | Tái lập B1–B3 và DQN cũ |
| `data/raw/PTS_Multi_2026-11/` | Dữ liệu gốc | Kiểm tra lại khâu tiền xử lý |

Để tái lập kết quả cũ, chép 3 file CSV Đà Nẵng vào `data/generated/` **trên một bản clone riêng**, và không commit thay đổi đó. Không so trực tiếp số liệu chạy trên hai bộ dữ liệu khác nhau.

Giữ nguyên `eval/flights_snapshot.json` để tái lập kết quả cũ. Khi chạy thử nghiệm mới ở Đà Nẵng, dùng `eval/flights_snapshot_danang_full.json` và ghi rõ snapshot trong báo cáo.

## 5. Xem các tùy chọn chạy

```powershell
.venv\Scripts\python.exe -m eval.multicity_benchmark --help
.venv\Scripts\python.exe -m app.rl.train --help
.venv\Scripts\python.exe -m eval.rl_harness --help
```

Dùng tên riêng (`--tag`, `--name`, `--out`) cho mỗi lần chạy để không ghi đè kết quả cũ. Với DQN, chọn mô hình trên tập validation và chạy nhiều seed. Tập test chỉ dùng cho lần đánh giá cuối.

## 6. Trước khi mở pull request

1. Chạy lại toàn bộ test.
2. Ghi nhánh và commit, bộ dữ liệu, snapshot chuyến bay, seed và lệnh đã chạy.
3. Nêu cả kết quả không tốt, không chỉ những phần tăng.
4. Kiểm tra `git status` và `git diff --staged` để chắc rằng không có key hay thông tin người khảo sát.

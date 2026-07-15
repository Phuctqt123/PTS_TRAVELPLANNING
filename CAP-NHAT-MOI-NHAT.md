# Cập nhật mới nhất

Tóm tắt ngắn gọn các thay đổi đợt gần đây (độ chính xác dữ liệu + chất lượng chọn phương án + dọn code).

## Dữ liệu chính xác hơn

- **Chuyến bay đúng Google Flights** (SerpApi): giá + giờ + hãng thật, sắp rẻ nhất. Nguồn: SerpApi → web-search → CSV.
- **Ngày bay parse từ câu hỏi**: "đi ngày 25/7", "tuần sau", "5 ngày nữa"... → tra đúng ngày.
- **Vé khứ hồi**: tra cả chiều về (ngày về = ngày đi + số ngày), cộng **cả 2 vé** vào ngân sách, hiển thị "Chuyến bay ĐI / VỀ".
- **Quãng đường & thời gian THẬT** (OSRM, miễn phí không key): đường bộ thật thay cho ước lượng, sửa lỗi thời gian phóng đại ~2×.
- **Giá**: sửa 3 khách sạn còn giá mặc định → giá thật; công thức giá bữa ăn sát mặt bằng Việt Nam.
- **Dữ liệu Đà Nẵng**: 50 điểm tham quan + **202 nhà hàng** + 50 khách sạn thật (toạ độ đang được verify chéo 2 lượt).

## Chọn phương án thông minh (Tournament Selection)

- Nút **"🏆 AI chọn giúp (đấu loại)"**: trọng tài LLM so **từng cặp** phương án theo đúng yêu cầu người dùng
  (round-robin, **chạy song song** → nhanh hơn ~2×), chọn phương án thắng nhiều nhất + **giải thích vì sao**.
- Chỉ **sinh thêm ứng viên khi cần** (winner mơ hồ/yếu) và **tinh chỉnh** phương án thắng 1 lần.
- Cảm hứng từ paper Agentar-Scale-SQL (Step 3): tránh chọn theo 1 con số cứng.

## Cá nhân hoá

- **Khảo sát MCQ** cho người dùng mới → sinh sở thích + **trọng số**.
- **Công thức re-rank ĐỘNG**: điểm xếp hạng phụ thuộc trọng số khảo sát (ưu tiên sở thích / rating / giá rẻ),
  không còn cố định. Không khảo sát → về công thức mặc định.

## Tiền tệ

- Toàn bộ **hiển thị & nhập bằng VND** (nội bộ tính USD, quy đổi tập trung; tỷ giá chỉnh qua env `USD_TO_VND`).

## Chất lượng code

- Gom helper trùng của các provider vào `app/utils/providers.py`.
- **Ghi cache atomic** (temp + rename) — an toàn khi nhiều request cùng lúc.
- Đưa magic numbers vào config (giờ/ngày, trần giá khách sạn, trọng số phạt giá, giá bữa ăn).
- Thêm **16 test** (`tests/test_new_features.py`); PreferenceEncoder chịu được thiếu `reviews.csv`.
- Đồng hồ đếm giây khi chạy "AI chọn giúp".

## Cấu hình mới (env)

| Biến | Ý nghĩa |
|---|---|
| `SERPAPI_KEY` | Key SerpApi Google Flights (hoặc file `data/cache/serpapi_key.txt`) |
| `USE_OSRM`, `OSRM_BASE_URL` | Bật OSRM / đổi server (mặc định public, có thể self-host) |
| `USD_TO_VND` | Tỷ giá hiển thị (mặc định 25.400) |

## Chạy

```powershell
python web_app.py --host 127.0.0.1 --port 8010
```
Mở http://127.0.0.1:8010 → nhập yêu cầu (có thể kèm "đi ngày 25/7", ngân sách "dưới 30 triệu") → bấm
**"Tạo phương án"** hoặc **"🏆 AI chọn giúp"**.

## Self-host OSRM (nếu chạy production)

Đang dùng server OSRM công khai (miễn phí, đủ cho demo). Muốn ổn định/không giới hạn thì tự host bằng Docker
rồi trỏ `OSRM_BASE_URL` về nó:

```bash
# Tải bản đồ Việt Nam (OpenStreetMap) rồi build
wget https://download.geofabrik.de/asia/vietnam-latest.osm.pbf
docker run -t -v "%cd%:/data" osrm/osrm-backend osrm-extract -p /opt/car.lua /data/vietnam-latest.osm.pbf
docker run -t -v "%cd%:/data" osrm/osrm-backend osrm-partition /data/vietnam-latest.osrm
docker run -t -v "%cd%:/data" osrm/osrm-backend osrm-customize /data/vietnam-latest.osrm
docker run -t -i -p 5000:5000 -v "%cd%:/data" osrm/osrm-backend osrm-routed --algorithm mld /data/vietnam-latest.osrm
```
```powershell
$env:OSRM_BASE_URL="http://localhost:5000"
```

## Chốt phương án (AI chọn giúp)

Sau khi "🏆 AI chọn giúp" ra đề xuất, bấm **"✅ Chốt phương án này"** để lưu vào `final_plans.csv` (tái dựng
tất định từ chiến lược + exclude của phương án thắng). Có **thanh tiến trình thật** (`/api/progress`) hiển thị
từng bước khi đang đấu loại.

## Còn lại (tuỳ chọn)

- Verify toạ độ 202 nhà hàng (đang chạy nền).
- Giá thật per-nhà-hàng (fetch giá TB từng quán).
- Streaming tiến trình real-time (SSE) thay đồng hồ đếm giây.
- Mở rộng dữ liệu thật sang thành phố khác ngoài Đà Nẵng.

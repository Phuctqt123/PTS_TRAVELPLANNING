# Công thức tính điểm & chi phí của hệ thống Travel AI

Tài liệu liệt kê **toàn bộ công thức** hệ thống dùng để chấm điểm, chọn lựa và tính chi phí — từ xếp hạng
điểm tham quan đến chi phí đi lại và các chỉ số đánh giá. Đây là tài liệu tham chiếu về **cách máy quyết định**.

> Quy ước: hệ thống **tính nội bộ bằng USD**, chỉ **hiển thị bằng VND** (× tỷ giá). Các công thức dưới đây
> dùng đơn vị tiền nội bộ (USD); phần hiển thị đã quy đổi.

---

## Mục lục
1. [Xếp hạng điểm tham quan (Rerank)](#1-xếp-hạng-điểm-tham-quan-rerank)
2. [Bộ tối ưu chọn điểm tham quan (Solver)](#2-bộ-tối-ưu-chọn-điểm-tham-quan-solver)
3. [Chọn vé / khách sạn / nhà hàng](#3-chọn-vé--khách-sạn--nhà-hàng)
4. [Ngân sách & phần chừa cho đi lại](#4-ngân-sách--phần-chừa-cho-đi-lại)
5. [Chi phí đi lại & phương tiện (Grab)](#5-chi-phí-đi-lại--phương-tiện-grab)
6. [Điểm phù hợp sở thích của lịch trình](#6-điểm-phù-hợp-sở-thích-của-lịch-trình)
7. [Các chỉ số đánh giá](#7-các-chỉ-số-đánh-giá-hiển-thị)
8. [Ghi chú về trọng số khảo sát](#8-ghi-chú-về-trọng-số-khảo-sát-mcq)

---

## 1. Xếp hạng điểm tham quan (Rerank) — CÔNG THỨC ĐỘNG

Mỗi điểm tham quan nhận một `rank_score`. Công thức **KHÔNG cố định** — có **trọng số động** lấy từ khảo sát
người dùng (câu trả lời MCQ), nên mỗi user chấm điểm khác nhau:

```
rank_score = W_pref × (similarity + preference_bonus)
           + W_rating × (rating/10)
           − W_cost × (price/100)

  W_pref   = 1 + weights["preference"]   (Q2 "hợp sở thích nhất" -> khuếch đại sở thích)
  W_rating = 1 + weights["rating"]       (Q4 "rating cao" / Q3 "cao cấp" -> tăng trọng số đánh giá)
  W_cost   = weights["cost"]             (Q2 "chi phí thấp" / Q3 "tiết kiệm" -> phạt theo phí vào cửa)
```

| Thành phần | Ý nghĩa | Cách tính |
|---|---|---|
| `similarity` | Độ tương đồng ngữ nghĩa hồ sơ sở thích ↔ điểm tham quan | cosine giữa 2 vector embedding, khoảng [0..1] |
| `preference_bonus` | Cộng/trừ theo tag khớp sở thích | `(+0.15 × mỗi tag "thích") − (0.25 × mỗi tag "tránh")` |
| `rating/10` | Điểm đánh giá Google | ví dụ 4.5 → 0.45 |
| `price/100` | Phí vào cửa (chỉ trừ khi user ưu tiên giá rẻ) | ví dụ $32 → 0.32 |

**Người dùng KHÔNG làm khảo sát** → `weights` rỗng → `W_pref=1, W_rating=1, W_cost=0` → **quay về công thức cũ**
`similarity + preference_bonus + rating/10` (tương thích ngược).

**Ví dụ tác động thật**: Bà Nà Hills (phí $32) đứng hạng #7 khi mặc định, nhưng tụt xuống #49 khi user chọn
"ưu tiên giá rẻ" (W_cost = 2).

**Vector embedding**: dùng **Gemini Embedding** nếu có `GOOGLE_API_KEY`; nếu không thì **TF-IDF** (hoặc **hash**)
cục bộ. Text đem đi embedding: của điểm tham quan là "tên + mô tả + tag + rating"; của người dùng là
"Thích: … Không thích: … tóm tắt".

---

## 2. Bộ tối ưu chọn điểm tham quan (Solver)

### 2.1 Giá trị mỗi điểm (tùy chiến lược)
```
• Chiến lược "preference" (đậm sở thích):
      value = rank_score + tag_score
      tag_score = (+10 × mỗi tag "thích")  −  (20 × mỗi tag "tránh")

• Chiến lược khác (tiết kiệm / đi lại tối ưu / đa dạng):
      value = rating
```

### 2.2 Chọn tập điểm bằng OR-Tools (tối ưu có ràng buộc)
```
Tối đa hóa:  Σ ( value×1000  −  price×cost_weight )   trên các điểm được chọn
Ràng buộc:   Σ price  ≤  ngân_sách_còn_lại
             số_điểm_chọn ∈ [ tối_thiểu (1 × số_ngày) , tối_đa (3 × số_ngày) ]

cost_weight = 20  nếu chiến lược "tiết kiệm"
            =  5  mặc định
```

### 2.3 Nếu không có OR-Tools → heuristic tham lam
```
solver_score = value − price/100
→ sắp theo solver_score giảm dần, chọn dần đến khi hết ngân sách hoặc đủ số điểm
```

### 2.4 Đảm bảo không ngày trống
Nếu số điểm chọn được ít hơn (1 × số_ngày) mà còn ứng viên → **bù thêm các điểm RẺ NHẤT** cho đủ, để mỗi
ngày luôn có điểm (tránh lỗi "0 km / 0 điểm").

---

## 3. Chọn vé / khách sạn / nhà hàng

```
• Vé máy bay:  chọn RẺ NHẤT đúng tuyến origin → destination
• Khách sạn:   loại nơi giá > 45% ngân_sách/ngày, rồi sắp:
                 - mặc định:          (giá ↑, rating ↓)
                 - "khám phá":        (rating ↓, giá ↑)
                 - "đi lại tối ưu":   (gần tâm thành phố ↑, giá ↑)
• Nhà hàng:    sắp theo (khớp cuisine yêu cầu ↓, rating ↓, mức giá ↑)
               chọn 3 bữa/ngày
```

---

## 4. Ngân sách & phần chừa cho đi lại

```
ngân_sách_còn_lại = ngân_sách
                    − giá_vé
                    − (giá_khách_sạn × số_ngày)
                    − Σ(giá ước tính các bữa ăn)
                    − dự_phòng_chi_phí_Grab        (ước tính trước 1 ngày điển hình × số ngày)
```
Phần `ngân_sách_còn_lại` mới được dùng để chọn điểm tham quan (mục 2). Nhờ **chừa trước chi phí Grab**, tổng
chi phí cuối (gồm cả đi lại) vẫn nằm trong ngân sách.

---

## 5. Chi phí đi lại & phương tiện (Grab)

```
quãng_đường = khoảng_cách_chim_bay × 1.35          (hệ số → đường bộ ước tính)
thời_gian   = quãng_đường ÷ 30 (km/h) × 60         (phút)

chi_phí_ngày = số_chặng × giá_mở_cửa
             + quãng_đường × giá_mỗi_km
             + thời_gian  × giá_mỗi_phút
   số_chặng = số_điểm_trong_ngày + 1               (khứ hồi từ khách sạn)
```

**Đề xuất phương tiện**:
```
• quãng_đường ≤ 0.8 km        → Đi bộ (miễn phí)
• từ 2 người / chặng dài      → GrabCar (4 chỗ)
• còn lại                     → GrabBike
```
Biểu giá (giá mở cửa / mỗi km / mỗi phút) lấy **thật từ web** theo thành phố; thiếu thì dùng mức mặc định VN.

---

## 6. Điểm phù hợp sở thích của lịch trình

```
preference_score = Σ ( tag_score + rating )   trên MỌI điểm tham quan trong lịch trình
   tag_score = (+10 × tag "thích")  −  (20 × tag "tránh")
```
(Đây là điểm tổng của cả lịch trình, khác với `rank_score` của từng điểm.)

---

## 7. Các chỉ số đánh giá (hiển thị)

```
Đạt ràng buộc (ty_le_dat_rang_buoc) = số_ràng_buộc_đạt ÷ tổng_số_ràng_buộc
Chính xác ngân sách                  = min( 1 , ngân_sách ÷ tổng_chi_phí )
Hợp sở thích (do_phu_hop_so_thich)   = số_tag_"thích"_xuất_hiện ÷ số_tag_"thích"
Đa dạng (diem_da_dang)               = số_tag_khác_nhau ÷ tổng_số_tag
```
Chỉ số bổ sung/ngày:
```
Quãng đường TB/ngày = tổng_quãng_đường ÷ số_ngày
Thời gian TB/ngày   = tổng_thời_gian   ÷ số_ngày
```

**9 ràng buộc** được kiểm: ngân sách, đúng tuyến bay, loại phòng, khẩu vị, thời gian trong ngày, số điểm/ngày,
đủ 3 bữa, không trùng điểm, giờ mở cửa hợp lệ.

---

## 8. Trọng số khảo sát (MCQ) — ĐÃ tham gia công thức

Khảo sát người dùng mới sinh ra bộ **trọng số** (ví dụ `{cost: 1.5, rating: 1, preference: 1}`). Các con số này
**ĐÃ được nối trực tiếp vào công thức Rerank (mục 1)** — nên chúng thật sự "cân" điểm theo tỉ lệ:

- `weights["preference"]` → `W_pref` = khuếch đại (similarity + tag).
- `weights["rating"]` → `W_rating` = tăng trọng số đánh giá.
- `weights["cost"]` → `W_cost` = phạt theo phí vào cửa (điểm đắt tụt hạng).

Ngoài ra, ý định người dùng còn tác động qua:
- **Chiến lược** (Q2): đổi cách chấm ở solver — "tiết kiệm" làm `cost_weight` 5 → 20 (mục 2.2).
- **Tag thích/tránh** (Q1, Q4, Q5): vào `preference_bonus` (mục 1) và `tag_score` (mục 2).

Người **không làm khảo sát** → trọng số rỗng → công thức về mặc định (tương thích ngược).

---

## Tóm tắt một dòng

> Điểm một địa điểm ≈ **độ hợp gu** (embedding + tag) **cộng đánh giá**, **trừ giá** (nặng hay nhẹ tùy chiến
> lược), tất cả **gói trong ràng buộc ngân sách** — rồi tính thêm **chi phí đi lại** theo quãng đường đường bộ
> ước tính.

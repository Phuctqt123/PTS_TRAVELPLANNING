# Nguyên lý hệ thống Travel AI (PTS)

Tài liệu mô tả **nguyên lý hoạt động** của hệ thống lập kế hoạch du lịch bằng AI — ở mức ý tưởng/khái niệm,
không đi vào code. Mục tiêu: người đọc hiểu hệ thống "nghĩ" và "làm" như thế nào để biến một câu tiếng Việt
thành một lịch trình đầy đủ, cá nhân hoá, dựa trên dữ liệu thật.

---

## 1. Triết lý tổng thể

Hệ thống đi theo tư tưởng **Personal Travel Solver (PTS)**: tách bài toán lập kế hoạch thành nhiều bước có
ranh giới rõ ràng, mỗi bước làm một việc, ghép lại thành một dây chuyền (pipeline). Ba trụ cột:

1. **AI theo cơ chế CLI** — không dùng API key. Thay vì gọi dịch vụ AI qua khóa bí mật, hệ thống **khởi chạy
   một phiên trợ lý AI chạy ngầm** cho từng tác vụ (hiểu yêu cầu, suy sở thích, so sánh phương án, tra dữ liệu web).
2. **Dữ liệu THẬT thay cho dữ liệu giả** — chuyến bay, điểm tham quan (kèm toạ độ), khách sạn, nhà hàng và giá
   cước đi lại đều được **tra trực tuyến từ web** (Google Maps, các trang đặt vé/khách sạn), thay cho dữ liệu
   sinh giả lập.
3. **Luôn có phương án dự phòng** — nếu không tra được dữ liệu thật (mất mạng, thiếu công cụ), hệ thống tự
   quay về dữ liệu/logic cục bộ để **vẫn chạy được**, không bao giờ đứng.

---

## 2. Nguyên lý "AI theo cơ chế CLI"

- Mỗi khi cần trí tuệ ngôn ngữ (hiểu câu hỏi, tóm tắt, so sánh) hoặc cần tra cứu web, hệ thống **mở một phiên
  trợ lý AI riêng, chạy nền, làm xong một việc rồi tắt**.
- Ưu điểm: không phải quản lý khóa API; tận dụng phiên đăng nhập sẵn có; có thể **bật khả năng tìm kiếm web**
  cho những tác vụ cần dữ liệu thật.
- Nguyên tắc an toàn: chỉ cấp quyền **tối thiểu** cho mỗi phiên (ví dụ chỉ cho phép tìm kiếm/đọc web khi cần
  lấy dữ liệu), không cấp quyền rộng.
- Nếu phiên AI lỗi hay không sẵn sàng, bước đó **tự chuyển sang xử lý cục bộ** (quy tắc/từ điển) để pipeline
  không gãy.

---

## 3. Nguyên lý dữ liệu: THẬT trước, DỰ PHÒNG sau

Mọi nguồn dữ liệu thật hoạt động theo cùng một khuôn mẫu **ba tầng**:

```
1) Bộ nhớ đệm (cache)  → nếu còn hạn thì dùng ngay (nhanh, khỏi tra lại)
2) Tra web trực tuyến  → nếu cache hết hạn/chưa có thì hỏi trợ lý AI đi tìm thật
3) Dữ liệu dự phòng     → nếu web thất bại thì dùng dữ liệu cục bộ (hoặc bỏ trống an toàn)
```

Quyết định "thật hay dự phòng" diễn ra **theo từng yêu cầu, từng tuyến/thành phố** — không phải một công tắc
chung. Nhờ vậy một kế hoạch có thể vừa có vé thật, điểm tham quan thật, vừa dùng ước lượng cho phần mà web
không trả lời được.

**Bộ nhớ đệm** đóng vai trò quan trọng: dữ liệu ít đổi (điểm tham quan, giá cước) được lưu lâu; dữ liệu hay đổi
(giá vé) lưu ngắn. Điều này giúp hệ thống nhanh mà vẫn "tươi".

---

## 4. Luồng lập một kế hoạch (từng bước, theo nguyên lý)

### Bước 1 — Hiểu yêu cầu
Câu tiếng Việt tự do ("4 ngày từ TP HCM đến Đà Nẵng dưới 1200 USD, thích lịch sử và hải sản") được **bóc tách**
thành thông tin có cấu trúc: điểm đi/đến, số ngày, ngân sách, sở thích, loại ẩm thực, số người... Trợ lý AI làm
việc này; nếu không dùng được thì hệ thống dùng quy tắc/từ điển để đoán.

### Bước 2 — Hiểu sở thích người dùng
Hệ thống dựng "hồ sơ sở thích" (thích gì, tránh gì):
- Người dùng **có lịch sử**: suy từ các đánh giá/review cũ của họ.
- Người dùng **mới (chưa có dữ liệu)**: trả lời **bộ câu hỏi trắc nghiệm (MCQ)** để khai gu ngay (xem mục 6).

### Bước 3 — Tìm ứng viên thật
Với điểm đến, hệ thống đi tìm: **chuyến bay** đúng tuyến, **khách sạn**, **nhà hàng** (đủ loại ẩm thực),
**điểm tham quan** (kèm toạ độ thật). Ưu tiên dữ liệu thật; thiếu thì dùng dự phòng.

### Bước 4 — Xếp hạng theo sở thích
Mỗi điểm tham quan được **so khớp với hồ sơ sở thích**: điểm nào hợp gu (đúng "thích", tránh "không thích",
đánh giá cao) thì được đẩy lên đầu. Đây là lý do hai người khác gu sẽ nhận được danh sách khác hẳn nhau
(người mê lịch sử → bảo tàng; người thích nghỉ dưỡng → bãi biển).

### Bước 5 — Tối ưu lịch trình
Bộ tối ưu chọn ra tổ hợp tốt nhất **trong ngân sách**:
- Chọn chuyến bay **rẻ nhất** đúng tuyến, khách sạn hợp túi tiền, nhà hàng theo khẩu vị.
- Chọn tập điểm tham quan **tối đa hoá độ hợp gu** mà vẫn không vượt ngân sách.
- **Chia điểm vào từng ngày theo cụm gần nhau** (đi ít, gọn tuyến), đảm bảo **mỗi ngày đều có điểm để đi**
  (không để ngày trống).

### Bước 6 — Chi phí & phương tiện đi lại
Từ lộ trình mỗi ngày, hệ thống ước tính **quãng đường, thời gian** và **chi phí đi lại nội thành** (theo biểu
giá Grab thật), đồng thời **đề xuất phương tiện** (GrabBike/GrabCar/đi bộ) tùy số người và độ dài chặng.

### Bước 7 — Trình bày & đánh giá
Kết quả được viết thành lịch trình dễ đọc (kèm **link tra giá vé** để chốt giá thật), và chấm **các chỉ số
chất lượng** (xem mục 9).

---

## 5. Nguyên lý về khoảng cách & thời gian

- Toạ độ các địa điểm là **thật**, nhưng khoảng cách giữa chúng được ước tính chứ chưa phải đường lái xe thật.
- Hệ thống lấy **khoảng cách đường chim bay** rồi **nhân một hệ số hiệu chỉnh** để ra **quãng đường đường bộ
  ước tính** (đường thực luôn dài hơn đường thẳng do vòng vèo, một chiều, qua cầu...).
- Thời gian di chuyển suy ra từ quãng đường với **tốc độ trung bình đô thị**.
- Đây là **ước lượng hợp lý** để so sánh/gom cụm và tính chi phí — không phải đo đạc chính xác từng mét.

---

## 6. Nguyên lý sở thích & khảo sát cho người dùng mới (MCQ)

Sở thích được biểu diễn bằng **nhãn (tag)**: lịch sử, biển, bảo tàng, thiên nhiên, ẩm thực địa phương... cùng
danh sách "thích" và "tránh".

Với **người dùng mới chưa có dữ liệu** (bài toán "khởi động lạnh"), hệ thống dùng **bộ 5 câu trắc nghiệm (MCQ)**:
1. Kiểu du lịch yêu thích → suy ra **nhóm sở thích** (thích gì).
2. Tiêu chí ưu tiên khi chọn lịch trình → suy ra **chiến lược tối ưu** (rẻ nhất / đi lại tối ưu / hợp gu nhất /
   đa dạng nhất).
3. Mức ngân sách mong muốn.
4. Kiểu chỗ ở & ăn uống.
5. Điều muốn tránh → suy ra **danh sách "tránh"**.

Từ các lựa chọn này, hệ thống dựng ngay hồ sơ sở thích + chọn chiến lược phù hợp, giúp cá nhân hoá **ngay từ
kế hoạch đầu tiên** mà không cần chờ người dùng tích luỹ lịch sử.

---

## 7. Nguyên lý chi phí & ngân sách

- Ngân sách là **ràng buộc hàng đầu**. Hệ thống phân bổ: vé + khách sạn + ăn uống + **phần chừa cho đi lại** →
  phần còn lại mới dành cho điểm tham quan.
- Nhờ **chừa trước ngân sách đi lại**, tổng chi phí cuối (bao gồm cả Grab) vẫn nằm trong mức người dùng đặt.
- Khi ngân sách quá chặt để làm một lịch trình đầy đủ, hệ thống **vẫn tạo lịch trình có nội dung** nhưng **báo
  cảnh báo ngân sách một cách trung thực**, thay vì trả về lịch trình rỗng vô nghĩa.

---

## 8. Nguyên lý đảm bảo chất lượng & tính trung thực

- **Không có ngày trống**: nếu còn ứng viên, mỗi ngày luôn được lấp ít nhất một điểm — tránh lỗi "0 km, 0 điểm".
- **Kiểm tra toạ độ bằng đồng thuận**: khi lấy dữ liệu địa điểm, toạ độ được **tra lại nhiều lần độc lập** và
  chỉ chấp nhận sửa khi các lần **khớp nhau**; nếu mâu thuẫn thì **giữ nguyên, không đoán bừa**. Nguyên tắc:
  thà giữ dữ liệu cũ còn hơn thay bằng dữ liệu sai một cách âm thầm.
- **Giá là ước tính, có đường kiểm chứng**: giá vé/khách sạn/Grab do trợ lý tổng hợp từ web nên là **mức tham
  khảo tại thời điểm tra**, không phải giá bảo đảm đặt được — vì vậy hệ thống **kèm link** để người dùng chốt
  giá thật.
- **Minh bạch nguồn**: ở mỗi bước, hệ thống cho biết dữ liệu đến từ **web thật / bộ nhớ đệm / dự phòng**, để
  người dùng biết mức độ tin cậy.

---

## 9. Các chỉ số đánh giá một kế hoạch

- **Tỷ lệ đạt ràng buộc**: bao nhiêu điều kiện (ngân sách, đúng tuyến, loại phòng, khẩu vị, thời gian trong
  ngày, đủ bữa ăn, không trùng điểm...) được thoả mãn.
- **Độ chính xác ngân sách**: kế hoạch nằm trong ngân sách đến đâu.
- **Độ phù hợp sở thích**: các điểm được chọn khớp "thích" của người dùng đến mức nào.
- **Độ đa dạng**: mức phong phú về loại hình trải nghiệm (đo qua sự khác nhau của các nhãn) — tránh lịch trình
  đơn điệu (ví dụ toàn bãi biển).

---

## 10. Nguyên tắc thiết kế xuyên suốt

1. **Thật là mặc định, dự phòng là lưới an toàn** — luôn ưu tiên dữ liệu thật, nhưng không bao giờ để hệ thống
   chết vì thiếu dữ liệu.
2. **Chạy được offline** — mọi bước dùng AI/web đều có lối lui cục bộ.
3. **Trung thực hơn là đẹp mã** — thà báo cảnh báo/để trống còn hơn bịa số liệu; toạ độ/giá không chắc thì
   không tự ý sửa.
4. **Cá nhân hoá từ đầu** — người mới cũng được cá nhân hoá nhờ khảo sát, không cần chờ lịch sử.
5. **Tách bước rõ ràng** — mỗi module một việc, dễ thay từng phần (đổi nguồn dữ liệu, đổi cách tối ưu) mà không
   phá phần khác.

---

## 11. Hạn chế (nói thẳng)

- Dữ liệu thật hiện đầy đủ nhất cho **một thành phố trọng điểm**; thành phố khác có thể phải tra khi cần hoặc
  dùng dự phòng.
- Giá vé/khách sạn/Grab là **ước tính tham khảo**, không phải giá chốt — dùng link để xác nhận.
- Khoảng cách là **đường bộ ước tính** (chưa phải định tuyến đường thật).
- Toạ độ chính xác ở mức đủ để lập lộ trình (~vài trăm mét), không phải độ chính xác đo đạc.
- Một phần tín hiệu khảo sát (các trọng số tinh) hiện được lưu lại nhưng chưa tác động hết vào việc chấm điểm;
  phần cốt lõi (thích/tránh/chiến lược) thì đã hoạt động đầy đủ.

---

## 12. Tóm tắt một câu

> Hệ thống biến **một câu tiếng Việt** thành **một lịch trình cá nhân hoá dựa trên dữ liệu thật** — hiểu yêu
> cầu và sở thích (kể cả người mới nhờ khảo sát), tìm chuyến bay/khách sạn/nhà hàng/điểm tham quan thật, tối ưu
> trong ngân sách kèm chi phí đi lại, và luôn có phương án dự phòng để chạy được trong mọi hoàn cảnh — với tinh
> thần **ưu tiên dữ liệu thật và trung thực về độ tin cậy**.

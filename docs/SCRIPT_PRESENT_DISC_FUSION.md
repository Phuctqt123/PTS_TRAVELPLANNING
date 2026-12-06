# Kịch bản thuyết trình DISC Onboarding và Fusion Layer

**Dùng với:** `DISC_PTS.pdf` (slide 1–12 trước demo, slide 13 để kết thúc).  
**Thời lượng gợi ý:** 6–8 phút trước demo, chưa tính thao tác và hỏi đáp.  
**Thông điệp chính:** PTS nay có một luồng riêng để chuyển câu trả lời DISC và prompt chuyến đi thành một cấu trúc sở thích, ràng buộc có thể kiểm tra; kế hoạch chỉ được tạo khi đầu vào phù hợp với khả năng thực thi hiện tại.

> Phần trong ngoặc vuông là chỉ dẫn cho người trình bày, không đọc thành tiếng.

## Slide 1 — Mở đầu

“Xin chào thầy cô và các bạn. Hôm nay nhóm trình bày bản cập nhật lớn của Personal Travel Solver: **DISC Onboarding và Fusion Layer**. Trước đây, hệ thống chủ yếu bắt đầu từ một prompt chuyến đi. Trong bản cập nhật này, người dùng còn trả lời bảy câu hỏi để hệ thống có thêm bằng chứng về cách họ ưu tiên các thành phần của chuyến đi. Mục tiêu của phần trình bày là cho thấy dữ liệu đó đi đâu, được kết hợp như thế nào, và cần đọc hai khối output DISC và Fusion ra sao trước khi đánh giá kế hoạch.”

## Slide 2–3 — Nhóm và nội dung

“Đây là các thành viên thực hiện. Phần trình bày đi theo năm bước: bài toán và luồng xử lý, DISC Onboarding, Fusion Layer, cách đọc output và mức áp dụng thực tế, cuối cùng là demo local. Mình sẽ dành thời gian nhất cho đường đi của dữ liệu, vì đó là điểm khác biệt của bản cập nhật.”

## Slide 4 — Bài toán

“Một prompt như ‘đi Đà Nẵng ba ngày, ngân sách cho cả nhóm’ cho biết **chuyến đi cần gì**. Nhưng prompt không nhất thiết nói rõ người dùng ưu tiên nhà hàng, điểm tham quan hay sự thoải mái khi di chuyển. Bảy câu DISC cung cấp thêm bằng chứng về **người đi muốn ưu tiên gì**. Nếu để hai nguồn này tách rời, bộ lập kế hoạch sẽ khó biết sở thích nào là lâu dài và yêu cầu nào chỉ áp dụng cho chuyến đi hiện tại. Fusion Layer được thêm vào để hợp nhất chúng thành một đầu vào có cấu trúc.”

## Slide 5 — Luồng xử lý và các thay đổi lớn

“Nhìn từ trái sang phải, prompt được dịch thành `TravelQuery`; bảy câu hỏi tạo ra `DISC profile` và `Initial State`. Fusion nhận cả hai, tạo `Fused IR`, rồi kiểm tra đầu vào và khả năng thực thi. Nếu yêu cầu được hỗ trợ, PTS tiếp tục tìm ứng viên, xếp hạng, lập kế hoạch và đánh giá. Nếu có yêu cầu bắt buộc mà bộ lập kế hoạch hiện tại chưa xử lý được, hệ thống trả trạng thái chặn và giữ nguyên thông tin trong IR để giải thích lý do.

Điểm cập nhật quan trọng là luồng này chạy bằng `mode: disc_fusion`, tách khỏi chế độ PTS mặc định. Nó cũng có các endpoint onboarding, hồ sơ lưu theo `user_id`, và trip session để giữ kết quả cho những bước tương tác tiếp theo.”

## Slide 6 — DISC Onboarding

“Người dùng trả lời đúng bảy câu. Ba câu đầu tạo tỉ lệ D, I, S, C; bốn câu sau hỏi cụ thể về ưu tiên du lịch. Các lựa chọn trong cả bộ câu hỏi góp bằng chứng vào trọng số hạng mục. Tỉ lệ DISC ở đây chỉ mô tả **mẫu lựa chọn trong bộ câu hỏi**, không phải một chẩn đoán tâm lý.

Sau khi gửi, hệ thống cấp `user_id` và lưu hồ sơ DISC. `submission_id` giúp việc gửi lại cùng một lần đăng ký không sinh thêm user trùng. Trong demo, chúng ta sẽ xem chính JSON của hồ sơ này ở khối ‘DISC Layer’.”

## Slide 7 — Initial State

“Từ câu trả lời, hệ thống tạo hai nhóm trọng số. `category_weights` có năm hạng mục: lưu trú, nhà hàng, chuyến bay, điểm tham quan và di chuyển nội thành. Chúng thể hiện mức ưu tiên tương đối, **không phải** năm phần trăm để chia tiền. `criterion_weights` có năm tiêu chí: khớp thuộc tính, đánh giá, chi phí, độ đa dạng và độ gọn của lịch trình.

Hồ sơ còn có các thuộc tính thích/không thích và nhịp độ hoạt động. Ở demo, nếu một trường là mặc định hoặc suy ra từ quy tắc, chúng ta sẽ đọc nó như bằng chứng của hệ thống, không nói rằng người dùng đã nhập trực tiếp điều đó.”

## Slide 8 — Fusion Layer

“Fusion nhận `TravelQuery`, hồ sơ DISC và phần sở thích PTS đã có. Output là `FusedPreferenceConstraintIR` phiên bản 1.1. Có thể hiểu IR là bản ghi trung gian cho biết chuyến đi, sở thích đang có hiệu lực, trọng số, yêu cầu và nguồn bằng chứng. Prompt gốc vẫn được giữ lại để đối chiếu.

Lợi ích lớn là khi nhìn một output, chúng ta có thể hỏi: ‘Hệ thống hiểu ngân sách theo nhóm hay theo người? Sở thích này đến từ câu trả lời hay từ prompt? Ràng buộc nào đang chờ dữ liệu?’ Thay vì chỉ nhận một lịch trình cuối cùng, ta có đường truy vết của quyết định.”

## Slide 9 — Kiểm tra đầu vào

“Fusion đặc biệt thận trọng với ràng buộc. Ví dụ ‘800 USD’ cần nói rõ cho cả nhóm hay mỗi người; hai phạm vi này tạo hai bài toán rất khác nhau. Nếu prompt và lựa chọn trên form mâu thuẫn, hệ thống yêu cầu làm rõ hoặc chặn. Yêu cầu bắt buộc mà solver hiện tại chưa hỗ trợ vẫn được giữ trong IR và báo rõ, không tự ý bỏ qua.

Với chế độ local fallback, hệ thống không tự suy đoán câu nào là ‘bắt buộc’. Khi LLM trích một yêu cầu có mức độ ưu tiên, hệ thống yêu cầu đoạn bằng chứng khớp với prompt gốc. Vì vậy, chất lượng hiểu prompt cần được kiểm tra riêng với chất lượng tạo kế hoạch.”

## Slide 10 — Cách đọc hai tầng trạng thái

“Trên màn hình sẽ có `status` của Fusion và `downstream_execution` của bước lập kế hoạch. `status` cho biết IR và handoff có hợp lệ, có cần làm rõ hoặc có ràng buộc chưa được hỗ trợ hay không. `downstream_execution` cho biết bộ lập kế hoạch đã thực sự hoàn thành, vi phạm ràng buộc hay bị chặn.

Một trạng thái `ready_with_pending_data_binding` **không có nghĩa** lịch trình đã hoàn chỉnh. Chúng ta vẫn phải xem số ứng viên chuyến bay, khách sạn, điểm tham quan, chi phí và các cờ kiểm tra trong `plan`. Đây là cách tránh nhầm ‘đã hiểu yêu cầu’ với ‘đã giải được bài toán’.”

## Slide 11 — Mức áp dụng hiện tại

“Một phần dữ liệu Fusion đã có tác động trực tiếp: các thẻ sở thích điểm tham quan có thể thay đổi xếp hạng nếu khớp thẻ trong dữ liệu; trọng số khớp sở thích, đánh giá và chi phí của điểm tham quan được đưa vào reranker; một số sở thích nhà hàng giá rẻ ảnh hưởng cách chọn nhà hàng.

Các trọng số của cả năm hạng mục và nhiều tiêu chí như di chuyển, độ đa dạng, độ gọn vẫn được giữ trong IR nhưng chưa có hàm mục tiêu chung áp dụng hết trong solver PTS hiện tại. Vì vậy, **thấy một trọng số trong JSON chưa chứng minh trọng số đó đã làm thay đổi lịch trình**. Đây cũng là giới hạn kỹ thuật mà nhóm trình bày minh bạch.”

## Slide 12 — Chuyển sang demo

“Bây giờ nhóm chuyển sang demo local. Script `run_sandbox_demo.ps1` mở giao diện ở cổng 8010 và dùng một kho CSV riêng. Tuyến bay TP.HCM ↔ Đà Nẵng trong sandbox là dữ liệu giả lập để kiểm tra pipeline, không phải vé có thể đặt. Gemini API key là tùy chọn; nếu cuộc gọi text thất bại, hệ thống có thể chạy fallback, và chúng ta sẽ kiểm tra nguồn xử lý thay vì chỉ nhìn dòng ‘đã nạp key’.

Trong demo, mình sẽ nhập prompt có **ba ngày và ngày đi/ngày về nhất quán**, ngân sách ghi rõ ‘cho cả nhóm’, rồi trả lời bảy câu DISC. Khi output xuất hiện, mọi người chú ý ba chỗ: thứ nhất là `disc_profile` và `initial_state`; thứ hai là ngân sách, sở thích và bằng chứng trong Fusion IR; thứ ba là `downstream_execution` cùng các phép kiểm tra của kế hoạch. Nếu một bước bị chặn, đó cũng là một output có ý nghĩa vì hệ thống cho biết chính xác mình còn thiếu gì. Sau phần này, hướng phát triển tiếp theo là formalization ASTOR để thực thi được nhiều loại ràng buộc hơn.”

[Mở `http://127.0.0.1:8010/gemini_demo.html`; chỉ bấm chạy sau khi đã xác nhận server khởi động bằng `run_sandbox_demo.ps1` và phạm vi ngân sách trên form khớp prompt.]

## Câu dẫn ngắn khi output vừa hiện

“Đây là output DISC: bốn tỉ lệ D/I/S/C và các trọng số sở thích ban đầu. Tiếp theo là Fusion: nó ghi lại ngữ cảnh chuyến đi, bằng chứng và trạng thái tương thích. Cuối cùng, mình kiểm tra `downstream_execution`, số ứng viên và các cờ ràng buộc để xác nhận kế hoạch có thật sự đầy đủ hay không.”

## Slide 13 — Kết thúc sau demo

“Tóm lại, bản cập nhật đưa dữ liệu DISC vào PTS qua một lớp Fusion có thể truy vết và kiểm tra. Nhóm đã nối được luồng từ onboarding đến kế hoạch local; phần tiếp theo là mở rộng bộ thực thi để các sở thích và ràng buộc trong IR tác động đầy đủ hơn. Cảm ơn thầy cô và các bạn; nhóm xin nhận câu hỏi.”

## Ghi chú cho người demo

- Dùng prompt có thời lượng và khoảng ngày thống nhất. Ví dụ: `Plan a 3-day trip from Ho Chi Minh City to Da Nang from 10/12/2026 to 12/12/2026 with a total budget of 800 USD for the entire group of 4 people.`
- Xác nhận pipeline ghi `data/sandbox/`. Nếu hiện `data/generated/`, demo đang dùng kho cũ thiếu `flights.csv` và sẽ có kế hoạch một phần.
- `GET /api/llm-check` kiểm tra cuộc gọi text Gemini; việc embedding dùng Gemini là một kiểm tra khác. Không tuyên bố Gemini text đã chạy chỉ vì key hiện “đã nạp”.
- Không dùng một yêu cầu “phải ghé Bà Nà Hills” làm bằng chứng solver đã thực thi constraint bắt buộc, trừ khi output IR và kế hoạch cùng xác nhận điều đó.

**Nguồn đối chiếu:** `README_DISC_FUSION.md`, `docs/PREFERENCE_PROPAGATION_CONTRACT.md`, `docs/GEMINI_LOCAL_DEMO.md` và code hiện tại của `app/disc_fusion/`, `app/planning_service.py`.

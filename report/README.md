# Báo cáo Đồ án chuyên ngành (PTS)

Mã nguồn LaTeX của báo cáo.

- Đọc online và tải PDF mới nhất: https://phuctqt123.github.io/PTS_TRAVELPLANNING/
- Bản PDF trong repo: `PTS_DACN_report.pdf`

Báo cáo trước đây soạn trên Prism. Prism đã ngừng hoạt động, nên mã nguồn được chuyển vào repo này để mọi máy đều sửa được.

## Cấu trúc

- `report.tex`: file chính (trang bìa, mục lục, danh sách chương)
- `chapters/*.tex`: mỗi chương một file, có thể dựng riêng nhờ gói `subfiles`
- `hcmut-report.cls`: định dạng trang bìa, header và footer
- `codespace.sty`: thiết lập cho đoạn code (`lstlisting`)
- `graphics/hcmut.png`: logo trường

`hcmut-report.cls` và `codespace.sty` được dựng lại vì bản gốc trên Prism không lấy ra được. Do đó bố cục có khác bản Prism (70 trang thay vì khoảng 86 trang), còn nội dung giữ nguyên.

## Dựng PDF

Cách nhanh nhất là dùng [Tectonic](https://tectonic-typesetting.github.io/), một file chạy duy nhất. Lần chạy đầu, Tectonic tự tải các gói LaTeX cần thiết.

```
cd report
tectonic -X compile report.tex --outdir build
```

Có thể dùng XeLaTeX từ TeX Live hoặc MiKTeX thay cho Tectonic. Overleaf cũng được, nhưng phải chọn compiler là XeLaTeX.

```
xelatex report.tex && xelatex report.tex
```

## Trang web tự cập nhật

Workflow `.github/workflows/report-site.yml` chạy mỗi lần có push thay đổi trong `report/` lên nhánh `main` hoặc `feat/astor-execution`. Workflow dựng PDF bằng Tectonic rồi đẩy trang đọc (`report/site/index.html`) cùng file PDF lên nhánh `gh-pages`, và GitHub Pages phục vụ nhánh đó. Thành viên chỉ cần sửa file `.tex` rồi push, khoảng 2–3 phút sau trang web sẽ đổi theo. Bản PDF của mỗi lần chạy cũng được lưu trong mục Artifacts của workflow.

Thiết lập một lần, chủ repo làm: Settings → Pages → Build and deployment → Source: **Deploy from a branch**, Branch: **gh-pages**, thư mục **/ (root)**. Nhánh `gh-pages` chỉ xuất hiện sau lần chạy workflow đầu tiên.

Nếu muốn, có thể chép `build/report.pdf` đè lên `PTS_DACN_report.pdf` sau khi sửa. Việc này không bắt buộc, vì trang web luôn dùng bản do workflow dựng.

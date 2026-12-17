# Báo cáo Đồ án chuyên ngành (PTS)

Mã nguồn LaTeX của báo cáo. Bản PDF dựng sẵn: `PTS_DACN_report.pdf`.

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

Sau khi sửa, hãy dựng lại PDF rồi chép `build/report.pdf` đè lên `PTS_DACN_report.pdf` trước khi commit.

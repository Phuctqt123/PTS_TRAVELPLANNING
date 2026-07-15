# Web test UI

## Cau truc

```text
backend/server.py      # BE: HTTP server, API /api/plan, /api/key-status
frontend/index.html    # FE: khung HTML
frontend/styles.css    # FE: giao dien
frontend/app.js        # FE: goi API va render ket qua
web_app.py             # entrypoint giu lenh chay cu
```

Chay giao dien web:

```powershell
python web_app.py --host 127.0.0.1 --port 8010
```

Sau do mo:

```text
http://127.0.0.1:8010
```

Giao dien web dung cung pipeline voi lenh `python main.py plan`: parse yeu cau, doc ho so nguoi dung, tim ung vien, rerank diem tham quan, toi uu lich trinh va tra ve cau tra loi.

Luu y khi chay CLI bang PowerShell: neu viet ngan sach dang `$1200` trong chuoi double quote, PowerShell co the hieu `$1200` la bien. Nen dung `1200 USD`, escape ky tu `$`, hoac dung single quote.

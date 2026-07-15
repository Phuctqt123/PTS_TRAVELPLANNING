from __future__ import annotations

"""Parse ngày khởi hành từ câu hỏi tiếng Việt -> ISO YYYY-MM-DD.

Hỗ trợ: 'ngày 25/7', '25/07/2026', 'ngày 25 tháng 7', 'ngày mai', 'ngày kia',
'tuần sau/tới', 'X ngày nữa/tới/sau'. Không nhận ra -> None (caller dùng mặc định).
"""

import datetime
import re
from typing import Optional


def parse_depart_date(text: str, today: Optional[datetime.date] = None) -> Optional[str]:
    today = today or datetime.date.today()
    low = text.lower()

    # Tương đối
    if "ngày mai" in low:
        return (today + datetime.timedelta(days=1)).isoformat()
    if "ngày kia" in low or "ngày mốt" in low:
        return (today + datetime.timedelta(days=2)).isoformat()
    if "tuần sau" in low or "tuần tới" in low:
        return (today + datetime.timedelta(days=7)).isoformat()
    m = re.search(r"(\d{1,3})\s*ngày\s*(?:nữa|nua|tới|toi|sau)", low)
    if m:
        return (today + datetime.timedelta(days=int(m.group(1)))).isoformat()

    # dd/mm hoặc dd/mm/yyyy  (chặn nhầm với 'X ngày' bằng cách yêu cầu dấu /)
    m = re.search(r"\b(\d{1,2})\s*/\s*(\d{1,2})(?:\s*/\s*(\d{2,4}))?\b", low)
    if m:
        return _build(int(m.group(1)), int(m.group(2)), m.group(3), today)

    # 'ngày dd tháng mm [năm yyyy]'
    m = re.search(r"(?:ngày\s*)?(\d{1,2})\s*(?:tháng|thang)\s*(\d{1,2})(?:\s*(?:năm|nam)?\s*(\d{4}))?", low)
    if m:
        return _build(int(m.group(1)), int(m.group(2)), m.group(3), today)

    return None


def _build(day: int, month: int, year_str: Optional[str], today: datetime.date) -> Optional[str]:
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return None
    if year_str:
        year = int(year_str)
        if year < 100:
            year += 2000
    else:
        year = today.year
    try:
        d = datetime.date(year, month, day)
    except ValueError:
        return None
    # Không có năm mà ngày đã qua -> hiểu là năm sau.
    if not year_str and d < today:
        try:
            d = datetime.date(year + 1, month, day)
        except ValueError:
            return None
    return d.isoformat()

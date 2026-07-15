from __future__ import annotations

"""Tiền tệ: nội bộ hệ thống tính bằng USD (do dữ liệu web trả về USD ổn định hơn),
nhưng HIỂN THỊ cho người dùng bằng VND. Module này quy đổi & định dạng tập trung."""

import re
from typing import Optional

from app.config import settings


def to_vnd(usd: float) -> float:
    return float(usd) * settings.usd_to_vnd


def format_vnd(usd: float) -> str:
    """USD (nội bộ) -> chuỗi VND đẹp, làm tròn tới nghìn. Vd 47.5 -> '1.207.000₫'."""
    vnd = round(float(usd) * settings.usd_to_vnd / 1000) * 1000
    return f"{vnd:,}".replace(",", ".") + "₫"


def budget_text_to_usd(text: str) -> Optional[float]:
    """Đọc ngân sách người dùng nhập (ưu tiên VND) và quy về USD nội bộ.

    Hỗ trợ: '30 triệu', '30tr', '30.000.000', '30000000 VNĐ', '500 nghìn/500k',
    và vẫn tương thích '1200 USD'/'$1200'. Trả None nếu không tìm thấy số ngân sách.
    """
    low = text.lower()
    rate = settings.usd_to_vnd

    # 1) Đơn vị "triệu"/"tr"
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:triệu|trieu|tr)\b", low)
    if m:
        return round(float(m.group(1).replace(",", ".")) * 1_000_000 / rate, 2)

    # 2) Đơn vị "nghìn"/"ngàn"/"k"
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:nghìn|nghin|ngàn|ngan|k)\b", low)
    if m:
        return round(float(m.group(1).replace(",", ".")) * 1_000 / rate, 2)

    # 3) USD tường minh ($ / usd / đô)
    m = re.search(r"\$\s*(\d[\d.,]*)", low) or re.search(r"(\d[\d.,]*)\s*(?:usd|đô|dollar)", low)
    if m:
        digits = re.sub(r"[.,]", "", m.group(1))
        if digits.isdigit():
            return float(digits)

    # 4) Số lớn kèm dấu VND (vnd/vnđ/đồng/đ) hoặc >= 6 chữ số -> VND
    m = re.search(r"(\d[\d.\s]{4,}\d)\s*(?:vnđ|vnd|đồng|dong|đ)\b", low)
    if not m:
        m = re.search(r"\b(\d{6,})\b", re.sub(r"[.\s]", "", low))
    if m:
        digits = re.sub(r"[^\d]", "", m.group(1))
        if digits.isdigit() and float(digits) >= 100_000:
            return round(float(digits) / rate, 2)

    return None

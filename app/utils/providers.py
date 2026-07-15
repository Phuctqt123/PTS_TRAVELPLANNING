from __future__ import annotations

"""Tiện ích dùng chung cho các provider dữ liệu thật (flight/hotel/restaurant/attraction/transport).

Gom các helper từng bị lặp ở nhiều file: parse số, slug hoá tên, ghi cache atomic,
kiểm tra toạ độ hợp lệ trong Việt Nam / gần thành phố.
"""

import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Optional

from app.utils.geo import CITY_CENTERS, haversine_km

# Biên toạ độ hợp lệ trong lãnh thổ Việt Nam (chặn rác).
VN_LAT = (8.0, 24.0)
VN_LON = (102.0, 110.0)


def num(value: Any) -> Optional[float]:
    """Parse một số (int/float/chuỗi có số) -> float, hoặc None nếu không có."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"-?\d+(?:[.,]\d+)?", str(value).replace(",", "."))
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def clamp_int(value: Any, lo: int, hi: int, default: int) -> int:
    v = num(value)
    if v is None:
        return default
    return max(lo, min(hi, int(round(v))))


def slug(value: str) -> str:
    """Chuẩn hoá tên -> slug ascii an toàn cho tên file cache."""
    decomposed = unicodedata.normalize("NFD", value.lower())
    ascii_only = "".join(c for c in decomposed if unicodedata.category(c) != "Mn").replace("đ", "d")
    return re.sub(r"[^a-z0-9]+", "_", ascii_only).strip("_") or "x"


def valid_vn_coord(lat: Optional[float], lon: Optional[float]) -> bool:
    return (
        lat is not None
        and lon is not None
        and VN_LAT[0] <= lat <= VN_LAT[1]
        and VN_LON[0] <= lon <= VN_LON[1]
    )


def near_city(city: str, lat: float, lon: float, max_km: float) -> bool:
    """True nếu (lat,lon) nằm trong bán kính max_km quanh tâm thành phố (hoặc không biết tâm)."""
    center = CITY_CENTERS.get(city)
    if center is None:
        return True
    return haversine_km(center[0], center[1], lat, lon) <= max_km


def atomic_write_json(path: Path, payload: Any, *, is_text: bool = False) -> None:
    """Ghi JSON an toàn: viết ra file tạm rồi đổi tên (tránh hỏng file khi ghi đồng thời).

    ``is_text=True`` khi ``payload`` đã là chuỗi (vd frame.to_json); ngược lại json.dumps.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    data = payload if is_text else json.dumps(payload, ensure_ascii=False)
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, path)  # đổi tên atomic trên cùng ổ đĩa

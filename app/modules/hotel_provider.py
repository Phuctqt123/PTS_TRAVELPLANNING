from __future__ import annotations

"""Lấy KHÁCH SẠN THẬT + toạ độ thật ở Đà Nẵng (web search: Google Maps/Booking/Agoda).

Chuẩn hoá về schema ``hotels`` (hotel_id, city, name, room_type, occupancy,
price_per_night, rating, tags, lat, lon). Giá/đêm biến động theo ngày nên là mức tham
khảo (như giá vé). Gom tích luỹ nhiều lượt, cache đĩa + fallback CSV.
"""

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from app.config import Settings, settings
from app.services.cli_llm import ClaudeCLIClient
from app.utils.geo import CITY_CENTERS, haversine_km
from app.utils.providers import atomic_write_json, clamp_int as _clamp_int, num as _num, slug as _slug

logger = logging.getLogger(__name__)

HOTEL_COLUMNS = ["hotel_id", "city", "name", "room_type", "occupancy", "price_per_night", "rating", "tags", "lat", "lon"]
ROOM_TYPES = ["phòng riêng", "phòng ghép", "suite", "phòng gia đình", "phòng deluxe"]
ROOM_ALIASES = {
    "private": "phòng riêng", "single": "phòng riêng", "double": "phòng riêng", "standard": "phòng riêng",
    "dorm": "phòng ghép", "shared": "phòng ghép", "hostel": "phòng ghép",
    "suite": "suite",
    "family": "phòng gia đình", "gia đình": "phòng gia đình",
    "deluxe": "phòng deluxe", "superior": "phòng deluxe",
}
HOTEL_TAGS = ["yên tĩnh", "trung tâm", "hồ bơi", "bữa sáng", "gia đình"]
MAX_ROWS = 20
MAX_PRICE_USD = 2000.0
VN_LAT, VN_LON, NEAR_CITY_KM = (8.0, 24.0), (102.0, 110.0), 45.0


class HotelProvider:
    def __init__(self, config: Settings = settings, cli: ClaudeCLIClient | None = None) -> None:
        self.config = config
        self.cli = cli or ClaudeCLIClient(config)
        self.last_source = "not_called"

    # ------------------------------------------------------------------
    def search_hotels(self, city: str) -> pd.DataFrame:
        if not self.config.use_live_hotels or not self.cli.available:
            self.last_source = "disabled" if not self.config.use_live_hotels else "no_cli"
            return _empty()
        cached = self._load_cache(city)
        if cached is not None and len(cached) >= self.config.min_live_hotels:
            self.last_source = "cache"
            return cached
        rows = self._fetch(city, MAX_ROWS, exclude=None)
        frame = _rows_to_frame(rows, city)
        if len(frame) < self.config.min_live_hotels:
            self.last_source = "cli_too_few"
            return _empty()
        self._save_cache(city, frame)
        self.last_source = "live_cli"
        return frame

    def collect(self, city: str, target: int = 50, max_rounds: int = 6) -> pd.DataFrame:
        have: dict[str, dict[str, Any]] = {}
        for rec in _rows_to_frame(self._read_cache_raw(city), city).to_dict("records"):
            have[rec["name"].strip().lower()] = rec
        rounds = 0
        while len(have) < target and rounds < max_rounds:
            need = target - len(have)
            rows = self._fetch(city, min(MAX_ROWS, max(need, 8)), exclude=list(have.keys()))
            before = len(have)
            for rec in _rows_to_frame(rows, city).to_dict("records"):
                have.setdefault(rec["name"].strip().lower(), rec)
            rounds += 1
            print(f"  [KS {city}] lượt {rounds}: +{len(have)-before} -> {len(have)}")
            if len(have) == before:
                break
        frame = pd.DataFrame(list(have.values()))
        if frame.empty:
            return _empty()
        frame = frame.drop(columns=["hotel_id"], errors="ignore").reset_index(drop=True)
        frame.insert(0, "hotel_id", range(1, len(frame) + 1))
        frame = frame[HOTEL_COLUMNS]
        if len(frame) >= self.config.min_live_hotels:
            self._save_cache(city, frame)
            self.last_source = "live_cli"
        return frame

    # ------------------------------------------------------------------
    def _fetch(self, city: str, count: int, exclude: list[str] | None) -> list[dict[str, Any]]:
        prompt = _build_prompt(city, count, exclude)
        data = self.cli.invoke_json_list(prompt, web=True)
        if data is None:
            obj = self.cli.invoke_json(prompt, web=True)
            if isinstance(obj, dict):
                for key in ("hotels", "places", "data", "results"):
                    if isinstance(obj.get(key), list):
                        data = obj[key]
                        break
        if not data:
            self.last_source = "cli_" + self.cli.last_source
            return []
        return [x for x in data if isinstance(x, dict)]

    def _cache_path(self, city: str) -> Path:
        return self.config.cache_dir / f"hotels_{_slug(city)}.json"

    def _read_cache_raw(self, city: str) -> list[dict[str, Any]]:
        p = self._cache_path(city)
        if not p.exists():
            return []
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            return d if isinstance(d, list) else []
        except (json.JSONDecodeError, OSError):
            return []

    def _load_cache(self, city: str) -> Optional[pd.DataFrame]:
        p = self._cache_path(city)
        if not p.exists():
            return None
        ttl = self.config.place_cache_ttl_hours * 3600
        if ttl > 0 and (time.time() - p.stat().st_mtime) > ttl:
            return None
        frame = _rows_to_frame(self._read_cache_raw(city), city)
        return frame if not frame.empty else None

    def _save_cache(self, city: str, frame: pd.DataFrame) -> None:
        try:
            atomic_write_json(self._cache_path(city), frame.to_json(orient="records", force_ascii=False), is_text=True)
        except OSError as exc:
            logger.warning("Không ghi được cache khách sạn: %s", exc)


# ----------------------------------------------------------------------
def _build_prompt(city: str, count: int, exclude: list[str] | None) -> str:
    excl = ""
    if exclude:
        excl = "\nKHÔNG lặp lại các khách sạn ĐÃ CÓ (tìm nơi KHÁC): " + "; ".join(exclude[:60]) + "."
    return (
        f"Dùng web search liệt kê tối đa {count} KHÁCH SẠN/HOMESTAY CÓ THẬT ở {city}, Việt Nam, kèm TỌA ĐỘ THẬT "
        "(như trên Google Maps). Chỉ trả về DUY NHẤT một JSON array, không giải thích. Mỗi phần tử:\n"
        '{"name": "Mường Thanh Luxury Đà Nẵng", "room_type": "phòng deluxe", "occupancy": 2, '
        '"price_per_night_usd": 45, "lat": 16.0620, "lon": 108.2440, "rating": 4.5, "tags": ["trung tâm", "hồ bơi"]}\n'
        f"- room_type CHỌN 1 trong: {', '.join(ROOM_TYPES)}.\n"
        "- occupancy: sức chứa (1-8).\n"
        "- price_per_night_usd: giá mỗi đêm quy đổi USD (mức tham khảo).\n"
        "- rating: điểm Google/Booking 3.0-5.0 nếu biết.\n"
        "- lat/lon: toạ độ thực tế WGS84.\n"
        f"- tags: 0-2 nhãn trong [{', '.join(HOTEL_TAGS)}].\n"
        f"Chỉ liệt kê khách sạn NẰM TRONG hoặc SÁT {city}. Đa dạng phân khúc (rẻ đến sang)."
        + excl
    )


def _rows_to_frame(rows: list[dict[str, Any]], city: str) -> pd.DataFrame:
    center = CITY_CENTERS.get(city)
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        if not name or name.lower() in seen:
            continue
        lat, lon = _num(row.get("lat")), _num(row.get("lon"))
        if lat is None or lon is None or not (VN_LAT[0] <= lat <= VN_LAT[1] and VN_LON[0] <= lon <= VN_LON[1]):
            continue
        if center is not None and haversine_km(center[0], center[1], lat, lon) > NEAR_CITY_KM:
            continue
        price = _num(row.get("price_per_night_usd", row.get("price_per_night")))
        if price is None or price <= 0 or price > MAX_PRICE_USD:
            price = 40.0  # mức mặc định hợp lý nếu thiếu/vô lý
        seen.add(name.lower())
        records.append(
            {
                "city": city,
                "name": name,
                "room_type": _norm_room(row.get("room_type")),
                "occupancy": _clamp_int(_num(row.get("occupancy")), 1, 8, 2),
                "price_per_night": round(float(price), 2),
                "rating": round(min(max(_num(row.get("rating")) or 4.3, 1.0), 5.0), 2),
                "tags": "|".join(_clean_tags(row.get("tags"))),
                "lat": round(float(lat), 5),
                "lon": round(float(lon), 5),
            }
        )
    if not records:
        return _empty()
    frame = pd.DataFrame(records)
    frame.insert(0, "hotel_id", range(1, len(frame) + 1))
    return frame[HOTEL_COLUMNS]


def _norm_room(value: Any) -> str:
    text = str(value or "").strip()
    if text in ROOM_TYPES:
        return text
    low = text.lower()
    for alias, canon in ROOM_ALIASES.items():
        if alias in low:
            return canon
    return "phòng riêng"


def _clean_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = re.split(r"[|,;]", value)
    elif isinstance(value, list):
        raw = [str(t) for t in value]
    else:
        raw = []
    return [t.strip() for t in raw if t.strip() in HOTEL_TAGS][:2]


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=HOTEL_COLUMNS)


if __name__ == "__main__":
    p = HotelProvider()
    df = p.collect("Đà Nẵng", target=50)
    print(f"Đà Nẵng: {len(df)} khách sạn thật ({p.last_source})")

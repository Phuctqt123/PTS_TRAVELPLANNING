from __future__ import annotations

"""Lấy NHÀ HÀNG THẬT + toạ độ thật ở Đà Nẵng (web search: Google Maps/TripAdvisor/Foody).

Chuẩn hoá về schema ``restaurants`` (restaurant_id, city, name, cuisine, price_level,
rating, tags, lat, lon). Gom tích luỹ nhiều lượt để đạt số lượng lớn, cache đĩa + fallback CSV.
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

RESTAURANT_COLUMNS = ["restaurant_id", "city", "name", "cuisine", "price_level", "rating", "tags", "lat", "lon"]
# Bộ cuisine hợp lệ của hệ thống (khớp translator + ràng buộc cuisine).
CUISINES = ["Việt Nam", "Hải sản", "Pháp", "Nhật", "Chay", "Ý", "Hàn Quốc", "Đường phố"]
CUISINE_ALIASES = {
    "vietnamese": "Việt Nam", "việt": "Việt Nam", "vietnam": "Việt Nam", "local": "Việt Nam",
    "seafood": "Hải sản", "hải sản": "Hải sản", "hai san": "Hải sản",
    "french": "Pháp", "pháp": "Pháp",
    "japanese": "Nhật", "nhật": "Nhật", "sushi": "Nhật",
    "vegetarian": "Chay", "vegan": "Chay", "chay": "Chay",
    "italian": "Ý", "pizza": "Ý", "ý": "Ý",
    "korean": "Hàn Quốc", "hàn": "Hàn Quốc", "bbq": "Hàn Quốc",
    "street food": "Đường phố", "street": "Đường phố", "đường phố": "Đường phố",
}
REST_TAGS = ["yên tĩnh", "gia đình", "ẩm thực địa phương", "lãng mạn", "phục vụ nhanh"]
MAX_ROWS = 20
VN_LAT, VN_LON, NEAR_CITY_KM = (8.0, 24.0), (102.0, 110.0), 45.0


class RestaurantProvider:
    def __init__(self, config: Settings = settings, cli: ClaudeCLIClient | None = None) -> None:
        self.config = config
        self.cli = cli or ClaudeCLIClient(config)
        self.last_source = "not_called"

    # ------------------------------------------------------------------
    def search_restaurants(self, city: str) -> pd.DataFrame:
        if not self.config.use_live_restaurants or not self.cli.available:
            self.last_source = "disabled" if not self.config.use_live_restaurants else "no_cli"
            return _empty()
        cached = self._load_cache(city)
        if cached is not None and len(cached) >= self.config.min_live_restaurants:
            self.last_source = "cache"
            return cached
        rows = self._fetch(city, MAX_ROWS, exclude=None)
        frame = _rows_to_frame(rows, city)
        if len(frame) < self.config.min_live_restaurants:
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
            print(f"  [NH {city}] lượt {rounds}: +{len(have)-before} -> {len(have)}")
            if len(have) == before:
                break
        frame = pd.DataFrame(list(have.values()))
        if frame.empty:
            return _empty()
        frame = frame.drop(columns=["restaurant_id"], errors="ignore").reset_index(drop=True)
        frame.insert(0, "restaurant_id", range(1, len(frame) + 1))
        frame = frame[RESTAURANT_COLUMNS]
        if len(frame) >= self.config.min_live_restaurants:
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
                for key in ("restaurants", "places", "data", "results"):
                    if isinstance(obj.get(key), list):
                        data = obj[key]
                        break
        if not data:
            self.last_source = "cli_" + self.cli.last_source
            return []
        return [x for x in data if isinstance(x, dict)]

    def _cache_path(self, city: str) -> Path:
        return self.config.cache_dir / f"restaurants_{_slug(city)}.json"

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
            logger.warning("Không ghi được cache nhà hàng: %s", exc)


# ----------------------------------------------------------------------
def _build_prompt(city: str, count: int, exclude: list[str] | None) -> str:
    excl = ""
    if exclude:
        excl = "\nKHÔNG lặp lại các quán ĐÃ CÓ (tìm quán KHÁC): " + "; ".join(exclude[:60]) + "."
    return (
        f"Dùng web search liệt kê tối đa {count} NHÀ HÀNG/QUÁN ĂN CÓ THẬT ở {city}, Việt Nam, kèm TỌA ĐỘ THẬT "
        "(như trên Google Maps). Chỉ trả về DUY NHẤT một JSON array, không giải thích. Mỗi phần tử:\n"
        '{"name": "Bé Mặn - Hải sản", "cuisine": "Hải sản", "lat": 16.0544, "lon": 108.2497, '
        '"price_level": 2, "rating": 4.4, "tags": ["ẩm thực địa phương"]}\n'
        f"- cuisine CHỌN 1 trong: {', '.join(CUISINES)}.\n"
        "- price_level: 1 (rất rẻ) đến 5 (sang), theo mặt bằng giá.\n"
        "- rating: điểm Google 3.0-5.0 nếu biết.\n"
        "- lat/lon: toạ độ thực tế WGS84.\n"
        f"- tags: 0-2 nhãn trong [{', '.join(REST_TAGS)}].\n"
        f"Chỉ liệt kê quán NẰM TRONG hoặc SÁT {city}. Cố gắng ĐA DẠNG cuisine (đủ Hải sản, Việt Nam, Nhật, Hàn, Chay, Ý, Pháp, Đường phố)."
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
        seen.add(name.lower())
        records.append(
            {
                "city": city,
                "name": name,
                "cuisine": _norm_cuisine(row.get("cuisine")),
                "price_level": _clamp_int(_num(row.get("price_level")), 1, 5, 2),
                "rating": round(min(max(_num(row.get("rating")) or 4.2, 1.0), 5.0), 2),
                "tags": "|".join(_clean_tags(row.get("tags"))),
                "lat": round(float(lat), 5),
                "lon": round(float(lon), 5),
            }
        )
    if not records:
        return _empty()
    frame = pd.DataFrame(records)
    frame.insert(0, "restaurant_id", range(1, len(frame) + 1))
    return frame[RESTAURANT_COLUMNS]


def _norm_cuisine(value: Any) -> str:
    text = str(value or "").strip()
    if text in CUISINES:
        return text
    low = text.lower()
    for alias, canon in CUISINE_ALIASES.items():
        if alias in low:
            return canon
    return "Việt Nam"


def _clean_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = re.split(r"[|,;]", value)
    elif isinstance(value, list):
        raw = [str(t) for t in value]
    else:
        raw = []
    return [t.strip() for t in raw if t.strip() in REST_TAGS][:2]


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=RESTAURANT_COLUMNS)


if __name__ == "__main__":
    p = RestaurantProvider()
    df = p.collect("Đà Nẵng", target=50)
    print(f"Đà Nẵng: {len(df)} nhà hàng thật ({p.last_source})")

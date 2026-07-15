from __future__ import annotations

"""Lấy ĐIỂM THAM QUAN THẬT + TỌA ĐỘ THẬT qua web search (Google Maps/Wikipedia/…).

Thay cho việc tự sinh POI giả lập, module dùng cơ chế CLI (Claude Code + WebSearch/
WebFetch) tra các địa điểm có thật của từng thành phố kèm toạ độ WGS84, rồi chuẩn hoá
về đúng schema ``attractions`` mà solver/reranker đang dùng.

Phòng thủ: không có CLI / tắt live / lỗi / quá ít kết quả -> trả rỗng để ``SearchEngine``
rơi về CSV. Có cache đĩa theo thành phố (TTL dài vì POI ít đổi).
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
from app.utils.providers import atomic_write_json, num as _num, slug as _slug

logger = logging.getLogger(__name__)

ATTRACTION_COLUMNS = [
    "attraction_id", "city", "name", "description", "tags",
    "price", "duration", "opening_hours", "rating", "lat", "lon",
]
# Bộ nhãn hợp lệ của hệ thống (khớp translator/preference/rerank).
KNOWN_TAGS = [
    "bảo tàng", "lịch sử", "kiến trúc", "thiên nhiên", "gia đình",
    "đời sống đêm", "yên tĩnh", "biển", "ẩm thực địa phương", "phiêu lưu",
]
MAX_POIS = 18
# Toạ độ hợp lệ trong lãnh thổ Việt Nam (chặn rác).
VN_LAT = (8.0, 24.0)
VN_LON = (102.0, 110.0)
NEAR_CITY_KM = 45.0  # giữ điểm nằm trong/sát thành phố


class AttractionProvider:
    def __init__(self, config: Settings = settings, cli: ClaudeCLIClient | None = None) -> None:
        self.config = config
        self.cli = cli or ClaudeCLIClient(config)
        self.last_source = "not_called"
        self.last_error: str | None = None

    # ------------------------------------------------------------------
    def search_attractions(self, city: str) -> pd.DataFrame:
        """DataFrame điểm tham quan thật cho ``city`` (rỗng nghĩa là nên fallback CSV)."""
        if not self.config.use_live_attractions:
            self.last_source = "disabled"
            return _empty()
        if not self.cli.available:
            self.last_source = "no_cli"
            return _empty()

        cached = self._load_cache(city)
        if cached is not None and len(cached) >= self.config.min_live_attractions:
            self.last_source = "cache"
            return cached

        rows = self._fetch_via_cli(city)
        frame = _rows_to_frame(rows, city)
        if len(frame) < self.config.min_live_attractions:
            self.last_source = self.last_source if self.last_source != "not_called" else "cli_too_few"
            return _empty()
        self._save_cache(city, frame)
        self.last_source = "live_cli"
        self.last_error = None
        return frame

    # ------------------------------------------------------------------
    def collect(self, city: str, target: int = 50, max_rounds: int = 6) -> pd.DataFrame:
        """Gom tích lũy POI thật qua NHIỀU lượt web search cho tới khi đạt ``target``.

        Mỗi lượt loại trừ các địa điểm đã có (để không lặp) và xin thêm điểm mới,
        dedupe theo tên. Ghi cache để plan-time dùng được ngay bộ lớn này.
        """
        have: dict[str, dict[str, Any]] = {}
        # Mồi từ cache sẵn có (nếu có) để không tra lại từ đầu.
        existing = self._read_cache_raw(city)
        for rec in _rows_to_frame(existing, city).to_dict("records"):
            have[rec["name"].strip().lower()] = rec

        rounds = 0
        while len(have) < target and rounds < max_rounds:
            need = target - len(have)
            rows = self._fetch_via_cli(city, count=min(MAX_POIS, max(need, 8)), exclude=list(have.keys()))
            before = len(have)
            for rec in _rows_to_frame(rows, city).to_dict("records"):
                key = rec["name"].strip().lower()
                have.setdefault(key, rec)
            rounds += 1
            print(f"  [{city}] lượt {rounds}: +{len(have) - before} mới -> tổng {len(have)}")
            if len(have) == before:  # lượt này không thêm được gì -> dừng sớm
                break

        frame = pd.DataFrame(list(have.values()))
        if frame.empty:
            return _empty()
        frame = frame.drop(columns=["attraction_id"], errors="ignore").reset_index(drop=True)
        frame.insert(0, "attraction_id", range(1, len(frame) + 1))
        frame = frame[ATTRACTION_COLUMNS]
        if len(frame) >= self.config.min_live_attractions:
            self._save_cache(city, frame)
            self.last_source = "live_cli"
        return frame

    def _read_cache_raw(self, city: str) -> list[dict[str, Any]]:
        path = self._cache_path(city)
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        return data if isinstance(data, list) else []

    # ------------------------------------------------------------------
    def _fetch_via_cli(self, city: str, count: int = MAX_POIS, exclude: list[str] | None = None) -> list[dict[str, Any]]:
        prompt = _build_prompt(city, count=count, exclude=exclude)
        data = self.cli.invoke_json_list(prompt, web=True)
        # Nếu model bọc trong {"places": [...]} thay vì array trần, bóc lại từ object.
        if data is None:
            obj = self.cli.invoke_json(prompt, web=True)
            if isinstance(obj, dict):
                for key in ("places", "attractions", "data", "results"):
                    if isinstance(obj.get(key), list):
                        data = obj[key]
                        break
        self.last_error = self.cli.last_error
        if not data:
            self.last_source = "cli_" + self.cli.last_source
            return []
        return [item for item in data if isinstance(item, dict)]

    # ----- Cache -----
    def _cache_path(self, city: str) -> Path:
        return self.config.cache_dir / f"attractions_{_slug(city)}.json"

    def _load_cache(self, city: str) -> Optional[pd.DataFrame]:
        path = self._cache_path(city)
        if not path.exists():
            return None
        ttl = self.config.attraction_cache_ttl_hours * 3600
        if ttl > 0 and (time.time() - path.stat().st_mtime) > ttl:
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        frame = _rows_to_frame(payload, city)
        return frame if not frame.empty else None

    def _save_cache(self, city: str, frame: pd.DataFrame) -> None:
        try:
            atomic_write_json(self._cache_path(city), frame.to_json(orient="records", force_ascii=False), is_text=True)
        except OSError as exc:
            logger.warning("Không ghi được cache điểm tham quan: %s", exc)


# ----------------------------------------------------------------------
def _build_prompt(city: str, count: int = MAX_POIS, exclude: list[str] | None = None) -> str:
    tag_list = ", ".join(KNOWN_TAGS)
    exclude_line = ""
    if exclude:
        # Chỉ liệt kê một phần để prompt gọn; đủ để model tránh lặp phần lớn.
        sample = "; ".join(exclude[:60])
        exclude_line = (
            f"\nKHÔNG lặp lại các địa điểm ĐÃ CÓ sau đây, hãy tìm điểm KHÁC/mới lạ hơn "
            f"(gồm cả điểm nhỏ, chùa, làng nghề, quán/chợ, công viên, bảo tàng, bãi biển, "
            f"điểm ngắm cảnh...): {sample}."
        )
    return (
        f"Dùng web search liệt kê tối đa {count} ĐIỂM THAM QUAN CÓ THẬT ở {city}, Việt Nam, "
        "kèm TỌA ĐỘ THẬT (như trên Google Maps). Chỉ trả về DUY NHẤT một JSON array, không giải thích. "
        "Mỗi phần tử:\n"
        '{"name": "Cầu Rồng", "lat": 16.0612, "lon": 108.2270, "tags": ["kiến trúc"], '
        '"rating": 4.5, "entry_fee_usd": 0, "duration_hours": 1.0, '
        '"opening_hours": "00:00-23:59", "description": "Cầu hình rồng biểu tượng Đà Nẵng."}\n'
        f"- lat/lon: toạ độ thực tế WGS84.\n"
        f"- tags: 1-3 nhãn CHỌN TỪ danh sách: [{tag_list}].\n"
        "- rating: điểm Google 3.0-5.0 nếu biết.\n"
        "- entry_fee_usd: phí vào cửa quy đổi USD (0 nếu miễn phí).\n"
        "- duration_hours: thời lượng tham quan hợp lý (0.5-5).\n"
        '- opening_hours: "HH:MM-HH:MM".\n'
        "- description: một câu tiếng Việt.\n"
        f"Chỉ liệt kê địa điểm NẰM TRONG hoặc SÁT {city} (bán kính ~30km)."
        + exclude_line
    )


def _rows_to_frame(rows: list[dict[str, Any]], city: str) -> pd.DataFrame:
    center = CITY_CENTERS.get(city)
    records: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        if not name or name.lower() in seen_names:
            continue
        lat, lon = _num(row.get("lat")), _num(row.get("lon"))
        if lat is None or lon is None:
            continue
        if not (VN_LAT[0] <= lat <= VN_LAT[1] and VN_LON[0] <= lon <= VN_LON[1]):
            continue
        if center is not None and haversine_km(center[0], center[1], lat, lon) > NEAR_CITY_KM:
            continue
        tags = _clean_tags(row.get("tags"))
        price = _num(row.get("entry_fee_usd", row.get("price"))) or 0.0
        if price < 0 or price > 500:
            price = 0.0
        duration = _num(row.get("duration_hours", row.get("duration"))) or 1.5
        duration = min(max(duration, 0.5), 6.0)
        rating = _num(row.get("rating")) or 4.3
        rating = min(max(rating, 1.0), 5.0)
        hours = str(row.get("opening_hours") or "").strip()
        if "-" not in hours:
            hours = "08:00-17:00"
        description = str(row.get("description") or "").strip() or f"Điểm tham quan {', '.join(tags)} tại {city}."
        seen_names.add(name.lower())
        records.append(
            {
                "city": city,
                "name": name,
                "description": description,
                "tags": "|".join(tags),
                "price": round(float(price), 2),
                "duration": round(float(duration), 1),
                "opening_hours": hours,
                "rating": round(float(rating), 2),
                "lat": round(float(lat), 5),
                "lon": round(float(lon), 5),
            }
        )
    if not records:
        return _empty()
    frame = pd.DataFrame(records)
    frame.insert(0, "attraction_id", range(1, len(frame) + 1))
    return frame[ATTRACTION_COLUMNS]


def _clean_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = [t.strip() for t in re.split(r"[|,;]", value)]
    elif isinstance(value, list):
        raw = [str(t).strip() for t in value]
    else:
        raw = []
    tags = [t for t in raw if t in KNOWN_TAGS]
    return tags[:3] or ["thiên nhiên"]


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=ATTRACTION_COLUMNS)


def warm_all_cities() -> None:
    """Tra & cache trước điểm tham quan thật cho mọi thành phố (chạy 1 lần cho nhanh về sau)."""
    provider = AttractionProvider()
    for city in CITY_CENTERS:
        frame = provider.search_attractions(city)
        print(f"{city}: {len(frame)} POI thật ({provider.last_source})")


if __name__ == "__main__":
    warm_all_cities()

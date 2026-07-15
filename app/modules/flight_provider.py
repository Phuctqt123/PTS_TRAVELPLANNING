from __future__ import annotations

"""Lấy dữ liệu chuyến bay THẬT qua web search (module hóa, không phụ thuộc API key).

Thay vì gọi một API chuyến bay đơn thuần, module dùng cơ chế CLI của Claude Code
(có bật ``WebSearch``/``WebFetch``) để tra cứu chuyến bay thực tế trên tuyến yêu
cầu, rồi chuẩn hóa kết quả về đúng schema ``flights`` mà solver đang dùng
(``flight_id, origin, destination, departure_time, arrival_time, price, airline``).

Thiết kế phòng thủ:
- Có cache đĩa theo tuyến + TTL để tránh gọi CLI (chậm) lặp lại.
- Nếu CLI không khả dụng / lỗi / trả rỗng => trả DataFrame rỗng để tầng gọi
  (``SearchEngine``) rơi về dữ liệu CSV. Nhờ vậy vẫn chạy được offline & test.
"""

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from app.config import Settings, settings
from app.schemas.travel import TravelQuery
from app.services.cli_llm import ClaudeCLIClient
from app.utils.providers import atomic_write_json, num as _coerce_price, slug as _slug

logger = logging.getLogger(__name__)

FLIGHT_COLUMNS = ["flight_id", "origin", "destination", "departure_time", "arrival_time", "price", "airline"]
MAX_FLIGHTS = 12
# Chặn giá vô lý (thường do model trả VND thay vì USD) làm nhiễu dữ liệu.
MAX_REASONABLE_USD = 20000.0


class FlightProvider:
    def __init__(self, config: Settings = settings, cli: ClaudeCLIClient | None = None) -> None:
        self.config = config
        self.cli = cli or ClaudeCLIClient(config)
        self.last_source = "not_called"
        self.last_error: str | None = None

    # ------------------------------------------------------------------
    def search_flights(self, query: TravelQuery) -> pd.DataFrame:
        """Trả về DataFrame chuyến bay thật cho tuyến ``origin -> destination``.

        DataFrame rỗng nghĩa là không lấy được dữ liệu thật -> caller nên fallback.
        """
        if not self.config.use_live_flights:
            self.last_source = "disabled"
            return _empty_frame()

        cached = self._load_cache(query)
        if cached is not None:
            self.last_source = "cache"
            return cached

        # 1) SerpApi Google Flights (giá/giờ ĐÚNG Google Flights) nếu có key.
        source = "serpapi"
        rows = self._fetch_via_serpapi(query)
        # 2) Fallback: web-search qua CLI (ước lượng) nếu chưa có key/không ra.
        if not rows and self.cli.available:
            rows = self._fetch_via_cli(query)
            source = "live_cli"

        if not rows:
            self.last_source = self.last_source if self.last_source != "not_called" else "empty"
            return _empty_frame()

        frame = _rows_to_frame(rows, query)
        if frame.empty:
            self.last_source = source + "_unparsable"
            return frame
        self._save_cache(query, frame)
        self.last_source = source
        self.last_error = None
        return frame

    # ------------------------------------------------------------------
    def _fetch_via_serpapi(self, query: TravelQuery) -> list[dict[str, Any]]:
        """Lấy chuyến bay THẬT từ SerpApi Google Flights (đúng giá/giờ Google Flights)."""
        import datetime
        import ssl
        import urllib.parse
        import urllib.request

        import certifi

        from app.utils.geo import CITY_IATA

        key = self.config.serpapi_key
        orig = CITY_IATA.get(query.origin)
        dest = CITY_IATA.get(query.destination)
        if not key or not orig or not dest or orig == dest:
            return []
        date = _resolve_date(query)
        params = {
            "engine": "google_flights", "departure_id": orig, "arrival_id": dest,
            "outbound_date": date, "type": "2", "currency": "VND", "hl": "vi", "gl": "vn", "api_key": key,
        }
        url = "https://serpapi.com/search?" + urllib.parse.urlencode(params)
        try:
            ctx = ssl.create_default_context(cafile=certifi.where())
            with urllib.request.urlopen(url, timeout=40, context=ctx) as resp:
                data = json.loads(resp.read())
        except Exception as exc:
            self.last_error = str(exc)
            logger.warning("SerpApi lỗi, thử fallback: %s", exc)
            return []
        if isinstance(data, dict) and data.get("error"):
            self.last_error = str(data["error"])
            return []
        groups = (data.get("best_flights") or []) + (data.get("other_flights") or [])
        rate = self.config.usd_to_vnd
        out: list[dict[str, Any]] = []
        for g in groups:
            segs = g.get("flights") or []
            if not segs:
                continue
            vnd = _coerce_price(g.get("price"))
            if vnd is None or vnd <= 0:
                continue
            out.append(
                {
                    "airline": str(segs[0].get("airline") or "").strip(),
                    "departure_time": str(segs[0].get("departure_airport", {}).get("time") or "").strip(),
                    "arrival_time": str(segs[-1].get("arrival_airport", {}).get("time") or "").strip(),
                    "price_usd": round(vnd / rate, 4),  # VND -> USD nội bộ (hiển thị sẽ đổi lại VND)
                }
            )
        return out

    def _fetch_via_cli(self, query: TravelQuery) -> list[dict[str, Any]]:
        prompt = _build_prompt(query)
        data = self.cli.invoke_json_list(prompt, web=True)
        self.last_error = self.cli.last_error
        if data is None:
            self.last_source = "cli_" + self.cli.last_source
            return []
        return [item for item in data if isinstance(item, dict)]

    # ----- Cache -----
    def _cache_path(self, query: TravelQuery) -> Path:
        # Cache theo tuyến + NGÀY (giá/giờ khác nhau theo ngày).
        slug = _slug(f"{query.origin}__{query.destination}")
        return self.config.cache_dir / f"flights_{slug}_{_resolve_date(query)}.json"

    def _load_cache(self, query: TravelQuery) -> Optional[pd.DataFrame]:
        path = self._cache_path(query)
        if not path.exists():
            return None
        ttl_seconds = self.config.flight_cache_ttl_hours * 3600
        if ttl_seconds > 0 and (time.time() - path.stat().st_mtime) > ttl_seconds:
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        frame = _rows_to_frame(payload, query)
        return frame if not frame.empty else None

    def _save_cache(self, query: TravelQuery, frame: pd.DataFrame) -> None:
        try:
            atomic_write_json(self._cache_path(query), frame.to_json(orient="records", force_ascii=False), is_text=True)
        except OSError as exc:
            logger.warning("Không ghi được cache chuyến bay: %s", exc)


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def _resolve_date(query: TravelQuery) -> str:
    """Ngày khởi hành: lấy từ câu hỏi nếu có, ngược lại mặc định ~10 ngày tới."""
    import datetime

    depart = getattr(query, "depart_date", None)
    if depart:
        return depart
    return (datetime.date.today() + datetime.timedelta(days=10)).isoformat()


def _build_prompt(query: TravelQuery) -> str:
    return (
        "Bạn là công cụ tra cứu chuyến bay GIÁ RẺ. Dùng web search (Google Flights, Traveloka, "
        "Skyscanner, trang hãng...) để tìm các vé MỘT CHIỀU RẺ NHẤT đúng chiều "
        f"từ '{query.origin}' ĐẾN '{query.destination}' (KHÔNG lấy chiều ngược lại), "
        "khởi hành trong khoảng 1-2 tuần tới.\n"
        "Ưu tiên hãng giá rẻ (VietJet Air, Vietravel Airlines, Pacific Airlines) và các mức giá THẤP NHẤT tìm được. "
        f"Sắp xếp theo giá TĂNG DẦN (rẻ nhất lên đầu) và trả tối đa {MAX_FLIGHTS} vé rẻ nhất.\n"
        "Chỉ trả về DUY NHẤT một JSON array, không kèm giải thích. Mỗi phần tử:\n"
        '{"airline": "VietJet Air", "departure_time": "2026-07-10T08:00", '
        '"arrival_time": "2026-07-10T09:20", "price_usd": 28.0, '
        f'"origin": "{query.origin}", "destination": "{query.destination}"}}\n'
        "Yêu cầu: departure_time/arrival_time theo ISO 8601; price_usd là SỐ theo đơn vị USD, là giá vé "
        "MỘT CHIỀU đúng tuyến (quy đổi nếu nguồn ghi VND). Nếu không chắc giá, ước lượng hợp lý theo mặt bằng thị trường."
    )


def _rows_to_frame(rows: list[dict[str, Any]], query: TravelQuery) -> pd.DataFrame:
    records: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for idx, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        price = _coerce_price(row.get("price_usd", row.get("price")))
        if price is None or price <= 0 or price > MAX_REASONABLE_USD:
            continue
        airline = str(row.get("airline") or "").strip() or "Unknown Airline"
        # Khử trùng: cùng hãng + giờ đi + giá -> coi là một chuyến.
        dep = str(row.get("departure_time") or "").strip()
        sig = (airline.lower(), dep, round(float(price), 2))
        if sig in seen:
            continue
        seen.add(sig)
        records.append(
            {
                "flight_id": idx,
                # Ép đúng tuyến người dùng yêu cầu để ràng buộc 'flight' của solver luôn khớp.
                "origin": query.origin,
                "destination": query.destination,
                "departure_time": str(row.get("departure_time") or "").strip(),
                "arrival_time": str(row.get("arrival_time") or "").strip(),
                "price": round(float(price), 2),
                "airline": airline,
            }
        )
    if not records:
        return _empty_frame()
    frame = pd.DataFrame(records, columns=FLIGHT_COLUMNS)
    frame = frame.sort_values("price").reset_index(drop=True)
    frame["flight_id"] = range(1, len(frame) + 1)
    return frame.head(MAX_FLIGHTS)


def _empty_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=FLIGHT_COLUMNS)

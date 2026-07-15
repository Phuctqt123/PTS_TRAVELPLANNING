from __future__ import annotations

"""Định tuyến đường bộ THẬT bằng OSRM (Open Source Routing Machine).

Thay cho ước lượng "chim bay × 1.35", module gọi OSRM để lấy quãng đường + thời gian
ĐI ĐƯỜNG BỘ THẬT cho cả lộ trình một ngày (KS → các điểm → KS) trong MỘT lần gọi,
kèm chi tiết từng chặng. Miễn phí, không cần API key (server công khai mặc định).

Phòng thủ: tắt OSRM / offline / lỗi mạng → fallback công thức cũ (haversine × 1.35,
30 km/h) để hệ thống vẫn chạy. Có cache trong tiến trình để không gọi lại lộ trình trùng.
"""

import json
import logging
import urllib.request
from typing import Any

from app.config import Settings, settings
from app.utils.geo import ROAD_DISTANCE_FACTOR, haversine_km, travel_minutes

logger = logging.getLogger(__name__)

# Cache theo tiến trình: chữ ký lộ trình -> kết quả. Sống suốt vòng đời server.
_CACHE: dict[str, dict[str, Any]] = {}
_LAST_SOURCE = "not_called"


def last_source() -> str:
    return _LAST_SOURCE


def _signature(coords: list[tuple[float, float]]) -> str:
    return ";".join(f"{round(lat, 5)},{round(lon, 5)}" for lat, lon in coords)


class RoutingProvider:
    def __init__(self, config: Settings = settings) -> None:
        self.config = config

    def route(self, coords: list[tuple[float, float]]) -> dict[str, Any]:
        """Trả về {distance_km, time_min, legs:[{distance_km,time_min}...], source} cho lộ trình.

        ``coords`` là danh sách (lat, lon) theo thứ tự ghé.
        """
        global _LAST_SOURCE
        if len(coords) < 2:
            return {"distance_km": 0.0, "time_min": 0.0, "legs": [], "source": "empty"}

        key = _signature(coords)
        if key in _CACHE:
            _LAST_SOURCE = _CACHE[key]["source"]
            return _CACHE[key]

        result = self._via_osrm(coords) or self._fallback(coords)
        _CACHE[key] = result
        _LAST_SOURCE = result["source"]
        return result

    # ------------------------------------------------------------------
    def _via_osrm(self, coords: list[tuple[float, float]]) -> dict[str, Any] | None:
        if not self.config.use_osrm:
            return None
        # OSRM đọc lon,lat (kinh độ trước).
        path = ";".join(f"{lon},{lat}" for lat, lon in coords)
        url = f"{self.config.osrm_base_url}/route/v1/driving/{path}?overview=false&steps=false&annotations=false"
        try:
            with urllib.request.urlopen(url, timeout=self.config.osrm_timeout) as resp:
                data = json.loads(resp.read())
        except Exception as exc:  # mạng lỗi/timeout/parse
            logger.warning("OSRM lỗi, dùng ước lượng: %s", exc)
            return None
        if data.get("code") != "Ok" or not data.get("routes"):
            return None
        route = data["routes"][0]
        legs = [
            {"distance_km": leg.get("distance", 0.0) / 1000.0, "time_min": leg.get("duration", 0.0) / 60.0}
            for leg in route.get("legs", [])
        ]
        return {
            "distance_km": route.get("distance", 0.0) / 1000.0,
            "time_min": route.get("duration", 0.0) / 60.0,
            "legs": legs,
            "source": "osrm",
        }

    def _fallback(self, coords: list[tuple[float, float]]) -> dict[str, Any]:
        """Ước lượng cũ: mỗi chặng = chim bay × 1.35; thời gian theo 30 km/h."""
        legs: list[dict[str, float]] = []
        total = 0.0
        for i in range(1, len(coords)):
            km = haversine_km(coords[i - 1][0], coords[i - 1][1], coords[i][0], coords[i][1]) * ROAD_DISTANCE_FACTOR
            legs.append({"distance_km": km, "time_min": travel_minutes(km)})
            total += km
        return {"distance_km": total, "time_min": travel_minutes(total), "legs": legs, "source": "fallback"}

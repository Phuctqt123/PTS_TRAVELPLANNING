from __future__ import annotations

"""Ước tính chi phí đi lại nội thành + phương tiện đề xuất (Grab/taxi).

Lấy biểu giá cước THẬT (giá mở cửa, giá/km, giá/phút cho GrabBike & GrabCar) của
từng thành phố qua web search bằng cơ chế CLI (Claude Code), rồi tính chi phí mỗi
ngày từ quãng đường + thời gian di chuyển mà solver đã tính.

Phòng thủ: không có CLI / tắt live / lỗi -> dùng biểu giá mặc định (Việt Nam) để
kết quả vẫn hợp lý và test tất định. Có cache đĩa + cache RAM theo thành phố.
"""

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Optional

from app.config import Settings, settings
from app.services.cli_llm import ClaudeCLIClient
from app.utils.providers import atomic_write_json, num as _num, slug as _slug

logger = logging.getLogger(__name__)

# Biểu giá mặc định (USD) — xấp xỉ mặt bằng Grab Việt Nam, dùng khi không tra được web.
DEFAULT_RATES: dict[str, dict[str, float]] = {
    "bike": {"base": 0.50, "per_km": 0.16, "per_min": 0.008},
    "car": {"base": 1.15, "per_km": 0.34, "per_min": 0.012},
}
MODE_LABELS = {"bike": "GrabBike", "car": "GrabCar (4 chỗ)"}
WALK_THRESHOLD_KM = 0.8

# Cache RAM theo thành phố cho vòng đời tiến trình (solver gọi nhiều lần/kế hoạch).
_RATE_CACHE: dict[str, dict[str, Any]] = {}


class TransportProvider:
    def __init__(self, config: Settings = settings, cli: ClaudeCLIClient | None = None) -> None:
        self.config = config
        self.cli = cli or ClaudeCLIClient(config)
        self.last_source = "not_called"

    # ------------------------------------------------------------------
    def rates_for_city(self, city: str) -> dict[str, Any]:
        """Trả về {'bike':{base,per_km,per_min}, 'car':{...}, 'source', 'currency'}."""
        if city in _RATE_CACHE:
            self.last_source = _RATE_CACHE[city].get("source", "cache")
            return _RATE_CACHE[city]

        rates = self._load_disk(city)
        if rates is None:
            rates = self._fetch_via_cli(city)
        if rates is None:
            rates = {"bike": dict(DEFAULT_RATES["bike"]), "car": dict(DEFAULT_RATES["car"]),
                     "currency": "USD", "source": "default"}
        _RATE_CACHE[city] = rates
        self.last_source = rates.get("source", "default")
        return rates

    def estimate_day(
        self,
        city: str,
        distance_km: float,
        time_min: float,
        num_stops: int,
        occupancy: int = 1,
    ) -> dict[str, Any]:
        """Ước tính chi phí + phương tiện đề xuất cho lộ trình một ngày.

        Mỗi chặng (KS -> điểm -> ... -> KS) là một cuốc xe riêng nên giá mở cửa tính
        theo số chặng. Trả về mode đề xuất + chi phí, kèm phương án thay thế để so sánh.
        """
        if distance_km <= WALK_THRESHOLD_KM or num_stops <= 0:
            return {"mode": "Đi bộ", "cost": 0.0, "options": [], "source": self.last_source}

        rates = self.rates_for_city(city)
        num_legs = num_stops + 1  # khứ hồi từ khách sạn
        options = []
        for key in ("bike", "car"):
            r = rates.get(key, DEFAULT_RATES[key])
            cost = num_legs * r["base"] + distance_km * r["per_km"] + time_min * r["per_min"]
            options.append({"mode": MODE_LABELS[key], "cost": round(cost, 2), "_key": key})

        avg_leg = distance_km / max(num_legs, 1)
        # GrabBike chỉ chở 1 khách -> từ 2 người trở lên nên đi GrabCar; chặng quá dài cũng ưu tiên car.
        suggest_key = "car" if (occupancy >= 2 or avg_leg > 10.0) else "bike"
        suggested = next(o for o in options if o["_key"] == suggest_key)
        alt = next(o for o in options if o["_key"] != suggest_key)
        return {
            "mode": suggested["mode"],
            "cost": suggested["cost"],
            "options": [{"mode": o["mode"], "cost": o["cost"]} for o in (suggested, alt)],
            "source": rates.get("source", self.last_source),
        }

    # ------------------------------------------------------------------
    def _fetch_via_cli(self, city: str) -> Optional[dict[str, Any]]:
        if not self.config.use_live_transport or not self.cli.available:
            return None
        prompt = _build_prompt(city)
        data = self.cli.invoke_json(prompt, web=True)
        if not isinstance(data, dict):
            return None
        parsed = _parse_rates(data)
        if parsed is None:
            return None
        parsed["source"] = "live_cli"
        self._save_disk(city, parsed)
        return parsed

    # ----- Cache đĩa -----
    def _disk_path(self, city: str) -> Path:
        return self.config.cache_dir / f"transport_{_slug(city)}.json"

    def _load_disk(self, city: str) -> Optional[dict[str, Any]]:
        path = self._disk_path(city)
        if not path.exists():
            return None
        ttl = self.config.transport_cache_ttl_hours * 3600
        if ttl > 0 and (time.time() - path.stat().st_mtime) > ttl:
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        parsed = _parse_rates(data)
        if parsed is None:
            return None
        parsed["source"] = "cache"
        return parsed

    def _save_disk(self, city: str, rates: dict[str, Any]) -> None:
        try:
            atomic_write_json(self._disk_path(city), rates)
        except OSError as exc:
            logger.warning("Không ghi được cache giá cước: %s", exc)


# ----------------------------------------------------------------------
def _build_prompt(city: str) -> str:
    return (
        f"Dùng web search tìm biểu giá cước Grab HIỆN TẠI ở {city}, Việt Nam. "
        "Cần giá cho GrabBike (xe máy) và GrabCar 4 chỗ, quy đổi sang USD. "
        "Chỉ trả về DUY NHẤT một JSON, không giải thích, dạng:\n"
        '{"bike": {"base": 0.5, "per_km": 0.16, "per_min": 0.008}, '
        '"car": {"base": 1.15, "per_km": 0.34, "per_min": 0.012}}\n'
        "Trong đó base = giá mở cửa (USD), per_km = giá mỗi km (USD), per_min = giá mỗi phút (USD). "
        "Nếu nguồn ghi VND, hãy tự quy đổi sang USD theo tỷ giá hiện hành."
    )


def _parse_rates(data: dict[str, Any]) -> Optional[dict[str, Any]]:
    out: dict[str, Any] = {}
    for key in ("bike", "car"):
        section = data.get(key)
        if not isinstance(section, dict):
            return None
        try:
            base = _num(section.get("base"))
            per_km = _num(section.get("per_km"))
            per_min = _num(section.get("per_min", 0.0))
        except (TypeError, ValueError):
            return None
        # Chặn giá trị vô lý (khả năng model trả VND thay vì USD).
        if base is None or per_km is None or base > 50 or per_km > 20:
            return None
        out[key] = {"base": base, "per_km": per_km, "per_min": per_min or 0.0}
    out["currency"] = "USD"
    return out



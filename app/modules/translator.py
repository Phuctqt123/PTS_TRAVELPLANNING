from __future__ import annotations

import re
import unicodedata
from typing import Any

from pydantic import ValidationError

from app.schemas.travel import TravelQuery
from app.services.llm import GeminiClient
from app.utils.dates import parse_depart_date
from app.utils.money import budget_text_to_usd


KNOWN_CITIES = ["Hà Nội", "Đà Nẵng", "TP Hồ Chí Minh", "Huế", "Hội An", "Nha Trang", "Đà Lạt", "Phú Quốc"]
CITY_ALIASES = {
    "ha noi": "Hà Nội",
    "hanoi": "Hà Nội",
    "da nang": "Đà Nẵng",
    "danang": "Đà Nẵng",
    "tp ho chi minh": "TP Hồ Chí Minh",
    "thanh pho ho chi minh": "TP Hồ Chí Minh",
    "ho chi minh city": "TP Hồ Chí Minh",
    "sai gon": "TP Hồ Chí Minh",
    "saigon": "TP Hồ Chí Minh",
    "hue": "Huế",
    "hoi an": "Hội An",
    "nha trang": "Nha Trang",
    "da lat": "Đà Lạt",
    "phu quoc": "Phú Quốc",
}
KNOWN_TAGS = [
    "lịch sử",
    "bảo tàng",
    "kiến trúc",
    "thiên nhiên",
    "gia đình",
    "đời sống đêm",
    "yên tĩnh",
    "biển",
    "ẩm thực địa phương",
    "phiêu lưu",
]
TAG_ALIASES = {
    "historical": "lịch sử",
    "history": "lịch sử",
    "museum": "bảo tàng",
    "architecture": "kiến trúc",
    "nature": "thiên nhiên",
    "family": "gia đình",
    "nightlife": "đời sống đêm",
    "quiet": "yên tĩnh",
    "beach": "biển",
    "food": "ẩm thực địa phương",
    "local food": "ẩm thực địa phương",
    "adventure": "phiêu lưu",
}
KNOWN_CUISINES = {
    "việt nam": "Việt Nam",
    "vietnamese": "Việt Nam",
    "hải sản": "Hải sản",
    "seafood": "Hải sản",
    "pháp": "Pháp",
    "french": "Pháp",
    "nhật": "Nhật",
    "japanese": "Nhật",
    "chay": "Chay",
    "vegetarian": "Chay",
    "ý": "Ý",
    "italian": "Ý",
    "hàn quốc": "Hàn Quốc",
    "korean": "Hàn Quốc",
    "đường phố": "Đường phố",
    "street food": "Đường phố",
}
ROOM_TYPES = ["phòng riêng", "phòng ghép", "suite", "phòng gia đình", "phòng deluxe"]


class Translator:
    def __init__(self, client: GeminiClient | None = None) -> None:
        self.client = client or GeminiClient()
        self.last_source = "not_called"

    def parse(self, query: str) -> TravelQuery:
        prompt = (
            "Bạn là bộ dịch truy vấn du lịch tiếng Việt. Hãy trích xuất yêu cầu sau thành JSON "
            "với các khóa origin, destination, days, budget, preferences, dislikes, cuisine, "
            "room_type, occupancy. Chỉ trả về JSON hợp lệ.\n"
            f"Yêu cầu: {query}"
        )
        data = self.client.invoke_json(prompt)
        # Ngân sách nhập bằng VND (vd "30 triệu") -> quy về USD nội bộ; ưu tiên số từ câu gốc.
        override_budget = budget_text_to_usd(query)
        depart_date = parse_depart_date(query)
        if data:
            normalized = _normalize_llm_query(data)
            if override_budget is not None:
                normalized["budget"] = override_budget
            if depart_date is not None:
                normalized["depart_date"] = depart_date
            try:
                self.last_source = "claude_cli_json"
                return TravelQuery.model_validate(normalized)
            except ValidationError as exc:
                self.client.last_error = str(exc)
                self.last_source = "fallback_validation_error"
        self.last_source = self.client.last_json_source
        return self._fallback_parse(query, override_budget, depart_date)

    def _fallback_parse(self, text: str, override_budget: float | None = None, depart_date: str | None = None) -> TravelQuery:
        lowered = text.lower()
        normalized = _strip_accents(lowered)
        days_match = re.search(r"(\d+)\s*(?:ngày|ngay|[- ]?day)", lowered)
        budget_match = re.search(r"(?:dưới|duoi|không quá|khong qua|tối đa|toi da|under|budget|within|below)?\s*\$?\s*(\d{2,6})", lowered)
        cities = _find_cities(normalized)
        origin = cities[0] if cities else "Hà Nội"
        destination = cities[1] if len(cities) > 1 else ("Đà Nẵng" if origin != "Đà Nẵng" else "Hà Nội")
        from_to = re.search(
            r"(?:từ|tu|from)\s+(.+?)\s+(?:đến|den|to)\s+(.+?)(?:\s+dưới|\s+duoi|\s+không quá|\s+khong qua|\s+trong|\s+under|\s+within|\s+for|\s+\d|$)",
            text,
            flags=re.I,
        )
        if from_to:
            origin = _canonical_city(from_to.group(1).strip()) or origin
            destination = _canonical_city(from_to.group(2).strip()) or destination
        room_type = next((room for room in ROOM_TYPES if room in lowered), None)
        # Bỏ cụm loại phòng trước khi dò tag để "phòng gia đình" không bị hiểu thành sở thích "gia đình".
        tag_text = lowered.replace(room_type, " ") if room_type else lowered
        prefs = _find_tags(tag_text, _strip_accents(tag_text))
        cuisine = _find_cuisine(lowered, normalized)
        occupancy_match = re.search(r"(\d+)\s*(?:người|nguoi|khách|khach|people|persons?|guests?)", lowered)
        return TravelQuery(
            origin=origin,
            destination=destination,
            days=int(days_match.group(1)) if days_match else 3,
            budget=override_budget if override_budget is not None else (float(budget_match.group(1)) if budget_match else 800.0),
            preferences=prefs,
            cuisine=cuisine,
            room_type=room_type,
            occupancy=min(8, max(1, int(occupancy_match.group(1)))) if occupancy_match else 1,
            depart_date=depart_date,
        )


def _strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFD", value)
    without_marks = "".join(char for char in decomposed if unicodedata.category(char) != "Mn")
    return without_marks.replace("đ", "d").replace("Đ", "D")


def _canonical_city(value: str) -> str | None:
    normalized = _strip_accents(value.lower())
    for alias, city in CITY_ALIASES.items():
        if alias in normalized:
            return city
    return None


def _find_cities(normalized_text: str) -> list[str]:
    matches: list[tuple[int, str]] = []
    for alias, city in CITY_ALIASES.items():
        position = normalized_text.find(alias)
        if position >= 0:
            matches.append((position, city))
    found: list[str] = []
    for _, city in sorted(matches, key=lambda item: item[0]):
        if city not in found:
            found.append(city)
    return found


def _find_cuisine(lowered: str, normalized: str) -> str | None:
    """Dò ẩm thực theo RANH GIỚI TỪ. Khoá ngắn (vd "ý") chỉ khớp bản có dấu, vì bản bỏ dấu ("y")
    xuất hiện trong hầu hết mọi câu (vd "ngay") và từng khiến mọi yêu cầu bị hiểu thành ẩm thực Ý."""
    for key, value in KNOWN_CUISINES.items():
        if re.search(rf"(?<!\w){re.escape(key)}(?!\w)", lowered):
            return value
        plain = _strip_accents(key)
        if len(plain) >= 4 and re.search(rf"(?<!\w){re.escape(plain)}(?!\w)", normalized):
            return value
    return None


def _find_tags(lowered: str, normalized: str) -> list[str]:
    tags = [tag for tag in KNOWN_TAGS if tag in lowered or _strip_accents(tag) in normalized]
    for alias, tag in TAG_ALIASES.items():
        if alias in lowered or _strip_accents(alias) in normalized:
            tags.append(tag)
    return sorted(set(tags))


def _normalize_llm_query(data: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(data)
    normalized["budget"] = _coerce_number(normalized.get("budget"), default=800.0)
    normalized["days"] = int(_coerce_number(normalized.get("days"), default=3))
    normalized["occupancy"] = int(_coerce_number(normalized.get("occupancy"), default=1))
    normalized["preferences"] = _coerce_string_list(normalized.get("preferences"))
    normalized["dislikes"] = _coerce_string_list(normalized.get("dislikes"))
    normalized["cuisine"] = _coerce_optional_string(normalized.get("cuisine"))
    normalized["room_type"] = _coerce_optional_string(normalized.get("room_type"))
    return normalized


def _coerce_number(value: Any, default: float) -> float:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"\d+(?:[.,]\d+)?", str(value))
    if not match:
        return default
    return float(match.group(0).replace(",", "."))


def _coerce_string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        parts = re.split(r"[|,;]", value)
        return [part.strip() for part in parts if part.strip()]
    return [str(value).strip()] if str(value).strip() else []


def _coerce_optional_string(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, list):
        for item in value:
            text = str(item).strip()
            if text:
                return text
        return None
    text = str(value).strip()
    return text or None

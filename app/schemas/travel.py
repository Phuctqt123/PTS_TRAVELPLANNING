from __future__ import annotations

from datetime import time
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator


class TravelQuery(BaseModel):
    origin: str
    destination: str
    days: int = Field(ge=1, le=30)
    budget: float = Field(gt=0)
    preferences: list[str] = Field(default_factory=list)
    dislikes: list[str] = Field(default_factory=list)
    cuisine: Optional[str] = None
    room_type: Optional[str] = None
    occupancy: int = Field(default=1, ge=1, le=8)
    depart_date: Optional[str] = None  # ngày khởi hành (ISO YYYY-MM-DD) parse từ câu hỏi
    original_text: str | None = None
    fusion_requirements: list[dict[str, Any]] = Field(default_factory=list)
    budget_evidence: dict[str, Any] | None = None

    @field_validator("origin", "destination")
    @classmethod
    def normalize_city(cls, value: str) -> str:
        normalized = " ".join(value.strip().split())
        aliases = {
            "hanoi": "Hà Nội",
            "ha noi": "Hà Nội",
            "hà nội": "Hà Nội",
            "danang": "Đà Nẵng",
            "da nang": "Đà Nẵng",
            "đà nẵng": "Đà Nẵng",
            "ho chi minh city": "TP Hồ Chí Minh",
            "tp hồ chí minh": "TP Hồ Chí Minh",
            "tp ho chi minh": "TP Hồ Chí Minh",
            "sài gòn": "TP Hồ Chí Minh",
            "saigon": "TP Hồ Chí Minh",
            "sai gon": "TP Hồ Chí Minh",
            "hue": "Huế",
            "huế": "Huế",
            "hoi an": "Hội An",
            "hội an": "Hội An",
            "da lat": "Đà Lạt",
            "đà lạt": "Đà Lạt",
            "phu quoc": "Phú Quốc",
            "phú quốc": "Phú Quốc",
            "nha trang": "Nha Trang",
        }
        return aliases.get(normalized.lower(), normalized.title())

    @field_validator("preferences", "dislikes")
    @classmethod
    def normalize_tags(cls, values: list[str]) -> list[str]:
        return sorted({value.strip().lower() for value in values if value.strip()})


class User(BaseModel):
    user_id: int
    age: int
    country: str
    travel_style: str
    budget_level: str
    preferences: list[str]
    dislikes: list[str]

    @field_validator("preferences", "dislikes", mode="before")
    @classmethod
    def split_user_tags(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            return [item for item in value.split("|") if item]
        if isinstance(value, list):
            return value
        return []


class Attraction(BaseModel):
    attraction_id: int
    city: str
    name: str
    description: str
    tags: list[str]
    price: float
    duration: float
    opening_hours: str
    rating: float
    lat: float = 0.0
    lon: float = 0.0

    @field_validator("tags", mode="before")
    @classmethod
    def split_tags(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            return [item for item in value.split("|") if item]
        if isinstance(value, list):
            return value
        return []


class Restaurant(BaseModel):
    restaurant_id: int
    city: str
    name: str
    cuisine: str
    price_level: int = Field(ge=1, le=5)
    rating: float
    tags: list[str] = Field(default_factory=list)
    lat: float = 0.0
    lon: float = 0.0

    @property
    def estimated_price(self) -> float:
        # Giá 1 bữa/người (USD nội bộ) theo mặt bằng VN: mức 1 rẻ (~vỉa hè) đến 5 (cao cấp).
        from app.config import settings

        return float(settings.restaurant_meal_base_usd + self.price_level * settings.restaurant_meal_per_level_usd)

    @field_validator("tags", mode="before")
    @classmethod
    def split_tags(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            return [item for item in value.split("|") if item]
        if isinstance(value, list):
            return value
        return []


class Hotel(BaseModel):
    hotel_id: int
    city: str
    name: str
    room_type: str
    occupancy: int
    price_per_night: float
    rating: float
    tags: list[str] = Field(default_factory=list)
    lat: float = 0.0
    lon: float = 0.0

    @field_validator("tags", mode="before")
    @classmethod
    def split_tags(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            return [item for item in value.split("|") if item]
        if isinstance(value, list):
            return value
        return []


class Flight(BaseModel):
    flight_id: int
    origin: str
    destination: str
    departure_time: str
    arrival_time: str
    price: float
    airline: str
    booking_url: Optional[str] = None


class Review(BaseModel):
    review_id: int
    user_id: int
    poi_id: int
    rating: int = Field(ge=1, le=5)
    review_text: str


class PreferenceProfile(BaseModel):
    user_id: int
    likes: list[str] = Field(default_factory=list)
    dislikes: list[str] = Field(default_factory=list)
    summary: str = ""

    def as_text(self) -> str:
        return f"Thích: {', '.join(self.likes)}. Không thích: {', '.join(self.dislikes)}. {self.summary}"


class RankedItem(BaseModel):
    item_type: str
    item_id: int
    score: float
    explanation: str
    data: dict[str, Any]


class ItineraryDay(BaseModel):
    day: int
    breakfast: Optional[Restaurant] = None
    lunch: Optional[Restaurant] = None
    dinner: Optional[Restaurant] = None
    attractions: list[Attraction] = Field(default_factory=list)
    hotel: Optional[Hotel] = None
    daily_cost: float = 0.0
    travel_distance_km: float = 0.0
    travel_time_min: float = 0.0
    transport_mode: str = ""
    transport_cost: float = 0.0
    transport_options: list[dict[str, Any]] = Field(default_factory=list)


class Itinerary(BaseModel):
    query: TravelQuery
    flight: Optional[Flight] = None
    return_flight: Optional[Flight] = None
    days: list[ItineraryDay]
    total_cost: float
    preference_score: float
    constraints_passed: dict[str, bool]
    notes: list[str] = Field(default_factory=list)
    strategy: str = "preference"
    total_travel_distance_km: float = 0.0
    total_travel_time_min: float = 0.0
    total_transport_cost: float = 0.0
    transport_note: str = ""
    routing_source: str = ""

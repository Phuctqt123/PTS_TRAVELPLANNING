from __future__ import annotations

import argparse
import random
from datetime import datetime, timedelta

import numpy as np

try:
    from faker import Faker
except ImportError:  # pragma: no cover - exercised in minimal environments
    Faker = None

try:
    from tqdm import tqdm
except ImportError:  # pragma: no cover
    tqdm = None

from app.config import settings
from app.database.repository import TravelRepository
from app.utils.geo import CITY_CENTERS


CITIES = ["Hà Nội", "Đà Nẵng", "TP Hồ Chí Minh", "Huế", "Hội An", "Nha Trang", "Đà Lạt", "Phú Quốc"]

# Bán kính rải POI quanh tâm thành phố (độ ~ 0.07° ≈ 7-8 km).
CITY_SPREAD_DEG = 0.07


def _city_coords(rng: random.Random, city: str) -> tuple[float, float]:
    """Sinh toạ độ giả lập của một POI quanh tâm thành phố."""
    center = CITY_CENTERS.get(city, (16.0, 108.0))
    lat = center[0] + rng.uniform(-CITY_SPREAD_DEG, CITY_SPREAD_DEG)
    lon = center[1] + rng.uniform(-CITY_SPREAD_DEG, CITY_SPREAD_DEG)
    return round(lat, 5), round(lon, 5)
TAGS = ["bảo tàng", "lịch sử", "kiến trúc", "thiên nhiên", "gia đình", "đời sống đêm", "yên tĩnh", "biển", "ẩm thực địa phương", "phiêu lưu"]
CUISINES = ["Việt Nam", "Hải sản", "Pháp", "Nhật", "Chay", "Ý", "Hàn Quốc", "Đường phố"]
ROOM_TYPES = ["phòng riêng", "phòng ghép", "suite", "phòng gia đình", "phòng deluxe"]
TRAVEL_STYLES = ["lịch sử", "ẩm thực", "nghỉ dưỡng", "phiêu lưu", "gia đình", "đời sống đêm"]
DISLIKES = ["đông đúc", "đắt đỏ", "ồn ào", "quá du lịch hóa", "xếp hàng lâu", "quá cay"]


def _sample_tags(rng: random.Random, k_min: int = 2, k_max: int = 5) -> list[str]:
    return rng.sample(TAGS, rng.randint(k_min, k_max))


def generate_dataset(
    users: int = 500,
    attractions: int = 3000,
    restaurants: int = 1000,
    hotels: int = 500,
    flights: int = 2000,
    reviews: int = 10000,
    seed: int = settings.random_seed,
) -> dict[str, str]:
    fake = Faker() if Faker else None
    rng = random.Random(seed)
    np.random.seed(seed)
    repo = TravelRepository()

    user_rows = []
    for user_id in range(1, users + 1):
        likes = _sample_tags(rng, 2, 4)
        user_rows.append(
            {
                "user_id": user_id,
                "age": rng.randint(18, 72),
                "country": rng.choice(["Việt Nam", "Hoa Kỳ", "Nhật Bản", "Pháp", "Úc"]),
                "travel_style": rng.choice(TRAVEL_STYLES),
                "budget_level": rng.choice(["tiết kiệm", "trung bình", "cao cấp"]),
                "preferences": "|".join(likes),
                "dislikes": "|".join(rng.sample(DISLIKES, rng.randint(1, 3))),
            }
        )

    attraction_rows = []
    for attraction_id in range(1, attractions + 1):
        # Rải đều theo vòng (round-robin) để MỌI thành phố đều đủ điểm tham quan,
        # tránh tình trạng thành phố bị "đói" dữ liệu -> ngày trống -> 0km.
        city = CITIES[(attraction_id - 1) % len(CITIES)]
        tags = _sample_tags(rng)
        open_hour = rng.choice([7, 8, 9, 10])
        close_hour = rng.choice([17, 18, 20, 22])
        lat, lon = _city_coords(rng, city)
        attraction_rows.append(
            {
                "attraction_id": attraction_id,
                "city": city,
                "name": f"{city} {_company_name(rng, fake)} {rng.choice(['Bảo tàng', 'Công viên', 'Đền', 'Phòng trưng bày', 'Chợ'])}",
                "description": f"Một điểm tham quan về {', '.join(tags)} tại {city}, có không khí {rng.choice(['thanh bình', 'sôi động', 'địa phương', 'nhiều cảnh đẹp'])}.",
                "tags": "|".join(tags),
                "price": round(rng.uniform(0, 45), 2),
                "duration": round(rng.choice([1.0, 1.5, 2.0, 2.5, 3.0]), 1),
                "opening_hours": f"{open_hour:02d}:00-{close_hour:02d}:00",
                "rating": round(rng.uniform(3.5, 5.0), 2),
                "lat": lat,
                "lon": lon,
            }
        )

    restaurant_rows = []
    for restaurant_id in range(1, restaurants + 1):
        city = CITIES[(restaurant_id - 1) % len(CITIES)]
        # Đảm bảo mỗi thành phố có đủ mọi loại ẩm thực (đặc biệt Hải sản) để ràng
        # buộc cuisine luôn có ứng viên khớp.
        cuisine = CUISINES[(restaurant_id - 1) // len(CITIES) % len(CUISINES)]
        lat, lon = _city_coords(rng, city)
        restaurant_rows.append(
            {
                "restaurant_id": restaurant_id,
                "city": city,
                "name": f"{_last_name(rng, fake)} Quán {cuisine}",
                "cuisine": cuisine,
                "price_level": rng.randint(1, 5),
                "rating": round(rng.uniform(3.4, 5.0), 2),
                "tags": "|".join(rng.sample(["yên tĩnh", "gia đình", "ẩm thực địa phương", "lãng mạn", "phục vụ nhanh"], 2)),
                "lat": lat,
                "lon": lon,
            }
        )

    hotel_rows = []
    for hotel_id in range(1, hotels + 1):
        city = CITIES[(hotel_id - 1) % len(CITIES)]
        # Xoay vòng loại phòng để mỗi thành phố có đủ các loại (phòng deluxe, suite...).
        room_type = ROOM_TYPES[(hotel_id - 1) // len(CITIES) % len(ROOM_TYPES)]
        lat, lon = _city_coords(rng, city)
        hotel_rows.append(
            {
                "hotel_id": hotel_id,
                "city": city,
                "name": f"{_last_name(rng, fake)} {rng.choice(['Khách sạn', 'Nhà nghỉ', 'Residence', 'Homestay'])}",
                "room_type": room_type,
                "occupancy": rng.randint(1, 5),
                "price_per_night": round(rng.uniform(25, 260), 2),
                "rating": round(rng.uniform(3.2, 5.0), 2),
                "tags": "|".join(rng.sample(["yên tĩnh", "trung tâm", "hồ bơi", "bữa sáng", "gia đình"], 2)),
                "lat": lat,
                "lon": lon,
            }
        )

    flight_rows = []
    start = datetime(2026, 6, 1, 6, 0)
    for flight_id in range(1, flights + 1):
        origin, destination = rng.sample(CITIES, 2)
        depart = start + timedelta(days=rng.randint(0, 90), hours=rng.randint(0, 14))
        arrive = depart + timedelta(hours=rng.randint(1, 3), minutes=rng.choice([0, 15, 30, 45]))
        flight_rows.append(
            {
                "flight_id": flight_id,
                "origin": origin,
                "destination": destination,
                "departure_time": depart.isoformat(timespec="minutes"),
                "arrival_time": arrive.isoformat(timespec="minutes"),
                "price": round(rng.uniform(45, 450), 2),
                "airline": rng.choice(["Vietnam Airlines", "VietJet Air", "Bamboo Airways", "Pacific Airlines"]),
            }
        )

    review_rows = []
    templates = [
        "Tôi rất thích yếu tố {like} và không khí {mood}, nhưng phần {dislike} làm tôi hơi thất vọng.",
        "Rất hợp với người thích {like}; nên cân nhắc nếu bạn không thích {dislike}.",
        "Trải nghiệm {like} rất đáng nhớ và nhân viên hỗ trợ nhiệt tình.",
        "Nơi này hơi {dislike} so với gu của tôi, dù chi tiết về {like} khá hay.",
    ]
    review_iter = range(1, reviews + 1)
    if tqdm:
        review_iter = tqdm(review_iter, desc="Generating reviews")
    for review_id in review_iter:
        user = rng.choice(user_rows)
        poi = rng.choice(attraction_rows)
        like = rng.choice(user["preferences"].split("|"))
        dislike = rng.choice(user["dislikes"].split("|"))
        text = rng.choice(templates).format(like=like, dislike=dislike, mood=rng.choice(["thanh bình", "địa phương", "thân thiện"]))
        review_rows.append(
            {
                "review_id": review_id,
                "user_id": user["user_id"],
                "poi_id": poi["attraction_id"],
                "rating": rng.randint(3, 5) if "rất thích" in text or "Rất hợp" in text else rng.randint(1, 4),
                "review_text": text,
            }
        )

    paths = {
        "users": str(repo.save("users", user_rows)),
        "attractions": str(repo.save("attractions", attraction_rows)),
        "restaurants": str(repo.save("restaurants", restaurant_rows)),
        "hotels": str(repo.save("hotels", hotel_rows)),
        "flights": str(repo.save("flights", flight_rows)),
        "reviews": str(repo.save("reviews", review_rows)),
    }
    return paths


def _company_name(rng: random.Random, fake: object | None) -> str:
    return f"{rng.choice(['Sen', 'Sông', 'Vàng', 'Di sản', 'Mây'])} {rng.randint(100, 999)}"


def _last_name(rng: random.Random, fake: object | None) -> str:
    return rng.choice(["Nguyễn", "Trần", "Lê", "Phạm", "Hoàng", "Võ"])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--small", action="store_true", help="Tạo bộ dữ liệu nhỏ để kiểm tra nhanh.")
    args = parser.parse_args()
    sizes = dict(users=30, attractions=120, restaurants=80, hotels=40, flights=160, reviews=400) if args.small else {}
    paths = generate_dataset(**sizes)
    for name, path in paths.items():
        print(f"{name}: {path}")


if __name__ == "__main__":
    main()

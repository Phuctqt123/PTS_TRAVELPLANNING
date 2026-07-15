from __future__ import annotations

import os
from math import asin, cos, radians, sin, sqrt
from urllib.parse import quote

# Tốc độ di chuyển trung bình trong đô thị (km/h) để quy đổi quãng đường ra thời gian.
URBAN_SPEED_KMH = 30.0

# Hệ số hiệu chỉnh từ đường chim bay -> quãng đường ĐƯỜNG BỘ thực tế (đường không thẳng,
# một chiều, vòng cầu...). Mặc định 1.35; chỉnh qua env ROAD_DISTANCE_FACTOR.
ROAD_DISTANCE_FACTOR = float(os.getenv("ROAD_DISTANCE_FACTOR", "1.35"))

# Mã sân bay IATA theo thành phố để dựng link tra giá vé.
CITY_IATA: dict[str, str] = {
    "Hà Nội": "HAN",
    "Đà Nẵng": "DAD",
    "TP Hồ Chí Minh": "SGN",
    "Huế": "HUI",
    "Hội An": "DAD",  # sân bay gần nhất là Đà Nẵng
    "Nha Trang": "CXR",
    "Đà Lạt": "DLI",
    "Phú Quốc": "PQC",
}


def flight_price_url(origin: str, destination: str, departure_time: str | None = None) -> str:
    """Dựng link Google Flights để người dùng tra giá vé thật cho tuyến bay.

    Dùng mã IATA nếu biết, ngược lại dùng tên thành phố. Kèm ngày khởi hành (nếu có)
    để trang tìm kiếm mở đúng ngày.
    """
    orig = CITY_IATA.get(origin, origin)
    dest = CITY_IATA.get(destination, destination)
    query = f"Flights from {orig} to {dest}"
    date = (departure_time or "")[:10]
    if len(date) == 10 and date[4] == "-" and date[7] == "-":
        query += f" on {date}"
    return f"https://www.google.com/travel/flights?q={quote(query)}"

# Toạ độ trung tâm các thành phố (lat, lon) — dùng để sinh dữ liệu giả lập có cụm.
CITY_CENTERS: dict[str, tuple[float, float]] = {
    "Hà Nội": (21.0278, 105.8342),
    "Đà Nẵng": (16.0544, 108.2022),
    "TP Hồ Chí Minh": (10.7769, 106.7009),
    "Huế": (16.4637, 107.5909),
    "Hội An": (15.8801, 108.3380),
    "Nha Trang": (12.2388, 109.1967),
    "Đà Lạt": (11.9404, 108.4583),
    "Phú Quốc": (10.2899, 103.9840),
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Khoảng cách đường chim bay (km) giữa 2 toạ độ."""
    r = 6371.0
    d_lat = radians(lat2 - lat1)
    d_lon = radians(lon2 - lon1)
    a = sin(d_lat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(d_lon / 2) ** 2
    return 2 * r * asin(sqrt(a))


def road_distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Quãng đường ĐƯỜNG BỘ ước tính (km) = chim bay × hệ số hiệu chỉnh."""
    return haversine_km(lat1, lon1, lat2, lon2) * ROAD_DISTANCE_FACTOR


def travel_minutes(distance_km: float, speed_kmh: float = URBAN_SPEED_KMH) -> float:
    """Quy đổi quãng đường ra thời gian di chuyển (phút)."""
    if speed_kmh <= 0:
        return 0.0
    return distance_km / speed_kmh * 60.0


def route_distance_km(points: list[tuple[float, float]]) -> float:
    """Tổng quãng đường đi theo thứ tự các điểm trong danh sách."""
    total = 0.0
    for i in range(1, len(points)):
        total += haversine_km(points[i - 1][0], points[i - 1][1], points[i][0], points[i][1])
    return total


def nearest_neighbor_order(
    start: tuple[float, float],
    points: list[tuple[float, float]],
) -> list[int]:
    """Sắp xếp chỉ số các điểm theo lộ trình láng giềng gần nhất từ điểm xuất phát.

    Trả về danh sách index (theo `points` gốc) đã sắp để quãng đường ngắn gọn.
    """
    remaining = list(range(len(points)))
    order: list[int] = []
    current = start
    while remaining:
        best = min(remaining, key=lambda idx: haversine_km(current[0], current[1], points[idx][0], points[idx][1]))
        order.append(best)
        current = points[best]
        remaining.remove(best)
    return order

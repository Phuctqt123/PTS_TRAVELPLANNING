from __future__ import annotations

"""Bộ kiểm tra và chỉ số chấm một lịch trình (Appendix B của bài báo), dùng chung cho mọi bộ đánh giá.

Tách khỏi ``eval/harness.py`` để tầng ``app`` (môi trường RL, simulator) dùng ĐÚNG cùng một định nghĩa
mà không phải phụ thuộc ngược vào thư mục ``eval``.
"""

from app.config import settings
from app.schemas.travel import Itinerary, Restaurant, TravelQuery


def _all_attraction_ids(it: Itinerary) -> list[int]:
    return [a.attraction_id for d in it.days for a in d.attractions]


def _all_restaurants(it: Itinerary) -> list[Restaurant]:
    return [m for d in it.days for m in (d.breakfast, d.lunch, d.dinner) if m]


def commonsense_checks(it: Itinerary, q: TravelQuery) -> dict[str, bool]:
    aids = _all_attraction_ids(it)
    rests = _all_restaurants(it)
    within_city = all(a.city == q.destination for d in it.days for a in d.attractions) and \
        all(r.city == q.destination for r in rests) and \
        all(d.hotel is None or d.hotel.city == q.destination for d in it.days)
    complete_day = all(len(d.attractions) >= 1 and d.breakfast and d.lunch and d.dinner for d in it.days)
    no_dup = len(aids) == len(set(aids))
    meal_slots = q.days * 3
    diversity = (len({r.name for r in rests}) / meal_slots) >= 0.6 if meal_slots else True
    opening = all("-" in a.opening_hours for d in it.days for a in d.attractions) if aids else False
    time_ok = all(sum(a.duration for a in d.attractions) + d.travel_time_min / 60.0 <= settings.max_hours_per_day for d in it.days)
    count_ok = all(len(d.attractions) <= settings.max_daily_attractions for d in it.days)
    return {
        "within_destination_city": within_city,
        "complete_information_each_day": complete_day,
        "no_duplicate_attractions": no_dup,
        "restaurant_diversity": diversity,
        "valid_opening_hours": opening,
        "time_feasible_per_day": time_ok,
        "attraction_count_within_cap": count_ok,
    }


def hard_checks(it: Itinerary, q: TravelQuery) -> dict[str, bool]:
    rests = _all_restaurants(it)
    budget = it.total_cost <= q.budget
    dest_ok = (it.flight is None or it.flight.destination == q.destination)
    room_ok = q.room_type is None or (it.days and it.days[0].hotel is not None and it.days[0].hotel.room_type.lower() == q.room_type.lower())
    cuisine_ok = q.cuisine is None or any(r.cuisine.lower() == q.cuisine.lower() for r in rests)
    roundtrip = it.flight is not None and it.return_flight is not None
    date_ok = (it.flight is not None and str(it.flight.departure_time).startswith(q.depart_date)) if q.depart_date else True
    return {
        "budget": budget,
        "destination_consistency": dest_ok,
        "room_type": room_ok,
        "cuisine": cuisine_ok,
        "round_trip_feasibility": roundtrip,
        "date_consistency": date_ok,
    }


def weighted_preference_rate(it: Itinerary, q: TravelQuery, weights: dict[str, float]) -> float:
    """Điểm phù hợp sở thích theo trọng số (0..1): likes, dislikes, rating, giá, đa dạng, đi lại."""
    tags = [t.lower() for d in it.days for a in d.attractions for t in a.tags]
    likes = [p.lower() for p in q.preferences]
    dislikes = [p.lower() for p in q.dislikes]
    like_cov = (sum(1 for lk in likes if lk in tags) / len(likes)) if likes else 1.0
    dislike_avoid = 1.0 - (sum(1 for dk in dislikes if dk in tags) / len(dislikes)) if dislikes else 1.0
    ratings = [a.rating for d in it.days for a in d.attractions]
    rating_q = (sum(ratings) / len(ratings) / 5.0) if ratings else 0.0
    afford = min(1.0, q.budget / max(it.total_cost, 1.0))
    diversity = (len(set(tags)) / len(tags)) if tags else 0.0
    # đi lại: chuẩn hoá (<=60km/ngày ~ tốt)
    per_day_km = it.total_travel_distance_km / max(len(it.days), 1)
    travel = max(0.0, 1.0 - per_day_km / 60.0)
    # trọng số động (từ khảo sát) nâng thành phần tương ứng; nền cơ bản như nhau
    w = {"preference": 1.0 + weights.get("preference", 0.0), "rating": 1.0 + weights.get("rating", 0.0),
         "cost": 1.0 + weights.get("cost", 0.0), "diversity": 1.0 + weights.get("diversity", 0.0),
         "distance": 1.0 + weights.get("distance", 0.0)}
    comp = {
        "preference": (like_cov * 0.6 + dislike_avoid * 0.4),
        "rating": rating_q,
        "cost": afford,
        "diversity": diversity,
        "distance": travel,
    }
    num = sum(w[k] * comp[k] for k in comp)
    den = sum(w.values())
    return round(num / den, 4) if den else 0.0

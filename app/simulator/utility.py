from __future__ import annotations

"""Vector đặc trưng kế hoạch φ(x) và Hidden Preference Utility: HPU_u(x) = θ*_uᵀ · φ(x).

φ(x) = [S_attr, S_rating, S_budget, S_diversity, S_compactness], mỗi thành phần trong [0, 1].
Planner chọn kế hoạch bằng hồ sơ ƯỚC LƯỢNG; evaluator chấm bằng hồ sơ ẨN THẬT -> điểm cá nhân hoá độc lập
với ước lượng nội bộ của planner (tránh đánh giá vòng lặp của WPR).

Khác WPR ở ba điểm có chủ đích (để mỗi tiêu chí thật sự phân biệt được các kế hoạch):
- S_attr dùng TỈ LỆ điểm tham quan khớp sở thích (không phải "có ít nhất một điểm khớp").
- S_rating chuẩn hoá theo dải rating thực tế của kho dữ liệu (3.8–4.8) thay vì chia 5.
- S_budget có tính tới phần TIẾT KIỆM được: kế hoạch vừa khít ngân sách = 0.5, tiết kiệm ≥ 50% = 1,
  vượt ngân sách < 0.5 (WPR dùng min(1, B/C) nên mọi kế hoạch trong ngân sách đều bằng 1).
"""

from typing import Any, Iterable

import numpy as np
import pandas as pd

from app.schemas.travel import Itinerary, Restaurant, TravelQuery
from app.simulator.user_profile import CRITERIA, HiddenProfile
from app.utils.geo import CITY_CENTERS, haversine_km

RATING_FLOOR = 3.8          # mốc dưới / trên để chuẩn hoá rating về [0, 1]
RATING_CEIL = 4.8
KM_PER_DAY_REF = 60.0       # cùng mốc với WPR: ≤ 60 km/ngày
SAVING_REF = 0.5            # tiết kiệm ≥ 50% ngân sách -> S_budget = 1
HOTEL_CENTER_REF_KM = 8.0   # khách sạn cách tâm thành phố ≥ 8 km -> điểm "gọn" = 0
TAG_VOCABULARY_SIZE = 10    # số tag thuộc tính trong kho dữ liệu


def _clip01(value: float) -> float:
    return float(min(1.0, max(0.0, value)))


def _restaurants(it: Itinerary) -> list[Restaurant]:
    return [m for d in it.days for m in (d.breakfast, d.lunch, d.dinner) if m]


def _hotel(it: Itinerary):
    return next((d.hotel for d in it.days if d.hotel), None)


def attribute_score(it: Itinerary, likes: Iterable[str], dislikes: Iterable[str]) -> float:
    """0.6 · tỉ lệ điểm tham quan có tag được thích + 0.4 · tỉ lệ điểm tham quan KHÔNG dính tag bị ghét."""
    likes = {t.lower() for t in likes}
    dislikes = {t.lower() for t in dislikes}
    attractions = [a for d in it.days for a in d.attractions]
    if not attractions:
        return 0.0
    tag_sets = [{t.lower() for t in a.tags} for a in attractions]
    like_rate = sum(1 for tags in tag_sets if tags & likes) / len(tag_sets) if likes else 1.0
    dislike_rate = sum(1 for tags in tag_sets if tags & dislikes) / len(tag_sets) if dislikes else 0.0
    return _clip01(0.6 * like_rate + 0.4 * (1.0 - dislike_rate))


def rating_score(it: Itinerary) -> float:
    parts: list[float] = []
    hotel = _hotel(it)
    if hotel:
        parts.append(hotel.rating)
    rests = _restaurants(it)
    if rests:
        parts.append(sum(r.rating for r in rests) / len(rests))
    attractions = [a for d in it.days for a in d.attractions]
    if attractions:
        parts.append(sum(a.rating for a in attractions) / len(attractions))
    if not parts:
        return 0.0
    return _clip01((sum(parts) / len(parts) - RATING_FLOOR) / (RATING_CEIL - RATING_FLOOR))


def budget_score(total_cost: float, budget: float) -> float:
    """Liên tục và giảm dần theo chi phí: C = B -> 0.5; tiết kiệm ≥ 50% -> 1; vượt ngân sách -> 0.5·(B/C)²."""
    if budget <= 0 or total_cost <= 0:
        return 0.0
    if total_cost <= budget:
        return _clip01(0.5 + 0.5 * min(1.0, (budget - total_cost) / (SAVING_REF * budget)))
    return _clip01(0.5 * (budget / total_cost) ** 2)


def tag_diversity(it: Itinerary) -> float:
    """Số tag khác nhau / số tag khác nhau TỐI ĐA có thể có.

    WPR dùng (số tag khác nhau / tổng số tag), nhưng từ vựng chỉ có 10 tag nên chuyến đi dài (nhiều điểm) không
    bao giờ đạt điểm cao dù đa dạng tối đa. Ở đây mẫu số là min(tổng số tag, cỡ từ vựng) để điểm 1.0 luôn đạt được.
    """
    tags = [t.lower() for d in it.days for a in d.attractions for t in a.tags]
    return min(1.0, len(set(tags)) / min(len(tags), TAG_VOCABULARY_SIZE)) if tags else 0.0


def cuisine_diversity(it: Itinerary, cap: int = 5) -> float:
    rests = _restaurants(it)
    return min(1.0, len({r.cuisine.lower() for r in rests}) / min(len(rests), cap)) if rests else 0.0


def diversity_score(it: Itinerary) -> float:
    return _clip01(0.6 * tag_diversity(it) + 0.4 * cuisine_diversity(it))


def compactness_score(it: Itinerary) -> float:
    per_day = it.total_travel_distance_km / max(len(it.days), 1)
    return _clip01(1.0 - per_day / KM_PER_DAY_REF)


def plan_features(it: Itinerary, likes: Iterable[str], dislikes: Iterable[str]) -> np.ndarray:
    """φ(x) theo thứ tự CRITERIA."""
    return np.asarray(
        [
            attribute_score(it, likes, dislikes),
            rating_score(it),
            budget_score(it.total_cost, it.query.budget),
            diversity_score(it),
            compactness_score(it),
        ],
        dtype=float,
    )


def hidden_preference_utility(it: Itinerary, profile: HiddenProfile) -> float:
    """HPU_u(x) = θ*_uᵀ φ(x), với φ tính bằng L*, D* THẬT."""
    phi = plan_features(it, profile.likes, profile.dislikes)
    return float(np.dot(np.asarray(profile.theta, dtype=float), phi))


def estimated_utility(it: Itinerary, theta_hat: np.ndarray, likes: Iterable[str], dislikes: Iterable[str]) -> float:
    """Cùng công thức nhưng dùng hồ sơ ƯỚC LƯỢNG (thứ duy nhất planner được phép dùng)."""
    return float(np.dot(np.asarray(theta_hat, dtype=float), plan_features(it, likes, dislikes)))


# ----------------------------------------------------------------------
# Điểm theo TỪNG THÀNH PHẦN (để simulator quyết định duyệt / từ chối từng phần)
# ----------------------------------------------------------------------
def _pct_at_most(value: float, pool: Iterable[float]) -> float:
    """Tỉ lệ phần tử trong pool có giá trị ≤ value (rating cao -> gần 1)."""
    values = [float(v) for v in pool]
    return sum(1 for v in values if v <= value + 1e-9) / len(values) if values else 0.5


def _pct_at_least(value: float, pool: Iterable[float]) -> float:
    """Tỉ lệ phần tử trong pool có giá trị ≥ value (giá thấp -> gần 1)."""
    values = [float(v) for v in pool]
    return sum(1 for v in values if v >= value - 1e-9) / len(values) if values else 0.5


def _col(frame: pd.DataFrame | None, name: str) -> list[float]:
    if frame is None or frame.empty or name not in frame.columns:
        return []
    return pd.to_numeric(frame[name], errors="coerce").dropna().tolist()


def component_scores(
    it: Itinerary,
    query: TravelQuery,
    likes: Iterable[str],
    dislikes: Iterable[str],
    pools: dict[str, pd.DataFrame],
) -> dict[str, dict[str, float]]:
    """Điểm [0, 1] của từng thành phần theo từng tiêu chí liên quan.

    Rating và giá được đo TƯƠNG ĐỐI trong pool ứng viên (percentile) nên ngưỡng duyệt có nghĩa như nhau ở
    mọi tầng ngân sách. Tiêu chí không áp dụng cho thành phần thì không xuất hiện trong dict.
    """
    likes = {t.lower() for t in likes}
    dislikes = {t.lower() for t in dislikes}
    out: dict[str, dict[str, float]] = {}

    for cat, flight, pool_key in (("flight", it.flight, "flights"), ("return_flight", it.return_flight, "return_flights")):
        if flight is not None:
            out[cat] = {"budget": _pct_at_least(flight.price, _col(pools.get(pool_key), "price"))}

    hotel = _hotel(it)
    if hotel is not None:
        hotels = pools.get("hotels")
        scores = {
            "rating": _pct_at_most(hotel.rating, _col(hotels, "rating")),
            "budget": _pct_at_least(hotel.price_per_night, _col(hotels, "price_per_night")),
        }
        center = CITY_CENTERS.get(query.destination)
        if center and not (hotel.lat == 0.0 and hotel.lon == 0.0):
            scores["compactness"] = _clip01(1.0 - haversine_km(center[0], center[1], hotel.lat, hotel.lon) / HOTEL_CENTER_REF_KM)
        out["hotel"] = scores

    rests = _restaurants(it)
    if rests:
        rest_ratings = _col(pools.get("restaurants"), "rating")
        scores = {
            "rating": sum(_pct_at_most(r.rating, rest_ratings) for r in rests) / len(rests),
            "budget": _clip01(1.0 - (sum(r.price_level for r in rests) / len(rests) - 1.0) / 4.0),
            "diversity": cuisine_diversity(it, cap=4),
        }
        if likes:
            tagged = [r for r in rests if {t.lower() for t in r.tags} & likes]
            # Chỉ chấm "hợp thuộc tính" khi từ vựng tag nhà hàng có giao với sở thích của người dùng.
            rest_vocab = {"ẩm thực địa phương", "gia đình", "yên tĩnh"}
            if likes & rest_vocab:
                scores["attribute"] = len(tagged) / len(rests)
        out["restaurants"] = scores

    attractions = [a for d in it.days for a in d.attractions]
    if attractions:
        attr_ratings = _col(pools.get("attractions"), "rating")
        fees = sum(a.price for a in attractions)
        out["attractions"] = {
            "attribute": attribute_score(it, likes, dislikes),
            "rating": sum(_pct_at_most(a.rating, attr_ratings) for a in attractions) / len(attractions),
            "budget": _clip01(1.0 - fees / max(0.10 * query.budget, 1e-6)),
            "diversity": _clip01(tag_diversity(it)),
            "compactness": compactness_score(it),
        }
    return out


def features_as_dict(phi: np.ndarray) -> dict[str, float]:
    return {name: round(float(v), 4) for name, v in zip(CRITERIA, phi)}


def describe(it: Itinerary, profile: HiddenProfile) -> dict[str, Any]:
    phi = plan_features(it, profile.likes, profile.dislikes)
    return {"phi": features_as_dict(phi), "hpu": round(float(np.dot(profile.theta, phi)), 4)}

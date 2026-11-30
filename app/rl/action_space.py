from __future__ import annotations

"""Không gian hành động: 13 hành động sửa MỨC CAO + action mask.

DQN không chọn trực tiếp khách sạn / nhà hàng / điểm tham quan cụ thể. Nó chỉ chọn CHIẾN LƯỢC SỬA; sau đó
re-ranker + PTS/CP-SAT quyết định ứng viên nào được thay vào. Mỗi hành động chỉ vặn các "núm" có sẵn của solver
(``exclude`` theo hạng mục, ``strategy``, ``weights``, ``top_k``, trần điểm tham quan mỗi ngày).
"""

from enum import IntEnum

import numpy as np

from app.rl.env_data import PlanConfig
from app.schemas.travel import Itinerary

MAX_PRIORITY_WEIGHT = 2.0
EXPAND_STEP = 20
MIN_DAILY_CAP = 2
DEFAULT_DAILY_CAP = 3


class Action(IntEnum):
    KEEP_CURRENT_PLAN = 0
    REPAIR_OUTBOUND_FLIGHT = 1
    REPAIR_RETURN_FLIGHT = 2
    REPAIR_HOTEL = 3
    REPAIR_RESTAURANTS = 4
    REPAIR_ATTRACTIONS = 5
    REDUCE_TOTAL_COST = 6
    REDUCE_TRAVEL_DISTANCE = 7
    REDUCE_TRAVEL_TIME = 8
    EXPAND_CANDIDATE_POOL = 9
    INCREASE_PREFERENCE_PRIORITY = 10
    INCREASE_AFFORDABILITY_PRIORITY = 11
    SUBMIT_PLAN = 12


N_ACTIONS = len(Action)
ACTION_NAMES = [a.name for a in Action]

# Hành động sửa theo hạng mục -> (tên hạng mục trong phản hồi, khoá exclude của solver).
REPAIR_TARGET = {
    Action.REPAIR_OUTBOUND_FLIGHT: ("flight", "flight"),
    Action.REPAIR_RETURN_FLIGHT: ("return_flight", "return_flight"),
    Action.REPAIR_HOTEL: ("hotel", "hotel"),
    Action.REPAIR_RESTAURANTS: ("restaurants", "restaurant"),
    Action.REPAIR_ATTRACTIONS: ("attractions", "attraction"),
}
# Các hạng mục mà hành động đổi chiến lược / ưu tiên có thể tác động.
REPLANNABLE = ("hotel", "restaurants", "attractions")


def category_ids(plan: Itinerary, category: str) -> list[int]:
    """Id các phần tử của một hạng mục (bữa ăn giữ đúng thứ tự, cho phép lặp — dùng để khoá)."""
    if category == "flight":
        return [plan.flight.flight_id] if plan.flight else []
    if category == "return_flight":
        return [plan.return_flight.flight_id] if plan.return_flight else []
    if category == "hotel":
        return [next(d.hotel.hotel_id for d in plan.days if d.hotel)] if any(d.hotel for d in plan.days) else []
    if category == "restaurants":
        return [m.restaurant_id for d in plan.days for m in (d.breakfast, d.lunch, d.dinner) if m]
    if category == "attractions":
        return [a.attraction_id for d in plan.days for a in d.attractions]
    return []


def apply_action(action: Action, config: PlanConfig, plan: Itinerary, pool_size: int) -> PlanConfig:
    """Trả về cấu hình giải MỚI sau khi áp dụng hành động (KEEP / SUBMIT không đổi cấu hình)."""
    cfg = config.copy()
    if action in REPAIR_TARGET:
        category, key = REPAIR_TARGET[action]
        cfg.exclude.setdefault(key, set()).update(category_ids(plan, category))
    elif action == Action.REDUCE_TOTAL_COST:
        cfg.strategy = "cost_efficient"
    elif action == Action.REDUCE_TRAVEL_DISTANCE:
        cfg.strategy = "time_distance_efficient"
    elif action == Action.REDUCE_TRAVEL_TIME:
        # Ít điểm hơn mỗi ngày -> ít giờ tham quan + di chuyển hơn.
        cfg.daily_cap = max(MIN_DAILY_CAP, (cfg.daily_cap or DEFAULT_DAILY_CAP) - 1)
    elif action == Action.EXPAND_CANDIDATE_POOL:
        # Nới tập ứng viên và chuyển sang chiến lược khám phá: chất lượng trên pool rộng hơn + bữa ăn đa dạng.
        cfg.top_k = min(max(pool_size, cfg.top_k), cfg.top_k + EXPAND_STEP)
        cfg.strategy = "discovery"
        cfg.weights["meal_variety"] = 1.0
    elif action == Action.INCREASE_PREFERENCE_PRIORITY:
        # Hợp gu hơn + bật chế độ ưu tiên chất lượng (rating ≥ 1 -> khách sạn / nhà hàng chọn theo rating).
        cfg.strategy = "preference"
        cfg.weights["preference"] = min(MAX_PRIORITY_WEIGHT, float(cfg.weights.get("preference", 0.0)) + 0.5)
        cfg.weights["rating"] = min(MAX_PRIORITY_WEIGHT, max(1.0, float(cfg.weights.get("rating", 0.0))))
        cfg.weights["meal_preference"] = 1.0      # nhà hàng cũng được chọn theo sở thích
    elif action == Action.INCREASE_AFFORDABILITY_PRIORITY:
        # cost ≥ 1 -> nhà hàng chọn theo giá, CP-SAT phạt giá mạnh hơn.
        cfg.weights["cost"] = min(MAX_PRIORITY_WEIGHT, float(cfg.weights.get("cost", 0.0)) + 1.0)
    return cfg


def valid_action_mask(config: PlanConfig, plan: Itinerary, approved: dict[str, bool], pool_size: int) -> np.ndarray:
    """Action mask: True = hành động hợp lệ ở trạng thái hiện tại.

    - Hạng mục đã DUYỆT bị khoá -> không được sửa hạng mục đó.
    - Hành động đổi chiến lược / ưu tiên chỉ hợp lệ khi còn hạng mục chưa khoá VÀ thật sự làm đổi cấu hình
      (loại các hành động chắc chắn là no-op).
    - KEEP chỉ hợp lệ khi không còn gì bị từ chối; SUBMIT luôn hợp lệ.
    """
    mask = np.zeros(N_ACTIONS, dtype=bool)
    rejected = [c for c, ok in approved.items() if not ok]
    mask[Action.SUBMIT_PLAN] = True
    mask[Action.KEEP_CURRENT_PLAN] = not rejected
    for action, (category, _key) in REPAIR_TARGET.items():
        mask[action] = (not approved.get(category, True)) and bool(category_ids(plan, category))
    if any(not approved.get(c, True) for c in REPLANNABLE):
        for action in (
            Action.REDUCE_TOTAL_COST, Action.REDUCE_TRAVEL_DISTANCE, Action.REDUCE_TRAVEL_TIME,
            Action.EXPAND_CANDIDATE_POOL, Action.INCREASE_PREFERENCE_PRIORITY, Action.INCREASE_AFFORDABILITY_PRIORITY,
        ):
            mask[action] = apply_action(action, config, plan, pool_size).key() != config.key()
        # Giảm trần điểm/ngày chỉ có nghĩa khi hạng mục điểm tham quan chưa khoá.
        mask[Action.REDUCE_TRAVEL_TIME] &= not approved.get("attractions", True)
    return mask

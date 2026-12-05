from __future__ import annotations

"""State encoder: s_t = [Q, U_t, P_t, V_t, B_t, F_t, M_t] -> vector số.

Chỉ dùng thông tin mà HỆ THỐNG quan sát được (yêu cầu, khảo sát, kế hoạch, kết quả kiểm tra, phản hồi và lý do
người dùng nói ra, lịch sử phiên). Hồ sơ ẩn của người dùng KHÔNG bao giờ đi vào vector này.

  Q   yêu cầu            : số ngày, số khách, ngân sách, số sở thích nêu ra, có yêu cầu ẩm thực / loại phòng
  U_t sở thích quan sát   : trọng số từ khảo sát + trọng số ưu tiên hiện tại
  P_t kế hoạch            : chiến lược, đặc trưng φ̂ theo sở thích ước lượng, WPR, quãng đường, chi phí,
                            điểm từng thành phần (rating / giá tương đối trong pool…)
  V_t vi phạm             : cờ vi phạm 6 ràng buộc cứng + tỉ lệ đạt ràng buộc của solver
  B_t ngân sách           : phần còn lại, cờ vượt ngân sách
  F_t phản hồi hiện tại   : duyệt / từ chối 5 thành phần + lý do được tiết lộ
  M_t bộ nhớ phiên        : số bước, số lần sửa mỗi hạng mục, số lần mở rộng, tổng lượt từ chối, bước trước vô ích
"""

import math
from dataclasses import dataclass, field

import numpy as np

from app.rl.env_data import PlanConfig
from app.schemas.travel import Itinerary, TravelQuery
from app.simulator.user_profile import CRITERIA, WEIGHT_KEYS
from app.simulator.user_simulator import CATEGORIES, HARD_REASONS
from app.simulator.utility import plan_features
from app.solver.planner_solver import STRATEGIES

HARD_KEYS = ["budget", "destination_consistency", "room_type", "cuisine", "round_trip_feasibility", "date_consistency"]
COMPONENT_FEATURES = [
    ("flight", "budget"), ("return_flight", "budget"),
    ("hotel", "rating"), ("hotel", "budget"), ("hotel", "compactness"),
    ("restaurants", "rating"), ("restaurants", "budget"), ("restaurants", "diversity"), ("restaurants", "attribute"),
    ("attractions", "attribute"), ("attractions", "rating"), ("attractions", "budget"),
    ("attractions", "diversity"), ("attractions", "compactness"),
]
REASON_CATEGORIES = ["hotel", "restaurants", "attractions"]


@dataclass
class Observation:
    """Mọi thứ hệ thống nhìn thấy ở một bước (đầu vào của state encoder)."""

    query: TravelQuery
    survey_weights: dict[str, float]
    config: PlanConfig
    plan: Itinerary
    likes: list[str]
    dislikes: list[str]
    wpr: float
    hard: dict[str, bool]
    component_scores: dict[str, dict[str, float]]
    approved: dict[str, bool]
    shown_reasons: dict[str, list[str]]
    step: int
    max_steps: int
    pool_size: int
    repairs: dict[str, int] = field(default_factory=dict)
    expansions: int = 0
    rejections_seen: int = 0
    last_noop: bool = False


def feature_names() -> list[str]:
    names = ["q_days", "q_occupancy", "q_budget_log", "q_n_prefs", "q_has_cuisine", "q_has_room"]
    names += [f"u_survey_{k}" for k in WEIGHT_KEYS] + [f"u_priority_{k}" for k in WEIGHT_KEYS]
    names += ["u_meal_variety", "u_meal_preference"]
    names += [f"p_strategy_{s}" for s in STRATEGIES] + [f"p_phi_{c}" for c in CRITERIA]
    names += ["p_wpr", "p_km_per_day", "p_cost_ratio", "p_attraction_fill", "p_topk_ratio", "p_daily_cap"]
    names += [f"p_{cat}_{crit}" for cat, crit in COMPONENT_FEATURES]
    names += [f"v_{k}" for k in HARD_KEYS] + ["v_solver_pass_rate"]
    names += ["b_remaining", "b_over_budget"]
    names += [f"f_approved_{c}" for c in CATEGORIES]
    names += [f"f_reason_{cat}_{crit}" for cat in REASON_CATEGORIES for crit in CRITERIA]
    names += [f"f_reason_{r}" for r in HARD_REASONS] + ["f_n_rejected"]
    names += ["m_step"] + [f"m_repairs_{c}" for c in CATEGORIES] + ["m_expansions", "m_rejections_seen", "m_last_noop"]
    return names


STATE_DIM = len(feature_names())


def _clip(value: float, hi: float = 1.0) -> float:
    return float(min(hi, max(0.0, value)))


def encode(obs: Observation) -> np.ndarray:
    q, plan, cfg = obs.query, obs.plan, obs.config
    days = max(len(plan.days), 1)
    budget = max(q.budget, 1e-6)
    feats: list[float] = [
        q.days / 6.0, q.occupancy / 6.0, _clip(math.log10(max(q.budget, 1.0)) / 4.0),
        _clip(len(q.preferences) / 3.0), float(bool(q.cuisine)), float(bool(q.room_type)),
    ]
    feats += [_clip(float(obs.survey_weights.get(k, 0.0)) / 2.0) for k in WEIGHT_KEYS]
    feats += [_clip(float(cfg.weights.get(k, 0.0)) / 2.0) for k in WEIGHT_KEYS]
    feats += [float(cfg.weights.get("meal_variety", 0.0) >= 1.0), float(cfg.weights.get("meal_preference", 0.0) >= 1.0)]
    feats += [float(cfg.strategy == s) for s in STRATEGIES]
    feats += [float(v) for v in plan_features(plan, obs.likes, obs.dislikes)]
    n_attractions = sum(len(d.attractions) for d in plan.days)
    feats += [
        _clip(obs.wpr),
        _clip(plan.total_travel_distance_km / days / 60.0),
        _clip(plan.total_cost / budget, hi=2.0) / 2.0,
        _clip(n_attractions / (days * 3.0)),
        _clip(cfg.top_k / max(obs.pool_size, 1)),
        (cfg.daily_cap or 3) / 3.0,
    ]
    feats += [float(obs.component_scores.get(cat, {}).get(crit, 1.0)) for cat, crit in COMPONENT_FEATURES]
    feats += [float(not obs.hard.get(k, True)) for k in HARD_KEYS]
    solver_checks = plan.constraints_passed or {}
    feats.append(sum(1 for v in solver_checks.values() if v) / len(solver_checks) if solver_checks else 1.0)
    feats += [_clip(1.0 - plan.total_cost / budget), float(plan.total_cost > q.budget)]
    feats += [float(obs.approved.get(c, True)) for c in CATEGORIES]
    for cat in REASON_CATEGORIES:
        shown = set(obs.shown_reasons.get(cat, []))
        feats += [float(crit in shown) for crit in CRITERIA]
    all_shown = {r for reasons in obs.shown_reasons.values() for r in reasons}
    feats += [float(r in all_shown) for r in HARD_REASONS]
    feats.append(sum(1 for c in CATEGORIES if not obs.approved.get(c, True)) / len(CATEGORIES))
    feats.append(obs.step / max(obs.max_steps, 1))
    feats += [_clip(obs.repairs.get(c, 0) / 3.0) for c in CATEGORIES]
    feats += [_clip(obs.expansions / 2.0), _clip(obs.rejections_seen / 10.0), float(obs.last_noop)]
    vector = np.asarray(feats, dtype=np.float32)
    assert vector.shape[0] == STATE_DIM, (vector.shape[0], STATE_DIM)
    return vector

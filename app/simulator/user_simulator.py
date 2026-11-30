from __future__ import annotations

"""Người dùng mô phỏng: duyệt / từ chối TỪNG THÀNH PHẦN dựa trên hồ sơ ẩn Z*_u.

Quy tắc phản hồi:
- Người dùng chỉ "khó tính" với các tiêu chí họ thật sự coi trọng (θ*_j ≥ ``active_min``). Với mỗi tiêu chí
  như vậy, ngưỡng hài lòng là τ_j = base + slope · θ*_j (coi trọng càng nhiều thì đòi hỏi càng cao).
- Một thành phần bị TỪ CHỐI nếu điểm của nó ở một tiêu chí đang được coi trọng thấp hơn ngưỡng; tiêu chí đó
  trở thành LÝ DO từ chối.
- Vi phạm yêu cầu nói rõ (sai loại phòng, thiếu món ăn yêu cầu, vượt ngân sách) thì ai cũng từ chối.
- Người dùng mệt dần: mỗi vòng tương tác ngưỡng giảm ``patience_decay`` (chấp nhận "miễn cưỡng").
- Nhiễu ngưỡng được cố định theo (người dùng, phiên) nên cùng một thành phần luôn nhận cùng một phán quyết
  trong một phiên.

Agent / planner KHÔNG được đọc hồ sơ ẩn; chỉ nhận ``Feedback`` (và lý do, nếu người dùng nói ra).
"""

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from app.schemas.travel import Itinerary, TravelQuery
from app.simulator.user_profile import CRITERIA, HiddenProfile
from app.simulator.utility import component_scores, hidden_preference_utility

CATEGORIES = ["flight", "return_flight", "hotel", "restaurants", "attractions"]
HARD_REASONS = ["room_type", "cuisine", "over_budget"]
REASONS = CRITERIA + HARD_REASONS


@dataclass
class Feedback:
    """Phản hồi theo từng thành phần. ``reasons`` là lý do THẬT (simulator biết); agent chỉ thấy phần được tiết lộ."""

    approved: dict[str, bool]
    reasons: dict[str, list[str]] = field(default_factory=dict)
    scores: dict[str, dict[str, float]] = field(default_factory=dict)   # chỉ để chẩn đoán / đánh giá

    @property
    def rejected(self) -> list[str]:
        return [c for c in CATEGORIES if not self.approved.get(c, True)]

    @property
    def approved_list(self) -> list[str]:
        return [c for c in CATEGORIES if self.approved.get(c, True)]

    @property
    def all_approved(self) -> bool:
        return not self.rejected


@dataclass(frozen=True)
class SimulatorConfig:
    active_min: float = 0.22        # tiêu chí có θ*_j ≥ mức này mới khiến người dùng từ chối
    threshold_base: float = 0.35    # τ_j = base + slope · θ*_j
    threshold_slope: float = 0.80
    threshold_noise: float = 0.03   # độ lệch chuẩn nhiễu ngưỡng (cố định trong một phiên)
    patience_decay: float = 0.02    # mỗi vòng tương tác ngưỡng giảm bấy nhiêu
    min_threshold: float = 0.20


class UserSimulator:
    def __init__(self, profile: HiddenProfile, config: SimulatorConfig | None = None, episode_seed: int = 0) -> None:
        self.profile = profile
        self.config = config or SimulatorConfig()
        rng = np.random.default_rng([int(profile.seed) % (2**32), int(episode_seed) % (2**32)])
        self._noise = {
            (cat, crit): float(rng.normal(0.0, self.config.threshold_noise))
            for cat in CATEGORIES
            for crit in CRITERIA
        }

    # ------------------------------------------------------------------
    def active_criteria(self) -> list[str]:
        return [c for c in CRITERIA if self.profile.weight(c) >= self.config.active_min]

    def threshold(self, category: str, criterion: str, step: int = 0) -> float:
        cfg = self.config
        tau = cfg.threshold_base + cfg.threshold_slope * self.profile.weight(criterion)
        tau += self._noise[(category, criterion)] - cfg.patience_decay * max(step, 0)
        return float(max(cfg.min_threshold, tau))

    # ------------------------------------------------------------------
    def give_feedback(self, it: Itinerary, query: TravelQuery, pools: dict[str, pd.DataFrame], step: int = 0) -> Feedback:
        scores = component_scores(it, query, self.profile.likes, self.profile.dislikes, pools)
        active = self.active_criteria()
        approved: dict[str, bool] = {}
        reasons: dict[str, list[str]] = {}
        for cat in CATEGORIES:
            why: list[str] = []
            for crit, value in scores.get(cat, {}).items():
                if crit in active and value < self.threshold(cat, crit, step):
                    why.append(crit)
            approved[cat] = not why
            reasons[cat] = why

        # ----- Yêu cầu nói rõ: ai cũng từ chối khi bị vi phạm -----
        hotel = next((d.hotel for d in it.days if d.hotel), None)
        if query.room_type and hotel is not None and hotel.room_type.lower() != query.room_type.lower():
            approved["hotel"] = False
            reasons["hotel"] = reasons.get("hotel", []) + ["room_type"]
        meals = [m for d in it.days for m in (d.breakfast, d.lunch, d.dinner) if m]
        if query.cuisine and meals and not any(m.cuisine.lower() == query.cuisine.lower() for m in meals):
            approved["restaurants"] = False
            reasons["restaurants"] = reasons.get("restaurants", []) + ["cuisine"]
        if it.total_cost > query.budget:
            # Vượt ngân sách: chê thành phần "đắt" nhất (điểm ngân sách thấp nhất) trong các phần tốn tiền chính.
            costly = {c: scores.get(c, {}).get("budget", 1.0) for c in ("hotel", "restaurants", "attractions") if c in scores}
            if costly:
                worst = min(costly, key=lambda c: costly[c])
                approved[worst] = False
                reasons[worst] = reasons.get(worst, []) + ["over_budget"]
        return Feedback(approved=approved, reasons=reasons, scores=scores)

    def accepts(self, feedback: Feedback, hard_ok: bool) -> bool:
        """Người dùng chấp nhận kế hoạch cuối khi không còn thành phần nào bị từ chối và mọi ràng buộc cứng đạt."""
        return bool(feedback.all_approved and hard_ok)

    def utility(self, it: Itinerary) -> float:
        return hidden_preference_utility(it, self.profile)


def stated_preferences(profile: HiddenProfile, rng: np.random.Generator, p_like: float = 0.7, p_dislike: float = 0.5):
    """Phần sở thích người dùng NÓI RA trong câu yêu cầu: một tập con của L*, D* (ít nhất một điều thích)."""
    likes = [t for t in profile.likes if rng.random() < p_like]
    if not likes and profile.likes:
        likes = [str(rng.choice(list(profile.likes)))]
    dislikes = [t for t in profile.dislikes if rng.random() < p_dislike]
    return sorted(likes), sorted(dislikes)


def reveal_reasons(feedback: Feedback, rng: np.random.Generator, reason_prob: float = 0.5) -> dict[str, list[str]]:
    """Lý do mà người dùng NÓI RA: mỗi thành phần bị từ chối chỉ kèm lý do với xác suất ``reason_prob``."""
    shown: dict[str, list[str]] = {}
    for cat in feedback.rejected:
        shown[cat] = list(feedback.reasons.get(cat, [])) if rng.random() < reason_prob else []
    return shown

from __future__ import annotations

"""Sinh tập nhiệm vụ (người dùng mô phỏng × yêu cầu du lịch) và chia train / validation / test.

Chia theo NHÓM người dùng và yêu cầu TRƯỚC khi sinh transition: người dùng (và mọi yêu cầu của họ) ở tập test
không bao giờ xuất hiện trong tập train -> không rò rỉ dữ liệu giữa các tập.
Ngân sách của mỗi yêu cầu được neo theo sàn chi phí thực nghiệm của chính yêu cầu đó (floor × hệ số tầng).
"""

from dataclasses import dataclass

import numpy as np

from app.rl.env_data import DEPART_DATE, ContextStore
from app.rl.environment import Task
from app.schemas.travel import TravelQuery
from app.simulator.user_profile import HiddenProfile, answer_survey, observe_survey, sample_population
from app.simulator.user_simulator import stated_preferences

CUISINES = ["Việt Nam", "Hải sản", "Đường phố", "Nhật", "Hàn Quốc", "Ý", "Chay", "Pháp", None, None]
ROOMS = ["phòng riêng", "phòng deluxe", "phòng gia đình", None, None]
# Tầng ngân sách = sàn chi phí thực nghiệm × hệ số.
TIER_MULT = {"comfortable": 1.70, "tight": 1.15}
HARD_TIER_MULT = {"very_tight": 1.03}


@dataclass
class TaskSplits:
    train: list[Task]
    validation: list[Task]
    test: list[Task]
    test_hard: list[Task]

    def sizes(self) -> dict[str, int]:
        return {"train": len(self.train), "validation": len(self.validation), "test": len(self.test), "test_hard": len(self.test_hard)}


def make_tasks(
    users: list[HiddenProfile],
    requests_per_user: int,
    store: ContextStore,
    seed: int,
    prefix: str,
    tier_mult: dict[str, float] | None = None,
    survey_noise: float = 0.15,
) -> list[Task]:
    """Mỗi người dùng trả lời khảo sát MỘT lần, rồi gửi ``requests_per_user`` yêu cầu khác nhau."""
    tier_mult = tier_mult or TIER_MULT
    tiers = list(tier_mult)
    rng = np.random.default_rng(seed)
    tasks: list[Task] = []
    for user in users:
        survey = observe_survey(answer_survey(user, rng, noise=survey_noise))
        for j in range(requests_per_user):
            likes, dislikes = stated_preferences(user, rng)
            tier = tiers[(user.user_id + j) % len(tiers)]
            query = TravelQuery(
                origin="TP Hồ Chí Minh", destination="Đà Nẵng",
                days=int(rng.choice([2, 3, 3, 4, 5])), budget=4000.0,
                preferences=likes, dislikes=dislikes,
                cuisine=CUISINES[int(rng.integers(len(CUISINES)))],
                room_type=ROOMS[int(rng.integers(len(ROOMS)))],
                occupancy=int(rng.choice([1, 2, 2, 3, 4])), depart_date=DEPART_DATE,
            )
            rid = f"{prefix}-u{user.user_id}-r{j}"
            ctx = store.get(rid, query, tier)
            task = Task(tid=rid, rid=rid, query=query, tier=tier, profile=user, survey=survey)
            floor = ctx.cost_floor(task.likes, task.dislikes, survey.weights)
            ctx.set_budget(round(floor * tier_mult[tier], 2))
            task.query = ctx.query
            tasks.append(task)
    return tasks


def build_splits(
    store: ContextStore,
    train_users_per_archetype: int = 16,
    val_users_per_archetype: int = 4,
    test_users_per_archetype: int = 8,
    requests_per_user: int = 3,
    seed: int = 20261005,
    concentration: float = 30.0,
) -> TaskSplits:
    """Ba quần thể người dùng TÁCH RỜI (seed khác nhau, id không trùng) -> ba tập nhiệm vụ không giao nhau."""
    train_users = sample_population(train_users_per_archetype, seed=seed + 1, concentration=concentration, start_id=1)
    val_users = sample_population(val_users_per_archetype, seed=seed + 2, concentration=concentration, start_id=10_001)
    test_users = sample_population(test_users_per_archetype, seed=seed + 3, concentration=concentration, start_id=20_001)
    return TaskSplits(
        train=make_tasks(train_users, requests_per_user, store, seed + 11, "train"),
        validation=make_tasks(val_users, max(1, requests_per_user - 1), store, seed + 12, "val"),
        test=make_tasks(test_users, requests_per_user, store, seed + 13, "test"),
        # Tổng quát hoá sang điều kiện khó hơn: người dùng mới + ngân sách chặt hơn mọi tầng đã thấy khi train.
        test_hard=make_tasks(test_users, 1, store, seed + 14, "hard", tier_mult=HARD_TIER_MULT),
    )

from __future__ import annotations

"""Môi trường sửa kế hoạch dạng MDP: ``reset()`` / ``step()``.

Một episode = một yêu cầu du lịch của một người dùng mô phỏng:

    reset : PTS sinh kế hoạch ban đầu P₀ -> người dùng phản hồi theo từng thành phần -> s₀
    step  : agent chọn 1 trong 13 hành động -> khoá phần đã duyệt -> re-rank + CP-SAT sửa kế hoạch
            -> kiểm tra ràng buộc -> người dùng phản hồi kế hoạch mới -> r_t, s_{t+1}
    done  : SUBMIT (terminated; được chấp nhận hay không) hoặc hết số bước (truncated)

Người dùng mô phỏng giữ hồ sơ ẩn; agent chỉ thấy vector trạng thái do ``state_encoder`` tạo ra.
"""

from dataclasses import dataclass

import numpy as np

from app.modules.plan_checks import hard_checks, weighted_preference_rate
from app.rl.action_space import (
    Action, N_ACTIONS, REPAIR_TARGET, apply_action, category_ids, valid_action_mask,
)
from app.rl.env_data import ContextStore, PlanConfig, RequestContext
from app.rl.reward import PlanSnapshot, RewardConfig, step_reward, submit_reward
from app.rl.state_encoder import Observation, encode
from app.schemas.travel import Itinerary, TravelQuery
from app.simulator.user_profile import HiddenProfile, SurveyObservation
from app.simulator.user_simulator import CATEGORIES, Feedback, SimulatorConfig, UserSimulator, reveal_reasons
from app.simulator.utility import component_scores, hidden_preference_utility


@dataclass
class Task:
    """Một (người dùng, yêu cầu). ``profile`` là hồ sơ ẨN — chỉ simulator / evaluator được dùng."""

    tid: str
    rid: str
    query: TravelQuery
    tier: str
    profile: HiddenProfile
    survey: SurveyObservation

    @property
    def likes(self) -> list[str]:
        """Sở thích mà hệ thống BIẾT: điều người dùng nói trong yêu cầu + suy ra từ khảo sát."""
        return sorted({*self.query.preferences, *(t.lower() for t in self.survey.likes)})

    @property
    def dislikes(self) -> list[str]:
        return sorted({*self.query.dislikes, *(t.lower() for t in self.survey.dislikes)})


class PlanRepairEnv:
    def __init__(
        self,
        store: ContextStore | None = None,
        sim_config: SimulatorConfig | None = None,
        reward_config: RewardConfig | None = None,
        max_steps: int = 8,
        reason_prob: float = 0.5,
        use_locking: bool = True,
    ) -> None:
        self.use_locking = bool(use_locking)      # False = ablation "không khoá thành phần đã duyệt"
        self.store = store or ContextStore()
        self.sim_config = sim_config or SimulatorConfig()
        self.reward_config = reward_config or RewardConfig()
        self.max_steps = int(max_steps)
        self.reason_prob = float(reason_prob)
        self.task: Task | None = None

    # ------------------------------------------------------------------
    def reset(self, task: Task, episode_seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
        self.task = task
        self.ctx: RequestContext = self.store.get(task.rid, task.query, task.tier)
        self.sim = UserSimulator(task.profile, self.sim_config, episode_seed=episode_seed)
        self._rng = np.random.default_rng([int(task.profile.seed) % (2**32), int(episode_seed) % (2**32), 7])
        self.likes, self.dislikes = task.likes, task.dislikes
        self.step_count = 0
        self.repairs = {c: 0 for c in CATEGORIES}
        self.expansions = 0
        self.rejections_seen = 0
        self.last_noop = False
        self.broken_total = 0
        self.noop_total = 0
        self.plan, self.config = self.ctx.initial_plan(self.likes, self.dislikes, task.survey.weights)
        self._assess(self.plan, step=0)
        self.rejections_seen = len(self.feedback.rejected)
        self.initial = {
            "wpr": self.snapshot.wpr, "hpu": hidden_preference_utility(self.plan, task.profile),
            "distance_km": self.plan.total_travel_distance_km, "n_rejected": len(self.feedback.rejected),
            "hard_ok": self.snapshot.hard_ok,
        }
        return self._state(), self.valid_mask()

    # ------------------------------------------------------------------
    def _assess(self, plan: Itinerary, step: int) -> None:
        """Kiểm tra ràng buộc + lấy phản hồi người dùng cho ``plan``; cập nhật mọi thứ agent quan sát được."""
        task = self.task
        assert task is not None
        self.feedback: Feedback = self.sim.give_feedback(plan, task.query, self.ctx.pools, step=step)
        self.shown_reasons = reveal_reasons(self.feedback, self._rng, self.reason_prob)
        self.hard = hard_checks(plan, task.query)
        self.observed_scores = component_scores(plan, task.query, self.likes, self.dislikes, self.ctx.pools)
        self.snapshot = PlanSnapshot(
            wpr=weighted_preference_rate(plan, task.query, task.survey.weights),
            distance_km=float(plan.total_travel_distance_km),
            cost=float(plan.total_cost),
            hard=dict(self.hard),
            approved=dict(self.feedback.approved),
            item_ids={c: tuple(category_ids(plan, c)) for c in CATEGORIES},
        )

    def _state(self) -> np.ndarray:
        task = self.task
        assert task is not None
        return encode(Observation(
            query=task.query, survey_weights=task.survey.weights, config=self.config, plan=self.plan,
            likes=self.likes, dislikes=self.dislikes, wpr=self.snapshot.wpr, hard=self.hard,
            component_scores=self.observed_scores, approved=self.feedback.approved,
            shown_reasons=self.shown_reasons, step=self.step_count, max_steps=self.max_steps,
            pool_size=self.ctx.pool_size, repairs=self.repairs, expansions=self.expansions,
            rejections_seen=self.rejections_seen, last_noop=self.last_noop,
        ))

    def valid_mask(self) -> np.ndarray:
        return valid_action_mask(self.config, self.plan, self.feedback.approved, self.ctx.pool_size)

    def locked_components(self) -> dict[str, list[int]]:
        """Thành phần người dùng ĐÃ DUYỆT -> khoá tường minh trong lần giải kế tiếp."""
        if not self.use_locking:
            return {}
        return {c: category_ids(self.plan, c) for c in CATEGORIES if self.feedback.approved.get(c, True)}

    # ------------------------------------------------------------------
    def step(self, action: int) -> tuple[np.ndarray, float, bool, bool, dict]:
        action = Action(int(action))
        if not self.valid_mask()[action]:
            raise ValueError(f"Hành động {action.name} không hợp lệ ở trạng thái hiện tại.")
        if action == Action.SUBMIT_PLAN:
            return self._submit()
        if action == Action.KEEP_CURRENT_PLAN:
            return self._advance(self.config, self.plan, action.name)
        new_config = apply_action(action, self.config, self.plan, self.ctx.pool_size)
        new_plan = self.ctx.solve(new_config, self.likes, self.dislikes, locked=self.locked_components())
        if action in REPAIR_TARGET:
            self.repairs[REPAIR_TARGET[action][0]] += 1
        if action == Action.EXPAND_CANDIDATE_POOL:
            self.expansions += 1
        return self._advance(new_config, new_plan, action.name)

    def step_rule_native(self) -> tuple[np.ndarray, float, bool, bool, dict]:
        """Baseline B2 đúng như hệ thống hiện tại: loại MỌI hạng mục đang bị từ chối trong một lượt rồi giải lại
        bằng chiến lược cũ; không còn gì bị từ chối thì chốt."""
        rejected = self.feedback.rejected
        if not rejected:
            return self._submit()
        new_config = self.config.copy()
        key_of = {category: key for category, key in REPAIR_TARGET.values()}
        for category in rejected:
            new_config.exclude.setdefault(key_of[category], set()).update(category_ids(self.plan, category))
            self.repairs[category] += 1
        new_plan = self.ctx.solve(new_config, self.likes, self.dislikes, locked=self.locked_components())
        return self._advance(new_config, new_plan, "RULE_REPAIR_ALL_REJECTED")

    # ------------------------------------------------------------------
    def _advance(self, new_config: PlanConfig, new_plan: Itinerary, label: str) -> tuple[np.ndarray, float, bool, bool, dict]:
        previous = self.snapshot
        changed = {c: tuple(category_ids(new_plan, c)) for c in CATEGORIES} != previous.item_ids
        self.step_count += 1
        self.config, self.plan = new_config, new_plan
        self._assess(new_plan, step=self.step_count)
        reward, parts = step_reward(self.reward_config, previous, self.snapshot, plan_changed=changed)
        broke = sum(1 for c in CATEGORIES if previous.approved.get(c, True) and not self.snapshot.approved.get(c, True))
        self.broken_total += broke
        self.noop_total += int(not changed)
        self.last_noop = not changed
        self.rejections_seen += sum(
            1 for c in CATEGORIES
            if not self.snapshot.approved.get(c, True) and self.snapshot.item_ids[c] != previous.item_ids.get(c)
        )
        truncated = self.step_count >= self.max_steps
        return self._state(), reward, False, truncated, self._info(label, parts, accepted=False, changed=changed)

    def _submit(self) -> tuple[np.ndarray, float, bool, bool, dict]:
        accepted = self.sim.accepts(self.feedback, self.snapshot.hard_ok)
        reward, parts = submit_reward(self.reward_config, self.snapshot, accepted)
        self.step_count += 1
        return self._state(), reward, True, False, self._info(Action.SUBMIT_PLAN.name, parts, accepted=accepted, changed=False)

    def _info(self, label: str, parts: dict[str, float], accepted: bool, changed: bool) -> dict:
        task = self.task
        assert task is not None
        return {
            "action": label, "reward_parts": parts, "accepted": bool(accepted), "plan_changed": bool(changed),
            "steps": self.step_count, "wpr": self.snapshot.wpr,
            "hpu": hidden_preference_utility(self.plan, task.profile),
            "hard_ok": self.snapshot.hard_ok, "budget_ok": bool(self.hard.get("budget", True)),
            "n_rejected": len(self.feedback.rejected), "rejected": list(self.feedback.rejected),
            "distance_km": float(self.plan.total_travel_distance_km), "cost": float(self.plan.total_cost),
            "broken_total": self.broken_total, "noop_total": self.noop_total,
        }


__all__ = ["PlanRepairEnv", "Task", "N_ACTIONS"]

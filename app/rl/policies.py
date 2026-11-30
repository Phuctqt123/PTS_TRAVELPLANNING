from __future__ import annotations

"""Các chính sách sửa kế hoạch dùng để so sánh, và hàm chạy một episode.

  B2  rule_native     : hệ thống hiện tại — loại MỌI hạng mục bị từ chối trong một lượt, giải lại bằng chiến lược cũ
  B2′ rule_sequential : cùng luật nhưng bị ràng trong không gian 13 hành động (mỗi lượt sửa một hạng mục)
  B2+ reason_rule     : luật chuyên gia viết tay, ánh xạ (hạng mục, lý do người dùng nói ra) -> hành động
  B3  random          : chọn ngẫu nhiên đều trong các hành động hợp lệ
  B4  bandit          : DQN với γ = 0 (chỉ tối ưu thưởng tức thời)
  B5  dqn             : chính sách đề xuất
"""

import numpy as np

from app.rl.action_space import Action
from app.rl.dqn_agent import DQNAgent
from app.rl.environment import PlanRepairEnv, Task

_REPAIR_OF = {
    "flight": Action.REPAIR_OUTBOUND_FLIGHT, "return_flight": Action.REPAIR_RETURN_FLIGHT,
    "hotel": Action.REPAIR_HOTEL, "restaurants": Action.REPAIR_RESTAURANTS, "attractions": Action.REPAIR_ATTRACTIONS,
}


class RuleNativePolicy:
    name = "rule_native"
    native = True

    def act(self, env: PlanRepairEnv, state: np.ndarray, mask: np.ndarray) -> int | None:
        return None      # env.step_rule_native()


class RuleSequentialPolicy:
    name = "rule_sequential"
    native = False

    def act(self, env: PlanRepairEnv, state: np.ndarray, mask: np.ndarray) -> int:
        rejected = env.feedback.rejected
        return int(_REPAIR_OF[rejected[0]]) if rejected else int(Action.SUBMIT_PLAN)


# Luật chuyên gia viết tay: (hạng mục bị từ chối, lý do người dùng nói ra) -> hành động sửa.
_REASON_ACTION = {
    ("hotel", "compactness"): Action.REDUCE_TRAVEL_DISTANCE,
    ("hotel", "rating"): Action.INCREASE_PREFERENCE_PRIORITY,
    ("hotel", "budget"): Action.REDUCE_TOTAL_COST,
    ("hotel", "over_budget"): Action.REDUCE_TOTAL_COST,
    ("restaurants", "diversity"): Action.EXPAND_CANDIDATE_POOL,
    ("restaurants", "attribute"): Action.INCREASE_PREFERENCE_PRIORITY,
    ("restaurants", "budget"): Action.INCREASE_AFFORDABILITY_PRIORITY,
    ("restaurants", "over_budget"): Action.INCREASE_AFFORDABILITY_PRIORITY,
    ("attractions", "compactness"): Action.REDUCE_TRAVEL_DISTANCE,
    ("attractions", "rating"): Action.EXPAND_CANDIDATE_POOL,
    ("attractions", "attribute"): Action.INCREASE_PREFERENCE_PRIORITY,
    ("attractions", "diversity"): Action.EXPAND_CANDIDATE_POOL,
    ("attractions", "budget"): Action.REDUCE_TOTAL_COST,
    ("attractions", "over_budget"): Action.REDUCE_TOTAL_COST,
}


class ReasonRulePolicy:
    """Baseline heuristic mạnh: dùng LÝ DO người dùng nói ra để chọn hành động theo bảng luật viết tay;
    không có lý do (hoặc hành động không hợp lệ) thì sửa đúng hạng mục bị từ chối như luật gốc."""

    name = "reason_rule"
    native = False

    def act(self, env: PlanRepairEnv, state: np.ndarray, mask: np.ndarray) -> int:
        rejected = env.feedback.rejected
        if not rejected:
            return int(Action.SUBMIT_PLAN)
        for category in rejected:
            for reason in env.shown_reasons.get(category, []):
                action = _REASON_ACTION.get((category, reason))
                if action is not None and mask[action]:
                    return int(action)
        return int(_REPAIR_OF[rejected[0]])


class RandomPolicy:
    name = "random"
    native = False

    def __init__(self, seed: int = 0) -> None:
        self._rng = np.random.default_rng(seed)

    def act(self, env: PlanRepairEnv, state: np.ndarray, mask: np.ndarray) -> int:
        return int(self._rng.choice(np.flatnonzero(mask)))


class AgentPolicy:
    native = False

    def __init__(self, agent: DQNAgent, name: str = "dqn") -> None:
        self.agent = agent
        self.name = name

    def act(self, env: PlanRepairEnv, state: np.ndarray, mask: np.ndarray) -> int:
        return self.agent.act(state, mask, greedy=True)      # ε = 0: chính sách cố định, không cập nhật θ


def run_episode(env: PlanRepairEnv, task: Task, policy, episode_seed: int = 0) -> dict:
    """Chạy một episode với chính sách CỐ ĐỊNH và trả về các chỉ số của episode."""
    state, mask = env.reset(task, episode_seed)
    initial = dict(env.initial)
    total, actions, info = 0.0, [], {}
    done = False
    while not done:
        action = policy.act(env, state, mask)
        if action is None:
            state, reward, terminated, truncated, info = env.step_rule_native()
        else:
            state, reward, terminated, truncated, info = env.step(action)
        actions.append(info["action"])
        mask = env.valid_mask()
        total += reward
        done = terminated or truncated
    accepted = bool(info["accepted"])
    return {
        "tid": task.tid, "tier": task.tier, "archetype": task.profile.archetype,
        "accepted": int(accepted), "steps": int(info["steps"]), "return": round(total, 3),
        "truncated": int(not accepted and info["action"] != Action.SUBMIT_PLAN.name),
        "hpu_initial": round(initial["hpu"], 4), "hpu_final": round(info["hpu"], 4),
        "wpr_initial": round(initial["wpr"], 4), "wpr_final": round(info["wpr"], 4),
        "distance_initial": round(initial["distance_km"], 2), "distance_final": round(info["distance_km"], 2),
        "hard_ok": int(info["hard_ok"]), "budget_ok": int(info["budget_ok"]),
        "rejected_initial": int(initial["n_rejected"]), "rejected_final": int(info["n_rejected"]),
        "broken_approved": int(info["broken_total"]), "noop_steps": int(info["noop_total"]),
        "actions": actions,
    }

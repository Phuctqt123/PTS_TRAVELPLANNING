"""Test cho lớp RL: action mask, hàm thưởng, môi trường reset/step, replay buffer và DQN."""

import numpy as np
import pytest

from app.modules.dataset_generator import generate_dataset
from app.rl.action_space import Action, N_ACTIONS, category_ids
from app.rl.dqn_agent import DQNAgent, DQNConfig
from app.rl.env_data import ContextStore
from app.rl.environment import PlanRepairEnv
from app.rl.policies import RandomPolicy, ReasonRulePolicy, RuleNativePolicy, RuleSequentialPolicy, run_episode
from app.rl.replay_buffer import ReplayBuffer
from app.rl.reward import PlanSnapshot, RewardConfig, REWARD_VARIANTS, step_reward, submit_reward
from app.rl.state_encoder import STATE_DIM, feature_names
from app.rl.tasks import make_tasks
from app.simulator.user_profile import sample_population
from app.simulator.user_simulator import CATEGORIES

ALL_OK = {c: True for c in CATEGORIES}
HARD_OK = {"budget": True, "cuisine": True}


def snapshot(**overrides) -> PlanSnapshot:
    base = {"wpr": 0.70, "distance_km": 60.0, "cost": 300.0, "hard": dict(HARD_OK), "approved": dict(ALL_OK),
            "item_ids": {c: (1,) for c in CATEGORIES}}
    base.update(overrides)
    return PlanSnapshot(**base)


@pytest.fixture
def tasks_and_store():
    generate_dataset(users=12, attractions=200, restaurants=128, hotels=72, flights=0, reviews=0, seed=7)
    store = ContextStore()
    users = sample_population(1, seed=11)
    return make_tasks(users, 1, store, seed=3, prefix="t"), store


# ----- hàm thưởng -----
def test_reward_pays_only_for_changes_not_for_standing_still():
    cfg = RewardConfig()
    reward, parts = step_reward(cfg, snapshot(), snapshot(), plan_changed=False)
    assert parts == {"unnecessary": -2.0, "step": -1.0} and reward == -3.0     # kế hoạch tốt sẵn: không được thưởng lặp lại


def test_reward_for_new_approval_and_broken_approval():
    cfg = RewardConfig()
    before = snapshot(approved={**ALL_OK, "restaurants": False})
    after = snapshot(wpr=0.78, item_ids={**{c: (1,) for c in CATEGORIES}, "restaurants": (2,)})
    reward, parts = step_reward(cfg, before, after, plan_changed=True)
    assert parts == {"wpr_up": 10.0, "new_approved": 5.0, "keep_approved": 3.0, "step": -1.0} and reward == 17.0

    broke = snapshot(approved={**ALL_OK, "hotel": False})
    _, parts = step_reward(cfg, snapshot(), broke, plan_changed=True)
    assert parts["broke_approved"] == -10.0 and "keep_approved" not in parts


def test_new_budget_violation_is_penalised_once():
    cfg = RewardConfig()
    over = snapshot(hard={"budget": False, "cuisine": True})
    _, parts = step_reward(cfg, snapshot(), over, plan_changed=True)
    assert parts["budget_violation"] == -30.0
    _, again = step_reward(cfg, over, over, plan_changed=False)
    assert "budget_violation" not in again                    # vi phạm cũ không bị phạt lặp lại mỗi bước


def test_submit_reward():
    cfg = RewardConfig()
    assert submit_reward(cfg, snapshot(), accepted=True)[0] == 119.0            # 100 + 20 − 1
    rejected = snapshot(approved={**ALL_OK, "hotel": False, "attractions": False})
    assert submit_reward(cfg, rejected, accepted=False)[0] == -21.0             # 2 × (−10) − 1
    assert submit_reward(REWARD_VARIANTS["terminal_only"], snapshot(), accepted=True)[0] == 100.0


# ----- môi trường -----
def test_reset_returns_observable_state_and_valid_mask(tasks_and_store):
    tasks, store = tasks_and_store
    env = PlanRepairEnv(store)
    state, mask = env.reset(tasks[0], episode_seed=1)
    assert state.shape == (STATE_DIM,) == (len(feature_names()),)
    assert np.isfinite(state).all() and mask.shape == (N_ACTIONS,)
    assert mask[Action.SUBMIT_PLAN]
    assert mask[Action.KEEP_CURRENT_PLAN] == (not env.feedback.rejected)
    for category, action in (("hotel", Action.REPAIR_HOTEL), ("restaurants", Action.REPAIR_RESTAURANTS)):
        if env.feedback.approved[category]:
            assert not mask[action]                           # hạng mục đã duyệt bị khoá
    same_state, _ = env.reset(tasks[0], episode_seed=1)
    assert np.array_equal(state, same_state)                  # cùng seed -> cùng trạng thái


def test_invalid_action_is_refused(tasks_and_store):
    tasks, store = tasks_and_store
    env = PlanRepairEnv(store)
    _, mask = env.reset(tasks[0])
    invalid = np.flatnonzero(~mask)
    if len(invalid):
        with pytest.raises(ValueError):
            env.step(int(invalid[0]))


def test_approved_components_stay_locked_when_strategy_changes(tasks_and_store):
    tasks, store = tasks_and_store
    env = PlanRepairEnv(store)
    for seed in range(8):
        _, mask = env.reset(tasks[0], episode_seed=seed)
        if mask[Action.REDUCE_TRAVEL_DISTANCE] or mask[Action.REDUCE_TOTAL_COST]:
            approved = [c for c in CATEGORIES if env.feedback.approved[c]]
            before = {c: category_ids(env.plan, c) for c in approved}
            action = Action.REDUCE_TRAVEL_DISTANCE if mask[Action.REDUCE_TRAVEL_DISTANCE] else Action.REDUCE_TOTAL_COST
            env.step(action)
            assert {c: category_ids(env.plan, c) for c in approved} == before
            return
    pytest.skip("không có phiên nào bị từ chối với dữ liệu test này")


@pytest.mark.parametrize("policy", [RuleNativePolicy(), RuleSequentialPolicy(), ReasonRulePolicy(), RandomPolicy(seed=0)])
def test_every_policy_finishes_within_the_step_limit(tasks_and_store, policy):
    tasks, store = tasks_and_store
    env = PlanRepairEnv(store, max_steps=6)
    for task in tasks:
        row = run_episode(env, task, policy, episode_seed=2)
        assert 1 <= row["steps"] <= 6
        assert row["accepted"] in (0, 1) and 0.0 <= row["hpu_final"] <= 1.0
        if row["accepted"]:
            assert row["hard_ok"] == 1 and row["rejected_final"] == 0     # chỉ chấp nhận kế hoạch sạch


def test_submitting_a_rejected_plan_is_not_accepted(tasks_and_store):
    tasks, store = tasks_and_store
    env = PlanRepairEnv(store)
    for seed in range(8):
        env.reset(tasks[0], episode_seed=seed)
        if env.feedback.rejected:
            _, reward, terminated, _, info = env.step(Action.SUBMIT_PLAN)
            assert terminated and not info["accepted"] and reward < 0
            return
    pytest.skip("không có phiên nào bị từ chối với dữ liệu test này")


# ----- replay buffer + DQN -----
def test_replay_buffer_is_circular():
    buffer = ReplayBuffer(capacity=4, state_dim=2, n_actions=3)
    for i in range(6):
        buffer.add(np.full(2, i), i % 3, float(i), np.full(2, i + 1), i == 5, np.ones(3, dtype=bool))
    assert len(buffer) == 4 and set(buffer.rewards.tolist()) == {2.0, 3.0, 4.0, 5.0}
    assert buffer.sample(8)["states"].shape == (8, 2)


def test_agent_never_picks_a_masked_action():
    agent = DQNAgent(DQNConfig(state_dim=3, n_actions=5, seed=0))
    mask = np.array([False, True, False, True, False])
    state = np.zeros(3, dtype=np.float32)
    assert {agent.act(state, mask) for _ in range(200)} <= {1, 3}
    assert agent.act(state, mask, greedy=True) in (1, 3)


def test_td_target_drops_the_future_when_episode_terminates():
    """y = r + γ(1 − d)·max Q_θ⁻: với d = 1, mạng phải học Q(s, a) = r (không cộng giá trị tương lai)."""
    config = DQNConfig(state_dim=2, n_actions=2, hidden=(16,), learning_rate=5e-3, gamma=0.95, batch_size=16,
                       learning_starts=16, target_sync_every=20, reward_scale=1.0, seed=1)
    agent = DQNAgent(config)
    state, mask = np.array([1.0, 0.0], dtype=np.float32), np.ones(2, dtype=bool)
    for _ in range(600):
        agent.observe(state, 0, 1.0, state, True, mask)      # hành động 0: thưởng 1 rồi kết thúc
        agent.observe(state, 1, -1.0, state, True, mask)     # hành động 1: thưởng −1 rồi kết thúc
    q = agent.q_values(state)
    assert q[0] == pytest.approx(1.0, abs=0.15) and q[1] == pytest.approx(-1.0, abs=0.15)
    assert agent.act(state, mask, greedy=True) == 0


def test_dqn_learns_a_delayed_reward_that_a_bandit_misses():
    """Chuỗi 2 bước: ở s0, hành động 0 cho +0.2 rồi kết thúc; hành động 1 cho 0 nhưng dẫn tới s1 có thưởng +1.

    DQN (γ > 0) phải chọn hành động 1 ở s0; bandit (γ = 0) chỉ thấy thưởng tức thời nên chọn hành động 0.
    """
    s0, s1 = np.array([1.0, 0.0], dtype=np.float32), np.array([0.0, 1.0], dtype=np.float32)
    mask = np.ones(2, dtype=bool)

    def train(gamma: float) -> DQNAgent:
        agent = DQNAgent(DQNConfig(state_dim=2, n_actions=2, hidden=(16,), learning_rate=5e-3, gamma=gamma, batch_size=32,
                                   learning_starts=32, target_sync_every=25, reward_scale=1.0, seed=2))
        for _ in range(500):
            agent.observe(s0, 0, 0.2, s0, True, mask)
            agent.observe(s0, 1, 0.0, s1, False, mask)
            agent.observe(s1, 0, 1.0, s1, True, mask)
            agent.observe(s1, 1, 1.0, s1, True, mask)
        return agent

    assert train(0.95).act(s0, mask, greedy=True) == 1
    assert train(0.0).act(s0, mask, greedy=True) == 0


def test_checkpoint_roundtrip(tmp_path):
    agent = DQNAgent(DQNConfig(state_dim=4, n_actions=3, seed=5))
    state = np.linspace(0, 1, 4).astype(np.float32)
    path = tmp_path / "agent.npz"
    agent.save(path)
    restored = DQNAgent.load(path)
    assert np.allclose(agent.q_values(state), restored.q_values(state))
    assert restored.config.hidden == agent.config.hidden

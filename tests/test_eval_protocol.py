"""Test cho giao thức đánh giá mới: thống kê ghép cặp, hồ sơ ẩn, HPU, khoá thành phần, học từ phản hồi."""

import numpy as np
import pytest

from app.modules.dataset_generator import generate_dataset
from app.modules.preference_updater import PreferenceEstimate, update_from_feedback
from app.modules.translator import Translator
from app.rl.action_space import category_ids
from app.rl.env_data import PlanConfig, RequestContext
from app.schemas.travel import TravelQuery
from app.simulator.user_profile import (
    ARCHETYPES, CRITERIA, answer_survey, observe_survey, preference_error, sample_population, weights_to_theta,
)
from app.simulator.user_simulator import UserSimulator
from app.simulator.utility import budget_score, hidden_preference_utility, plan_features
from eval.stats import mcnemar_exact, wilcoxon_signed_rank, wilson_ci


@pytest.fixture
def context():
    generate_dataset(users=12, attractions=200, restaurants=128, hotels=72, flights=0, reviews=0, seed=7)
    query = TravelQuery(origin="TP Hồ Chí Minh", destination="Đà Nẵng", days=3, budget=1500.0,
                        preferences=["lịch sử", "biển"], cuisine=None, occupancy=2, depart_date="2026-07-25")
    return RequestContext("t-1", query)


# ----- thống kê -----
def test_wilson_interval_is_not_degenerate_at_zero():
    low, high = wilson_ci(0, 40)
    assert low == 0.0 and 0.08 < high < 0.10          # bootstrap sẽ cho [0, 0]


def test_mcnemar_exact_matches_binomial_tail():
    fail, ok = [0] * 4 + [1] * 10, [1] * 4 + [1] * 10
    assert mcnemar_exact(fail, ok)["p_value"] == pytest.approx(0.125)          # 4 cặp bất đồng cùng chiều
    assert mcnemar_exact([0] * 6, [1] * 6)["p_value"] == pytest.approx(0.03125)  # cần ≥ 6 cặp mới đạt p < 0.05
    assert mcnemar_exact([1, 0, 1], [1, 0, 1])["p_value"] == 1.0


def test_wilcoxon_handles_identical_samples():
    assert wilcoxon_signed_rank([0.5, 0.7], [0.5, 0.7])["p_value"] == 1.0


# ----- hồ sơ ẩn -----
def test_population_is_valid_reproducible_and_centred_on_archetype():
    users = sample_population(40, seed=3)
    assert len(users) == 40 * len(ARCHETYPES)
    assert all(abs(sum(u.theta) - 1.0) < 1e-4 and min(u.theta) >= 0 for u in users)
    assert [u.theta for u in sample_population(40, seed=3)] == [u.theta for u in users]
    budget_users = np.asarray([u.theta for u in users if u.archetype == "budget_traveler"])
    assert np.abs(budget_users.mean(axis=0) - np.asarray(ARCHETYPES["budget_traveler"]["mean"])).max() < 0.04


def test_survey_is_a_noisy_observation_not_the_hidden_profile():
    user = sample_population(1, seed=5)[0]
    rng = np.random.default_rng(0)
    answers = answer_survey(user, rng, noise=0.15)
    assert set(answers) == {"q1", "q2", "q3", "q4", "q5"}
    observed = observe_survey(answers)
    assert abs(weights_to_theta(observed.weights).sum() - 1.0) < 1e-9
    assert 0.0 <= preference_error(observed.weights, user) <= 2.0
    # Cùng một người, trả lời nhiều lần sẽ không luôn ra cùng đáp án (có nhiễu).
    assert len({tuple(answer_survey(user, rng, noise=0.5).values()) for _ in range(30)}) > 1


# ----- HPU -----
def test_budget_score_is_continuous_and_decreasing_in_cost():
    assert budget_score(100, 100) == pytest.approx(0.5)
    assert budget_score(50, 100) == pytest.approx(1.0)
    assert budget_score(200, 100) == pytest.approx(0.125)
    costs = [40, 60, 80, 100, 120, 160]
    scores = [budget_score(c, 100) for c in costs]
    assert all(a >= b for a, b in zip(scores, scores[1:]))


def test_hpu_uses_hidden_profile_and_stays_in_unit_interval(context):
    plan = context.solve(PlanConfig(), ["lịch sử"], [])
    users = sample_population(2, seed=1)
    values = [hidden_preference_utility(plan, u) for u in users]
    assert all(0.0 <= v <= 1.0 for v in values)
    assert len(set(round(v, 6) for v in values)) > 1      # cùng một kế hoạch, người khác nhau -> tiện ích khác nhau
    assert plan_features(plan, ["lịch sử"], []).shape == (len(CRITERIA),)


# ----- khoá thành phần đã duyệt -----
def test_locked_components_survive_a_strategy_change(context):
    base = context.solve(PlanConfig(strategy="preference"), ["lịch sử"], [])
    locked = {c: category_ids(base, c) for c in ("flight", "return_flight", "hotel", "restaurants")}
    changed = context.solve(PlanConfig(strategy="discovery"), ["lịch sử"], [], locked=locked)
    for category in locked:
        assert category_ids(changed, category) == locked[category]
    free = context.solve(PlanConfig(strategy="discovery"), ["lịch sử"], [])
    assert category_ids(free, "hotel") != category_ids(base, "hotel")     # không khoá thì khách sạn đổi


def test_locked_attractions_are_kept_even_outside_top_k(context):
    base = context.solve(PlanConfig(), ["lịch sử"], [])
    locked = {"attractions": category_ids(base, "attractions")}
    narrow = context.solve(PlanConfig(strategy="cost_efficient", top_k=3), ["lịch sử"], [], locked=locked)
    assert sorted(category_ids(narrow, "attractions")) == sorted(locked["attractions"])


def test_meal_variety_knob_is_off_by_default_and_diversifies_cuisines(context):
    query = context.query.model_copy(update={"cuisine": "Hải sản"})
    ctx = RequestContext("t-2", query)
    default = ctx.solve(PlanConfig(), ["lịch sử"], [])
    varied = ctx.solve(PlanConfig(weights={"meal_variety": 1.0}), ["lịch sử"], [])

    def cuisines(plan):
        return [m.cuisine for d in plan.days for m in (d.breakfast, d.lunch, d.dinner) if m]

    assert len(set(cuisines(varied))) >= len(set(cuisines(default)))
    assert any(c == "Hải sản" for c in cuisines(varied))     # vẫn đáp ứng món được yêu cầu


# ----- simulator -----
def test_simulator_feedback_is_deterministic_within_an_episode(context):
    user = sample_population(1, seed=9)[0]
    plan = context.solve(PlanConfig(), ["lịch sử"], [])
    sim = UserSimulator(user, episode_seed=4)
    first = sim.give_feedback(plan, context.query, context.pools, step=0)
    second = sim.give_feedback(plan, context.query, context.pools, step=0)
    assert first.approved == second.approved
    assert set(first.approved) == {"flight", "return_flight", "hotel", "restaurants", "attractions"}
    assert all(first.reasons[c] for c in first.rejected)     # mọi lượt từ chối đều có lý do thật


def test_everyone_rejects_an_over_budget_plan(context):
    tight = RequestContext("t-3", context.query.model_copy(update={"budget": 50.0}))
    plan = tight.solve(PlanConfig(), ["lịch sử"], [])
    assert plan.total_cost > tight.query.budget
    for user in sample_population(1, seed=2):
        feedback = UserSimulator(user).give_feedback(plan, tight.query, tight.pools)
        assert any("over_budget" in feedback.reasons[c] for c in feedback.rejected)


# ----- học từ phản hồi -----
def test_stated_rejection_reason_raises_the_matching_weight(context):
    plan = context.solve(PlanConfig(), ["lịch sử"], [])
    approved = {"flight": True, "return_flight": True, "hotel": True, "restaurants": True, "attractions": False}
    estimate, learned = update_from_feedback(PreferenceEstimate(), plan, approved, {"attractions": ["compactness"]})
    assert estimate.weights["distance"] == 0.5 and learned["weights"] == {"distance": 0.5}
    for _ in range(10):
        estimate, _ = update_from_feedback(estimate, plan, approved, {"attractions": ["compactness"]})
    assert estimate.weights["distance"] == 2.0               # có chặn trên
    assert estimate.strategy() == "time_distance_efficient"
    silent, _ = update_from_feedback(PreferenceEstimate(), plan, approved, {})
    assert silent.weights == {}                               # không nói lý do thì không suy diễn trọng số


# ----- translator (nhánh luật) -----
def test_fallback_translator_parses_occupancy_and_does_not_invent_italian_cuisine():
    translator = Translator()
    plain = translator.parse("Lên kế hoạch 3 ngày từ TP Hồ Chí Minh đến Đà Nẵng cho 4 người, ngân sách 20 triệu, thích biển.")
    assert plain.cuisine is None and plain.occupancy == 4
    italian = translator.parse("Đi 2 ngày từ TP Hồ Chí Minh đến Đà Nẵng, ngân sách 9 triệu, ẩm thực Ý, ở phòng gia đình.")
    assert italian.cuisine == "Ý" and italian.room_type == "phòng gia đình"
    assert "gia đình" not in italian.preferences             # loại phòng không bị hiểu thành sở thích

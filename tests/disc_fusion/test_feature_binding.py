"""Phase 3 shadow feature binding on actual PTS itinerary and IR models."""
from copy import deepcopy
import math

import pytest
from pydantic import ValidationError

from app.disc_fusion.core.astor_handoff import prepare_astor_input
from app.disc_fusion.core.astor_lexicographic import CandidateFacts, rank_completed_plans
from app.disc_fusion.core.feature_binding import (
    CandidateFeatureEvaluation, HISTORICAL_QUALITY_POLICY, binding_registry,
    compare_shadow_candidates as _compare_shadow_candidates,
    evaluate_shadow_candidate as _evaluate_shadow_candidate,
    projected_criterion_weights, shadow_evaluate_options as _shadow_evaluate_options,
)
from app.disc_fusion.core.profile_contract import build_canonical_profile
from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion
from app.disc_fusion.models.schemas import CATEGORY_ORDER, CRITERION_ORDER
from app.modules.plan_selector import _composite_score
from app.schemas.travel import Attraction, Itinerary, ItineraryDay, TravelQuery
from tests.disc_fusion.test_onboarding_runtime import five_submissions, v2
from tests.disc_fusion.test_astor_lexicographic import handoff_for


def evaluate_shadow_candidate(*args, **kwargs):
    return _evaluate_shadow_candidate(*args, quality_policy=HISTORICAL_QUALITY_POLICY, **kwargs)


def compare_shadow_candidates(*args, **kwargs):
    return _compare_shadow_candidates(*args, quality_policy=HISTORICAL_QUALITY_POLICY, **kwargs)


def shadow_evaluate_options(*args, **kwargs):
    return _shadow_evaluate_options(*args, quality_policy=HISTORICAL_QUALITY_POLICY, **kwargs)


def profile(criterion=None, scope="specialized"):
    submission = v2(prompt="I enjoy historical places.",
        activity={**v2()["activity"], "preference_scope": scope})
    if criterion is not None:
        submission["criterion_override"] = criterion
    return build_canonical_profile(1, v2_submission=submission)


def ir_for(profile_value=None, *, only_attractions=True, requirements=None, priority=None):
    excluded = [c for c in CATEGORY_ORDER if c != "attractions"] if only_attractions else []
    request = {"request_id": "feature-evaluation",
        "user_id": str(profile_value.user_id) if profile_value is not None else "1",
        "trip_context": {"excluded_categories": excluded}, "requirements": requirements or []}
    if priority is not None:
        request["priority_policy"] = priority
    return PreferenceConstraintFusion().fuse(profile_value or profile(), request)


def itinerary(label, *, tags=("history",), rating=4.0, price=10.0, attractions=True):
    item = Attraction(attraction_id=1 if label == "A" else 2, city="Da Nang",
        name=label, description="fixture", tags=list(tags), price=price, duration=1,
        opening_hours="08:00-18:00", rating=rating, lat=16.0, lon=108.0)
    return Itinerary(query=TravelQuery(origin="Ha Noi", destination="Da Nang", days=1,
        budget=1000, occupancy=1), days=[ItineraryDay(day=1,
        attractions=[item] if attractions else [])], total_cost=price,
        preference_score=0, constraints_passed={"budget": True})


def feature(result, category, criterion):
    return next(item for item in result.features if item.category == category and item.criterion == criterion)


def complete_ir(weights=None, scope="specialized"):
    weights = weights or {"attribute_match": .5, "rating": .3, "budget": .2,
        "diversity": 0, "compactness": 0}
    return ir_for(profile(weights, scope))


def test_registry_projection_zero_denominator_and_immutability():
    registry = binding_registry()
    assert set(registry) == {(c, k) for c in CATEGORY_ORDER for k in CRITERION_ORDER}
    assert all(registry[("attractions", k)].binding_status == "bound"
        for k in ("attribute_match", "rating", "budget"))
    assert registry[("flights", "rating")].binding_status == "unavailable"
    assert registry[("accommodation", "diversity")].binding_status == "not_applicable"
    ir = ir_for()
    original = ir.to_dict()
    projected = projected_criterion_weights(ir)
    assert projected == ir.effective_criterion_weights
    assert set(projected) == {"attractions"}
    projected["attractions"]["rating"] = 99
    assert ir.to_dict() == original
    with pytest.raises((ValidationError, ValueError)):
        profile(dict.fromkeys(CRITERION_ORDER, 0))


def test_actual_feature_formulas_and_true_zero():
    ir = complete_ir()
    result = evaluate_shadow_candidate(ir, "A", itinerary("A"))
    assert result.completeness == "complete"
    assert result.utility_score == pytest.approx(.8)
    assert result.evaluated_mass == pytest.approx(1)
    assert result.unresolved_mass == pytest.approx(0)
    assert result.criterion_contributions["attractions"] == pytest.approx(
        {"attribute_match": .5, "rating": .15, "budget": .15})
    assert feature(result, "attractions", "rating").raw_value == 4
    assert feature(result, "attractions", "rating").raw_unit == "rating_0_to_5"
    assert feature(result, "attractions", "budget").raw_unit == "USD_per_attraction_entry"
    assert feature(result, "attractions", "attribute_match").source_fact_references == (
        "days[0].attractions[0].tags",)
    zero = evaluate_shadow_candidate(ir, "Z", itinerary("Z", tags=("nature",), rating=3, price=40))
    assert zero.utility_score == 0
    assert all(feature(zero, "attractions", k).evaluation_status == "available"
        and feature(zero, "attractions", k).normalized_value == 0
        for k in ("attribute_match", "rating", "budget"))


@pytest.mark.parametrize("rating,price,bad", [(6, 10, "rating"), (float("nan"), 10, "rating"),
    (4, -1, "budget"), (4, float("inf"), "budget")])
def test_invalid_candidate_fields_never_become_scores(rating, price, bad):
    candidate = itinerary("A", rating=rating, price=price)
    try:
        result = evaluate_shadow_candidate(complete_ir(), "A", candidate)
    except (ValidationError, ValueError):
        return
    assert feature(result, "attractions", bad).evaluation_status == "invalid"
    assert feature(result, "attractions", bad).normalized_value is None
    assert result.utility_score is None


def test_missing_feature_fairness_common_support_and_bounds():
    ir = complete_ir()
    a, b = itinerary("A"), itinerary("B", attractions=False)
    complete = evaluate_shadow_candidate(ir, "A", a)
    missing = evaluate_shadow_candidate(ir, "B", b)
    assert complete.utility_score == pytest.approx(.8)
    assert missing.utility_score is None and missing.lower_bound == 0 and missing.upper_bound == 1
    assert missing.unresolved_mass == pytest.approx(1)
    assert feature(missing, "attractions", "rating").evaluation_status == "missing"
    forward = compare_shadow_candidates(ir, [("A", a), ("B", b)])
    backward = compare_shadow_candidates(ir, [("B", b), ("A", a)])
    assert forward == backward
    assert forward.common_mass == 0 and forward.discarded_mass == 1
    assert forward.partial_scores == {"A": 0, "B": 0}
    assert forward.bound_dominance is None
    partial = evaluate_shadow_candidate(ir_for(), "A", a)
    support = sum(ir_for().effective_criterion_weights["attractions"][k]
        for k in ("attribute_match", "rating", "budget"))
    assert partial.evaluated_mass == pytest.approx(support)
    assert partial.unresolved_mass == pytest.approx(1-support)
    assert partial.lower_bound == pytest.approx(partial.known_contribution)
    assert partial.upper_bound == pytest.approx(partial.known_contribution + partial.unresolved_mass)
    assert partial.utility_score is None
    across = evaluate_shadow_candidate(ir_for(only_attractions=False), "A", a)
    assert any(reason.startswith("flights:") and reason.endswith("pending_binding")
        for reason in across.unresolved_reasons)


def test_criterion_specialization_and_applicability_sensitivity():
    a, b = itinerary("A"), itinerary("B", tags=("nature",), rating=5, price=20)
    match = complete_ir({"attribute_match": .7, "rating": .2, "budget": .1,
        "diversity": 0, "compactness": 0})
    rating = complete_ir({"attribute_match": .1, "rating": .8, "budget": .1,
        "diversity": 0, "compactness": 0})
    assert match.effective_category_weights == rating.effective_category_weights
    assert evaluate_shadow_candidate(match, "A", a).utility_score > evaluate_shadow_candidate(match, "B", b).utility_score
    assert evaluate_shadow_candidate(rating, "A", a).utility_score < evaluate_shadow_candidate(rating, "B", b).utility_score
    general = complete_ir({"attribute_match": .7, "rating": .2, "budget": .1,
        "diversity": 0, "compactness": 0}, scope="general")
    assert match.effective_category_weights == general.effective_category_weights
    assert feature(evaluate_shadow_candidate(match, "A", a), "attractions", "attribute_match").normalized_value == 1
    assert feature(evaluate_shadow_candidate(general, "A", a), "attractions", "attribute_match").normalized_value == .5
    stored = profile()
    before = stored.model_dump(mode="json")
    full = ir_for(stored, only_attractions=False)
    excluded = ir_for(stored, only_attractions=True)
    assert full.initial_category_weights == excluded.initial_category_weights
    assert full.effective_category_weights != excluded.effective_category_weights
    assert stored.model_dump(mode="json") == before


def test_snapshot_option_boundary_hard_priority_and_pts_are_unchanged():
    ir = complete_ir()
    candidate = itinerary("A")
    before_ir, before_candidate = ir.to_dict(), candidate.model_dump(mode="json")
    out = shadow_evaluate_options(ir, [{"label": "A", "itinerary": before_candidate}])
    assert out["A"].candidate_id == "A"
    assert ir.to_dict() == before_ir and candidate.model_dump(mode="json") == before_candidate
    stale = deepcopy(before_ir)
    stale["request_id"] = "tampered-feature-evaluation"
    with pytest.raises((ValidationError, ValueError), match="(?i)snapshot content changed"):
        evaluate_shadow_candidate(stale, "A", candidate)
    hard = {"id": "history_required", "category": "attractions", "target": "visit_type",
        "operator": "contains", "value": "history", "modality": "must",
        "evidence_references": ["fixture:history"]}
    soft = {"id": "nature_soft", "category": "attractions", "target": "visit_type",
        "operator": "contains", "value": "nature", "modality": "prefer",
        "evidence_references": ["fixture:nature"]}
    priority = {"status": "explicit", "ordered_tiers": [["nature_soft"]],
        "evidence_references": ["fixture:priority"]}
    constrained = ir_for(profile({"attribute_match": .1, "rating": .8, "budget": .1,
        "diversity": 0, "compactness": 0}), only_attractions=False,
        requirements=[hard, soft], priority=priority)
    # The pilot ASTOR comparator accepts only formalized conditions. Canonical
    # onboarding also emits pending semantic preferences, so its handoff is not
    # yet a directly rankable condition set.
    handoff = handoff_for(hard, soft, legacy_cap=False)
    facts = [CandidateFacts(candidate_id="A", total_cost_vnd=100, visit_types={"history"}),
        CandidateFacts(candidate_id="B", total_cost_vnd=90, visit_types={"nature"})]
    old_rank = rank_completed_plans(handoff, facts)
    plan = {"summary": {"preference_match": .8, "constraint_pass_rate": 1,
        "budget_accuracy": .9, "diversity": .6, "total_travel_distance_km": 40}}
    old_pts_score = _composite_score(deepcopy(plan))
    high_utility = evaluate_shadow_candidate(constrained, "B",
        itinerary("B", tags=("nature",), rating=5, price=0))
    low_utility = evaluate_shadow_candidate(constrained, "A",
        itinerary("A", tags=("history",), rating=3, price=40))
    assert high_utility.known_contribution > low_utility.known_contribution
    assert rank_completed_plans(handoff, facts) == old_rank
    assert old_rank.winner == "A" and old_rank.rejected["B"] == ("hard:history_required",)
    assert _composite_score(plan) == old_pts_score


def test_feature_contract_and_reference_arithmetic():
    with pytest.raises(ValidationError):
        CandidateFeatureEvaluation(candidate_id="A", ir_snapshot_id="id", category="attractions",
            criterion="rating", binding_status="bound", evaluation_status="missing", normalized_value=0)
    with pytest.raises(ValidationError):
        CandidateFeatureEvaluation(candidate_id="A", ir_snapshot_id="id", category="attractions",
            criterion="rating", binding_status="bound", evaluation_status="available", normalized_value=math.nan)
    weights = {"flights": .15, "accommodation": .15, "restaurants": .10,
        "attractions": .45, "local_mobility": .15}
    a = {"flights": .70, "accommodation": .70, "restaurants": .80,
        "attractions": .95, "local_mobility": .50}
    b = {"flights": .90, "accommodation": .80, "restaurants": .60,
        "attractions": .65, "local_mobility": .95}
    assert sum(weights[k] * a[k] for k in weights) == pytest.approx(.7925)
    assert sum(weights[k] * b[k] for k in weights) == pytest.approx(.7500)
    mobility = {**weights, "attractions": .10, "local_mobility": .50}
    assert sum(mobility[k] * a[k] for k in mobility) == pytest.approx(.6350)
    assert sum(mobility[k] * b[k] for k in mobility) == pytest.approx(.8550)


def test_five_onboarding_profiles_fixed_candidates_report_partial_category_support():
    submissions = five_submissions()
    profiles = [build_canonical_profile(index, v2_submission=submission)
        for index, submission in enumerate(submissions.values(), 1)]
    assert len(profiles) == 5
    assert len({tuple(p.initial_state.category_weights.values()) for p in profiles}) >= 4
    fixed = [("A", itinerary("A")),
        ("B", itinerary("B", tags=("nature",), rating=5, price=20))]
    for current in profiles:
        ir = ir_for(current, only_attractions=False)
        result = compare_shadow_candidates(ir, fixed)
        assert result.status == "partial"
        assert result.discarded_mass > 0
        assert result.common_mass < 1
        assert all(evaluate_shadow_candidate(ir, label, plan).utility_score is None
            for label, plan in fixed)

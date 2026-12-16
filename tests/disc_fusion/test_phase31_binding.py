"""Deterministic cross-category projection and candidate-fact checks."""
from statistics import mean, median

import pytest
from pydantic import ValidationError

from app.disc_fusion.core.criterion_policy import PROJECTION_POLICY_VERSION
from app.disc_fusion.core.feature_binding import (
    HISTORICAL_QUALITY_POLICY, binding_registry,
    compare_shadow_candidates as _compare_shadow_candidates,
    evaluate_shadow_candidate as _evaluate_shadow_candidate,
    projected_criterion_weights,
)
from app.disc_fusion.core.profile_contract import build_canonical_profile
from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion
from app.disc_fusion.lifecycle import _selector_criterion_view
from app.disc_fusion.models.schemas import CATEGORY_ORDER, CRITERION_ORDER
from app.schemas.travel import Flight, Hotel, Restaurant
from tests.disc_fusion.test_feature_binding import itinerary
from tests.disc_fusion.test_onboarding_runtime import v2


def evaluate_shadow_candidate(*args, **kwargs):
    return _evaluate_shadow_candidate(*args, quality_policy=HISTORICAL_QUALITY_POLICY, **kwargs)


def compare_shadow_candidates(*args, **kwargs):
    return _compare_shadow_candidates(*args, quality_policy=HISTORICAL_QUALITY_POLICY, **kwargs)


def profile(attraction_weight=.5, hotel_weight=.5, criteria=None, prompt="Historical places",
            restaurant_weight=0.0, category_weights=None, scope="specialized"):
    weights = category_weights or {category: 0.0 for category in CATEGORY_ORDER}
    if category_weights is None:
        weights["attractions"] = attraction_weight
        weights["accommodation"] = hotel_weight
        weights["restaurants"] = restaurant_weight
    submission = v2(prompt=prompt, category_override=weights,
        activity={**v2()["activity"], "preference_scope": scope},
        criterion_override=criteria or {"attribute_match": 0, "rating": 1,
            "budget": 0, "diversity": 0, "compactness": 0})
    return build_canonical_profile(1, v2_submission=submission)


def fused(profile_value, excluded=(), *, flight_based=None):
    return PreferenceConstraintFusion().fuse(profile_value,
        {"request_id": "phase31", "user_id": profile_value.user_id,
            "trip_context": {"excluded_categories": list(excluded),
                "flight_based": flight_based}, "requirements": []})


def plan(label, attraction_rating, hotel_rating, cuisines=()):
    candidate = itinerary(label, rating=attraction_rating)
    hotel = Hotel(hotel_id=1 if label == "A" else 2, city="Da Nang",
        name="Hotel " + label, room_type="standard", occupancy=2,
        price_per_night=50, rating=hotel_rating)
    meals = [Restaurant(restaurant_id=100 + index, city="Da Nang",
        name=f"Restaurant {index}", cuisine=cuisine, price_level=2,
        rating=5 if index % 2 else 3) for index, cuisine in enumerate(cuisines)]
    day = candidate.days[0].model_copy(update={"hotel": hotel,
        "breakfast": meals[0] if len(meals) > 0 else None,
        "lunch": meals[1] if len(meals) > 1 else None,
        "dinner": meals[2] if len(meals) > 2 else None})
    return candidate.model_copy(update={"days": [day]})


def feature(result, category, criterion):
    return next(item for item in result.features
        if item.category == category and item.criterion == criterion)


def test_projection_is_canonical_versioned_and_keeps_unbound_mass():
    criteria = dict.fromkeys(CRITERION_ORDER, .2)
    ir = fused(profile(.4, .4, criteria=criteria, restaurant_weight=.2))
    assert ir.criterion_resolution["attractions"] == "inherited_global"
    assert all(ir.criterion_resolution[category] == "projected_global"
        for category in CATEGORY_ORDER if category != "attractions")
    vectors = projected_criterion_weights(ir)
    assert vectors["attractions"] == criteria
    assert vectors["accommodation"]["diversity"] == 0
    assert vectors["flights"]["diversity"] == 0
    assert vectors["local_mobility"]["diversity"] == 0
    assert vectors["restaurants"] == criteria
    assert vectors["accommodation"]["compactness"] == pytest.approx(.25)
    assert all(sum(vector.values()) == pytest.approx(1) for vector in vectors.values())
    assert ir.criterion_binding["accommodation"]["rating"] == "bound"
    assert ir.criterion_binding["accommodation"]["budget"] == "pending_binding"
    assert ir.criterion_binding["flights"]["rating"] == "unavailable"
    traces = [item for item in ir.decision_trace if item.get("policy_version") == PROJECTION_POLICY_VERSION]
    assert len(traces) == 4
    assert all(item["projected_weights"] == vectors[item["field"].split(".")[-1]]
        for item in traces)
    assert _selector_criterion_view(ir.to_dict()) == {"attractions": vectors["attractions"]}
    original = ir.to_dict()
    vectors["restaurants"]["rating"] = 99
    assert ir.to_dict() == original
    zero = fused(profile(criteria={"attribute_match": 0, "rating": 0,
        "budget": 0, "diversity": 1, "compactness": 0}))
    assert "accommodation" not in zero.effective_criterion_weights
    assert any(item.get("field") == "criterion_weights.accommodation" and
        item.get("status") == "unresolved_zero_denominator" for item in zero.decision_trace)


def test_hotel_and_restaurant_rating_fact_contract_and_missing():
    criteria = {"attribute_match": 0, "rating": 1, "budget": 0,
        "diversity": 0, "compactness": 0}
    ir = fused(profile(.4, .4, criteria=criteria, restaurant_weight=.2))
    candidate = plan("A", 4, 5, ("vietnamese", "japanese"))
    before = candidate.model_dump(mode="json")
    result = evaluate_shadow_candidate(ir, "A", candidate)
    hotel = feature(result, "accommodation", "rating")
    restaurant = feature(result, "restaurants", "rating")
    assert hotel.evaluation_status == "available" and hotel.normalized_value == 1
    assert hotel.raw_unit == "rating_1_to_5" and hotel.fact_scope == "distinct_hotel_collection"
    assert hotel.fact_origin == "candidate_model_provider_reported_or_imputed"
    assert hotel.source_fact_references == ("days[0].hotel.rating",)
    assert restaurant.evaluation_status == "available" and restaurant.normalized_value == pytest.approx(.75)
    assert restaurant.source_fact_references == ("days[0].breakfast.rating", "days[0].lunch.rating")
    assert candidate.model_dump(mode="json") == before
    missing = itinerary("B")
    absent = evaluate_shadow_candidate(ir, "B", missing)
    assert feature(absent, "accommodation", "rating").evaluation_status == "missing"
    assert feature(absent, "accommodation", "rating").normalized_value is None
    invalid = plan("A", 4, 6, ("vietnamese",))
    bad = evaluate_shadow_candidate(ir, "A", invalid)
    assert feature(bad, "accommodation", "rating").evaluation_status == "invalid"
    assert bad.utility_score is None


def test_restaurant_diversity_aggregation_duplicate_and_true_zero():
    criteria = {"attribute_match": 0, "rating": 0, "budget": 0,
        "diversity": 1, "compactness": 0}
    ir = fused(profile(attraction_weight=0, hotel_weight=0,
        restaurant_weight=1, criteria=criteria))
    different = evaluate_shadow_candidate(ir, "A", plan("A", 4, 4,
        ("vietnamese", "japanese")))
    value = feature(different, "restaurants", "diversity")
    assert value.evaluation_status == "available" and value.normalized_value == 1
    assert value.raw_value == 2 and value.raw_unit == "distinct_cuisine_count"
    assert different.utility_score == 1
    same = evaluate_shadow_candidate(ir, "B", plan("B", 4, 4,
        ("vietnamese", "vietnamese")))
    assert feature(same, "restaurants", "diversity").normalized_value == 0
    assert same.utility_score == 0
    repeated = plan("B", 4, 4, ("vietnamese", "japanese"))
    day = repeated.days[0]
    repeated = repeated.model_copy(update={"days": [day.model_copy(update={"lunch":
        day.lunch.model_copy(update={"restaurant_id": day.breakfast.restaurant_id})})]})
    conflicting = evaluate_shadow_candidate(ir, "B", repeated)
    assert feature(conflicting, "restaurants", "diversity").evaluation_status == "invalid"
    duplicate = repeated.model_copy(update={"days": [day.model_copy(update={"lunch": day.breakfast})]})
    assert feature(evaluate_shadow_candidate(ir, "B", duplicate), "restaurants", "diversity").normalized_value == 0
    single = plan("A", 4, 4, ("vietnamese",))
    assert feature(evaluate_shadow_candidate(ir, "A", single), "restaurants", "diversity").normalized_value == 0
    missing = plan("A", 4, 4, ("",))
    assert feature(evaluate_shadow_candidate(ir, "A", missing),
        "restaurants", "diversity").evaluation_status == "missing"
    multi = plan("A", 4, 4, ("vietnamese|japanese",))
    assert feature(evaluate_shadow_candidate(ir, "A", multi),
        "restaurants", "diversity").evaluation_status == "pending_binding"


def test_category_weight_reversal_on_real_pts_facts_and_mass_conservation():
    a = plan("A", 5, 1)
    b = plan("B", 3, 5)
    outcomes = []
    for attraction_weight in (.8, .2):
        current = profile(attraction_weight=attraction_weight,
            hotel_weight=1 - attraction_weight)
        prior = current.model_dump(mode="json")
        ir = fused(current)
        results = [evaluate_shadow_candidate(ir, label, candidate)
            for label, candidate in (("A", a), ("B", b))]
        assert current.model_dump(mode="json") == prior
        assert all(result.evaluated_mass + result.unresolved_mass == pytest.approx(1)
            and result.utility_score is not None for result in results)
        comparison = compare_shadow_candidates(ir, [("A", a), ("B", b)])
        assert comparison.status == "complete" and comparison.common_mass == pytest.approx(1)
        outcomes.append(tuple(result.utility_score for result in results))
    assert outcomes[0] == pytest.approx((.8, .2))
    assert outcomes[1] == pytest.approx((.2, .8))
    assert compare_shadow_candidates(fused(profile(.8, .2)), [("B", b), ("A", a)]) == \
        compare_shadow_candidates(fused(profile(.8, .2)), [("A", a), ("B", b)])


def test_candidate_set_independence_and_partial_support():
    ir = fused(profile(.8, .2))
    a, b = plan("A", 5, 1), plan("B", 3, 5)
    initial = evaluate_shadow_candidate(ir, "A", a)
    _ = compare_shadow_candidates(ir, [("A", a), ("B", b)])
    _ = evaluate_shadow_candidate(ir, "unrelated", plan("C", 1, 1))
    assert evaluate_shadow_candidate(ir, "A", a) == initial
    missing = itinerary("B", rating=3)
    partial = evaluate_shadow_candidate(ir, "B", missing)
    assert partial.utility_score is None
    assert partial.evaluated_mass == pytest.approx(.8)
    assert partial.unresolved_mass == pytest.approx(.2)
    assert partial.lower_bound == partial.known_contribution
    assert partial.upper_bound == pytest.approx(partial.known_contribution + .2)
    common = compare_shadow_candidates(ir, [("A", a), ("B", missing)])
    assert common.common_mass == pytest.approx(.8)
    assert common.discarded_mass == pytest.approx(.2)
    assert common.partial_scores["B"] == 0


def test_cost_scope_rating_boundaries_and_duplicate_hotel_identity():
    ir = fused(profile())
    candidate = plan("A", 4, 1)
    result = evaluate_shadow_candidate(ir, "A", candidate)
    assert feature(result, "accommodation", "rating").normalized_value == 0
    assert feature(result, "attractions", "budget").currency == "USD"
    assert feature(result, "attractions", "budget").raw_unit == "USD_per_attraction_entry"
    with pytest.raises(ValidationError):
        evaluate_shadow_candidate(ir, "A", candidate,
            {"price_currency": "VND", "attraction_price_scope": "entry_fee"})
    with pytest.raises(ValidationError):
        evaluate_shadow_candidate(ir, "A", candidate,
            {"price_currency": "USD", "attraction_price_scope": "group_total"})
    with pytest.raises(ValidationError):
        compare_shadow_candidates(ir, [("A", candidate), ("B", plan("B", 3, 5))],
            {"A": {"price_currency": "USD"}, "B": {"price_currency": "VND"}})
    day = candidate.days[0]
    conflict = day.model_copy(update={"hotel": day.hotel.model_copy(update={"rating": 5})})
    repeated = candidate.model_copy(update={"days": [day, conflict]})
    assert feature(evaluate_shadow_candidate(ir, "A", repeated),
        "accommodation", "rating").evaluation_status == "invalid"
    duplicated = candidate.model_copy(update={"days": [day, day]})
    assert feature(evaluate_shadow_candidate(ir, "A", duplicated),
        "accommodation", "rating").normalized_value == 0


def test_semantic_specialization_with_equal_category_and_criterion_weights():
    category_weights = {category: (1.0 if category == "attractions" else 0.0)
        for category in CATEGORY_ORDER}
    criteria = {"attribute_match": 1, "rating": 0, "budget": 0,
        "diversity": 0, "compactness": 0}
    history = profile(criteria=criteria, category_weights=category_weights,
        prompt="I enjoy historical places.", scope="specialized")
    nature = profile(criteria=criteria, category_weights=category_weights,
        prompt="I enjoy nature parks.", scope="specialized")
    general = profile(criteria=criteria, category_weights=category_weights,
        prompt="I enjoy historical places.", scope="general")
    assert history.initial_state.category_weights == nature.initial_state.category_weights
    assert history.initial_state.criterion_weights == nature.initial_state.criterion_weights
    a, b = itinerary("A", tags=("history",)), itinerary("B", tags=("nature",))
    h, n, g = (fused(item) for item in (history, nature, general))
    assert evaluate_shadow_candidate(h, "A", a).utility_score > \
        evaluate_shadow_candidate(h, "B", b).utility_score
    assert evaluate_shadow_candidate(n, "A", a).utility_score < \
        evaluate_shadow_candidate(n, "B", b).utility_score
    assert evaluate_shadow_candidate(g, "A", a).utility_score == pytest.approx(.5)


def test_fixture_coverage_summary_is_deterministic():
    cases = [(profile(.8, .2), plan("A", 5, 1)),
        (profile(.2, .8), plan("B", 3, 5)),
        (profile(.8, .2), itinerary("A", rating=5)),
        (profile(.2, .8), itinerary("B", rating=3))]
    evaluations = [evaluate_shadow_candidate(fused(p), f"candidate-{i}", candidate)
        for i, (p, candidate) in enumerate(cases)]
    masses = [result.evaluated_mass for result in evaluations]
    assert (mean(masses), median(masses), min(masses), max(masses)) == pytest.approx((.75, .9, .2, 1))
    assert sum(result.utility_score is not None for result in evaluations) == 2
    assert len(binding_registry()) == 25
    assert sum(item.binding_status == "bound" for item in binding_registry().values()) == 6


def coverage_benchmark(quality_policy=HISTORICAL_QUALITY_POLICY):
    """Controlled fixtures; never interpreted as production coverage."""
    rating = {"attribute_match": 0, "rating": 1, "budget": 0,
        "diversity": 0, "compactness": 0}
    attraction = {"attribute_match": .5, "rating": .3, "budget": .2,
        "diversity": 0, "compactness": 0}
    diverse = {"attribute_match": 0, "rating": 0, "budget": 0,
        "diversity": 1, "compactness": 0}
    match = {"attribute_match": 1, "rating": 0, "budget": 0,
        "diversity": 0, "compactness": 0}
    weights = lambda **values: {category: values.get(category, 0.0) for category in CATEGORY_ORDER}
    full = dict.fromkeys(CATEGORY_ORDER, .2)
    with_flight = plan("A", 5, 4, ("vietnamese", "japanese"))
    with_flight = with_flight.model_copy(update={"flight": Flight(flight_id=1,
        origin="Ha Noi", destination="Da Nang", departure_time="08:00",
        arrival_time="09:00", price=100, airline="fixture")})
    cases = [
        ("attractions_only", profile(criteria=attraction,
            category_weights=weights(attractions=1)),
            ("flights", "accommodation", "restaurants", "local_mobility"), None,
            plan("A", 4, 4)),
        ("accommodation_attractions", profile(criteria=rating,
            category_weights=weights(attractions=.5, accommodation=.5)),
            ("flights", "restaurants", "local_mobility"), None, plan("A", 5, 4)),
        ("restaurants_attractions", profile(criteria=rating,
            category_weights=weights(attractions=.5, restaurants=.5)),
            ("flights", "accommodation", "local_mobility"), None,
            plan("A", 5, 4, ("vietnamese", "japanese"))),
        ("full_with_flights", profile(criteria=rating, category_weights=full),
            (), True, with_flight),
        ("full_without_flights", profile(criteria=rating, category_weights=full),
            (), False, plan("A", 5, 4, ("vietnamese",))),
        ("mobility_oriented", profile(criteria=rating,
            category_weights=weights(attractions=.2, accommodation=.2, local_mobility=.6)),
            (), False, plan("A", 5, 4)),
        ("missing_hotel", profile(criteria=rating,
            category_weights=weights(attractions=.5, accommodation=.5)),
            (), None, itinerary("A", rating=5)),
        ("invalid_hotel_rating", profile(criteria=rating,
            category_weights=weights(attractions=.5, accommodation=.5)),
            (), None, plan("A", 5, 6)),
        ("unsupported_flight_rating", profile(criteria=rating,
            category_weights=weights(attractions=.2, flights=.8)),
            (), True, with_flight),
        ("specialized_history", profile(criteria=match,
            category_weights=weights(attractions=1),
            prompt="I enjoy historical places.", scope="specialized"),
            (), None, plan("A", 4, 4)),
        ("general_history", profile(criteria=match,
            category_weights=weights(attractions=1),
            prompt="I enjoy historical places.", scope="general"),
            (), None, plan("A", 4, 4)),
        ("restaurant_diversity", profile(criteria=diverse,
            category_weights=weights(restaurants=1)),
            (), None, plan("A", 4, 4, ("vietnamese", "japanese"))),
    ]
    rows = []
    comparisons = []
    for name, current, excluded, flight_based, candidate in cases:
        ir = fused(current, excluded, flight_based=flight_based)
        evaluated = _evaluate_shadow_candidate(ir, "A", candidate,
            quality_policy=quality_policy)
        historical = _evaluate_shadow_candidate(ir, "A", candidate,
            quality_policy=HISTORICAL_QUALITY_POLICY)
        old_mass = sum(ir.effective_category_weights["attractions"]
            * ir.effective_criterion_weights.get("attractions", {}).get(key, 0)
            for key in ("attribute_match", "rating", "budget")
            if feature(historical, "attractions", key).evaluation_status == "available")
        rows.append({"context": name, "baseline_mass": old_mass,
            "evaluated_mass": evaluated.evaluated_mass,
            "unresolved_mass": evaluated.unresolved_mass,
            "complete": evaluated.utility_score is not None,
            "interval_width": evaluated.upper_bound - evaluated.lower_bound,
            "unresolved_by_category": {
                category: ir.effective_category_weights[category]
                - sum(ir.effective_category_weights[category]
                    * ir.effective_criterion_weights.get(category, {}).get(key, 0)
                    for key in CRITERION_ORDER
                    if feature(evaluated, category, key).evaluation_status == "available")
                for category in CATEGORY_ORDER}})
        comparison = _compare_shadow_candidates(ir,
            [("A", candidate), ("B", plan("B", 3, 5, ("vietnamese", "japanese")))],
            quality_policy=quality_policy)
        comparisons.append(comparison)
    masses = [row["evaluated_mass"] for row in rows]
    baseline = [row["baseline_mass"] for row in rows]
    return {"rows": rows, "count": len(rows),
        "baseline_mean": mean(baseline), "current_mean": mean(masses),
        "baseline_median": median(baseline), "current_median": median(masses),
        "minimum": min(masses), "maximum": max(masses),
        "complete_rate": sum(row["complete"] for row in rows) / len(rows),
        "mean_interval_width": mean(row["interval_width"] for row in rows),
        "decisive_rate": sum(item.bound_dominance is not None for item in comparisons) / len(comparisons),
        "unresolved_comparison_rate": sum(item.bound_dominance is None for item in comparisons) / len(comparisons)}


def test_coverage_benchmark_improves_same_fixture_mass_without_fabrication():
    report = coverage_benchmark()
    assert report["count"] == 12
    assert report["current_mean"] > report["baseline_mean"]
    assert report["complete_rate"] < 1
    assert all(row["evaluated_mass"] + row["unresolved_mass"] == pytest.approx(1)
        for row in report["rows"])
    assert next(row for row in report["rows"]
        if row["context"] == "unsupported_flight_rating")["unresolved_by_category"]["flights"] == pytest.approx(.8)

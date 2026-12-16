"""Candidate fact identity, parser provenance, and conservative shadow utility."""
from copy import deepcopy
from statistics import mean, median

import pytest
from pydantic import ValidationError

from app.disc_fusion.core.candidate_facts import (
    CandidateFactSnapshot, FactEvidence, extract_candidate_fact_snapshot,
    flight_conversion_evidence, parser_boundary_evidence,
)
from app.disc_fusion.core.feature_binding import (
    COMMON_RATING_POLICY, HISTORICAL_QUALITY_POLICY,
    assess_shadow_candidate_set, compare_shadow_candidates,
    evaluate_shadow_candidate,
)
from app.modules.attraction_provider import _rows_to_frame as parse_attractions
from app.modules.hotel_provider import _rows_to_frame as parse_hotels
from app.modules.restaurant_provider import _rows_to_frame as parse_restaurants
from app.schemas.travel import Attraction, Flight, Hotel, Restaurant
from tests.disc_fusion.test_phase31_binding import fused, plan, profile
from tests.disc_fusion.test_phase31_binding import coverage_benchmark
from tests.disc_fusion.test_feature_binding import itinerary


def feature(result, category, criterion):
    return next(item for item in result.features
        if item.category == category and item.criterion == criterion)


def reported(path, value):
    return {path: FactEvidence(quality_status="provider_reported",
        source_type="provider_response", source_reference="raw.rating",
        source_value=value)}


def test_parser_boundary_distinguishes_equal_default_and_imputation():
    location = {"lat": 16.0678, "lon": 108.2208}
    genuine = {**location, "name": "Hotel A", "rating": 4.3,
        "price_per_night_usd": 40}
    defaulted = {**location, "name": "Hotel B"}
    first = Hotel.model_validate(parse_hotels([genuine], "Da Nang").iloc[0].to_dict())
    second = Hotel.model_validate(parse_hotels([defaulted], "Da Nang").iloc[0].to_dict())
    assert first.rating == second.rating == 4.3
    supplied = parser_boundary_evidence("accommodation", genuine, first, "days[0].hotel")
    imputed = parser_boundary_evidence("accommodation", defaulted, second, "days[0].hotel")
    assert supplied["days[0].hotel.rating"].quality_status == "provider_reported"
    assert imputed["days[0].hotel.rating"].quality_status == "default_imputed"
    assert imputed["days[0].hotel.price_per_night"].quality_status == "default_imputed"
    assert parser_boundary_evidence("accommodation", {**defaulted, "stars": 5}, second,
        "days[0].hotel")["days[0].hotel.rating"].quality_status == "default_imputed"
    restaurant_raw = {**location, "name": "Food"}
    restaurant = Restaurant.model_validate(parse_restaurants([restaurant_raw], "Da Nang").iloc[0].to_dict())
    assert restaurant.rating == 4.2
    assert parser_boundary_evidence("restaurants", restaurant_raw, restaurant,
        "days[0].lunch")["days[0].lunch.rating"].quality_status == "default_imputed"


def test_actual_free_admission_is_distinct_from_missing_default_zero():
    location = {"lat": 16.0678, "lon": 108.2208, "name": "Place", "tags": ["history"]}
    free_raw = {**location, "entry_fee_usd": 0, "rating": 4.3}
    absent_raw = {**location, "rating": 4.3}
    free = Attraction.model_validate(parse_attractions([free_raw], "Da Nang").iloc[0].to_dict())
    absent = Attraction.model_validate(parse_attractions([absent_raw], "Da Nang").iloc[0].to_dict())
    assert free.price == absent.price == 0
    free_evidence = parser_boundary_evidence("attractions", free_raw, free,
        "days[0].attractions[0]")
    absent_evidence = parser_boundary_evidence("attractions", absent_raw, absent,
        "days[0].attractions[0]")
    assert free_evidence["days[0].attractions[0].price"].quality_status == "provider_reported"
    assert absent_evidence["days[0].attractions[0].price"].quality_status == "default_imputed"
    criteria = {"attribute_match": 0, "rating": 0, "budget": 1,
        "diversity": 0, "compactness": 0}
    ir = fused(profile(attraction_weight=1, hotel_weight=0, criteria=criteria))
    candidate = itinerary("A", rating=4.3, price=0)
    free_snapshot = extract_candidate_fact_snapshot(ir, "A", candidate, evidence=free_evidence)
    absent_snapshot = extract_candidate_fact_snapshot(ir, "A", candidate, evidence=absent_evidence)
    assert evaluate_shadow_candidate(ir, "A", candidate,
        fact_snapshot=free_snapshot).utility_score == 1
    missing = evaluate_shadow_candidate(ir, "A", candidate, fact_snapshot=absent_snapshot)
    assert missing.utility_score is None and missing.unresolved_mass == 1
    assert feature(missing, "attractions", "budget").evaluation_status == "missing"


def test_reported_admission_without_source_currency_is_unresolved():
    ir = fused(profile(attraction_weight=1, hotel_weight=0,
        criteria={"attribute_match": 0, "rating": 0, "budget": 1,
            "diversity": 0, "compactness": 0}))
    candidate = itinerary("A", price=0)
    raw = {"name": "Place", "lat": 16.0678, "lon": 108.2208,
        "entry_fee_usd": 0, "price": 0, "rating": 4.3, "tags": ["history"]}
    evidence = parser_boundary_evidence("attractions", raw, candidate.days[0].attractions[0],
        "days[0].attractions[0]")
    path = "days[0].attractions[0].price"
    evidence[path] = evidence[path].model_copy(update={"source_currency": None})
    snapshot = extract_candidate_fact_snapshot(ir, "A", candidate, evidence=evidence)
    result = evaluate_shadow_candidate(ir, "A", candidate, fact_snapshot=snapshot)
    assert feature(result, "attractions", "budget").evaluation_status == "missing"
    assert result.utility_score is None


def test_fact_snapshot_stale_identity_and_quality_gate():
    ir = fused(profile(.5, .5))
    candidate = plan("A", 5, 4.3)
    legacy = evaluate_shadow_candidate(ir, "A", candidate,
        quality_policy=HISTORICAL_QUALITY_POLICY)
    conservative = evaluate_shadow_candidate(ir, "A", candidate)
    assert legacy.utility_score is not None
    assert conservative.utility_score is None and conservative.unresolved_mass == 1
    assert conservative.fact_snapshot_id != ir.snapshot_context.snapshot_id
    evidence = {**reported("days[0].attractions[0].rating", 5),
        **reported("days[0].hotel.rating", 4.3)}
    snap = extract_candidate_fact_snapshot(ir, "A", candidate,
        candidate_revision=7, evidence=evidence)
    assert snap.candidate_revision == 7
    assert CandidateFactSnapshot.model_validate_json(snap.model_dump_json()) == snap
    verified = evaluate_shadow_candidate(ir, "A", candidate, fact_snapshot=snap)
    assert verified.utility_score is not None and verified.evaluated_mass == 1
    assert feature(verified, "accommodation", "rating").fact_quality_statuses == ("provider_reported",)
    changed = candidate.model_copy(update={"days": [candidate.days[0].model_copy(
        update={"hotel": candidate.days[0].hotel.model_copy(update={"rating": 5})})]})
    with pytest.raises(ValueError, match="Stale candidate"):
        evaluate_shadow_candidate(ir, "A", changed, fact_snapshot=snap)
    with pytest.raises(ValueError, match="identity mismatch"):
        evaluate_shadow_candidate(ir, "B", candidate, fact_snapshot=snap)
    other_ir = fused(profile(.8, .2))
    with pytest.raises(ValueError, match="identity mismatch"):
        evaluate_shadow_candidate(other_ir, "A", candidate, fact_snapshot=snap)
    altered = snap.model_dump(mode="json")
    altered["facts"][0]["value"] = ["nature"]
    with pytest.raises(ValidationError, match="snapshot content changed"):
        CandidateFactSnapshot.model_validate(altered)
    newer = extract_candidate_fact_snapshot(ir, "A", changed, candidate_revision=8)
    assert newer.fact_snapshot_id != snap.fact_snapshot_id


def test_flight_hotel_restaurant_mobility_scope_and_conversion():
    ir = fused(profile())
    candidate = plan("A", 4, 4, ("vietnamese",))
    flight = Flight(flight_id=1, origin="Ha Noi", destination="Da Nang",
        departure_time="2026-07-10T08:00", arrival_time="2026-07-10T09:20",
        price=40, airline="A")
    day = candidate.days[0].model_copy(update={"travel_time_min": 90.0,
        "transport_cost": 12.0})
    candidate = candidate.model_copy(update={"flight": flight, "days": [day]})
    evidence = flight_conversion_evidence(raw_vnd=1_000_000,
        usd_to_vnd=25_000, normalized_usd=40, path="flight.price",
        source_reference="serpapi.best_flights[0].price")
    snap = extract_candidate_fact_snapshot(ir, "A", candidate, evidence=evidence)
    facts = snap.by_id()
    assert facts["flight.price"].provenance.source_currency == "VND"
    assert facts["flight.price"].provenance.conversion_rate == 25_000
    assert facts["flight.price"].scope == "flight_leg"
    assert facts["flight.departure_time"].reference_context["timezone"] == "not_stored"
    assert facts["days[0].hotel.price_per_night"].reference_context["room_count"] == "not_stored"
    assert facts["days[0].breakfast.estimated_price"].quality_status == "estimated"
    assert facts["days[0].breakfast.estimated_price"].reference_context["estimation_policy_version"]
    assert facts["days[0].travel_time_min"].scope == "daily_total_route"
    assert facts["days[0].transport_cost"].quality_status == "estimated"
    with pytest.raises(ValueError, match="does not match"):
        flight_conversion_evidence(raw_vnd=1_000_000,
            usd_to_vnd=20_000, normalized_usd=40, path="flight.price",
            source_reference="serpapi.best_flights[0].price")


def test_rating_normalization_policy_can_reverse_order_without_changing_facts():
    ir = fused(profile(.5, .5))
    a, b = plan("A", 5, 1), plan("B", 3, 4)
    evidence_a = {**reported("days[0].attractions[0].rating", 5),
        **reported("days[0].hotel.rating", 1)}
    evidence_b = {**reported("days[0].attractions[0].rating", 3),
        **reported("days[0].hotel.rating", 4)}
    snaps = {"A": extract_candidate_fact_snapshot(ir, "A", a, evidence=evidence_a),
        "B": extract_candidate_fact_snapshot(ir, "B", b, evidence=evidence_b)}
    historical = compare_shadow_candidates(ir, [("A", a), ("B", b)], fact_snapshots=snaps)
    common = compare_shadow_candidates(ir, [("A", a), ("B", b)],
        fact_snapshots=snaps, normalization_policy=COMMON_RATING_POLICY)
    assert historical.partial_scores["A"] == pytest.approx(.5)
    assert historical.partial_scores["B"] == pytest.approx(.375)
    assert historical.bound_dominance == "A"
    assert common.partial_scores["A"] == pytest.approx(.5)
    assert common.partial_scores["B"] == pytest.approx(.625)
    assert common.bound_dominance == "B"
    assert a.days[0].attractions[0].rating == 5


def test_mixed_known_unknown_rating_origin_keeps_mass_unresolved():
    ir = fused(profile(.5, .5))
    candidate = plan("A", 5, 4.3)
    known = reported("days[0].attractions[0].rating", 5)
    snapshot = extract_candidate_fact_snapshot(ir, "A", candidate, evidence=known)
    result = evaluate_shadow_candidate(ir, "A", candidate, fact_snapshot=snapshot)
    assert result.evaluated_mass == pytest.approx(.5)
    assert result.unresolved_mass == pytest.approx(.5)
    assert result.lower_bound == pytest.approx(.5)
    assert result.upper_bound == pytest.approx(1)
    assert feature(result, "accommodation", "rating").fact_quality_statuses == ("unknown_origin",)


def test_candidate_set_eligibility_is_global_and_order_independent():
    ir = fused(profile(.5, .5))
    a, b = plan("A", 5, 1), plan("B", 3, 5)
    complete = assess_shadow_candidate_set(ir, [("A", a), ("B", b)],
        quality_policy=HISTORICAL_QUALITY_POLICY)
    assert complete.status == "unresolved_comparison"  # Both complete utilities tie at .5.
    stronger = plan("A", 5, 5)
    complete = assess_shadow_candidate_set(ir, [("A", stronger), ("B", b)],
        quality_policy=HISTORICAL_QUALITY_POLICY)
    reverse = assess_shadow_candidate_set(ir, [("B", b), ("A", stronger)],
        quality_policy=HISTORICAL_QUALITY_POLICY)
    assert complete == reverse
    assert complete.status == "complete_comparable" and complete.winner_id == "A"
    dominance_ir = fused(profile(.9, .1))
    low = itinerary("B", rating=1)
    high = itinerary("A", rating=5)
    dominance = assess_shadow_candidate_set(dominance_ir, [("A", high), ("B", low)],
        quality_policy=HISTORICAL_QUALITY_POLICY)
    assert dominance.status == "strict_interval_dominance" and dominance.winner_id == "A"
    overlap = assess_shadow_candidate_set(ir, [("A", high), ("B", itinerary("B", rating=3))],
        quality_policy=HISTORICAL_QUALITY_POLICY)
    assert overlap.status == "partial_common_support" and overlap.winner_id is None
    unknown = assess_shadow_candidate_set(ir, [("A", a), ("B", b)])
    assert unknown.status == "incompatible_fact_quality" and unknown.winner_id is None
    bad_scope = assess_shadow_candidate_set(ir, [("A", a), ("B", b)],
        fact_contexts={"B": {"price_currency": "VND"}})
    assert bad_scope.status == "invalid_comparison_context"
    unsupported = assess_shadow_candidate_set(ir, [("A", a), ("B", b)],
        normalization_policy="unknown")
    assert unsupported.status == "unsupported_feature_policy"


def provenance_coverage_benchmark():
    """Small controlled evidence-rich extension of the 12 legacy fixtures."""
    rating_ir = fused(profile(.5, .5))
    rating_plan = plan("A", 5, 4.3)
    both = {**reported("days[0].attractions[0].rating", 5),
        **reported("days[0].hotel.rating", 4.3)}
    imputed = {**reported("days[0].attractions[0].rating", 5),
        "days[0].hotel.rating": FactEvidence(quality_status="default_imputed",
            source_type="hotel_parser", source_reference="raw.rating")}
    budget_ir = fused(profile(attraction_weight=1, hotel_weight=0,
        criteria={"attribute_match": 0, "rating": 0, "budget": 1,
            "diversity": 0, "compactness": 0}))
    free = itinerary("A", price=0)
    dining_ir = fused(profile(attraction_weight=0, hotel_weight=0,
        restaurant_weight=1, criteria={"attribute_match": 0, "rating": 0,
            "budget": 0, "diversity": 1, "compactness": 0}))
    dining = plan("A", 4, 4, ("vietnamese", "japanese"))
    cuisines = {f"days[0].{meal}.cuisine": FactEvidence(
        quality_status="provider_reported", source_type="restaurant_response",
        source_reference="raw.cuisine", source_value=value)
        for meal, value in (("breakfast", "vietnamese"), ("lunch", "japanese"))}
    cases = [
        ("both_reported", rating_ir, rating_plan, both),
        ("one_imputed", rating_ir, rating_plan, imputed),
        ("both_unknown", rating_ir, rating_plan, {}),
        ("free_reported", budget_ir, free,
            {"days[0].attractions[0].price": FactEvidence(quality_status="provider_reported",
                source_type="attraction_response", source_reference="raw.entry_fee_usd",
                source_value=0, source_currency="USD")}),
        ("free_defaulted", budget_ir, free,
            {"days[0].attractions[0].price": FactEvidence(quality_status="default_imputed",
                source_type="attraction_parser", source_reference="raw.entry_fee_usd")}),
        ("cuisines_reported", dining_ir, dining, cuisines),
    ]
    rows = []
    for name, ir, candidate, evidence in cases:
        snapshot = extract_candidate_fact_snapshot(ir, "A", candidate, evidence=evidence)
        historical = evaluate_shadow_candidate(ir, "A", candidate,
            fact_snapshot=snapshot, quality_policy=HISTORICAL_QUALITY_POLICY)
        conservative = evaluate_shadow_candidate(ir, "A", candidate,
            fact_snapshot=snapshot)
        rows.append({"case": name, "historical_mass": historical.evaluated_mass,
            "conservative_mass": conservative.evaluated_mass,
            "complete": conservative.utility_score is not None,
            "interval_width": conservative.upper_bound-conservative.lower_bound,
            "unresolved_by_category": {category: ir.effective_category_weights[category]
                - sum(ir.effective_category_weights[category]
                    * ir.effective_criterion_weights.get(category, {}).get(feature.criterion, 0)
                    for feature in conservative.features if feature.category == category
                    and feature.evaluation_status == "available")
                for category in ir.effective_category_weights}})
    masses = [row["conservative_mass"] for row in rows]
    return {"rows": rows, "count": len(rows), "mean": mean(masses),
        "median": median(masses), "minimum": min(masses), "maximum": max(masses),
        "complete_rate": sum(row["complete"] for row in rows)/len(rows),
        "mean_interval_width": mean(row["interval_width"] for row in rows)}


def test_historical_parity_and_conservative_coverage_are_separate():
    historical = coverage_benchmark()
    conservative = coverage_benchmark("conservative_fact_quality/1.0")
    assert historical["count"] == conservative["count"] == 12
    assert historical["current_mean"] == pytest.approx(.7458333333333333)
    assert conservative["current_mean"] == 0
    assert conservative["complete_rate"] == 0
    evidenced = provenance_coverage_benchmark()
    assert evidenced["count"] == 6
    assert [row["conservative_mass"] for row in evidenced["rows"]] == pytest.approx(
        [1, .5, 0, 1, 0, 1])
    assert evidenced["complete_rate"] == pytest.approx(.5)

from __future__ import annotations

from copy import deepcopy
import json
import random
from decimal import Decimal

import pytest

from app.disc_fusion.core.astor_handoff import prepare_astor_input
from app.disc_fusion.core.fusion_numeric import _empty
from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion
from app.disc_fusion.core.simulator import generate_simulated_users
from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR, FusionValidationError

USER = generate_simulated_users(5, 42)[0]


def r(id, op, value, *, target="total_cost", unit="VND", modality="must", **extra):
    return {"id": id, "target": target, "operator": op, "value": value, "unit": unit,
            "modality": modality, "source": "explicit_request", "scope": "current_trip", **extra}


def fuse(requirements, context=None, config=None, profile=USER):
    request = {"request_id": "hardening", "user_id": USER.user_id,
        "trip_context": {"destination": "Da Nang", **(context or {})}, "requirements": requirements}
    return PreferenceConstraintFusion(config).fuse(profile, request)


def test_numeric_contradictions_and_intervals():
    bad = fuse([r("a", "lte", 8_000_000), r("b", "gte", 10_000_000)])
    assert any(x["status"] == "numeric_mandatory_contradiction" for x in bad.conflict_report["unresolved"])
    assert prepare_astor_input(bad).readiness_status == "requires_clarification"
    good = fuse([r("a", "lte", 8_000_000), r("b", "lte", 6_000_000)])
    assert not good.conflict_report["unresolved"]
    assert good.conflict_report["effective_numeric_intervals"][0]["effective_interval"]["upper"] == "6000000"
    assert not fuse([r("a", "lte", 20, target="travel_distance", unit="km"), r("b", "gte", 20, target="travel_distance", unit="km")]).conflict_report["unresolved"]
    assert fuse([r("a", "lt", 20, target="travel_distance", unit="km"), r("b", "gte", 20, target="travel_distance", unit="km")]).conflict_report["unresolved"]
    assert fuse([r("a", "eq", 20, target="travel_distance", unit="km"), r("b", "neq", 20, target="travel_distance", unit="km")]).conflict_report["unresolved"]
    assert fuse([r("a", "eq", 20, target="travel_distance", unit="km"), r("b", "eq", 20, target="travel_distance", unit="km", modality="must_not")]).conflict_report["unresolved"]
    assert fuse([r("a", "eq", 10), r("b", "eq", 11)]).conflict_report["unresolved"]
    assert not fuse([r("a", "gte", 5, target="daily_travel_distance", unit="km", temporal_scope="day_1"), r("b", "lte", 20, target="daily_travel_distance", unit="km", temporal_scope="day_1")]).conflict_report["unresolved"]
    assert not fuse([r("a", "gte", -5, target="elevation_change", unit="m"), r("b", "lte", -1, target="elevation_change", unit="m")]).conflict_report["unresolved"]


def test_scope_entity_category_separation():
    variants = [
        [r("a", "gte", 10, target="daily_cost", period="per_day"), r("b", "lte", 5, period="per_trip")],
        [r("a", "gte", 10, target="travel_distance", unit="km", temporal_scope="day_1"), r("b", "lte", 5, target="travel_distance", unit="km", temporal_scope="day_2")],
        [r("a", "gte", 10, target="travel_distance", unit="km", category="attractions"), r("b", "lte", 5, target="travel_distance", unit="km", category="local_mobility")],
        [r("a", "gte", "4.5", target="hotel_rating", unit=None, rating_scale="0-5", entity_reference="hotel_a"), r("b", "lte", "4.0", target="hotel_rating", unit=None, rating_scale="0-5", entity_reference="hotel_b")],
    ]
    for pair in variants:
        assert not fuse(pair).conflict_report["unresolved"]
    same = fuse([r("a", "gte", "4.5", target="hotel_rating", unit=None, rating_scale="0-5", entity_reference="hotel_a"), r("b", "lte", "4.0", target="hotel_rating", unit=None, rating_scale="0-5", entity_reference="hotel_a")])
    assert same.conflict_report["unresolved"]


def test_mandatory_soft_and_multiple_contributors():
    result = fuse([r("a", "lte", 8), r("b", "gte", 10, modality="prefer")])
    assert not result.conflict_report["unresolved"]
    assert any(x["status"] == "mandatory_soft_conflict" for x in result.conflict_report["potential_tradeoffs"])
    result = fuse([r("a", "gte", 5), r("b", "lte", 8), r("c", "gte", 10)])
    assert set(result.conflict_report["unresolved"][0]["requirements"]) == {"a", "b", "c"}


def test_units_and_budget_scope():
    per_person = fuse([], {"party_size": 3, "budget": {"amount": 8_000_000, "currency": "VND", "scope": "per_person"}})
    candidate = next(c for c in per_person.constraint_candidates if c["constraint_id"] == "CTX_BUDGET")
    assert candidate["original_value"] == 8_000_000
    assert candidate["normalized_value"] == "24000000"
    assert candidate["original_measurement_scope"] == "per_person"
    assert candidate["normalized_measurement_scope"] == "per_group"
    group = fuse([], {"party_size": 3, "budget": {"amount": 8_000_000, "currency": "VND", "scope": "per_group"}})
    assert next(c for c in group.constraint_candidates if c["constraint_id"] == "CTX_BUDGET")["normalized_value"] == "8000000"
    missing = fuse([], {"budget": {"amount": 8_000_000, "currency": "VND", "scope": "per_person"}})
    assert next(c for c in missing.constraint_candidates if c["constraint_id"] == "CTX_BUDGET")["normalization_status"] == "unresolved_party_size"
    assert prepare_astor_input(missing).readiness_status == "requires_clarification"
    distance = fuse([r("a", "lte", 2000, target="travel_distance", unit="m"), r("b", "gte", 2, target="travel_distance", unit="km")])
    assert not distance.conflict_report["unresolved"]
    assert distance.constraint_candidates[0]["normalized_value"] == "2.000"
    duration = fuse([r("a", "lte", 120, target="duration", unit="minutes")])
    assert duration.constraint_candidates[0]["normalized_value"] == "7200"
    assert duration.constraint_candidates[0]["normalized_unit"] == "seconds"


def test_currency_and_invalid_measurements():
    usd = fuse([], {"budget": {"amount": 100, "currency": "USD", "scope": "per_group"}})
    assert usd.constraint_candidates[0]["normalization_status"] == "unresolved_currency_conversion"
    converted = fuse([], {"budget": {"amount": 100, "currency": "USD", "scope": "per_group"}},
        {"exchange_rates": {"USD": {"rate": "25000", "source": "fixture_rate"}}})
    assert converted.constraint_candidates[0]["normalized_value"] == "2500000"
    assert converted.constraint_candidates[0]["normalization_evidence"][0]["source"] == "fixture_rate"
    for bad in [r("x", "lte", 30, target="travel_distance", unit="minutes"), r("x", "lte", -1), r("x", "lte", "1.5", target="attraction_count", unit="count")]:
        with pytest.raises(FusionValidationError):
            fuse([bad])
    with pytest.raises(FusionValidationError):
        fuse([r("x", "approximately", 5)])
    with pytest.raises(FusionValidationError):
        fuse([], {"party_size": 0})
    with pytest.raises(FusionValidationError):
        fuse([], {"budget": {"amount": -1, "currency": "VND"}})
    zero = fuse([], {"budget": {"amount": 0, "currency": "VND"}})
    assert zero.constraint_candidates[0]["original_value"] == 0


def test_context_budget_compares_only_matching_scope_and_period():
    conflicting = fuse([r("minimum", "gte", 10_000_000, measurement_scope="per_group", period="per_trip")],
        {"party_size": 2, "budget": {"amount": 8_000_000, "currency": "VND", "scope": "per_group", "period": "per_trip"}})
    assert any(x["status"] == "numeric_mandatory_contradiction" for x in conflicting.conflict_report["unresolved"])
    distinct = fuse([r("minimum", "gte", 10_000_000, measurement_scope="per_group", period="per_day")],
        {"party_size": 2, "budget": {"amount": 8_000_000, "currency": "VND", "scope": "per_group", "period": "per_trip"}})
    assert not distinct.conflict_report["unresolved"]


def test_rating_scale_mismatch_and_precise_decimal_money():
    mismatch = fuse([r("a", "gte", "4.5", target="hotel_rating", unit=None, rating_scale="0-5", entity_reference="h"),
        r("b", "lte", "4.0", target="hotel_rating", unit=None, rating_scale="0-10", entity_reference="h")])
    assert not mismatch.conflict_report["unresolved"]
    with pytest.raises(FusionValidationError):
        fuse([r("bad", "gte", "6", target="hotel_rating", unit=None, rating_scale="0-5", entity_reference="h")])
    with pytest.raises(FusionValidationError):
        fuse([r("vnd", "lte", "10.5")])
    exact = fuse([r("usd", "lte", "10.25", unit="USD")], config={"exchange_rates": {"USD": {"rate": "25000", "source": "fixture"}}})
    assert exact.constraint_candidates[0]["normalized_value"] == "256250.00"


def test_ir_rejects_structural_corruption():
    result = fuse([r("a", "lte", 8)])
    for mutate in [
        lambda d: d.update(schema_version="99"),
        lambda d: d["constraint_candidates"][0].update(modality_evidence="strong_soft"),
        lambda d: d["category_applicability"].update(flights="unknown"),
        lambda d: d["constraint_candidates"].append(deepcopy(d["constraint_candidates"][0])),
        lambda d: d["effective_category_weights"].update(flights=float("nan")),
    ]:
        damaged = result.to_dict()
        mutate(damaged)
        assert prepare_astor_input(damaged).readiness_status == "invalid_ir"


def test_seeded_fusion_properties():
    rng = random.Random(20261130)
    engine = PreferenceConstraintFusion()
    for _ in range(100):
        lower, upper = sorted((rng.randint(0, 1000), rng.randint(0, 1000)))
        requirements = [r("lower", "gte", lower), r("upper", "lte", upper)]
        before = deepcopy(requirements)
        result = fuse(requirements)
        assert not result.conflict_report["unresolved"]
        assert result.to_dict() == fuse(requirements).to_dict()
        assert requirements == before
        assert all(c["modality_evidence"] == "must" for c in result.constraint_candidates if c["constraint_id"] in {"lower", "upper"})


def test_seeded_weight_projection_properties():
    rng = random.Random(1129)
    categories = list(USER.initial_state.category_weights)
    for _ in range(100):
        raw = [rng.randint(1, 1000) for _ in categories]
        total = sum(raw)
        vector = {c: x / total for c, x in zip(categories, raw)}
        profile = USER.model_dump(mode="json")
        profile["initial_state"]["category_weights"] = vector
        excluded = rng.choice(categories)
        result = fuse([], {"excluded_categories": [excluded]}, profile=profile)
        assert result.initial_category_weights[excluded] == vector[excluded]
        assert result.effective_category_weights[excluded] == 0
        assert abs(sum(result.effective_category_weights.values()) - 1) < 1e-12
        assert all(x >= 0 for x in result.effective_category_weights.values())


def test_hierarchical_criteria_and_isolation():
    basic = fuse([])
    assert basic.global_criterion_weights == USER.initial_state.criterion_weights
    assert basic.criterion_resolution["attractions"] == "inherited_global"
    assert basic.criterion_resolution["flights"] == "projected_global"
    assert basic.effective_criterion_weights["flights"]["diversity"] == 0
    assert basic.criterion_binding["flights"]["rating"] == "unavailable"
    profile = USER.model_dump(mode="json")
    profile["initial_state"]["category_criterion_weights"] = {"flights": {"affordability": 0.7, "duration": 0.2, "schedule": 0.1}}
    original = deepcopy(profile)
    native = fuse([], profile=profile)
    assert native.criterion_resolution["flights"] == "native"
    assert native.effective_criterion_weights["flights"]["affordability"] == 0.7
    override = fuse([], config={"category_criterion_overrides": {"flights": {"affordability": 0.5, "duration": 0.5}}, "adjustment_source": "explicit_request", "adjustment_reason": "test"}, profile=profile)
    assert override.criterion_resolution["flights"] == "explicit_override"
    assert override.effective_criterion_weights["flights"]["affordability"] == 0.5
    assert profile == original
    assert fuse([], profile=profile).to_dict() == native.to_dict()
    missing = deepcopy(profile)
    del missing["initial_state"]["criterion_weights"]
    del missing["initial_state"]["category_criterion_weights"]
    assert fuse([], profile=missing).effective_criterion_weights == {}


def test_ir_roundtrip_legacy_and_handoff_validation():
    result = fuse([r("poi", "contains", "Cham Museum", target="visit", unit=None, category="attractions")])
    restored = FusedPreferenceConstraintIR.from_json(result.to_json())
    assert restored == result
    legacy = result.to_dict()
    legacy["schema_version"] = "1.0"
    legacy.pop("global_criterion_weights")
    legacy.pop("criterion_resolution")
    assert FusedPreferenceConstraintIR.model_validate(legacy).schema_version == "1.2"
    assert prepare_astor_input(result).readiness_status == "ready_with_pending_data_binding"
    damaged = result.to_dict()
    damaged["constraint_candidates"][0]["evidence_references"] = ["requirement:absent"]
    assert prepare_astor_input(damaged).readiness_status == "invalid_ir"
    damaged = result.to_dict()
    damaged["schema_version"] = "9.0"
    assert prepare_astor_input(damaged).readiness_status == "invalid_ir"
    damaged = result.to_dict()
    damaged["constraint_candidates"][0]["modality_evidence"] = "invalid"
    assert prepare_astor_input(damaged).readiness_status == "invalid_ir"
    damaged = result.to_dict()
    duplicate = deepcopy(damaged["effective_preferences"][0])
    duplicate["id"] = "P_DUPLICATE"
    damaged["effective_preferences"].append(duplicate)
    assert prepare_astor_input(damaged).readiness_status == "invalid_ir"
    assert prepare_astor_input("not json").readiness_status == "invalid_ir"


def test_seeded_interval_properties():
    rng = random.Random(20261129)
    for _ in range(250):
        a, b = rng.randint(-100, 100), rng.randint(-100, 100)
        interval = [("gte", Decimal(a)), ("lte", Decimal(b))]
        contradiction, effective = _empty(interval)
        assert contradiction == (a > b)
        assert _empty(list(reversed(interval)))[0] == contradiction
        if a <= b:
            tighter = min(b, rng.randint(a, b))
            assert _empty(interval + [("lte", Decimal(tighter))])[1]["upper"] == str(tighter)
            assert _empty(interval + [("lte", Decimal(b))])[1] == effective
        assert _empty([("gt", Decimal(a)), ("lte", Decimal(a))])[0]

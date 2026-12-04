from __future__ import annotations

from copy import deepcopy
import json
import math

import pytest

from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion
from app.disc_fusion.core.simulator import generate_simulated_users
from app.disc_fusion.models.fusion import FusionValidationError, FusedPreferenceConstraintIR
from tests.disc_fusion.examples.mock_request_provider import mock_da_nang_request


USERS = generate_simulated_users(5, seed=42)


def request(user, requirements=None, **context):
    return {"request_id": "trip", "user_id": user.user_id,
            "trip_context": {"destination": "Da Nang", "duration_days": 3, "duration_nights": 2, **context},
            "requirements": requirements or []}


def requirement(id, target, modality, **extra):
    return {"id": id, "target": target, "modality": modality, "source": "explicit_request", "scope": "current_trip", **extra}


def test_identity_and_five_real_simulated_users():
    for user in USERS:
        result = PreferenceConstraintFusion().fuse(user, request(user, [requirement("R1", "visit", "must", category="attractions", operator="contains", value="Cham Museum")]))
        assert result.effective_category_weights == user.initial_state.category_weights
        assert result.constraint_candidates[0]["modality_evidence"] == "must"
        assert result.effective_preferences
        assert FusedPreferenceConstraintIR.from_json(result.to_json()).to_dict() == result.to_dict()


def test_specialized_normal_and_distinct_specialties():
    a, b, c = USERS[:3]
    results = [PreferenceConstraintFusion().fuse(u, request(u)) for u in (a, b, c)]
    assert results[0].initial_category_weights == results[1].initial_category_weights == results[2].initial_category_weights
    assert results[0].effective_criterion_weights != results[1].effective_criterion_weights
    assert results[0].effective_preferences != results[2].effective_preferences
    assert any(p["effective_value"] == "specialized" for p in results[0].effective_preferences)
    assert any(p["effective_value"] == 25 for p in results[0].effective_preferences)


def test_trip_override_does_not_change_weight_or_profile():
    profile = USERS[0].model_dump()
    profile["initial_state"]["semantic_preferences"] = {"preferred_food_attributes": ["premium"]}
    before = deepcopy(profile)
    trip = request(USERS[0], [requirement("R1", "dining_style", "prefer", category="restaurants", value="inexpensive_local")])
    result = PreferenceConstraintFusion().fuse(profile, trip)
    assert result.effective_category_weights == profile["initial_state"]["category_weights"]
    assert profile == before
    assert any(p["effective_value"] == "premium" and p["status"] == "overridden" for p in result.effective_preferences)
    assert any(p["effective_value"] == "inexpensive_local" and p["status"] == "active" for p in result.effective_preferences)


def test_mandatory_budget_and_no_flights():
    user = USERS[0]
    trip = request(user, [requirement("B", "total_cost", "must", operator="lte", value=8000000, unit="VND")], flight_based=False)
    result = PreferenceConstraintFusion().fuse(user, trip)
    assert result.category_applicability["flights"] == "not_applicable"
    assert result.effective_category_weights["flights"] == 0
    assert math.isclose(sum(result.effective_category_weights.values()), 1)
    assert result.initial_category_weights["flights"] > 0
    assert any(c["target"] == "total_cost" and c["modality_evidence"] == "must" for c in result.constraint_candidates)
    assert any(c["target"] == "category_use" for c in result.constraint_candidates)


def test_mandatory_contradiction_and_soft_tradeoff():
    user = USERS[0]
    reqs = [requirement("A", "visit", "must", category="attractions", value="Cham Museum", operator="contains"),
            requirement("B", "visit", "must_not", category="attractions", value="Cham Museum", operator="contains"),
            requirement("C", "cultural_match", "should", category="attractions", direction="maximize"),
            requirement("D", "travel_distance", "should", category="local_mobility", direction="minimize")]
    result = PreferenceConstraintFusion().fuse(user, request(user, reqs))
    assert result.formalization_status == "blocked_semantic_conflict"
    assert result.conflict_report["unresolved"][0]["status"] == "semantic_contradiction"
    assert result.conflict_report["potential_tradeoffs"]
    assert len(result.constraint_candidates) >= 4


def test_invalid_and_incomplete_inputs():
    user = USERS[0].model_dump()
    for bad in (-1, float("nan"), float("inf")):
        profile = deepcopy(user)
        profile["initial_state"]["category_weights"]["flights"] = bad
        with pytest.raises(FusionValidationError):
            PreferenceConstraintFusion().fuse(profile, request(USERS[0]))
    profile = deepcopy(user)
    del profile["initial_state"]["criterion_weights"]
    result = PreferenceConstraintFusion().fuse(profile, request(USERS[0]))
    assert result.profile_evidence["criterion_availability"] == "unavailable"
    assert result.effective_criterion_weights == {}
    for context in ({"excluded_categories": ["x"]}, {"excluded_categories": list(user["initial_state"]["category_weights"] )}, {"budget": {"amount": -1, "currency": "VND"}}):
        with pytest.raises(FusionValidationError):
            PreferenceConstraintFusion().fuse(user, request(USERS[0], **context))
    with pytest.raises(FusionValidationError):
        PreferenceConstraintFusion().fuse(user, request(USERS[0], [requirement("A", "x", "weird", value="x")]))
    with pytest.raises(FusionValidationError):
        PreferenceConstraintFusion().fuse(user, request(USERS[0], [requirement("A", "x", "prefer", value="x"), requirement("A", "y", "prefer", value="y")]))


def test_repeated_trips_and_multiplier():
    user = USERS[0]
    before = user.model_dump_json()
    engine = PreferenceConstraintFusion({"category_strategy": "multiplicative", "category_multipliers": {"attractions": 2}, "criterion_multipliers": {"attractions": {"diversity": 2}}, "adjustment_source": "explicit_request", "adjustment_reason": "Trip experiment"})
    a = engine.fuse(user, request(user))
    b = engine.fuse(user, request(user, flight_based=False))
    assert a.to_json() == engine.fuse(user, request(user)).to_json()
    assert a.effective_category_weights != b.effective_category_weights
    assert user.model_dump_json() == before
    assert math.isclose(sum(a.effective_criterion_weights["attractions"].values()), 1)


def test_v2_profile_and_day_trip():
    legacy = USERS[0].model_dump(mode="json")
    state = legacy["initial_state"]
    v2 = {"user_id": legacy["user_id"], "initial_state": {
        "category_weights": state["category_weights"], "criterion_weights": state["criterion_weights"],
        "semantic_preferences": {"preferred_attraction_themes": ["history"], "liked_attributes": ["museum"]},
        "activity_preferences": state["activity_preferences"], "disc_profile": legacy["disc_profile"]},
        "provenance": {"category_source": "prompt_quiz_fusion"}, "future_field": "retained"}
    result = PreferenceConstraintFusion().fuse(v2, request(USERS[0], duration_nights=0))
    assert result.category_applicability["accommodation"] == "not_applicable"
    assert result.initial_category_weights["accommodation"] > 0
    assert result.profile_evidence["unknown_fields"]["future_field"] == "retained"
    assert result.profile_evidence["provenance"]["category_source"] == "prompt_quiz_fusion"


def test_mandatory_excluded_category_and_preference_polarity():
    user = USERS[0].model_dump(mode="json")
    user["initial_state"]["liked_attributes"].append("museum")
    user["initial_state"]["disliked_attributes"].append("museum")
    result = PreferenceConstraintFusion().fuse(user, request(USERS[0], [
        requirement("F", "flight", "must", category="flights", value="direct")], flight_based=False))
    assert result.conflict_report["requires_clarification"]
    assert any(c["status"] == "requires_clarification" for c in result.conflict_report["unresolved"])
    assert any(c["target"] == "flight" and c["modality_evidence"] == "must" for c in result.constraint_candidates)


def test_user_mismatch_and_unknown_criterion_override():
    user = USERS[0]
    trip = request(user)
    trip["user_id"] = "someone_else"
    with pytest.raises(FusionValidationError) as error:
        PreferenceConstraintFusion().fuse(user, trip)
    assert error.value.detail["code"] == "user_mismatch"
    with pytest.raises(FusionValidationError) as error:
        PreferenceConstraintFusion({"criterion_multipliers": {"attractions": {"unknown": 2}},
            "adjustment_source": "explicit_request", "adjustment_reason": "test"}).fuse(user, request(user))
    assert error.value.detail["code"] == "unknown_criterion"


def test_cultural_evidence_merges_without_duplicate_objective():
    profile = USERS[0].model_dump(mode="json")
    profile["initial_state"]["liked_attributes"].append("culture")
    result = PreferenceConstraintFusion().fuse(profile, request(USERS[0], [
        requirement("culture", "cultural_match", "should", category="attractions", direction="maximize")]))
    matched = [p for p in result.effective_preferences if p["target"] == "cultural_match"]
    assert len(matched) == 1
    assert matched[0]["decision"] == "merged"
    assert len(matched[0]["evidence_references"]) >= 2


def test_mock_request_complete_contract():
    user = USERS[0]
    result = PreferenceConstraintFusion().fuse(user, mock_da_nang_request(user.user_id))
    assert len([c for c in result.constraint_candidates if c["constraint_id"].startswith("R")]) == 6
    assert {c["constraint_id"] for c in result.constraint_candidates if c["modality_evidence"] == "must"} == {"R01", "R02", "CTX_BUDGET"}
    assert result.conflict_report["potential_tradeoffs"]


def test_optional_beach_does_not_erase_other_attraction_themes():
    user = USERS[0]
    result = PreferenceConstraintFusion().fuse(user, request(user, [
        requirement("beach", "visit_type", "optional", category="attractions", value="beach")]))
    assert any(p["effective_value"] == "history" and p["status"] == "active" for p in result.effective_preferences)
    assert any(p["effective_value"] == "beach" and p["status"] == "active" for p in result.effective_preferences)


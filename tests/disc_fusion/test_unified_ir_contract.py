"""Request-level IR 1.2 contract; no provider or candidate retrieval is used."""
from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.disc_fusion.core.astor_handoff import prepare_astor_input
from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion
from app.disc_fusion.integration import profile_for_fusion
from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR, FusionValidationError
from app.disc_fusion.models.schemas import CATEGORY_ORDER, CRITERION_ORDER
from app.schemas.travel import PreferenceProfile


INITIAL = {
    "accommodation": 0.15, "restaurants": 0.10, "flights": 0.20,
    "attractions": 0.40, "local_mobility": 0.15,
}
CRITERIA = dict.fromkeys(CRITERION_ORDER, 0.2)


def profile():
    return {"user_id": "7", "initial_state": {
        "category_weights": dict(INITIAL), "criterion_weights": dict(CRITERIA),
        "liked_attributes": ["history"]},
        "metadata": {"source": "disc_travel_onboarding"}}


def request(**overrides):
    return {"user_id": "7", "request_id": "request-1", "trip_context": {},
            "requirements": [], **overrides}


def fuse(*, user=None, **request_overrides):
    return PreferenceConstraintFusion().fuse(user or profile(), request(**request_overrides))


def test_reference_normalization_and_profile_immutability():
    source = profile()
    original = deepcopy(source)
    ir = fuse(user=source, trip_context={"excluded_categories": ["flights"]})
    assert ir.schema_version == "1.2"
    assert ir.initial_category_weights == INITIAL
    assert ir.effective_category_weights == pytest.approx({
        "accommodation": 0.1875, "restaurants": 0.125, "flights": 0.0,
        "attractions": 0.5, "local_mobility": 0.1875,
    })
    assert ir.category_exclusion_reasons == {"flights": "explicit_trip_exclusion"}
    assert ir.normalization_metadata.applicable_categories == [c for c in CATEGORY_ORDER if c != "flights"]
    assert ir.normalization_metadata.denominator == pytest.approx(0.8)
    assert ir.normalization_metadata.tolerance == 1e-6
    assert ir.weight_provenance.initial_category.source_type == "disc_onboarding"
    assert ir.weight_provenance.effective_category.source_reference == "initial_category_weights"
    assert ir.weight_provenance.initial_category.confidence is None
    assert ir.priority_policy.ordered_tiers == []
    assert not any(c["modality_evidence"] == "must" for c in ir.constraint_candidates)
    assert source == original
    assert fuse(user=source, trip_context={"excluded_categories": ["flights"]}).to_dict() == ir.to_dict()


@pytest.mark.parametrize("excluded", [[], ["flights", "restaurants"],
    [c for c in CATEGORY_ORDER if c != "flights"]])
def test_applicability_cases(excluded):
    ir = fuse(trip_context={"excluded_categories": excluded})
    assert sum(ir.effective_category_weights.values()) == pytest.approx(1)
    assert all(ir.effective_category_weights[c] == 0 for c in excluded)
    assert all(ir.category_exclusion_reasons[c] for c in excluded)


def test_zero_denominator_and_no_applicable_category():
    user = profile()
    user["initial_state"]["category_weights"] = {c: float(c == "flights") for c in CATEGORY_ORDER}
    with pytest.raises(FusionValidationError) as zero:
        fuse(user=user, trip_context={"excluded_categories": ["flights"]})
    assert zero.value.detail["code"] == "zero_denominator"
    with pytest.raises(FusionValidationError) as none:
        fuse(trip_context={"excluded_categories": CATEGORY_ORDER})
    assert none.value.detail["code"] == "zero_denominator"


def test_configured_normalization_tolerance_is_enforced():
    user = profile()
    user["initial_state"]["category_weights"]["attractions"] += 0.000005
    fusion = PreferenceConstraintFusion({"normalization_tolerance": 1e-5})
    ir = fusion.fuse(user, request())
    assert ir.normalization_metadata.tolerance == 1e-5
    assert abs(sum(ir.effective_category_weights.values()) - 1) < 1e-5
    user["initial_state"]["category_weights"]["attractions"] += 0.00002
    with pytest.raises(FusionValidationError) as invalid:
        fusion.fuse(user, request())
    assert invalid.value.detail["code"] == "invalid_normalization"


@pytest.mark.parametrize("bad", [-0.1, float("nan"), float("inf"), True])
def test_invalid_category_weight_values(bad):
    user = profile()
    user["initial_state"]["category_weights"]["flights"] = bad
    with pytest.raises(FusionValidationError):
        fuse(user=user)


def test_unknown_category_and_missing_metadata_rejected():
    user = profile()
    user["initial_state"]["category_weights"]["unknown"] = 0
    with pytest.raises(FusionValidationError):
        fuse(user=user)
    data = fuse().to_dict()
    data.pop("normalization_metadata")
    with pytest.raises(ValidationError):
        FusedPreferenceConstraintIR.model_validate(data)
    data = fuse().to_dict()
    data["schema_version"] = "99"
    with pytest.raises(ValidationError):
        FusedPreferenceConstraintIR.model_validate(data)


def test_criterion_binding_capability_is_not_candidate_data():
    ir = fuse()
    assert ir.global_criterion_weights == CRITERIA
    assert ir.effective_criterion_weights["attractions"] == CRITERIA
    assert ir.criterion_binding["attractions"]["attribute_match"] == "bound"
    assert ir.criterion_binding["attractions"]["rating"] == "bound"
    assert ir.criterion_binding["attractions"]["budget"] == "bound"
    assert ir.criterion_binding["attractions"]["diversity"] == "pending_binding"
    assert ir.criterion_binding["flights"]["rating"] == "unavailable"
    assert ir.candidate_feature_status == "not_evaluated"
    assert ir.criterion_resolution["flights"] == "projected_global"
    assert ir.effective_criterion_weights["flights"]["rating"] > 0
    assert ir.effective_criterion_weights["flights"]["diversity"] == 0
    no_flight = fuse(trip_context={"excluded_categories": ["flights"]})
    assert no_flight.criterion_binding["flights"]["rating"] == "not_applicable"


def test_unknown_legacy_provenance_stays_unknown():
    user = profile()
    user.pop("metadata")
    ir = fuse(user=user)
    assert ir.weight_provenance.initial_category.source_type == "unknown"
    assert ir.weight_provenance.initial_category.confidence is None
    assert FusedPreferenceConstraintIR.from_json(ir.to_json()).weight_provenance == ir.weight_provenance


def test_pts_memory_and_disc_tag_sources_are_distinct():
    user = profile()
    adapted = profile_for_fusion(7, PreferenceProfile(user_id=7, likes=["beach", "history"]), user)
    ir = fuse(user=adapted)
    by_value = {p["effective_value"]: p for p in ir.effective_preferences}
    assert by_value["beach"]["source"] == ["preference_memory"]
    assert set(by_value["history"]["source"]) == {"onboarding_survey", "preference_memory"}
    assert {p["source_type"] for p in by_value["history"]["provenance"]} == {
        "onboarding_survey", "preference_memory"}
    assert user == profile()


def test_legacy_pts_profile_uses_documented_default_without_claiming_disc():
    adapted = profile_for_fusion(7, PreferenceProfile(user_id=7, likes=["beach"]))
    ir = fuse(user=adapted)
    assert ir.weight_provenance.initial_category.source_type == "system_default"
    assert ir.weight_provenance.initial_category.value_origin == "defaulted"
    assert ir.weight_provenance.initial_category.confidence is None
    assert ir.effective_preferences[0]["source"] == ["preference_memory"]


def test_multiplicative_policy_is_recorded_and_checked():
    config = {"category_strategy": "multiplicative", "category_multipliers": {"attractions": 2},
        "adjustment_source": "explicit_request", "adjustment_reason": "fixture"}
    ir = PreferenceConstraintFusion(config).fuse(profile(), request())
    assert ir.normalization_metadata.policy == "multiplicative_then_renormalization"
    assert ir.normalization_metadata.category_multipliers == {"attractions": 2}
    assert ir.effective_category_weights["attractions"] == pytest.approx(0.8 / 1.4)
    damaged = ir.to_dict()
    damaged["effective_category_weights"]["flights"] += damaged["effective_category_weights"]["attractions"] - 0.4
    damaged["effective_category_weights"]["attractions"] = 0.4
    damaged["snapshot_context"]["snapshot_id"] = None
    with pytest.raises(ValidationError, match="normalization policy"):
        FusedPreferenceConstraintIR.model_validate(damaged)


def test_priority_and_overlap_are_structural_only():
    conditions = [{"id": "food", "category": "restaurants", "target": "cuisine",
        "operator": "contains", "value": "seafood", "modality": "prefer",
        "evidence_references": ["text:seafood"]}]
    policy = {"ordered_tiers": [["food"]], "weak_tier": [], "price_first": False,
        "evidence_references": ["text:seafood first"], "status": "explicit"}
    ir = fuse(requirements=conditions, priority_policy=policy)
    handoff = prepare_astor_input(ir)
    assert handoff.priority_policy["ordered_tiers"] == [["food"]]
    assert handoff.snapshot_context["snapshot_id"] == ir.snapshot_context.snapshot_id
    assert any(c["constraint_id"] == "food" and c["modality_evidence"] == "prefer" for c in ir.constraint_candidates)
    assert ir.preference_requirement_overlaps
    assert all("provenance" in c for c in ir.constraint_candidates)
    assert all("provenance" in p for p in ir.effective_preferences)
    bad = deepcopy(policy)
    bad["ordered_tiers"] = [["missing"]]
    with pytest.raises(ValidationError, match="invalid priority"):
        fuse(requirements=conditions, priority_policy=bad)
    bad = deepcopy(policy)
    bad["evidence_references"] = []
    with pytest.raises(ValidationError, match="priority needs evidence"):
        fuse(requirements=conditions, priority_policy=bad)


def test_snapshot_roundtrip_revision_and_mutation_detection():
    ir = fuse(session_id="session-1", revision=0)
    assert ir.snapshot_context.identity_status == "complete"
    assert FusedPreferenceConstraintIR.from_json(ir.to_json()).snapshot_context.snapshot_id == ir.snapshot_context.snapshot_id
    revised = fuse(session_id="session-1", revision=1)
    assert revised.snapshot_context.snapshot_id != ir.snapshot_context.snapshot_id
    view = ir.to_dict()
    view["initial_category_weights"]["flights"] = 0.9
    assert ir.initial_category_weights["flights"] == 0.2
    ir.effective_category_weights["flights"] = 0.3
    with pytest.raises(ValueError, match="snapshot content changed"):
        ir.to_dict()
    assert prepare_astor_input(ir).readiness_status == "invalid_ir"


def test_legacy_11_migration_is_idempotent_and_incomplete():
    old = fuse().to_dict()
    old["schema_version"] = "1.1"
    for key in ("snapshot_context", "normalization_metadata", "category_exclusion_reasons",
                "criterion_binding", "candidate_feature_status", "weight_provenance",
                "priority_policy", "preference_requirement_overlaps"):
        old.pop(key)
    migrated = FusedPreferenceConstraintIR.model_validate(old)
    assert migrated.schema_version == "1.2"
    assert migrated.snapshot_context.identity_status == "legacy_incomplete"
    assert migrated.weight_provenance.initial_category.source_type == "unknown"
    assert FusedPreferenceConstraintIR.model_validate(migrated.to_dict()).to_dict() == migrated.to_dict()

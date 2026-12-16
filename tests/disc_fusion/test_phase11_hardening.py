"""Independent checks for priority authority and snapshot consumption boundaries."""
from copy import deepcopy
from decimal import Decimal
import json

import pytest
from pydantic import ValidationError

from app.disc_fusion.astor_preview import PreparedAstorPreview
from app.disc_fusion.core.astor_english import EnglishAnnotations
from app.disc_fusion.core.astor_handoff import AstorInput, prepare_astor_input
from app.disc_fusion.core.astor_lexicographic import CandidateFacts, rank_completed_plans
from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion
from app.disc_fusion.integration import effective_pts_profile
from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR
from app.disc_fusion.models.schemas import CATEGORY_ORDER, CRITERION_ORDER
from app.disc_fusion.session import create_session, load_session, save_session
from app.schemas.travel import PreferenceProfile


def fixture_ir(*, priority=None):
    profile = {"user_id": "7", "initial_state": {
        "category_weights": {c: 0.2 for c in CATEGORY_ORDER},
        "criterion_weights": dict.fromkeys(CRITERION_ORDER, 0.2),
        "semantic_preferences": {}, "activity_preferences": {}}}
    request = {"request_id": "request-7", "user_id": "7", "trip_context": {},
        "requirements": [{"id": "soft", "category": "attractions", "target": "visit_type",
            "operator": "contains", "value": "museum", "modality": "prefer",
            "evidence_references": ["fixture:museum"]}]}
    if priority is not None:
        request["priority_policy"] = priority
    return PreferenceConstraintFusion().fuse(profile, request)


def preview(handoff, annotations):
    return PreparedAstorPreview(None, annotations, None, None, handoff, 1, Decimal(1))


def test_conflicting_legacy_annotations_cannot_override_ir_policy():
    policy = {"status": "explicit", "ordered_tiers": [["soft"]],
        "evidence_references": ["fixture:priority"]}
    handoff = prepare_astor_input(fixture_ir(priority=policy))
    matching = EnglishAnnotations(higher_soft_tiers=[["soft"]], priority_evidence="fixture:priority")
    assert preview(handoff, matching).ranking_arguments["soft_tiers"] == [["soft"]]
    conflicting = EnglishAnnotations(price_first=True, priority_evidence="fixture:price")
    with pytest.raises(ValueError, match="priority policy conflict"):
        preview(handoff, conflicting).ranking_arguments
    with pytest.raises(ValueError, match="priority policy conflict"):
        preview(handoff, EnglishAnnotations()).ranking_arguments
    wrong_evidence = EnglishAnnotations(higher_soft_tiers=[["soft"]], priority_evidence="fixture:other")
    with pytest.raises(ValueError, match="priority policy conflict"):
        preview(handoff, wrong_evidence).ranking_arguments


def test_direct_astor_ranking_obeys_explicit_ir_priority():
    policy = {"status": "explicit", "ordered_tiers": [["soft"]],
        "evidence_references": ["fixture:priority"]}
    handoff = prepare_astor_input(fixture_ir(priority=policy))
    facts = [CandidateFacts(candidate_id="A", total_cost_vnd=Decimal(100),
        visit_types={"museum"}), CandidateFacts(candidate_id="B", total_cost_vnd=Decimal(90),
        visit_types={"park"})]
    assert rank_completed_plans(handoff, facts).winner == "A"
    assert rank_completed_plans(handoff, facts, soft_tiers=[["soft"]], weak_tier=[],
        price_first=False).winner == "A"
    with pytest.raises(ValueError, match="priority policy conflict"):
        rank_completed_plans(handoff, facts, soft_tiers=[], weak_tier=[])
    with pytest.raises(ValueError, match="priority policy conflict"):
        rank_completed_plans(handoff, facts, price_first=True)


def test_direct_astor_ranking_inherits_explicit_price_first():
    policy = {"status": "explicit", "price_first": True,
        "evidence_references": ["fixture:price"]}
    handoff = prepare_astor_input(fixture_ir(priority=policy))
    facts = [CandidateFacts(candidate_id="A", total_cost_vnd=Decimal(100),
        visit_types={"museum"}), CandidateFacts(candidate_id="B", total_cost_vnd=Decimal(90),
        visit_types={"park"})]
    assert rank_completed_plans(handoff, facts).winner == "B"
    with pytest.raises(ValueError, match="priority policy conflict"):
        rank_completed_plans(handoff, facts, price_first=False)


def test_legacy_priority_adapter_and_invalid_reference():
    legacy = AstorInput(readiness_status="ready_with_pending_data_binding")
    annotations = EnglishAnnotations(higher_soft_tiers=[["soft"]], priority_evidence="fixture:priority")
    assert preview(legacy, annotations).ranking_arguments["soft_tiers"] == [["soft"]]
    with pytest.raises(ValidationError, match="priority tier references"):
        fixture_ir(priority={"status": "explicit", "ordered_tiers": [["absent"]],
            "evidence_references": ["fixture:priority"]})
    with pytest.raises(ValidationError, match="priority needs evidence"):
        fixture_ir(priority={"status": "explicit", "ordered_tiers": [["soft"]]})
    legacy_ir = fixture_ir().to_dict()
    legacy_ir["schema_version"] = "1.1"
    legacy_ir.pop("snapshot_context")
    legacy_ir.pop("priority_policy")
    migrated = prepare_astor_input(legacy_ir)
    assert migrated.priority_policy["status"] == "legacy_unavailable"
    assert preview(migrated, annotations).ranking_arguments["soft_tiers"] == [["soft"]]


def test_equivalent_soft_conditions_cannot_occupy_conflicting_tiers():
    profile = {"user_id": "7", "initial_state": {
        "category_weights": {c: 0.2 for c in CATEGORY_ORDER},
        "criterion_weights": None, "semantic_preferences": {}, "activity_preferences": {}}}
    request = {"request_id": "tiers", "user_id": "7", "trip_context": {},
        "requirements": [{"id": name, "category": "attractions", "target": "visit_type",
            "operator": "contains", "value": value, "modality": "prefer",
            "evidence_references": [f"fixture:{name}"]}
            for name, value in (("one", "Museum"), ("two", "museum"))],
        "priority_policy": {"status": "explicit", "ordered_tiers": [["one"], ["two"]],
            "evidence_references": ["fixture:priority"]}}
    with pytest.raises(ValidationError, match="equivalent soft constraints"):
        PreferenceConstraintFusion().fuse(profile, request)


def test_unestablished_modality_is_not_a_priority_eligible_soft_requirement():
    profile = {"user_id": "7", "initial_state": {
        "category_weights": {c: 0.2 for c in CATEGORY_ORDER},
        "criterion_weights": None, "semantic_preferences": {}, "activity_preferences": {}}}
    request = {"request_id": "unspecified", "user_id": "7", "trip_context": {},
        "requirements": [{"id": "uncertain", "category": "attractions", "target": "visit_type",
            "operator": "contains", "value": "museum", "modality": "unspecified",
            "evidence_references": ["fixture:uncertain"]}],
        "priority_policy": {"status": "explicit", "ordered_tiers": [["uncertain"]],
            "evidence_references": ["fixture:priority"]}}
    with pytest.raises(ValidationError, match="priority tier references"):
        PreferenceConstraintFusion().fuse(profile, request)


def test_mutated_astor_handoff_is_rejected_before_ranking():
    ir = fixture_ir()
    handoff = prepare_astor_input(ir)
    facts = [CandidateFacts(candidate_id="A", total_cost_vnd=Decimal(100),
        visit_types={"museum"}), CandidateFacts(candidate_id="B", total_cost_vnd=Decimal(90),
        visit_types={"park"})]
    assert rank_completed_plans(handoff, facts).winner == "A"
    handoff.constraint_candidates[0]["value"] = "park"
    with pytest.raises(ValueError, match="handoff content changed"):
        rank_completed_plans(handoff, facts)
    assert ir.constraint_candidates[0]["value"] == "museum"


def test_handoff_provenance_priority_and_roundtrip_integrity():
    policy = {"status": "explicit", "ordered_tiers": [["soft"]],
        "evidence_references": ["fixture:priority"]}
    handoff = prepare_astor_input(fixture_ir(priority=policy))
    restored = AstorInput.model_validate_json(handoff.to_json())
    assert restored.handoff_digest == handoff.handoff_digest
    with pytest.raises(ValidationError):
        handoff.constraint_candidates = []
    for mutate in (
        lambda h: h.weight_provenance["initial_category"].__setitem__("source_type", "forged"),
        lambda h: h.priority_policy["ordered_tiers"][0].append("soft"),
        lambda h: h.effective_category_weights.__setitem__("flights", 0.5),
    ):
        copy = AstorInput.model_validate_json(handoff.to_json())
        mutate(copy)
        with pytest.raises(ValueError, match="handoff content changed"):
            copy.verify_handoff()
    stale = handoff.model_dump()
    stale["constraint_candidates"][0]["value"] = "park"
    with pytest.raises(ValidationError, match="handoff content changed"):
        AstorInput.model_validate(stale)
    missing_identity = handoff.model_dump()
    missing_identity["snapshot_context"].pop("snapshot_id")
    with pytest.raises(ValidationError, match="handoff content changed"):
        AstorInput.model_validate(missing_identity)
    handoff.snapshot_context.pop("snapshot_id")
    with pytest.raises(ValueError, match="handoff content changed"):
        handoff.verify_handoff()


def test_compatibility_views_do_not_share_mutable_ir_state():
    ir = fixture_ir()
    handoff = prepare_astor_input(ir)
    pts_profile, weights = effective_pts_profile(ir.to_dict(), PreferenceProfile(user_id=7))
    pts_profile.likes.append("beach")
    weights["cost"] = 99
    handoff.effective_category_weights["flights"] = 0.9
    assert ir.effective_category_weights["flights"] == 0.2
    assert ir.effective_preferences[0]["effective_value"] == "museum"
    with pytest.raises(ValueError, match="handoff content changed"):
        handoff.verify_handoff()


def test_corrupt_session_snapshot_cannot_be_persisted(tmp_path, monkeypatch):
    monkeypatch.setattr("app.disc_fusion.session._directory", lambda: tmp_path)
    ir = fixture_ir()
    state = create_session(user_id=7, request_id=ir.request_id, query_text="fixture", query={},
        persistent_profile_snapshot={}, structured_request={}, fused_ir=ir.to_dict(),
        handoff_status="ready_with_pending_data_binding", legacy_execution_status="ready", top_k=1)
    state.fused_ir["constraint_candidates"][0]["value"] = "park"
    state.revision = 1
    with pytest.raises(ValueError, match="snapshot content changed"):
        save_session(state, 0)
    assert load_session(state.session_id).fused_ir == ir.to_dict()
    path = tmp_path / f"{state.session_id}.json"
    persisted = json.loads(path.read_text(encoding="utf-8"))
    persisted["fused_ir"]["constraint_candidates"][0]["value"] = "park"
    path.write_text(json.dumps(persisted), encoding="utf-8")
    with pytest.raises(ValidationError, match="snapshot content changed"):
        load_session(state.session_id)


def test_ir_nested_mutations_and_stale_id_are_detected():
    ir = fixture_ir(priority={"status": "explicit", "ordered_tiers": [["soft"]],
        "evidence_references": ["fixture:priority"]})
    with pytest.raises(ValidationError):
        ir.request_id = "changed"
    for edit in (
        lambda x: x.effective_category_weights.__setitem__("flights", 0.4),
        lambda x: x.effective_criterion_weights["attractions"].__setitem__("rating", 0.3),
        lambda x: x.weight_provenance.initial_category.evidence_references.append("forged"),
        lambda x: x.priority_policy.ordered_tiers[0].append("soft"),
        lambda x: x.constraint_candidates[0].__setitem__("value", "park"),
        lambda x: x.effective_preferences[0].__setitem__("effective_value", "park"),
    ):
        candidate = FusedPreferenceConstraintIR.from_json(ir.to_json())
        edit(candidate)
        with pytest.raises(ValueError, match="snapshot content changed"):
            candidate.to_dict()
        assert prepare_astor_input(candidate).readiness_status == "invalid_ir"
    stale = ir.to_dict()
    stale["constraint_candidates"][0]["value"] = "park"
    with pytest.raises(ValidationError, match="snapshot content changed"):
        FusedPreferenceConstraintIR.model_validate(stale)


def test_canonical_hash_ignores_dictionary_insertion_order():
    payload = fixture_ir().to_dict()
    reversed_payload = {key: deepcopy(value) for key, value in reversed(list(payload.items()))}
    reversed_payload["initial_category_weights"] = dict(reversed(list(
        reversed_payload["initial_category_weights"].items())))
    assert FusedPreferenceConstraintIR.model_validate(reversed_payload).snapshot_context.snapshot_id == payload["snapshot_context"]["snapshot_id"]

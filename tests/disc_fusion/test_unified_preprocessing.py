"""Deterministic preprocessing experiments; no solver, provider, or LLM calls."""
from copy import deepcopy

import pytest

from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion
from app.disc_fusion.core.unified_preprocessing import (
    PreprocessingResult, preprocess_existing_session, preprocess_trip_request,
    try_preprocess_trip_request,
)
from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR
from app.disc_fusion.models.schemas import CATEGORY_ORDER
from app.disc_fusion.session import create_session, load_session
from tests.disc_fusion.test_phase31_binding import profile


PROMPT = ("Plan a four-day trip to Da Nang with a maximum budget of 10 million VND. "
    "Hoi An must be included. I strongly prefer historical attractions and hotels "
    "with customer ratings of at least 4 out of 5. If possible, include a seafood "
    "meal and minimize unnecessary travel.")
CRITERIA = {"attribute_match": .5, "rating": .5, "budget": 0,
    "diversity": 0, "compactness": 0}


def run(text=PROMPT, *, category_weights=None, criteria=CRITERIA, prompt="Historical places",
        revision=0, session_id="a" * 32):
    p = profile(category_weights=category_weights, criteria=criteria, prompt=prompt)
    result = preprocess_trip_request(text, p, {"session_id": session_id, "revision": revision})
    return p, result


def test_reference_prompt_atomic_tiers_context_and_snapshot():
    p, result = run()
    assert result.preprocessing_status == "ready_with_warnings"
    assert len(result.atomic_requirements) == 8
    assert [a.tier for a in result.atomic_requirements] == [
        "deontic", "deontic", "deontic", "deontic",
        "teleological", "teleological", "bouletic", "bouletic"]
    assert result.ir["trip_context"]["destination"] == "Da Nang"
    assert result.ir["trip_context"]["duration_days"] == 4
    assert next(a for a in result.atomic_requirements if a.canonical_requirement["target"] == "total_cost").condition["value"] == 10_000_000
    assert all(a.evidence_span in PROMPT for a in result.atomic_requirements)
    assert result.ir["initial_category_weights"] == p.initial_state.category_weights
    assert result.ir["profile_evidence"]["disc_profile"] == p.initial_state.disc_profile
    assert FusedPreferenceConstraintIR.model_validate(result.ir).verify_snapshot() is None
    assert PreprocessingResult.model_validate_json(result.model_dump_json()) == result
    tampered = result.model_dump(mode="json")
    tampered["ir_snapshot_id"] = "stale"
    with pytest.raises(ValueError, match="identity mismatch"):
        PreprocessingResult.model_validate(tampered)


def test_category_and_criterion_sensitivity_keep_hard_modality():
    a = {category: 0.0 for category in CATEGORY_ORDER}
    a.update(attractions=.7, accommodation=.3)
    b = {category: 0.0 for category in CATEGORY_ORDER}
    b.update(attractions=.3, accommodation=.7)
    _, first = run(category_weights=a)
    _, second = run(category_weights=b)
    assert [x.tier for x in first.atomic_requirements] == [x.tier for x in second.atomic_requirements]
    assert first.soft_constraint_weights["PP005"] > second.soft_constraint_weights["PP005"]
    assert first.soft_constraint_weights["PP006"] < second.soft_constraint_weights["PP006"]
    assert first.ir["constraint_candidates"][0]["modality_evidence"] == "must"
    rating = {"attribute_match": .2, "rating": .8, "budget": 0,
        "diversity": 0, "compactness": 0}
    _, changed = run(category_weights=a, criteria=rating)
    assert changed.soft_constraint_weights["PP005"] < first.soft_constraint_weights["PP005"]
    assert changed.soft_constraint_weights["PP006"] > first.soft_constraint_weights["PP006"]


def test_specialization_changes_guidance_without_inventing_hard_requirements():
    _, history = run(prompt="Historical places")
    _, nature = run(prompt="Nature exploration")
    assert history.planning_context["semantic_preferences"] != nature.planning_context["semantic_preferences"]
    assert [a.condition for a in history.atomic_requirements if a.tier == "deontic"] == [
        a.condition for a in nature.atomic_requirements if a.tier == "deontic"]
    assert all(f.tier != "deontic" for f in nature.important_planning_factors["profile_guidance"])


def test_explicit_priority_overrides_inferred_weight_and_is_evidenced():
    weights = {category: 0.0 for category in CATEGORY_ORDER}
    weights.update(attractions=.8, accommodation=.2)
    text = PROMPT + " Hotel quality is more important than sightseeing."
    _, result = run(text, category_weights=weights)
    edge = result.priority_graph["strict_edges"][0]
    assert edge["higher"] == "PP006" and edge["lower"] == "PP005"
    assert result.soft_constraint_weights["PP006"] < result.soft_constraint_weights["PP005"]
    assert result.ir["priority_policy"]["status"] == "explicit"
    assert edge["evidence"] == "text:Hotel quality is more important than sightseeing"


def test_hard_budget_conflict_blocks_and_duplicate_mass_is_not_counted_twice():
    _, conflict = run("Total budget must be below 8 million VND. "
        "Total budget must be at least 10 million VND.")
    assert conflict.preprocessing_status == "conflicting_requirements"
    assert not conflict.planning_context["eligible_for_planning"]
    assert conflict.detected_conflicts[0]["status"] == "numeric_mandatory_contradiction"
    _, duplicate = run("I strongly prefer historical attractions. "
        "I strongly prefer historical attractions.")
    assert len(duplicate.atomic_requirements) == 1
    assert len(duplicate.soft_constraint_weights) == 1
    assert duplicate.mass_accounting["total_allocated"] <= 1


def test_ambiguous_mandatory_and_soft_budget_are_distinct():
    _, vague = run("We must have a hotel nearby.")
    assert vague.preprocessing_status == "clarification_required"
    assert not vague.planning_context["eligible_for_planning"]
    assert vague.atomic_requirements[0].tier == "deontic"
    assert vague.atomic_requirements[0].resolution_status == "clarification_required"
    _, approximate = run("Around 10 million VND would be ideal.")
    assert approximate.atomic_requirements[0].tier == "bouletic"
    assert approximate.atomic_requirements[0].canonical_requirement["modality"] == "prefer"
    _, negated = run("I do not necessarily need a five-star hotel.")
    assert not negated.atomic_requirements
    assert negated.preprocessing_status == "ready_with_warnings"


def test_annotation_evidence_and_mocked_context_handoff():
    text = "A seafood meal must be included."
    p = profile()
    row = {"id": "FOOD", "category": "restaurants", "target": "cuisine",
        "operator": "contains", "value": "seafood", "modality": "must",
        "criterion": "attribute_match", "evidence_span": text}
    result = preprocess_trip_request(text, p, {"session_id": "b" * 32, "revision": 0},
        annotated_requirements=[row])
    calls = []
    def mocked_planner(context):
        calls.append(deepcopy(context))
    mocked_planner(result.planning_context)
    assert calls[0]["ir_snapshot_id"] == result.ir_snapshot_id
    assert calls[0]["mandatory"][0]["requirement_ids"] == ["FOOD"]
    with pytest.raises(ValueError, match="Hard annotation"):
        preprocess_trip_request("I prefer seafood.", p,
            {"session_id": "b" * 32, "revision": 0},
            annotated_requirements=[{**row, "evidence_span": "I prefer seafood."}])
    with pytest.raises(ValueError, match="Incompatible category/criterion"):
        preprocess_trip_request(text, p, {"session_id": "b" * 32, "revision": 0},
            annotated_requirements=[{**row, "criterion": "budget"}])


def test_distinct_soft_requirements_share_one_cell_mass():
    text = "I prefer history and nature."
    p = profile(criteria={"attribute_match": 1, "rating": 0,
        "budget": 0, "diversity": 0, "compactness": 0})
    rows = [{"id": identifier, "category": "attractions", "target": "visit_type",
        "operator": "contains", "value": value, "modality": "prefer",
        "criterion": "attribute_match", "evidence_span": text}
        for identifier, value in (("HISTORY", "history"), ("NATURE", "nature"))]
    result = preprocess_trip_request(text, p, {"session_id": "d" * 32, "revision": 0},
        annotated_requirements=rows)
    joint = result.ir["effective_category_weights"]["attractions"]
    assert result.soft_constraint_weights == {"HISTORY": joint / 2, "NATURE": joint / 2}
    assert result.mass_accounting["allocated_by_cell"]["attractions.attribute_match"] == joint


def test_priority_cycle_and_unparsed_mandatory_clause_block():
    text = ("I strongly prefer historical attractions and hotels with customer ratings "
        "of at least 4 out of 5. Hotel quality is more important than sightseeing. "
        "Sightseeing is more important than hotel quality.")
    _, result = run(text)
    assert result.preprocessing_status == "conflicting_requirements"
    assert result.priority_graph["cycle"] is True
    assert not result.planning_context["eligible_for_planning"]
    _, unsupported = run("We must visit an undisclosed remote location.")
    assert unsupported.preprocessing_status == "clarification_required"
    assert not unsupported.planning_context["eligible_for_planning"]


def test_explicit_price_first_preserves_existing_priority_policy():
    _, result = run("Around 10 million VND would be ideal. "
        "Cost is more important than sightseeing.")
    assert result.ir["priority_policy"]["price_first"] is True
    assert result.ir["priority_policy"]["status"] == "explicit"
    assert result.priority_graph["price_first"] is True
    assert result.planning_context["original_objectives"][0]["target"] == "total_cost"
    assert result.planning_context["original_objectives"][0]["direction"] == "minimize"


def test_unknown_conditional_guard_remains_pending():
    _, result = run("If possible, include a seafood meal.")
    atom = result.atomic_requirements[0]
    assert atom.guard == {"kind": "availability", "expression": "if possible"}
    assert atom.resolution_status == "pending_binding"
    assert result.preprocessing_status == "ready_with_warnings"
    assert result.planning_context["eligible_for_planning"]


def test_route_dates_and_traveler_context_are_preserved():
    _, result = run("Travel from Hanoi to Da Nang for 2 travelers. "
        "Travel from 2026-07-10 to 2026-07-13.")
    trip = result.ir["trip_context"]
    assert trip["origin"] == "Hanoi" and trip["destination"] == "Da Nang"
    assert trip["party_size"] == 2
    assert trip["start_date"] == "2026-07-10" and trip["end_date"] == "2026-07-13"
    assert all(atom.tier == "deontic" for atom in result.atomic_requirements)


def test_invalid_input_has_explicit_failure_status_without_fabricated_ir():
    p = profile()
    data = p.model_dump(mode="json")
    data["initial_state"]["category_weights"]["attractions"] = -1
    failure = try_preprocess_trip_request(PROMPT, data,
        {"session_id": "f" * 32, "revision": 0})
    assert failure.preprocessing_status == "invalid_input"
    assert not hasattr(failure, "ir")


def test_existing_session_revision_and_stale_rejection(monkeypatch, tmp_path):
    import app.disc_fusion.session as storage
    monkeypatch.setattr(storage, "_directory", lambda: tmp_path)
    p = profile()
    sid = "c" * 32
    original = PreferenceConstraintFusion().fuse(p, {"request_id": "same-request",
        "session_id": sid, "revision": 0, "user_id": p.user_id,
        "trip_context": {"destination": "Da Nang", "duration_days": 4},
        "requirements": []})
    state = create_session(session_id=sid, user_id=1, request_id="same-request",
        query_text="old", query={}, persistent_profile_snapshot=p.model_dump(mode="json"),
        structured_request={}, fused_ir=original.to_dict(), handoff_status="old",
        legacy_execution_status="old", top_k=10)
    result = preprocess_existing_session(sid, 1, 0, PROMPT, p)
    saved = load_session(sid, 1)
    assert saved.session_id == state.session_id and saved.revision == 1
    assert saved.fused_ir["snapshot_context"]["snapshot_id"] != original.snapshot_context.snapshot_id
    assert saved.preprocessing_view["ir_snapshot_id"] == result.ir_snapshot_id
    assert saved.persistent_profile_snapshot == state.persistent_profile_snapshot
    revised = preprocess_existing_session(sid, 1, 1,
        "Plan a three-day trip to Da Nang with a maximum budget of 8 million VND. No flights.", p)
    saved_again = load_session(sid, 1)
    assert saved_again.revision == 2 and revised.ir_snapshot_id != result.ir_snapshot_id
    assert revised.ir["trip_context"]["duration_days"] == 3
    assert revised.ir["category_applicability"]["flights"] == "not_applicable"
    assert revised.ir["effective_category_weights"]["flights"] == 0
    assert any(a.condition["value"] == 8_000_000 for a in revised.atomic_requirements)
    assert saved_again.persistent_profile_snapshot == state.persistent_profile_snapshot
    altered = saved_again.model_copy(deep=True)
    altered.preprocessing_view["planning_context"]["eligible_for_planning"] = not (
        altered.preprocessing_view["planning_context"]["eligible_for_planning"])
    with pytest.raises(ValueError, match="preprocessing view"):
        storage._validate_snapshot(altered)
    with pytest.raises(ValueError, match="stale session"):
        preprocess_existing_session(sid, 1, 0, PROMPT, p)

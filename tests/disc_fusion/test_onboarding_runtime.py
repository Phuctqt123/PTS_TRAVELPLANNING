"""Production onboarding, canonical profile, and end-to-end IR propagation."""
from copy import deepcopy
from http.server import ThreadingHTTPServer
import json
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from pydantic import ValidationError

from app.database.repository import TravelRepository
from app.disc_fusion.core.initial_state import build_user_profile
from app.disc_fusion.core.profile_contract import build_canonical_profile, canonicalize_profile
from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion
from app.disc_fusion.core.questionnaire import public_questions
from app.disc_fusion.integration import (
    effective_pts_profile, load_disc_profile, profile_for_fusion, provision_disc_user, prepare_fusion,
)
from app.disc_fusion.core.astor_handoff import prepare_astor_input
from app.disc_fusion.models.schemas import CATEGORY_ORDER, CRITERION_ORDER, CriterionInput, PTSOnboardingProfile
from app.schemas.travel import PreferenceProfile, TravelQuery
from backend.server import TravelPlanHandler
from tests.disc_fusion.test_onboarding_v2 import payload


def v2(**changes):
    data = payload()
    data.update(changes)
    return data


def five_submissions():
    return {
        "attractions": v2(prompt="I like history museums and nature.",
            category_allocation=dict(zip(CATEGORY_ORDER, [10, 10, 10, 60, 10]))),
        "accommodation": v2(prompt="I want a hotel resort.",
            category_allocation=dict(zip(CATEGORY_ORDER, [60, 10, 10, 10, 10])),
            activity={**payload()["activity"], "preference_scope": "general"}),
        "price": v2(prompt="Ngan sach tiet kiem for this trip.",
            criterion_tradeoffs={key: "right" for key in payload()["criterion_tradeoffs"]},
            activity={**payload()["activity"], "preference_scope": "general"}),
        "mobility": v2(prompt="I prefer taxi and it di chuyen.",
            category_allocation=dict(zip(CATEGORY_ORDER, [10, 10, 10, 10, 60])),
            activity={**payload()["activity"], "preference_scope": "general", "max_transfer_minutes": 15}),
        "balanced": v2(prompt="A comfortable trip.",
            category_allocation=dict.fromkeys(CATEGORY_ORDER, 20),
            preserved_categories=["accommodation", "restaurants"],
            activity={**payload()["activity"], "preference_scope": "general"}),
    }


def test_five_real_v2_allocations_and_specialization_pairs():
    profiles = {name: build_canonical_profile(index, v2_submission=submission)
        for index, (name, submission) in enumerate(five_submissions().items(), 1)}
    for profile in profiles.values():
        assert profile.schema_version == "2.0"
        assert profile.profile_revision == 0
        assert profile.onboarding_metadata.execution_mode == "v2"
        assert profile.onboarding_metadata.fallback_status == "not_used"
        assert sum(profile.initial_state.category_weights.values()) == pytest.approx(1)
        assert sum(profile.initial_state.criterion_weights.values()) == pytest.approx(1)
        assert PTSOnboardingProfile.model_validate_json(profile.model_dump_json()) == profile
    assert profiles["attractions"].initial_state.category_weights["attractions"] > profiles["balanced"].initial_state.category_weights["attractions"]
    assert profiles["accommodation"].initial_state.category_weights["accommodation"] > profiles["balanced"].initial_state.category_weights["accommodation"]
    assert profiles["mobility"].initial_state.category_weights["local_mobility"] > profiles["balanced"].initial_state.category_weights["local_mobility"]
    assert profiles["price"].initial_state.criterion_weights["budget"] > profiles["balanced"].initial_state.criterion_weights["budget"]
    same_category = v2()
    changed_criterion = v2(criterion_tradeoffs={key: "right" for key in payload()["criterion_tradeoffs"]})
    a = build_canonical_profile(10, v2_submission=same_category)
    b = build_canonical_profile(11, v2_submission=changed_criterion)
    assert a.initial_state.category_weights == b.initial_state.category_weights
    assert a.initial_state.criterion_weights != b.initial_state.criterion_weights
    changed_scope = v2(activity={**payload()["activity"], "preference_scope": "general"})
    c = build_canonical_profile(12, v2_submission=changed_scope)
    assert a.initial_state.category_weights == c.initial_state.category_weights
    assert a.initial_state.activity_preferences.preference_scope != c.initial_state.activity_preferences.preference_scope


@pytest.mark.parametrize("bad", [True, -1, float("nan"), float("inf")])
def test_new_profile_rejects_invalid_weights(bad):
    submission = v2()
    submission["category_override"] = dict.fromkeys(CATEGORY_ORDER, 1)
    submission["category_override"]["flights"] = bad
    with pytest.raises((ValidationError, ValueError)):
        build_canonical_profile(1, v2_submission=submission)
    valid = build_canonical_profile(1, v2_submission=v2()).model_dump(mode="json")
    valid["initial_state"]["criterion_weights"]["rating"] = bad
    with pytest.raises((ValidationError, ValueError)):
        PTSOnboardingProfile.model_validate(valid)


def test_missing_and_unknown_v2_fields_are_rejected_without_fallback():
    for update in ({"criterion_tradeoffs": {}}, {"category_allocation": {}},
                   {"category_override": {**dict.fromkeys(CATEGORY_ORDER, 1), "unknown": 1}}):
        with pytest.raises((ValidationError, ValueError)):
            build_canonical_profile(1, v2_submission=v2(**update))
    with pytest.raises((ValidationError, ValueError)):
        build_canonical_profile(1, v2_submission={"prompt": "history"})
    with pytest.raises(ValueError, match="user-confirmed"):
        build_canonical_profile(1, v2_submission=v2(user_confirmed=False))


def test_legacy_adapter_preserves_values_and_unknown_history():
    answers = {q["id"]: q["options"][0]["id"] for q in public_questions()}
    original = build_user_profile("7", answers, CriterionInput()).model_dump(mode="json")
    original["initial_state"]["category_weights"]["hotel"] = original["initial_state"]["category_weights"].pop("accommodation")
    original["initial_state"]["criterion_weights"]["cost"] = original["initial_state"]["criterion_weights"].pop("budget")
    original["initial_state"]["specialized_preferences"] = {"attractions": {"specialty": ["history"]}}
    saved = deepcopy(original)
    adapted = canonicalize_profile(original)
    assert adapted.initial_state.category_weights["accommodation"] == saved["initial_state"]["category_weights"]["hotel"]
    assert adapted.initial_state.criterion_weights["budget"] == saved["initial_state"]["criterion_weights"]["cost"]
    assert adapted.profile_revision is None and adapted.confidence == {}
    assert adapted.compatibility_metadata["category_aliases"] == {"hotel": "accommodation"}
    assert adapted.initial_state.semantic_preferences["specialized_preferences"]["attractions"]["specialty"] == ["history"]
    assert canonicalize_profile(adapted) == adapted and original == saved
    missing = deepcopy(saved)
    missing["initial_state"].pop("criterion_weights")
    missing["initial_state"].pop("activity_preferences")
    missing["confidence"] = {"category_weights": None}
    unknown = canonicalize_profile(missing)
    assert unknown.initial_state.criterion_weights is None
    assert unknown.initial_state.activity_preferences is None
    assert unknown.compatibility_metadata["missing_specialization"] is True
    assert unknown.confidence["category_weights"] is None
    assert unknown.onboarding_metadata.fallback_status == "legacy_missing_criteria"
    legacy_ir = PreferenceConstraintFusion().fuse(unknown,
        {"request_id": "legacy", "user_id": "7", "trip_context": {}, "requirements": []})
    assert legacy_ir.global_criterion_weights is None
    assert legacy_ir.criterion_resolution["attractions"] == "unavailable"
    corrupt = deepcopy(saved)
    corrupt["initial_state"]["category_weights"]["hotel"] = float("nan")
    with pytest.raises((ValidationError, ValueError)):
        canonicalize_profile(corrupt)
    with pytest.raises(ValueError, match="Unsupported profile schema version"):
        canonicalize_profile({"schema_version": "3.0", **saved})


def test_profile_request_applicability_is_fusion_owned():
    profile = build_canonical_profile(1, v2_submission=v2()).model_dump(mode="json")
    unchanged = deepcopy(profile)
    fusion = PreferenceConstraintFusion()
    base = {"request_id": "one", "user_id": "1", "trip_context": {}, "requirements": []}
    first = fusion.fuse(profile, base)
    second = fusion.fuse(profile, {**base, "request_id": "two",
        "trip_context": {"excluded_categories": ["flights"]}})
    assert first.initial_category_weights == second.initial_category_weights
    assert second.effective_category_weights["flights"] == 0
    assert second.effective_category_weights["attractions"] > first.effective_category_weights["attractions"]
    assert profile == unchanged
    model_view = profile_for_fusion(1, PreferenceProfile(user_id=1),
        PTSOnboardingProfile.model_validate(profile))
    assert model_view["initial_state"]["category_weights"] == profile["initial_state"]["category_weights"]


def test_read_time_legacy_adaptation_does_not_rewrite_storage(tmp_path):
    answers = {q["id"]: q["options"][0]["id"] for q in public_questions()}
    legacy = build_user_profile("7", answers, CriterionInput()).model_dump(mode="json")
    path = tmp_path / "7.json"
    path.write_text(json.dumps(legacy), encoding="utf-8")
    before = path.read_bytes()
    first = load_disc_profile(7, tmp_path)
    second = load_disc_profile(7, tmp_path)
    assert first == second
    assert first["schema_version"] == "2.0"
    assert first["profile_revision"] is None
    first["initial_state"]["category_weights"]["flights"] = 99
    assert load_disc_profile(7, tmp_path) == second
    assert path.read_bytes() == before


def test_v2_provision_persistence_replay_and_failure_isolation(tmp_path):
    repo = TravelRepository(tmp_path)
    submission = v2()
    first = provision_disc_user(submission_id="v2-once", v2_submission=submission, repo=repo)
    stored_path = tmp_path / "disc_profiles" / "1.json"
    original = stored_path.read_bytes()
    assert first["profile"]["onboarding_metadata"]["execution_mode"] == "v2"
    assert first["profile"]["profile_revision"] == 0
    assert load_disc_profile(1, tmp_path / "disc_profiles") == first["profile"]
    assert provision_disc_user(submission_id="v2-once", v2_submission=submission, repo=repo)["replayed"] is True
    with pytest.raises(ValueError):
        provision_disc_user(submission_id="v2-once", v2_submission=v2(prompt="Different trip"), repo=repo)
    with pytest.raises((ValidationError, ValueError)):
        provision_disc_user(submission_id="v2-bad", v2_submission={"prompt": "incomplete"}, user_id=1, repo=repo)
    assert stored_path.read_bytes() == original
    assert load_disc_profile(1, tmp_path / "disc_profiles")["profile_revision"] == 0


def test_equal_category_priors_keep_criterion_and_scope_differences_through_ir(tmp_path):
    repo = TravelRepository(tmp_path)
    submissions = [v2(),
        v2(criterion_tradeoffs={key: "right" for key in payload()["criterion_tradeoffs"]}),
        v2(activity={**payload()["activity"], "preference_scope": "general"})]
    profiles = []
    irs = []
    for index, submission in enumerate(submissions, 1):
        provision_disc_user(submission_id=f"pair-{index}", v2_submission=submission, repo=repo)
        stored = load_disc_profile(index, tmp_path / "disc_profiles")
        profiles.append(stored)
        irs.append(PreferenceConstraintFusion().fuse(stored,
            {"request_id": f"pair-{index}", "user_id": str(index),
             "trip_context": {}, "requirements": []}))
    assert profiles[0]["initial_state"]["category_weights"] == profiles[1]["initial_state"]["category_weights"] == profiles[2]["initial_state"]["category_weights"]
    assert irs[0].initial_category_weights == irs[1].initial_category_weights
    assert irs[0].global_criterion_weights != irs[1].global_criterion_weights
    assert profiles[0]["initial_state"]["activity_preferences"]["preference_scope"] == "specialized"
    assert profiles[2]["initial_state"]["activity_preferences"]["preference_scope"] == "general"
    assert any(p["target"] == "preference_scope" and p["effective_value"] == "general"
               for p in irs[2].effective_preferences)


def test_production_http_api_v2_to_ir_pts_and_astor(tmp_path, monkeypatch):
    import app.disc_fusion.integration as integration
    repo = TravelRepository(tmp_path)
    monkeypatch.setattr(integration, "TravelRepository", lambda: repo)
    real_build = integration.build_canonical_profile
    called = []
    def spy(*args, **kwargs):
        called.append(kwargs.get("v2_submission") is not None)
        return real_build(*args, **kwargs)
    monkeypatch.setattr(integration, "build_canonical_profile", spy)
    server = ThreadingHTTPServer(("127.0.0.1", 0), TravelPlanHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    address = f"http://127.0.0.1:{server.server_port}"
    def post(data):
        request = Request(address + "/api/disc-onboarding", data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=5) as response:
            return json.load(response)
    try:
        with urlopen(address + "/api/disc-onboarding/quiz", timeout=5) as response:
            assert len(json.load(response)["questions"]) == 7
        created = post({"submission_id": "http-v2", "onboarding": v2()})
        assert called == [True]
        assert created["profile"]["onboarding_metadata"]["execution_mode"] == "v2"
        stored = load_disc_profile(created["user_id"], tmp_path / "disc_profiles")
        assert stored == created["profile"]
        neutral = PreferenceProfile(user_id=created["user_id"])
        query = TravelQuery(origin="Ha Noi", destination="Da Nang", days=3,
            budget=1100, occupancy=2)
        result = prepare_fusion(query, created["user_id"], neutral,
            disc_profile=stored, budget_scope="per_group")
        assert result["ir"]["schema_version"] == "1.2"
        assert result["ir"]["initial_category_weights"] == stored["initial_state"]["category_weights"]
        assert result["ir"]["global_criterion_weights"] == stored["initial_state"]["criterion_weights"]
        assert result["ir"]["weight_provenance"]["initial_category"]["profile_revision"] == 0
        assert result["ir"]["weight_provenance"]["initial_category"]["value_origin"] == "derived"
        assert "profile.provenance.category_source" in result["ir"]["weight_provenance"]["initial_category"]["evidence_references"]
        assert any("onboarding_prompt" in pref["source"] for pref in result["ir"]["effective_preferences"])
        assert result["ir"]["snapshot_context"]["snapshot_id"]
        pts, weights = effective_pts_profile(result["ir"], neutral)
        assert weights["rating"] == pytest.approx(stored["initial_state"]["criterion_weights"]["rating"])
        assert isinstance(pts, PreferenceProfile)
        handoff = prepare_astor_input(result["ir"])
        handoff.verify_handoff()
        assert handoff.handoff_digest
        with pytest.raises(HTTPError) as failure:
            post({"submission_id": "bad-v2", "onboarding": {"prompt": "incomplete"}})
        assert failure.value.code == 400
        with pytest.raises(HTTPError) as wrong_type:
            post({"submission_id": "bad-type", "onboarding": []})
        assert wrong_type.value.code == 400
        assert (tmp_path / "disc_profiles" / "1.json").exists()
        assert len(repo.load("users")) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_legacy_http_response_shape_and_canonical_opt_in(tmp_path, monkeypatch):
    import app.disc_fusion.integration as integration
    repo = TravelRepository(tmp_path)
    monkeypatch.setattr(integration, "TravelRepository", lambda: repo)
    server = ThreadingHTTPServer(("127.0.0.1", 0), TravelPlanHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    address = f"http://127.0.0.1:{server.server_port}/api/disc-onboarding"
    answers = {q["id"]: q["options"][0]["id"] for q in public_questions()}
    preferences = {"preferred_attraction_themes": ["history"]}
    def post(data):
        request = Request(address, data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=5) as response:
            return json.load(response)
    try:
        request = {"submission_id": "legacy-response", "answers": answers,
            "preferences": preferences}
        original = build_user_profile("1", answers,
            CriterionInput.model_validate(preferences)).model_dump(mode="json")
        original.update({"registration_submission_id": "legacy-response",
            "registration_preferences": preferences})
        response = post(request)
        assert response["profile"] == original
        assert response["replayed"] is False
        canonical = load_disc_profile(1, tmp_path / "disc_profiles")
        assert canonical["schema_version"] == "2.0"
        assert "liked_attributes" not in canonical["initial_state"]
        assert canonical["initial_state"]["semantic_preferences"]["liked_attributes"] == original["initial_state"]["liked_attributes"]
        replay = post({**request, "response_profile_version": "2.0"})
        assert replay["replayed"] is True
        assert replay["profile"] == canonical
        with pytest.raises(HTTPError) as bad_version:
            post({**request, "response_profile_version": "3.0"})
        assert bad_version.value.code == 400
        assert load_disc_profile(1, tmp_path / "disc_profiles") == canonical
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_v2_confidence_is_heuristic_and_provenance_replays_weights():
    submission = v2()
    profile = build_canonical_profile(42, v2_submission=submission)
    assert profile.onboarding_metadata.confidence_semantics == "heuristic_rule_score"
    assert profile.provenance["fusion_coefficients"]["disc_to_preference_contribution"] == 0.0
    provenance = profile.provenance
    assert provenance["normalized_category_allocation"]
    assert provenance["prompt_category_weights"]
    assert provenance["prompt_criterion_weights"]
    assert "prompt" not in profile.model_dump(mode="json")
    assert all(value is None for value in profile.initial_state.trip_constraints.model_dump().values())
    preserved = {key: 0.5 if key in provenance["preserved_categories"] else 0.0
        for key in CATEGORY_ORDER}
    parts = provenance["fusion_coefficients"]["category"]
    raw = {key: parts["prompt"] * provenance["prompt_category_weights"][key]
        + parts["allocation"] * provenance["normalized_category_allocation"][key]
        + parts["preservation_tradeoff"] * preserved[key] for key in CATEGORY_ORDER}
    expected = {key: value / sum(raw.values()) for key, value in raw.items()}
    assert profile.initial_state.category_weights == pytest.approx(expected)

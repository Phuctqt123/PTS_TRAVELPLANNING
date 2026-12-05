from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

from app.config import settings
from app.disc_fusion.astor_preview import AstorPreviewRequest, _candidate_facts, _resolve_ambiguous_winner, preview_astor_trip
from app.disc_fusion.core.astor_english import EnglishAnnotations
from app.disc_fusion.core.astor_lexicographic import CandidateFacts, rank_completed_plans
from app.schemas.travel import Itinerary
from backend.server import TravelPlanHandler
from scripts.check_astor_preprocessing import check_case
from scripts.init_local_sandbox import initialize
from tests.disc_fusion.test_astor_lexicographic import ARCHITECTURE, handoff_for


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    data = initialize(tmp_path / "sandbox", today=date(2026, 12, 5))
    monkeypatch.setattr(settings, "sandbox_mode", True)
    monkeypatch.setattr(settings, "generated_dir", data)
    monkeypatch.setattr(settings, "google_api_key", None)
    return data


def payload(query: str, **extra) -> dict:
    return {
        "query": query, "trip": {
            "origin": "Ho Chi Minh City", "destination": "Da Nang", "days": 3,
            "occupancy": 2, "depart_date": "2026-12-15",
        },
        "top_k": 15, **extra,
    }


def test_preprocessing_smoke_uses_no_candidate_store(monkeypatch, tmp_path):
    empty_store = tmp_path / "missing_data"
    monkeypatch.setattr(settings, "generated_dir", empty_store)
    assert check_case("hotel_exception", model=None)["pass"]
    assert not empty_store.exists()


def test_http_preview_ranks_real_pts_candidates_without_creating_a_session(sandbox):
    before = (sandbox / "users.csv").read_bytes()
    handler = object.__new__(TravelPlanHandler)
    handler.path = "/api/astor-preview"
    handler._read_json = lambda: payload("The total budget cannot exceed VND 20 million.", annotations={})
    responses = []
    handler._send_json = lambda data, status=200: responses.append((data, status))
    handler.do_POST()

    result, status = responses[0]
    assert status == 200
    assert result["status"] == "selected", result["rejected"]
    assert len(result["options"]) == 4
    assert result["winner"] in result["scores"]
    assert result["legacy_score_winner"] in {item["label"] for item in result["options"]}
    assert result["search_budget_vnd"] == 20_000_000
    assert any(item["total_cost_vnd"] for item in result["candidate_facts"])
    assert (sandbox / "users.csv").read_bytes() == before
    assert not (sandbox / "trip_sessions").exists()


def test_english_model_adapter_applies_priority_on_the_shared_pool(sandbox):
    sentence = "I'd like a seafood meal."
    priority = "Seafood matters more than staying within my target."
    text = f"The total must not exceed VND 20 million. Around VND 8 million. {sentence} {priority}"
    calls = []

    def invoke_json(prompt):
        calls.append(prompt)
        return {
            "conditions": [{"id": "seafood", "target": "cuisine", "operator": "contains",
                            "value": "seafood", "modality": "prefer", "evidence_span": sentence}],
            "higher_soft_tiers": [["seafood"]], "priority_evidence": priority,
        }

    result = preview_astor_trip(
        AstorPreviewRequest.model_validate(payload(text, use_model=True)),
        model=SimpleNamespace(invoke_json=invoke_json),
    )
    assert len(calls) == 1
    assert result["annotation_source"] == "model"
    assert result["status"] == "selected", result["rejected"]
    assert result["soft_tiers"] == (("seafood",), ("budget_target",))
    for label, score in result["scores"].items():
        facts = next(facts for facts in result["candidate_facts"] if facts["candidate_id"] == label)
        assert score[0] == int("Hải sản" not in facts["cuisines"])


def test_unverified_language_annotation_is_rejected():
    annotations = EnglishAnnotations.model_validate({"conditions": [{
        "id": "seafood", "target": "cuisine", "operator": "contains", "value": "seafood",
        "modality": "must", "evidence_span": "Seafood is compulsory.",
    }]})
    with pytest.raises(ValueError, match="evidence is missing"):
        annotations.to_requirements("Seafood would be nice.")


def seafood_annotation(text: str, modality: str) -> EnglishAnnotations:
    return EnglishAnnotations.model_validate({"conditions": [{
        "id": "seafood", "target": "cuisine", "operator": "contains",
        "value": "seafood", "modality": modality, "evidence_span": text,
    }]})


@pytest.mark.parametrize(("text", "correct", "wrong"), [
    ("Seafood is optional.", "prefer", "must"),
    ("Seafood is not optional.", "must", "prefer"),
    ("Seafood is mandatory.", "must", "prefer"),
    ("The itinerary must include at least one seafood meal.", "must", "prefer"),
    ("I won't choose an itinerary that doesn't include a seafood meal.", "must", "must_not"),
    ("No seafood meals.", "must_not", "should_not"),
])
def test_literal_evidence_must_support_the_model_modality(text, correct, wrong):
    assert seafood_annotation(text, correct).to_requirements(text)[0].modality == correct
    with pytest.raises(ValueError, match="contradicts explicit wording"):
        seafood_annotation(text, wrong).to_requirements(text)


def test_known_omitted_hard_requirement_is_detected():
    with pytest.raises(ValueError, match="Explicit hard requirement omitted"):
        EnglishAnnotations().to_requirements("The itinerary must include at least one seafood meal.")


def test_preview_blocks_a_model_modality_error_before_generating_plans(sandbox, monkeypatch):
    sentence = "Seafood is optional."
    annotation = seafood_annotation(sentence, "must")
    request = AstorPreviewRequest.model_validate(payload(
        f"The total budget cannot exceed VND 20 million. {sentence}", use_model=True,
    ))
    monkeypatch.setattr(
        "app.planning_service.generate_tournament_options",
        lambda *args, **kwargs: pytest.fail("Generation should not run after a modality error"),
    )
    with pytest.raises(ValueError, match="contradicts explicit wording"):
        preview_astor_trip(request, model=SimpleNamespace(invoke_json=lambda prompt: annotation.model_dump()))


def test_short_quote_cannot_hide_a_condition_or_negation():
    quote = "seafood is mandatory"
    wrong = seafood_annotation(quote, "must")
    with pytest.raises(ValueError, match="conditional"):
        wrong.to_requirements(f"We will change plans if {quote}.")
    with pytest.raises(ValueError, match="hard modality is unverified"):
        wrong.to_requirements(f"I never said {quote}.")


def test_uncertain_hardness_prompts_only_when_it_changes_the_winner():
    sentence = "Seafood matters a lot to my family."
    annotation = seafood_annotation(sentence, "hard_or_soft")
    handoff = handoff_for(*annotation.to_requirements(sentence))
    plans = [
        CandidateFacts(candidate_id="cheap", total_cost_vnd=7_000_000, cuisines=set()),
        CandidateFacts(candidate_id="fish", total_cost_vnd=7_100_000, cuisines={"Hải sản"}),
    ]
    pending = annotation.ambiguous_modalities()
    assert handoff.constraint_candidates[0]["modality_uncertainty"] == "hard_or_soft"
    with pytest.raises(ValueError, match="hard/soft modality is unresolved"):
        rank_completed_plans(handoff, plans)
    ranked = rank_completed_plans(handoff, plans, allow_provisional_modalities=True)
    winner, questions = _resolve_ambiguous_winner(ranked, pending)
    assert winner == "fish"
    assert questions == []
    ranked = rank_completed_plans(handoff, plans, price_first=True, allow_provisional_modalities=True)
    winner, questions = _resolve_ambiguous_winner(ranked, pending)
    assert winner is None
    assert [item["constraint_id"] for item in questions] == ["seafood"]


def test_uncertain_hardness_accepts_an_equally_good_plan_satisfying_both_meanings():
    sentence = "Seafood matters a lot to my family."
    annotation = seafood_annotation(sentence, "hard_or_soft")
    handoff = handoff_for(*annotation.to_requirements(sentence), ARCHITECTURE)
    plans = [
        CandidateFacts(candidate_id="A", total_cost_vnd=7_000_000, cuisines=set(), visit_types={"architecture"}),
        CandidateFacts(candidate_id="B", total_cost_vnd=7_000_000, cuisines={"Hải sản"}, visit_types=set()),
    ]
    ranked = rank_completed_plans(handoff, plans, allow_provisional_modalities=True)
    assert ranked.winner == "A"
    assert _resolve_ambiguous_winner(ranked, annotation.ambiguous_modalities()) == ("B", [])


@pytest.mark.parametrize(("cuisine", "expected_status"), [
    ("Việt Nam", "requires_clarification"),
    ("Hải sản", "selected"),
])
def test_preview_ambiguity_depends_on_the_actual_plan_pool(sandbox, cuisine, expected_status):
    table = sandbox / "restaurants.csv"
    restaurants = pd.read_csv(table)
    restaurants = restaurants[restaurants["cuisine"] == cuisine]
    assert len(restaurants) >= 9
    restaurants.to_csv(table, index=False)
    sentence = "Seafood matters a lot to my family."
    text = f"The total budget cannot exceed VND 20 million. {sentence}"
    request = AstorPreviewRequest.model_validate(payload(
        text, annotations=seafood_annotation(sentence, "hard_or_soft"),
    ))

    result = preview_astor_trip(request)
    assert result["status"] == expected_status, result["rejected"]
    assert result["ambiguous_modalities"] == {"seafood": sentence}
    if expected_status == "requires_clarification":
        assert result["winner"] is None
        assert [item["constraint_id"] for item in result["clarifications"]] == ["seafood"]
    else:
        assert result["winner"] in result["scores"]
        assert result["clarifications"] == []


def test_soft_budget_requires_a_separate_search_envelope(sandbox):
    request = AstorPreviewRequest.model_validate(payload("Around VND 8 million.", annotations={}))
    with pytest.raises(ValueError, match="candidate search budget"):
        preview_astor_trip(request)


def test_hotel_center_distance_requires_opt_in_and_actual_coordinates(sandbox):
    request = AstorPreviewRequest.model_validate(payload("Around VND 100,000.", annotations={},
                                                        search_budget_vnd=20_000_000))
    result = preview_astor_trip(request)
    assert result["status"] == "selected"
    assert all(score[0] == 1 for score in result["scores"].values())
    plan = next(p for p in result["options"] if p["label"] == result["winner"])
    itinerary = Itinerary.model_validate(plan["itinerary"])
    assert _candidate_facts("A", itinerary, Decimal("25400"), request).hotel_center_distance_km is None
    measured = request.model_copy(update={"hotel_center_metric": "pts_straight_line"})
    assert _candidate_facts("A", itinerary, Decimal("25400"), measured).hotel_center_distance_km is not None
    assert all(day.hotel is not None for day in itinerary.days)
    for day in itinerary.days:
        day.hotel.lat = day.hotel.lon = 0
    assert _candidate_facts("A", itinerary, Decimal("25400"), measured).hotel_center_distance_km is None


def test_preview_budget_exception_uses_only_opted_in_distances(sandbox):
    text = (
        "The total must not exceed VND 100,000, "
        "but we can go up to VND 20 million if the hotel is within 12 km of the city center."
    )
    request = AstorPreviewRequest.model_validate(payload(text, annotations={}))
    unmeasured = preview_astor_trip(request)
    assert unmeasured["status"] == "no_verified_candidate"
    assert any("missing:budget_cap" in reason for reason in unmeasured["rejected"].values())

    measured = preview_astor_trip(request.model_copy(update={"hotel_center_metric": "pts_straight_line"}))
    assert measured["status"] == "selected", measured["rejected"]
    facts = next(row for row in measured["candidate_facts"] if row["candidate_id"] == measured["winner"])
    assert Decimal(facts["hotel_center_distance_km"]) <= 12
    assert Decimal(facts["total_cost_vnd"]) > 100_000

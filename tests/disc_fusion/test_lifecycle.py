from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import os
import shutil
import subprocess
import sys

import pytest

from app.config import settings
from app.database.repository import TravelRepository
from app.disc_fusion.core.questionnaire import public_questions
from app.disc_fusion.integration import provision_disc_user, load_disc_profile
from app.disc_fusion.integration import prepare_fusion, effective_pts_profile
from app.disc_fusion.lifecycle import tournament, partial_approval, change_requirements, finalize, _prepared
from app.disc_fusion.session import TripSessionState, load_session
from app.modules.dataset_generator import generate_dataset
from app.modules.translator import Translator
from app.planning_service import plan_trip_disc_fusion
from app.schemas.travel import PreferenceProfile, TravelQuery
from app.modules.reranker import Reranker
from app.solver.planner_solver import PlannerSolver
import pandas as pd


@pytest.fixture(autouse=True)
def _wide_offline_time_window(monkeypatch):
    monkeypatch.setattr(settings, "max_hours_per_day", 24.0)


def _answers():
    return {q["id"]: q["options"][0]["id"] for q in public_questions()}


def _data():
    generate_dataset(users=12, attractions=80, restaurants=128, hotels=25,
                     flights=120, reviews=120, seed=7)


def test_provision_new_existing_duplicate_and_reload():
    _data()
    repo = TravelRepository()
    before = len(repo.load("users"))
    first = provision_disc_user(_answers(), {}, submission_id="submission-1", repo=repo)
    assert first["user_id"] == 13
    assert len(repo.load("users")) == before + 1
    assert load_disc_profile(13) == first["profile"]
    replay = provision_disc_user(_answers(), {}, submission_id="submission-1", repo=repo)
    assert replay["replayed"] is True
    with pytest.raises(ValueError, match="different PTS user"):
        provision_disc_user(_answers(), {}, submission_id="submission-1", user_id=1, repo=repo)
    assert len(repo.load("users")) == before + 1
    with pytest.raises(ValueError):
        provision_disc_user(_answers(), {}, submission_id="new", user_id=13, repo=repo)
    with pytest.raises(ValueError):
        provision_disc_user(_answers(), {}, submission_id="invalid", user_id=9999, repo=repo)
    existing = provision_disc_user(_answers(), {}, submission_id="existing", user_id=1, repo=repo)
    assert existing["user_id"] == 1
    assert len(repo.load("users")) == before + 1


def test_provision_concurrent_and_failed_validation():
    _data()
    repo = TravelRepository()
    with ThreadPoolExecutor(max_workers=4) as pool:
        records = list(pool.map(lambda i: provision_disc_user(_answers(), {},
                                 submission_id=f"parallel-{i}", repo=repo), range(4)))
    assert len({x["user_id"] for x in records}) == 4
    before = len(repo.load("users"))
    with pytest.raises(ValueError):
        provision_disc_user({"q1": "INVALID"}, {}, submission_id="bad", repo=repo)
    assert len(repo.load("users")) == before


def test_provision_rolls_back_profile_if_users_write_fails(monkeypatch):
    _data()
    repo = TravelRepository()
    before = len(repo.load("users"))
    allocated = before + 1
    original_replace = Path.replace
    def fail_users(self, target):
        if self.name.startswith(".users."):
            raise OSError("simulated users.csv replace failure")
        return original_replace(self, target)
    monkeypatch.setattr(Path, "replace", fail_users)
    with pytest.raises(OSError, match="simulated"):
        provision_disc_user(_answers(), {}, submission_id="write-failure", repo=repo)
    assert len(repo.load("users")) == before
    assert load_disc_profile(allocated) is None


class _RecordedClient:
    last_error = None
    last_json_source = "recorded"

    def __init__(self, data):
        self.data = data

    def invoke_json(self, prompt):
        return self.data


def test_translator_preserves_recorded_modality_and_budget_evidence():
    text = "Must visit Cham Museum. Beach is optional. 8,000,000 VND per person."
    data = {"origin": "Ha Noi", "destination": "Da Nang", "days": 3, "budget": 800,
        "preferences": [], "dislikes": [],
        "fusion_requirements": [
            {"id": "visit", "category": "attractions", "target": "visit", "operator": "contains",
             "value": "Cham Museum", "modality": "must", "evidence_span": "Must visit Cham Museum"},
            {"id": "beach", "category": "attractions", "target": "visit_type",
             "value": "beach", "modality": "optional", "evidence_span": "Beach is optional"},
            {"id": "bad", "target": "visit_type", "value": "nature", "modality": "must",
             "evidence_span": "not present"}]}
    query = Translator(_RecordedClient(data)).parse(text)
    assert query.original_text == text
    assert [r["modality"] for r in query.fusion_requirements] == ["must", "optional"]
    assert query.budget_evidence["amount"] == "8000000"
    assert query.budget_evidence["scope"] == "per_person"
    assert query.budget == round(8_000_000 / settings.usd_to_vnd, 2)
    ambiguous = Translator(_RecordedClient({**data, "fusion_requirements": []})).parse(
        "800 USD travel budget")
    assert ambiguous.budget_evidence["scope"] is None


@pytest.mark.parametrize("text,currency,scope,period", [
    ("8,000,000 VND per person", "VND", "per_person", "per_trip"),
    ("8,000,000 VND for the entire group", "VND", "per_group", "per_trip"),
    ("2,000,000 VND per day", "VND", None, "per_day"),
    ("800 USD total", "USD", "per_group", "per_trip"),
])
def test_budget_evidence_examples(text, currency, scope, period):
    data = {"origin": "Ha Noi", "destination": "Da Nang", "days": 3, "budget": 800,
            "preferences": [], "dislikes": []}
    query = Translator(_RecordedClient(data)).parse(text)
    assert (query.budget_evidence["currency"], query.budget_evidence["scope"],
            query.budget_evidence["period"]) == (currency, scope, period)


def test_mixed_currency_is_preserved_as_ambiguous():
    from app.disc_fusion.integration import adapt_request
    data = {"origin": "Ha Noi", "destination": "Da Nang", "days": 3, "budget": 800,
            "preferences": [], "dislikes": []}
    query = Translator(_RecordedClient(data)).parse("800 USD plus 2,000,000 VND")
    assert query.budget_evidence["ambiguous_multiple_amounts"] is True
    with pytest.raises(ValueError, match="multiple monetary amounts"):
        adapt_request(query, 1, budget_scope="per_group")


def test_negated_and_ambiguous_recorded_requirements():
    text = "Do not take flights. Maybe visit the beach. 800 USD total."
    data = {"origin": "Ha Noi", "destination": "Da Nang", "days": 3,
            "budget": 800, "preferences": [], "dislikes": [],
            "fusion_requirements": [
                {"id": "no_flight", "category": "flights", "target": "category_use",
                 "operator": "eq", "value": False, "modality": "must_not",
                 "evidence_span": "Do not take flights"},
                {"id": "beach", "category": "attractions", "target": "visit_type",
                 "value": "beach", "modality": "unknown",
                 "evidence_span": "Maybe visit the beach"}]}
    query = Translator(_RecordedClient(data)).parse(text)
    assert [r["modality"] for r in query.fusion_requirements] == ["must_not", "unspecified"]
    assert query.budget_evidence["scope"] == "per_group"


def test_session_lifecycle_and_isolation(monkeypatch):
    _data()
    first = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $2000", 1,
                                  top_k=15, budget_scope="per_group")
    assert first["downstream_execution"] == "completed"
    state = TripSessionState.model_validate(first["session"])
    original_ir = deepcopy(state.fused_ir)
    assert state.revision == 0
    assert original_ir["snapshot_context"]["session_id"] == state.session_id
    assert original_ir["snapshot_context"]["revision"] == 0
    assert load_session(state.session_id, 1).fused_ir == original_ir
    with pytest.raises(ValueError):
        load_session(state.session_id, 2)
    captured = {}
    original = __import__("app.modules.plan_selector", fromlist=["PlanSelector"]).PlanSelector.round_robin
    def record(self, query, plans):
        captured.update(self.context or {})
        return original(self, query, plans)
    monkeypatch.setattr("app.modules.plan_selector.PlanSelector.round_robin", record)
    selected = tournament(state.session_id, 1, 0)
    assert selected["session"]["revision"] == 1
    assert selected["tournament"]["source"] == "fallback"
    assert selected["session"]["fused_ir"] == original_ir
    assert captured["session_id"] == state.session_id
    assert captured["effective_category_weights"] == original_ir["effective_category_weights"]
    assert captured["effective_criterion_weights"] == {}
    with pytest.raises(ValueError, match="stale"):
        tournament(state.session_id, 1, 0)
    winner_plan = next(p for p in selected["options"] if p["label"] == selected["tournament"]["winner"])
    rejected_restaurant = winner_plan["itinerary"]["days"][0]["breakfast"]["restaurant_id"]
    feedback = partial_approval(state.session_id, 1, 1,
                                selected_label=selected["tournament"]["winner"],
                                approved=["hotel"], rejected=[],
                                rejected_candidates={"restaurant": [rejected_restaurant]})
    assert feedback["session"]["revision"] == 2
    assert feedback["session"]["fused_ir"] == original_ir
    assert feedback["session"]["approved_component_locks"]["hotel"]
    assert feedback["status"] in {"repaired", "requires_unlock_clarification"}
    if feedback["status"] == "requires_unlock_clarification":
        chosen = next(p for p in selected["options"] if p["label"] == selected["tournament"]["winner"])
        assert feedback["session"]["current_plan"] == chosen["itinerary"]
    else:
        from app.planning_service import _category_item_ids
        from app.schemas.travel import Itinerary
        assert _category_item_ids(Itinerary.model_validate(feedback["session"]["current_plan"]), "hotel") == feedback["session"]["approved_component_locks"]["hotel"]
    second = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $900", 1,
                                   top_k=15, budget_scope="per_group")
    assert second["session"]["session_id"] != state.session_id
    assert load_session(state.session_id, 1).query["budget"] == 2000


def test_changed_mandatory_requirement_blocks_and_revision_advances():
    _data()
    first = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $2000", 1,
                                  top_k=15, budget_scope="per_group")
    state = first["session"]
    requirements = [
        {"id": "lower", "target": "total_cost", "operator": "gte", "value": 2000,
         "unit": "USD", "measurement_scope": "per_group", "period": "per_trip", "modality": "must"},
        {"id": "upper", "target": "total_cost", "operator": "lte", "value": 1000,
         "unit": "USD", "measurement_scope": "per_group", "period": "per_trip", "modality": "must"}]
    changed = change_requirements(state["session_id"], 1, 0, requirements)
    assert changed["status"] == "requires_clarification"
    assert changed["session"]["revision"] == 1
    assert changed["session"]["fused_ir"]["snapshot_context"]["session_id"] == state["session_id"]
    assert changed["session"]["fused_ir"]["snapshot_context"]["revision"] == 1
    assert changed["session"]["fused_ir"]["snapshot_context"]["snapshot_id"] != state["fused_ir"]["snapshot_context"]["snapshot_id"]
    with pytest.raises(ValueError):
        tournament(state["session_id"], 1, 1)


def test_requirement_change_conflicting_with_approved_lock():
    _data()
    first = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $2000", 1,
                                  top_k=15, budget_scope="per_group")
    state = first["session"]
    approved = partial_approval(state["session_id"], 1, 0, approved=["hotel"], rejected=[])
    changed = change_requirements(state["session_id"], 1, 1, [{
        "id": "hotel_min", "category": "accommodation", "target": "hotel_rating",
        "operator": "gte", "value": 5, "rating_scale": "1-5", "modality": "must"}])
    assert changed["status"] == "requires_clarification"
    assert changed["lock_conflicts"] == ["hotel_min"]
    assert changed["session"]["approved_component_locks"] == approved["session"]["approved_component_locks"]


def test_soft_request_change_refuses_stale_plan_and_uses_new_effective_state():
    _data()
    first = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $2000", 1,
                                  top_k=15, budget_scope="per_group")
    session = first["session"]
    changed = change_requirements(session["session_id"], 1, 0, [{
        "id": "simple", "category": "restaurants", "target": "dining_style",
        "value": "simple", "modality": "prefer"}])
    assert changed["status"] == "request_updated"
    assert changed["session"]["current_plan"] is None
    assert _prepared(TripSessionState.model_validate(changed["session"])).weights["restaurant_cost"] == 1.0
    with pytest.raises(ValueError, match="select a plan"):
        finalize(session["session_id"], 1, 1)
    new_options = tournament(session["session_id"], 1, 1)
    assert new_options["session"]["revision"] == 2


def test_finalize_persists_only_explicit_learning_and_returning_memory():
    _data()
    first = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $2000", 1,
                                  top_k=15, budget_scope="per_group")
    state = first["session"]
    feedback = partial_approval(state["session_id"], 1, 0,
                                approved=["hotel"], rejected=[])
    final = finalize(state["session_id"], 1, 1, learned_likes=["new-memory-tag"])
    assert final["session"]["status"] == "finalized"
    repo = TravelRepository()
    row = repo.load("users").query("user_id == 1").iloc[0]
    assert "new-memory-tag" in row.preferences
    assert not repo.load("final_plans").empty
    returning = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $2000", 1,
                                      top_k=15, budget_scope="per_group")
    assert "new-memory-tag" in returning["session"]["persistent_profile_snapshot"]["likes"]


class _ZeroVector:
    client = _RecordedClient(None)
    build_source = "fixture"
    query_source = "fixture"
    def build(self, texts):
        pass
    def query(self, text):
        return [0.0, 0.0]


def test_specialty_changes_actual_reranker_scores():
    q = TravelQuery(origin="Ha Noi", destination="Da Nang", days=2, budget=800)
    neutral = PreferenceProfile(user_id=1)
    weights = {c: 0.2 for c in ["accommodation", "restaurants", "flights", "attractions", "local_mobility"]}
    criteria = {c: 0.2 for c in ["attribute_match", "rating", "budget", "diversity", "compactness"]}
    candidates = pd.DataFrame([
        {"name": "Museum", "description": "History", "tags": "history|culture", "rating": 4.5, "price": 10},
        {"name": "Forest", "description": "Nature", "tags": "nature|outdoor", "rating": 4.5, "price": 10},
    ])
    ranked = []
    for specialty in ("history", "nature"):
        disc = {"user_id": "1", "initial_state": {"category_weights": weights,
                "criterion_weights": criteria,
                "semantic_preferences": {"specialized_preferences": {
                    "attractions": {"specialty": [specialty]}}}}}
        fusion = prepare_fusion(q, 1, neutral, disc_profile=disc)
        profile, score_weights = effective_pts_profile(fusion["ir"], neutral)
        frame = Reranker(_ZeroVector()).rank_attractions(candidates, profile, weights=score_weights)
        ranked.append((frame.iloc[0]["name"], frame["rank_score"].tolist()))
    assert ranked[0][0] == "Museum"
    assert ranked[1][0] == "Forest"
    assert ranked[0][1] != ranked[1][1] or ranked[0][0] != ranked[1][0]


def test_specialized_vs_normal_and_category_weight_boundary():
    q = TravelQuery(origin="Ha Noi", destination="Da Nang", days=2, budget=800)
    neutral = PreferenceProfile(user_id=1)
    categories = ["accommodation", "restaurants", "flights", "attractions", "local_mobility"]
    criteria = {c: 0.2 for c in ["attribute_match", "rating", "budget", "diversity", "compactness"]}
    pool = pd.DataFrame([
        {"name": "Museum", "description": "History", "tags": "history", "rating": 4.5, "price": 10},
        {"name": "Forest", "description": "Nature", "tags": "nature", "rating": 4.5, "price": 10},
    ])
    def rank(semantic, vector):
        disc = {"user_id": "1", "initial_state": {"category_weights": vector,
                "criterion_weights": criteria, "semantic_preferences": semantic}}
        ir = prepare_fusion(q, 1, neutral, disc_profile=disc)["ir"]
        profile, weights = effective_pts_profile(ir, neutral)
        ranked = Reranker(_ZeroVector()).rank_attractions(pool, profile, weights=weights)
        return ranked.iloc[0]["name"], ir["effective_category_weights"]
    even = {c: 0.2 for c in categories}
    tilted = {"accommodation": 0.1, "restaurants": 0.1, "flights": 0.1,
              "attractions": 0.6, "local_mobility": 0.1}
    specialized, _ = rank({"specialized_preferences": {"attractions": {"specialty": ["history"]}}}, even)
    normal, _ = rank({"liked_attributes": ["nature"]}, even)
    tilted_rank, effective = rank({"liked_attributes": ["nature"]}, tilted)
    assert specialized == "Museum" and normal == "Forest"
    assert tilted_rank == normal and effective["attractions"] == 0.6


def test_restaurant_affordability_mapping_changes_existing_picker():
    q = TravelQuery(origin="Ha Noi", destination="Da Nang", days=1, budget=800)
    profile = PreferenceProfile(user_id=1)
    disc = {"user_id": "1", "initial_state": {
        "category_weights": {c: 0.2 for c in ["accommodation", "restaurants", "flights", "attractions", "local_mobility"]},
        "criterion_weights": None,
        "semantic_preferences": {"preferences": [{"category": "restaurants", "target": "dining_style",
                                                "value": "premium"}]}}}
    requirement = {"id": "cheap", "category": "restaurants", "target": "dining_style",
                   "value": "simple", "modality": "prefer"}
    result = prepare_fusion(q, 1, profile, disc_profile=disc, requirements=[requirement])
    prefs = result["ir"]["effective_preferences"]
    assert any(p["status"] == "overridden" and p["effective_value"] == "premium" for p in prefs)
    _, mapped = effective_pts_profile(result["ir"], profile)
    assert mapped["restaurant_cost"] == 1.0
    pool = pd.DataFrame([
        {"restaurant_id": 1, "city": "Da Nang", "name": "Premium", "cuisine": "Vietnamese",
         "price_level": 5, "rating": 5.0},
        {"restaurant_id": 2, "city": "Da Nang", "name": "Simple", "cuisine": "Vietnamese",
         "price_level": 1, "rating": 4.0},
    ])
    assert PlannerSolver._pick_restaurants(pool, 1, weights=mapped)[0].name == "Simple"


def test_trip_restaurant_preference_survives_repair():
    _data()
    requirement = {"id": "simple_meals", "category": "restaurants",
                   "target": "dining_style", "value": "simple", "modality": "prefer"}
    first = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $2000", 1,
                                  top_k=15, budget_scope="per_group", requirements=[requirement])
    assert first["downstream_execution"] == "completed"
    session = first["session"]
    assert _prepared(TripSessionState.model_validate(session)).weights["restaurant_cost"] == 1.0
    repaired = partial_approval(session["session_id"], 1, 0, approved=[], rejected=["restaurants"])
    assert repaired["session"]["fused_ir"] == session["fused_ir"]
    assert _prepared(TripSessionState.model_validate(repaired["session"])).weights["restaurant_cost"] == 1.0


def test_reject_specific_restaurant_preserves_hotel_or_reports_lock_conflict():
    _data()
    first = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $2000", 1,
                                  top_k=15, budget_scope="per_group")
    state = first["session"]
    rejected_id = state["current_plan"]["days"][0]["breakfast"]["restaurant_id"]
    result = partial_approval(state["session_id"], 1, 0, approved=["hotel"], rejected=[],
                              rejected_candidates={"restaurant": [rejected_id]})
    assert result["session"]["feedback_history"][-1]["rejected_candidates"] == {"restaurant": [rejected_id]}
    assert not result["session"]["feedback_history"][-1]["learned"].get("new_dislikes")
    if result["status"] == "repaired":
        assert all(meal is None or meal["restaurant_id"] != rejected_id
                   for day in result["session"]["current_plan"]["days"]
                   for meal in (day["breakfast"], day["lunch"], day["dinner"]))
    else:
        assert result["status"] in {"requires_unlock_clarification", "constraint_violation"}


def test_reject_specific_attraction_keeps_trip_preference():
    _data()
    first = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $2000", 1,
                                  top_k=15, budget_scope="per_group",
                                  requirements=[{"id": "history", "category": "attractions",
                                                 "target": "visit_type", "value": "lịch sử",
                                                 "modality": "prefer"}])
    state = first["session"]
    attraction_id = state["current_plan"]["days"][0]["attractions"][0]["attraction_id"]
    repaired = partial_approval(state["session_id"], 1, 0, approved=[], rejected=[],
                                rejected_candidates={"attraction": [attraction_id]})
    assert repaired["session"]["fused_ir"] == state["fused_ir"]
    assert any(p["target"] == "visit_type" and p["effective_value"] == "lịch sử"
               and p["status"] == "active" for p in repaired["session"]["fused_ir"]["effective_preferences"])
    if repaired["status"] == "repaired":
        assert attraction_id not in {a["attraction_id"] for day in repaired["session"]["current_plan"]["days"]
                                     for a in day["attractions"]}


def test_full_standalone_application_lifecycle(tmp_path):
    root = Path(__file__).resolve().parents[2]
    for name in ("app", "backend", "frontend"):
        shutil.copytree(root / name, tmp_path / name)
    code = '''
from app.config import settings
from app.modules.dataset_generator import generate_dataset
from app.disc_fusion.core.questionnaire import public_questions
from app.disc_fusion.integration import provision_disc_user
from app.planning_service import plan_trip_disc_fusion
from app.disc_fusion.lifecycle import tournament, partial_approval, finalize
from backend.server import TravelPlanHandler
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import Request, urlopen
import json
settings.ai_cli_cmd="__no_such_ai_cli__"
settings.max_hours_per_day=24.0
for key in ("use_live_flights","use_live_transport","use_live_attractions","use_live_restaurants","use_live_hotels","use_osrm"):
    setattr(settings,key,False)
server=ThreadingHTTPServer(("127.0.0.1",0),TravelPlanHandler)
thread=Thread(target=server.serve_forever,daemon=True)
thread.start()
base=f"http://127.0.0.1:{server.server_address[1]}"
def post(path,payload):
    request=Request(base+path,data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"},method="POST")
    with urlopen(request,timeout=20) as response:
        return json.load(response)
generate_dataset(users=12,attractions=80,restaurants=128,hotels=25,flights=120,reviews=120,seed=7)
answers={q["id"]:q["options"][0]["id"] for q in public_questions()}
user=post("/api/disc-onboarding",{"answers":answers,"preferences":{},"submission_id":"isolated-user"})
result=post("/api/plan",{"query":"3 days from Ha Noi to Da Nang under $2000","user_id":user["user_id"],"top_k":15,"mode":"disc_fusion","budget_scope":"per_group"})
assert result["downstream_execution"]=="completed",result
state=result["session"]
options=post("/api/tournament",{"session_id":state["session_id"],"user_id":user["user_id"],"revision":0})
winner_plan=next(p for p in options["options"] if p["label"]==options["tournament"]["winner"])
restaurant_id=winner_plan["itinerary"]["days"][0]["breakfast"]["restaurant_id"]
feedback=post("/api/partial-approval",{"session_id":state["session_id"],"user_id":user["user_id"],"revision":1,"selected_label":options["tournament"]["winner"],"approved":[],"rejected":[],"rejected_candidates":{"restaurant":[restaurant_id]}})
assert feedback["status"]=="repaired",feedback["status"]
end=post("/api/accept-plan",{"session_id":state["session_id"],"user_id":user["user_id"],"revision":2})
assert end["session"]["status"]=="finalized"
server.shutdown()
server.server_close()
print("standalone lifecycle complete")
'''
    env = {**os.environ, "PYTHONPATH": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONIOENCODING": "utf-8"}
    interpreter = ["py", "-3.12"] if os.name == "nt" else [sys.executable]
    run = subprocess.run([*interpreter, "-c", code], cwd=tmp_path,
                         env=env, capture_output=True, text=True, timeout=45)
    assert run.returncode == 0, run.stderr
    assert "standalone lifecycle complete" in run.stdout

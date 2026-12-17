"""ASTOR inside generation: compiler, lexicographic CP-SAT tiers, restaurants, and the web session."""

from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from app.config import settings
from app.disc_fusion.core.astor_execution import compile_astor, hard_violations
from app.disc_fusion.core.astor_lexicographic import CandidateFacts
from app.schemas.travel import PreferenceProfile, TravelQuery
from app.solver.planner_solver import PlannerSolver
from tests.disc_fusion.test_astor_lexicographic import TARGET, handoff_for

MUSEUM_MUST = dict(id="museum", target="visit_type", operator="contains", value="bảo tàng",
                   modality="must", category="attractions")
NIGHT_NOT = dict(id="no_night", target="visit_type", operator="contains", value="đời sống đêm",
                 modality="must_not", category="attractions")
BEACH = dict(id="beach", target="visit_type", operator="contains", value="biển",
             modality="prefer", category="attractions")
NATURE = dict(id="nature", target="visit_type", operator="contains", value="thiên nhiên",
              modality="prefer", category="attractions")
SEAFOOD_MUST = dict(id="seafood", target="cuisine", operator="contains", value="Hải sản",
                    modality="must", category="restaurants")
FRENCH_NOT = dict(id="no_french", target="cuisine", operator="contains", value="Pháp",
                  modality="must_not", category="restaurants")


def test_compiler_separates_generation_from_post_solve_checks():
    compiled = compile_astor(handoff_for(MUSEUM_MUST, NIGHT_NOT, BEACH, TARGET, SEAFOOD_MUST, FRENCH_NOT))
    view = compiled.directives.solver_view()
    assert view["require_tags"] == ["bảo tàng"]
    assert view["forbid_tags"] == ["đời sống đêm"]
    assert view["require_cuisines"] == ["hải sản"]
    assert view["forbid_cuisines"] == ["pháp"]
    assert view["soft_tag_tiers"] == [[{"id": "beach", "value": "biển", "negated": False}]]
    summary = compiled.directives.summary()
    assert set(summary["compiled_into_generation"]) == {"museum", "no_night", "beach", "seafood", "no_french"}
    assert set(summary["checked_after_generation"]) == {"CTX_BUDGET", "budget_target"}
    assert summary["hard_cost_cap_vnd"] == "8500000"
    assert summary["soft_cost_targets_vnd"] == {"budget_target": "7500000"}


def test_compiler_rejects_contradictory_hard_conditions():
    contradiction = dict(MUSEUM_MUST, id="no_museum", modality="must_not")
    # Fusion already flags the clash; the compiler refuses that handoff.
    with pytest.raises(ValueError, match="requires_clarification"):
        compile_astor(handoff_for(MUSEUM_MUST, contradiction))


def test_hard_violations_match_the_ranker_semantics():
    compiled = compile_astor(handoff_for(MUSEUM_MUST, NIGHT_NOT))
    ok = CandidateFacts(candidate_id="ok", total_cost_vnd=Decimal(8_000_000), visit_types={"bảo tàng"})
    night = CandidateFacts(candidate_id="night", total_cost_vnd=Decimal(8_000_000),
                           visit_types={"bảo tàng", "đời sống đêm"})
    pricey = CandidateFacts(candidate_id="pricey", total_cost_vnd=Decimal(9_000_000), visit_types={"bảo tàng"})
    assert hard_violations(compiled, ok) == []
    assert hard_violations(compiled, night) == ["hard:no_night"]
    assert hard_violations(compiled, pricey) == ["hard:CTX_BUDGET"]


def _attractions():
    rows = [
        # id, tags, price, rating: the two best-rated items carry none of the requested types.
        (1, "lịch sử", 0, 4.9), (2, "kiến trúc", 0, 4.8), (3, "bảo tàng", 0, 3.0),
        (4, "biển", 0, 3.1), (5, "thiên nhiên", 0, 3.2), (6, "đời sống đêm|lịch sử", 0, 5.0),
    ]
    return pd.DataFrame([{
        "attraction_id": i, "city": "Đà Nẵng", "name": f"A{i}", "description": "", "tags": tags,
        "price": price, "duration": 1, "opening_hours": "00:00-23:59", "rating": rating,
        "lat": 16.0 + i / 100, "lon": 108.2,
    } for i, tags, price, rating in rows])


def _pick(astor, *, days=1, cap=2):
    query = TravelQuery(origin="Hà Nội", destination="Đà Nẵng", days=days, budget=1000, occupancy=1)
    solver = PlannerSolver()
    picked = solver._pick_attractions(_attractions(), query, PreferenceProfile(user_id=1), None, None, [],
                                      strategy="discovery", daily_cap=cap, astor=astor)
    return {row["attraction_id"] for row in picked}, solver.last_solver_info


def test_cpsat_without_astor_keeps_the_original_objective():
    picked, info = _pick(None)
    assert picked == {6, 1}
    assert info["path"] == "cpsat"


def test_cpsat_enforces_hard_types_and_orders_soft_tiers():
    picked, info = _pick({"require_tags": ["bảo tàng"], "forbid_tags": ["đời sống đêm"]})
    assert 3 in picked and 6 not in picked
    assert info["path"] == "cpsat_astor"

    beach_first = {"soft_tag_tiers": [[{"id": "beach", "value": "biển", "negated": False}],
                                      [{"id": "nature", "value": "thiên nhiên", "negated": False}]],
                   "require_tags": ["bảo tàng"]}
    picked, info = _pick(beach_first)
    # Two slots: the museum is mandatory, the remaining slot goes to the higher soft tier.
    assert picked == {3, 4}
    assert [stage["stage"] for stage in info["astor"]["stages"]] == ["soft_tier_1", "soft_tier_2", "pts_objective"]

    nature_first = {**beach_first, "soft_tag_tiers": beach_first["soft_tag_tiers"][::-1]}
    assert _pick(nature_first)[0] == {3, 5}


def test_cpsat_reports_a_required_type_missing_from_the_pool():
    picked, info = _pick({"require_tags": ["phiêu lưu"]})
    assert info["astor"]["unsatisfiable_required_tags"] == ["phiêu lưu"]
    assert picked  # still a plan; the post-solve check rejects it honestly


def test_restaurants_follow_required_and_forbidden_cuisines():
    meals = pd.DataFrame([{
        "restaurant_id": i, "city": "Đà Nẵng", "name": f"R{i}", "cuisine": cuisine, "price_level": 2,
        "rating": rating, "lat": 16.0, "lon": 108.2,
    } for i, cuisine, rating in [(1, "Pháp", 5.0), (2, "Việt Nam", 4.5), (3, "Ý", 4.4), (4, "Hải sản", 3.0)]])
    plain = PlannerSolver._pick_restaurants(meals, 1)
    assert "Pháp" in {meal.cuisine for meal in plain}
    picked = PlannerSolver._pick_restaurants(meals, 1, astor={"require_cuisines": ["hải sản"],
                                                              "forbid_cuisines": ["pháp"]})
    cuisines = [meal.cuisine for meal in picked]
    assert len(picked) == 3 and "Pháp" not in cuisines and "Hải sản" in cuisines


# ---------------------------------------------------------------- web session

@pytest.fixture
def offline_data(monkeypatch):
    from app.modules.dataset_generator import generate_dataset

    monkeypatch.setattr(settings, "max_hours_per_day", 24.0)
    generate_dataset(users=12, attractions=80, restaurants=128, hotels=25, flights=120, reviews=120, seed=7)


def _astor_session(requirements):
    from app.disc_fusion.lifecycle import change_requirements
    from app.planning_service import plan_trip_disc_fusion

    first = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $2000", 1, top_k=15, budget_scope="per_group")
    session_id = first["session"]["session_id"]
    changed = change_requirements(session_id, 1, 0, requirements)
    return session_id, changed


def _tags(plan):
    return {tag for day in plan["days"] for item in day["attractions"] for tag in item["tags"]}


def test_session_runs_astor_where_the_legacy_gate_blocks(offline_data):
    from app.disc_fusion.lifecycle import finalize, partial_approval, tournament

    session_id, changed = _astor_session([MUSEUM_MUST, NIGHT_NOT])
    assert changed["status"] == "unsupported_legacy_execution"
    with pytest.raises(ValueError, match="unsupported_legacy_execution"):
        tournament(session_id, 1, 1)

    result = tournament(session_id, 1, 1, selector="astor")
    assert result["downstream_consumer"] == "rank_completed_plans"
    assert result["tournament"]["status"] == "selected"
    assert result["session"]["selector"] == "astor"
    for option in result["options"]:
        tags = _tags(option["itinerary"])
        assert "bảo tàng" in tags and "đời sống đêm" not in tags
    winner = result["tournament"]["winner"]
    assert result["session"]["current_plan"] == next(
        o["itinerary"] for o in result["options"] if o["label"] == winner)

    plan = result["session"]["current_plan"]
    museums = [a["attraction_id"] for d in plan["days"] for a in d["attractions"] if "bảo tàng" in a["tags"]]
    repaired = partial_approval(session_id, 1, 2, selected_label=winner, approved=[], rejected=[],
                                rejected_candidates={"attraction": museums[:1]})
    assert repaired["astor_violations"] == []
    assert repaired["status"] == "repaired"
    assert "bảo tàng" in _tags(repaired["session"]["current_plan"])
    assert finalize(session_id, 1, 3)["session"]["status"] == "finalized"


def test_session_repair_that_loses_a_hard_type_is_not_finalizable(offline_data, monkeypatch):
    from app.disc_fusion import lifecycle

    session_id, _ = _astor_session([MUSEUM_MUST])
    result = lifecycle.tournament(session_id, 1, 1, selector="astor")
    winner = result["tournament"]["winner"]
    every_museum = sorted({a["attraction_id"] for o in result["options"] for d in o["itinerary"]["days"]
                           for a in d["attractions"] if "bảo tàng" in a["tags"]})
    # Remove the re-admission step so that rejecting every museum empties the pool of that type.
    monkeypatch.setattr("app.disc_fusion.astor_planning.cover_required_types", lambda prep, directives: (prep, {}))
    pool = lifecycle._prepared(lifecycle.load_session(session_id, 1)).candidates["attractions"]
    every_museum += [int(i) for i, tags in zip(pool["attraction_id"], pool["tags"]) if "bảo tàng" in str(tags)]
    repaired = lifecycle.partial_approval(session_id, 1, 2, selected_label=winner, approved=[], rejected=[],
                                          rejected_candidates={"attraction": sorted(set(every_museum))})
    assert repaired["astor_violations"] == ["hard:museum"]
    assert repaired["status"] == "constraint_violation"
    with pytest.raises(ValueError, match="constraint_violation"):
        lifecycle.finalize(session_id, 1, 3)


def test_finalize_rechecks_hard_conditions(offline_data):
    from app.disc_fusion import lifecycle
    from app.disc_fusion.session import load_session, save_session

    session_id, _ = _astor_session([NIGHT_NOT])
    lifecycle.tournament(session_id, 1, 1, selector="astor")
    state = load_session(session_id, 1)
    plan = state.current_plan
    plan["days"][0]["attractions"][0]["tags"] = ["đời sống đêm"]
    state.revision += 1
    save_session(state, state.revision - 1)
    with pytest.raises(ValueError, match="hard:no_night"):
        lifecycle.finalize(session_id, 1, state.revision)
    assert load_session(session_id, 1).status == "tournament"  # nothing was finalized


def test_astor_selector_falls_back_to_the_legacy_tournament_when_nothing_to_compile(offline_data):
    from app.disc_fusion.lifecycle import tournament
    from app.planning_service import plan_trip_disc_fusion

    first = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $2000", 1, top_k=15, budget_scope="per_group")
    result = tournament(first["session"]["session_id"], 1, 0, selector="astor")
    # The session IR only carries the legacy budget cap, which ASTOR compiles; ASTOR therefore runs.
    assert result["session"]["selector"] == "astor"
    assert result["tournament"]["selector"] == "astor"


# ---------------------------------------------------------------- HTTP preview

def test_http_preview_astor_generation_finds_a_type_the_top_k_cut(tmp_path, monkeypatch):
    from backend.server import TravelPlanHandler
    from scripts.init_local_sandbox import initialize

    data = initialize(tmp_path / "sandbox", today=date(2026, 12, 5))
    monkeypatch.setattr(settings, "sandbox_mode", True)
    monkeypatch.setattr(settings, "generated_dir", data)
    monkeypatch.setattr(settings, "google_api_key", None)
    text = "The total budget cannot exceed VND 20 million. We must visit a museum."
    annotations = {"conditions": [{"id": "museum", "target": "visit_type", "operator": "contains",
                                   "value": "museum", "modality": "must",
                                   "evidence_span": "We must visit a museum"}]}
    results = {}
    for generation in ("legacy", "astor"):
        handler = object.__new__(TravelPlanHandler)
        handler.path = "/api/astor-preview"
        handler._read_json = lambda g=generation: {
            "query": text, "annotations": annotations, "top_k": 15, "generation": g,
            "trip": {"origin": "Ho Chi Minh City", "destination": "Da Nang", "days": 3,
                     "occupancy": 2, "depart_date": "2026-12-15"}}
        sent = []
        handler._send_json = lambda data, status=200: sent.append((data, status))
        handler.do_POST()
        assert sent[0][1] == 200, sent[0][0]
        results[generation] = sent[0][0]
    # Retrieval keeps 15 attractions and none is a museum: the original generation cannot comply.
    assert results["legacy"]["status"] == "no_verified_candidate"
    astor = results["astor"]
    assert astor["generation"] == "astor" and astor["status"] == "selected"
    assert astor["candidate_coverage"]["added"]["museum"]
    assert "museum" in astor["directives"]["compiled_into_generation"]

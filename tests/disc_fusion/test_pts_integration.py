from copy import deepcopy
import os
from pathlib import Path
import shutil
import subprocess
import sys

from app.disc_fusion.core.questionnaire import public_questions
from app.disc_fusion.core.fusion_numeric import _empty
from decimal import Decimal
from app.disc_fusion.integration import (
    adapt_request, load_disc_profile, onboard_disc_user, prepare_fusion, profile_for_fusion,
)
from app.modules.dataset_generator import generate_dataset
from app.planning_service import plan_trip_disc_fusion
from app.schemas.travel import PreferenceProfile, TravelQuery


def _query():
    return TravelQuery(origin="Ha Noi", destination="Da Nang", days=3,
                       budget=1100, occupancy=2, preferences=["history"])


def test_disc_onboarding_round_trip_and_no_profile_mutation(tmp_path):
    questions = public_questions()
    answers = {q["id"]: q["options"][0]["id"] for q in questions}
    profile = onboard_disc_user(77, answers, {"preferred_attraction_themes": ["history"]}, tmp_path)
    assert load_disc_profile(77, tmp_path) == profile
    original = deepcopy(profile)
    legacy = PreferenceProfile(user_id=77, likes=["beach"])
    adapted = profile_for_fusion(77, legacy, profile)
    result = prepare_fusion(_query(), 77, legacy, disc_profile=adapted, budget_scope="per_group")
    assert result["ir"]["schema_version"] == "1.1"
    assert result["ir"]["user_id"] == "77"
    assert profile == original


def test_request_scope_and_unsupported_mandatory_preserved():
    legacy = PreferenceProfile(user_id=1, likes=["history"])
    q = _query()
    request = adapt_request(q, 1, budget_scope="per_person")
    assert request.trip_context.budget.scope == "per_person"
    result = prepare_fusion(q, 1, legacy, budget_scope="per_person")
    assert result["ir"]["trip_context"]["budget"]["scope"] == "per_person"
    assert "CTX_BUDGET" in result["compatibility"]["unsupported_requirements"]
    assert result["status"] == "unsupported_legacy_execution"
    requirement = {"id": "hotel_cap", "category": "accommodation", "target": "hotel_rating",
                   "operator": "gte", "value": 5, "rating_scale": "1-5", "modality": "must"}
    result = prepare_fusion(q, 1, legacy, requirements=[requirement], budget_scope="per_group")
    assert any(c["constraint_id"] == "hotel_cap" for c in result["ir"]["constraint_candidates"])
    assert "hotel_cap" in result["compatibility"]["unsupported_requirements"]


def test_mandatory_contradiction_blocks_before_retrieval(monkeypatch):
    from app.modules.search import SearchEngine
    from app.modules.preference_encoder import PreferenceEncoder

    def forbidden(*args, **kwargs):
        raise AssertionError("retrieval must not run")

    monkeypatch.setattr(SearchEngine, "all_candidates", forbidden)
    monkeypatch.setattr(PreferenceEncoder, "encode", lambda self, user_id: PreferenceProfile(user_id=user_id))
    requirements = [
        {"id": "low", "target": "total_cost", "operator": "lte", "value": 100,
         "unit": "VND", "measurement_scope": "per_group", "period": "per_trip", "modality": "must"},
        {"id": "high", "target": "total_cost", "operator": "gte", "value": 200,
         "unit": "VND", "measurement_scope": "per_group", "period": "per_trip", "modality": "must"},
    ]
    result = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $1100", 1,
                                   requirements=requirements, budget_scope="per_group")
    assert result["status"] == "requires_clarification"
    assert result["downstream_execution"] == "blocked"


def test_real_pipeline_reachability_offline():
    generate_dataset(users=12, attractions=80, restaurants=50, hotels=25,
                     flights=120, reviews=120, seed=7)
    result = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $1100", 1,
                                   top_k=15, budget_scope="per_group")
    assert result["status"] == "ready_with_pending_data_binding"
    assert result["downstream_execution"] == "completed"
    assert result["plan"]["itinerary"]["days"]
    assert result["plan"]["itinerary"]["constraints_passed"]["budget"] in (True, False)


def test_no_flight_is_preserved_and_legacy_execution_blocked():
    result = prepare_fusion(_query(), 1, PreferenceProfile(user_id=1),
                            excluded_categories=["flights"], budget_scope="per_group")
    assert result["ir"]["category_applicability"]["flights"] == "not_applicable"
    assert "no_flight_legacy_planner" in result["compatibility"]["unsupported_requirements"]
    assert result["status"] == "unsupported_legacy_execution"


def test_disc_modules_run_without_sibling_checkout(tmp_path):
    root = Path(__file__).resolve().parents[2]
    package = tmp_path / "app"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    shutil.copytree(root / "app" / "disc_fusion", package / "disc_fusion")
    code = ("from app.disc_fusion.core.simulator import generate_simulated_users; "
            "from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion; "
            "u=generate_simulated_users(5,42)[0]; "
            "ir=PreferenceConstraintFusion().fuse(u, {'request_id':'isolated','user_id':u.user_id,'trip_context':{},'requirements':[]}); "
            "assert ir.schema_version == '1.1'")
    env = {**os.environ, "PYTHONPATH": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path,
                            env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_integer_domain_strict_and_excluded_values():
    assert _empty([("gt", Decimal(2)), ("lt", Decimal(3))], integer_domain=True)[0]
    assert _empty([("gte", Decimal(2)), ("lte", Decimal(3)),
                   ("neq", Decimal(2)), ("neq", Decimal(3))], integer_domain=True)[0]
    assert not _empty([("gte", Decimal(2)), ("lte", Decimal(3)),
                       ("neq", Decimal(2))], integer_domain=True)[0]

from app.database.repository import TravelRepository
from app.modules.dataset_generator import generate_dataset
from app.modules.preference_encoder import PreferenceEncoder
from app.modules.reranker import Reranker
from app.modules.search import SearchEngine
from app.modules.translator import Translator
from app.planning_service import plan_trip
from app.solver.planner_solver import PlannerSolver


def test_group_cost_counts_meals_per_person_and_hotel_per_night():
    import pandas as pd

    from app.schemas.travel import PreferenceProfile, TravelQuery

    candidates = {
        "flights": pd.DataFrame(), "return_flights": pd.DataFrame(),
        "attractions": pd.DataFrame(),
        "hotels": pd.DataFrame([{"hotel_id": 1, "city": "Đà Nẵng", "name": "Test Hotel",
                                  "room_type": "phòng riêng", "occupancy": 2,
                                  "price_per_night": 10, "rating": 4.0}]),
        "restaurants": pd.DataFrame([{"restaurant_id": 1, "city": "Đà Nẵng", "name": "Test Food",
                                       "cuisine": "Việt Nam", "price_level": 1, "rating": 4.0}]),
    }
    profile = PreferenceProfile(user_id=1)
    one = PlannerSolver().solve(TravelQuery(origin="Đà Nẵng", destination="Đà Nẵng", days=2,
                                             budget=500, occupancy=1), profile, candidates)
    two = PlannerSolver().solve(TravelQuery(origin="Đà Nẵng", destination="Đà Nẵng", days=2,
                                             budget=500, occupancy=2), profile, candidates)
    assert one.total_cost == 46
    assert two.total_cost == 82
    assert not any(day.hotel is None for day in two.days)


def test_disc_demo_prompt_uses_da_nang_candidates_and_flags_missing_flights():
    from app.config import settings
    from app.disc_fusion.core.questionnaire import public_questions
    from app.disc_fusion.integration import provision_disc_user
    from app.planning_service import plan_trip_disc_fusion
    from tests.test_translator import PDF_DEMO_PROMPT

    generate_dataset(users=3, attractions=80, restaurants=80, hotels=32, flights=80, reviews=30, seed=7)
    (settings.generated_dir / "flights.csv").unlink()
    answers = {q["id"]: q["options"][0]["id"] for q in public_questions()}
    user = provision_disc_user(answers, {}, submission_id="demo-prompt-test")
    result = plan_trip_disc_fusion(PDF_DEMO_PROMPT, user["user_id"], top_k=15)

    assert result["downstream_execution"] == "constraint_violation"
    assert result["plan"]["query"]["origin"] == "TP Hồ Chí Minh"
    assert result["plan"]["query"]["destination"] == "Đà Nẵng"
    assert result["plan"]["query"]["occupancy"] == 2
    assert result["plan"]["query"]["cuisine"] is None
    assert result["plan"]["candidate_counts"]["hotels"] > 0
    assert result["plan"]["candidate_counts"]["attractions"] > 0
    assert result["plan"]["itinerary"]["constraints_passed"]["flight"] is False
    assert "CHƯA HOÀN CHỈNH" in result["plan"]["rendered"]


def test_pipeline_smoke():
    generate_dataset(users=12, attractions=80, restaurants=50, hotels=25, flights=120, reviews=120, seed=7)
    query = Translator().parse("Lập kế hoạch du lịch 3 ngày từ Hà Nội đến Đà Nẵng dưới $1100. Tôi thích lịch sử, kiến trúc và hải sản.")
    profile = PreferenceEncoder(TravelRepository()).encode(user_id=1)
    candidates = SearchEngine(TravelRepository()).all_candidates(query)
    candidates["attractions"] = Reranker().rank_attractions(candidates["attractions"], profile, top_k=15)
    itinerary = PlannerSolver().solve(query, profile, candidates)

    assert itinerary.query.destination == "Đà Nẵng"
    assert itinerary.days
    assert len(itinerary.days) == 3
    assert "budget" in itinerary.constraints_passed


def test_planning_service_returns_rendered_answer():
    generate_dataset(users=12, attractions=80, restaurants=50, hotels=25, flights=120, reviews=120, seed=7)
    result = plan_trip(
        query_text="Lap ke hoach du lich 3 ngay tu Ha Noi den Da Nang duoi 1100 USD. Toi thich lich su va hai san.",
        user_id=1,
        top_k=15,
    )

    assert result.rendered
    assert result.query.days == 3
    assert result.metrics["ty_le_dat_rang_buoc"] >= 0

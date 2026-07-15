from app.database.repository import TravelRepository
from app.modules.dataset_generator import generate_dataset
from app.modules.preference_encoder import PreferenceEncoder
from app.modules.reranker import Reranker
from app.modules.search import SearchEngine
from app.modules.translator import Translator
from app.planning_service import plan_trip
from app.solver.planner_solver import PlannerSolver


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

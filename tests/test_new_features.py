"""Unit test cho các module thêm mới: tiền tệ, ngày, provider util, rerank động,
plan selector, khảo sát, chuẩn hoá chuyến bay. Tất cả tất định, không cần mạng/CLI."""

import datetime

import pandas as pd

from app.config import settings
from app.modules.flight_provider import _rows_to_frame as flight_rows
from app.modules.onboarding_survey import build_survey_result
from app.modules.plan_selector import PlanSelector
from app.modules.reranker import Reranker
from app.schemas.travel import PreferenceProfile, TravelQuery
from app.utils.dates import parse_depart_date
from app.utils.money import budget_text_to_usd, format_vnd
from app.utils.providers import atomic_write_json, clamp_int, near_city, num, slug, valid_vn_coord


# ----- Tiền tệ -----
def test_format_vnd_basic():
    assert format_vnd(0) == "0₫"
    assert format_vnd(47.5).endswith("₫")


def test_budget_parse_vnd_and_usd():
    assert budget_text_to_usd("dưới 30 triệu") == round(30_000_000 / settings.usd_to_vnd, 2)
    assert budget_text_to_usd("25tr") == round(25_000_000 / settings.usd_to_vnd, 2)
    assert budget_text_to_usd("dưới 1200 USD") == 1200.0
    assert budget_text_to_usd("$800") == 800.0
    assert budget_text_to_usd("không có số ngân sách") is None


# ----- Ngày khởi hành -----
def test_parse_depart_date():
    base = datetime.date(2026, 7, 12)
    assert parse_depart_date("đi ngày 25/7", base) == "2026-07-25"
    assert parse_depart_date("bay 25 tháng 7", base) == "2026-07-25"
    assert parse_depart_date("ngày mai", base) == "2026-07-13"
    assert parse_depart_date("tuần sau", base) == "2026-07-19"
    assert parse_depart_date("5 ngày nữa", base) == "2026-07-17"
    assert parse_depart_date("đi 01/08/2026", base) == "2026-08-01"
    assert parse_depart_date("không có ngày", base) is None


# ----- Provider util -----
def test_provider_helpers():
    assert num("28") == 28.0
    assert num("giá 28.5 usd") == 28.5
    assert num(None) is None
    assert num(True) is None
    assert slug("Đà Nẵng") == "da_nang"
    assert clamp_int("9", 1, 5, 2) == 5
    assert clamp_int(None, 1, 5, 7) == 7
    assert valid_vn_coord(16.0, 108.0) is True
    assert valid_vn_coord(50.0, 108.0) is False
    assert near_city("Đà Nẵng", 16.05, 108.20, 45) is True
    assert near_city("Đà Nẵng", 21.03, 105.85, 45) is False  # Hà Nội cách xa


def test_atomic_write(tmp_path):
    import json

    p = tmp_path / "x.json"
    atomic_write_json(p, {"a": 1})
    assert json.loads(p.read_text(encoding="utf-8")) == {"a": 1}


# ----- Khảo sát MCQ -> profile + weights -----
def test_survey_mapping():
    r = build_survey_result({"q1": "B", "q2": "A", "q3": "A", "q4": "D", "q5": "A"})
    assert "lịch sử" in r["likes"]
    assert r["strategy"] == "cost_efficient"
    assert r["budget_level"] == "tiết kiệm"
    assert "đông đúc" in r["dislikes"]
    assert r["weights"]["cost"] == 1.5  # Q2 A(1.0) + Q3 A(0.5)


# ----- Rerank ĐỘNG theo trọng số -----
def _sample_attractions():
    return pd.DataFrame(
        [
            {"attraction_id": 1, "name": "Bảo tàng", "description": "lịch sử", "tags": "lịch sử", "price": 0.0, "rating": 4.5},
            {"attraction_id": 2, "name": "Khu vui chơi", "description": "đắt", "tags": "gia đình", "price": 30.0, "rating": 4.5},
        ]
    )


def test_rerank_default_matches_old_formula():
    df = _sample_attractions()
    prof = PreferenceProfile(user_id=1, likes=["lịch sử"], dislikes=[], summary="lịch sử")
    ranked = Reranker().rank_attractions(df, prof, top_k=2, weights={})
    top = ranked.iloc[0]
    assert top["name"] == "Bảo tàng"  # khớp tag "lịch sử" -> hạng nhất


def test_rerank_cost_weight_penalizes_price():
    df = _sample_attractions()
    prof = PreferenceProfile(user_id=1, likes=["gia đình"], dislikes=[], summary="")
    base = Reranker().rank_attractions(df.copy(), prof, top_k=2, weights={})
    costed = Reranker().rank_attractions(df.copy(), prof, top_k=2, weights={"cost": 3.0})
    b_base = base[base.name == "Khu vui chơi"]["rank_score"].iloc[0]
    b_cost = costed[costed.name == "Khu vui chơi"]["rank_score"].iloc[0]
    assert b_cost < b_base  # trọng số cost làm tụt điểm điểm có phí


# ----- Plan selector (fallback, không cần CLI) -----
def _plan(label, pref, cost, dist, cons):
    return {
        "label": label,
        "title": label,
        "summary": {
            "preference_match": pref,
            "total_cost": cost,
            "total_travel_distance_km": dist,
            "constraint_pass_rate": cons,
            "budget_accuracy": 1.0,
            "diversity": 0.3,
        },
        "categories": {},
    }


def test_plan_selector_fallback_picks_better():
    q = TravelQuery(origin="Hà Nội", destination="Đà Nẵng", days=3, budget=1000)
    good = _plan("A", 0.8, 900, 30, 1.0)
    bad = _plan("B", 0.2, 900, 120, 0.5)
    result = PlanSelector().round_robin(q, [good, bad])
    assert result["winner"] == "A"
    assert result["source"] == "fallback"  # CLI không có trong test


# ----- Chuẩn hoá chuyến bay -----
def test_smart_tournament_offline():
    from app.modules.dataset_generator import generate_dataset
    from app.planning_service import smart_tournament

    generate_dataset(users=12, attractions=80, restaurants=50, hotels=25, flights=120, reviews=120, seed=7)
    r = smart_tournament("3 ngày từ Hà Nội đến Đà Nẵng dưới 25 triệu, thích lịch sử", user_id=1, top_k=15)
    labels = [o["label"] for o in r["options"]]
    assert r["recommended"] in labels
    assert r["tournament"]["source"] == "fallback"     # test không có CLI
    assert len(r["tournament"]["matchups"]) >= 6        # round-robin 4 phương án


def test_progress_tracking():
    from app.planning_service import _set_progress, get_progress

    _set_progress("job-x", "đang chạy", 50)
    assert get_progress("job-x")["pct"] == 50
    assert get_progress("không-tồn-tại") == {}


def test_flight_dedup():
    q = TravelQuery(origin="TP Hồ Chí Minh", destination="Đà Nẵng", days=3, budget=1000)
    rows = [
        {"airline": "VietJet", "departure_time": "2026-07-20T08:00", "arrival_time": "2026-07-20T09:20", "price_usd": 30},
        {"airline": "VietJet", "departure_time": "2026-07-20T08:00", "arrival_time": "2026-07-20T09:20", "price_usd": 30},  # trùng
    ]
    df = flight_rows(rows, q)
    assert len(df) == 1  # đã khử trùng


def test_flight_rows_normalization():
    q = TravelQuery(origin="TP Hồ Chí Minh", destination="Đà Nẵng", days=3, budget=1000)
    rows = [
        {"airline": "VietJet", "departure_time": "2026-07-20T08:00", "arrival_time": "2026-07-20T09:20", "price_usd": 40},
        {"airline": "X", "price_usd": -5},        # giá âm -> loại
        {"airline": "Y", "price_usd": 99999},     # quá vô lý -> loại
        {"airline": "Bamboo", "price_usd": 30},
    ]
    df = flight_rows(rows, q)
    assert len(df) == 2                            # 2 vé hợp lệ
    assert df.iloc[0]["price"] == 30               # sắp rẻ nhất trước
    assert (df["origin"] == "TP Hồ Chí Minh").all()  # ép đúng tuyến

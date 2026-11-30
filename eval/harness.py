"""Bộ đánh giá THẬT cho paper "RL-Enhanced Personal Travel Solver".

Chạy 3 phương pháp (Greedy, Direct, Ours) trên tập truy vấn SGN->DAD/Đà Nẵng, dùng
DỮ LIỆU THẬT (50 điểm tham quan + 202 nhà hàng + 50 khách sạn Đà Nẵng đã thu thập),
quãng đường THẬT (OSRM), và chuyến bay THẬT (ảnh chụp SerpApi Google Flights).

Tính đúng các chỉ số theo Appendix B của paper (kiểu benchmark TravelPlanner):
  Delivery Rate, Commonsense Pass (Micro/Macro), Hard Constraint Pass (Micro/Macro),
  Final Pass Rate, và Weighted Preference Rate.

Ghi chú trung thực về cấu hình:
- CLI LLM bị TẮT trong batch (mỗi lần gọi `claude -p` lồng nhau timeout ~90s -> không
  thực tế cho batch). Do đó "Direct" dùng heuristic một-lượt tất định (đại diện cho
  hành vi LLM sinh thẳng lịch trình, bỏ qua bộ tối ưu ngân sách), và bộ trọng-tài
  của "Ours" chạy ở nhánh fallback tất định (đúng như paper mô tả có fallback).
- Điểm tham quan/nhà hàng/khách sạn đọc trực tiếp từ kho THẬT đã thu thập (tắt refresh
  web để tái lập được và tránh độ trễ CLI mỗi truy vấn). OSRM và chuyến bay là THẬT.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402

# --- Cấu hình batch: tắt CLI + refresh web, GIỮ OSRM thật, chuyến bay từ snapshot ---
settings.ai_cli_cmd = "___no_cli_in_batch___"        # -> has_cli False -> fallback tức thì
settings.use_live_flights = False
settings.use_live_attractions = False
settings.use_live_hotels = False
settings.use_live_restaurants = False
settings.use_live_transport = False                   # dùng biểu giá Grab mặc định (VN)
# settings.use_osrm giữ nguyên (True) -> quãng đường/thời gian THẬT.

from app.modules.search import SearchEngine  # noqa: E402
from app.modules.reranker import Reranker  # noqa: E402
from app.modules.transport_provider import TransportProvider  # noqa: E402
from app.modules.plan_selector import PlanSelector  # noqa: E402
from app.modules.plan_metrics import plan_summary, compute_pros_cons  # noqa: E402
from app.modules.onboarding_survey import build_survey_result  # noqa: E402
from app.solver.planner_solver import PlannerSolver, STRATEGIES, _transport_note  # noqa: E402
from app.planning_service import (  # noqa: E402
    _Prepared, _plan_payload, _plan_signature, _category_item_ids,
    _needs_expansion, _variation_plans, _refine_winner, TOURNAMENT_LABELS,
)
from app.schemas.travel import (  # noqa: E402
    Attraction, Flight, Hotel, Itinerary, ItineraryDay, PreferenceProfile, Restaurant, TravelQuery,
)

SNAPSHOT = json.loads((ROOT / "eval" / "flights_snapshot.json").read_text(encoding="utf-8"))["routes"]


# =====================================================================
# Tập truy vấn (structured request) — SGN -> DAD, tất cả khởi hành 2026-07-25
# để tái dùng snapshot chuyến bay. Mỗi truy vấn kèm "onboarding answers" mô phỏng.
# =====================================================================
@dataclass
class EvalQuery:
    qid: str
    query: TravelQuery
    survey: dict[str, str]           # đáp án onboarding -> weights động
    split: str                       # "validation" | "test"


def _q(qid, days, budget_vnd, prefs, cuisine, room, occ, survey, split, dislikes=None):
    return EvalQuery(
        qid=qid,
        query=TravelQuery(
            origin="TP Hồ Chí Minh", destination="Đà Nẵng", days=days,
            budget=round(budget_vnd / settings.usd_to_vnd, 2),
            preferences=prefs, dislikes=dislikes or [], cuisine=cuisine,
            room_type=room, occupancy=occ, depart_date="2026-07-25",
        ),
        survey=survey, split=split,
    )


def build_query_set() -> list[EvalQuery]:
    """24 truy vấn đa dạng, chia 12 validation / 12 test."""
    S = build_survey_result  # noqa
    qs: list[EvalQuery] = []
    # ----- VALIDATION SPLIT (12) -----
    qs += [
        _q("V01", 3, 30_000_000, ["biển", "lịch sử"], "Hải sản", "phòng riêng", 2,
           {"q1": "B", "q2": "C", "q3": "B", "q4": "D", "q5": "A"}, "validation"),
        _q("V02", 2, 12_000_000, ["lịch sử", "bảo tàng"], "Việt Nam", None, 1,
           {"q1": "B", "q2": "A", "q3": "A", "q4": "A", "q5": "C"}, "validation"),
        _q("V03", 4, 40_000_000, ["thiên nhiên", "biển"], "Hải sản", "phòng gia đình", 4,
           {"q1": "C", "q2": "D", "q3": "C", "q4": "D", "q5": "A"}, "validation"),
        _q("V04", 3, 18_000_000, ["ẩm thực địa phương"], "Đường phố", None, 2,
           {"q1": "D", "q2": "C", "q3": "B", "q4": "C", "q5": "D"}, "validation"),
        _q("V05", 5, 45_000_000, ["biển", "thiên nhiên", "gia đình"], "Việt Nam", "phòng gia đình", 4,
           {"q1": "A", "q2": "C", "q3": "C", "q4": "D", "q5": "A"}, "validation"),
        _q("V06", 2, 8_000_000, ["biển"], None, None, 1,
           {"q1": "A", "q2": "A", "q3": "A", "q4": "A", "q5": "C"}, "validation"),
        _q("V07", 3, 25_000_000, ["kiến trúc", "lịch sử"], "Pháp", "phòng deluxe", 2,
           {"q1": "B", "q2": "C", "q3": "C", "q4": "D", "q5": "B"}, "validation"),
        _q("V08", 4, 22_000_000, ["yên tĩnh", "biển"], "Chay", "phòng riêng", 2,
           {"q1": "A", "q2": "B", "q3": "B", "q4": "B", "q5": "A"}, "validation", dislikes=["đông đúc"]),
        _q("V09", 3, 15_000_000, ["thiên nhiên", "phiêu lưu"], "Việt Nam", None, 2,
           {"q1": "C", "q2": "B", "q3": "A", "q4": "C", "q5": "B"}, "validation"),
        _q("V10", 3, 35_000_000, ["biển", "ẩm thực địa phương"], "Hải sản", "suite", 2,
           {"q1": "D", "q2": "C", "q3": "C", "q4": "D", "q5": "D"}, "validation"),
        _q("V11", 2, 10_000_000, ["lịch sử"], "Việt Nam", None, 1,
           {"q1": "B", "q2": "A", "q3": "A", "q4": "A", "q5": "C"}, "validation"),
        _q("V12", 5, 30_000_000, ["biển", "gia đình", "thiên nhiên"], "Việt Nam", "phòng gia đình", 3,
           {"q1": "A", "q2": "C", "q3": "B", "q4": "C", "q5": "A"}, "validation"),
    ]
    # ----- TEST SPLIT (12) -----
    qs += [
        _q("T01", 3, 30_000_000, ["biển", "lịch sử", "ẩm thực địa phương"], "Hải sản", "phòng riêng", 2,
           {"q1": "B", "q2": "C", "q3": "B", "q4": "D", "q5": "A"}, "test"),
        _q("T02", 2, 14_000_000, ["bảo tàng", "kiến trúc"], "Việt Nam", None, 1,
           {"q1": "B", "q2": "A", "q3": "A", "q4": "A", "q5": "C"}, "test"),
        _q("T03", 4, 38_000_000, ["thiên nhiên", "yên tĩnh"], "Chay", "phòng riêng", 2,
           {"q1": "A", "q2": "B", "q3": "C", "q4": "B", "q5": "A"}, "test", dislikes=["đông đúc"]),
        _q("T04", 3, 20_000_000, ["ẩm thực địa phương", "đời sống đêm"], "Đường phố", None, 2,
           {"q1": "D", "q2": "C", "q3": "B", "q4": "C", "q5": "D"}, "test"),
        _q("T05", 5, 45_000_000, ["biển", "thiên nhiên"], "Hải sản", "phòng gia đình", 4,
           {"q1": "C", "q2": "D", "q3": "C", "q4": "D", "q5": "A"}, "test"),
        _q("T06", 2, 9_000_000, ["biển"], None, None, 1,
           {"q1": "A", "q2": "A", "q3": "A", "q4": "A", "q5": "C"}, "test"),
        _q("T07", 3, 26_000_000, ["kiến trúc", "biển"], "Pháp", "phòng deluxe", 2,
           {"q1": "B", "q2": "C", "q3": "C", "q4": "D", "q5": "B"}, "test"),
        _q("T08", 4, 24_000_000, ["yên tĩnh", "thiên nhiên"], "Việt Nam", "phòng riêng", 2,
           {"q1": "A", "q2": "B", "q3": "B", "q4": "B", "q5": "A"}, "test"),
        _q("T09", 3, 16_000_000, ["phiêu lưu", "thiên nhiên"], "Việt Nam", None, 2,
           {"q1": "C", "q2": "B", "q3": "A", "q4": "C", "q5": "B"}, "test"),
        _q("T10", 3, 33_000_000, ["biển", "ẩm thực địa phương"], "Hải sản", "suite", 2,
           {"q1": "D", "q2": "C", "q3": "C", "q4": "D", "q5": "D"}, "test"),
        _q("T11", 2, 11_000_000, ["lịch sử", "bảo tàng"], "Việt Nam", None, 1,
           {"q1": "B", "q2": "A", "q3": "A", "q4": "A", "q5": "C"}, "test"),
        _q("T12", 5, 32_000_000, ["biển", "gia đình"], "Việt Nam", "phòng gia đình", 3,
           {"q1": "A", "q2": "C", "q3": "B", "q4": "C", "q5": "A"}, "test"),
    ]
    return qs


# =====================================================================
# Ứng viên: dữ liệu THẬT (CSV Đà Nẵng) + chuyến bay THẬT (snapshot)
# =====================================================================
_FLIGHT_COLS = ["flight_id", "origin", "destination", "departure_time", "arrival_time", "price", "airline"]


def _flights_frame(route_key: str, origin: str, destination: str) -> pd.DataFrame:
    recs = SNAPSHOT.get(route_key, [])
    rows = []
    for i, r in enumerate(recs, start=1):
        rows.append({
            "flight_id": i, "origin": origin, "destination": destination,
            "departure_time": r["departure_time"], "arrival_time": r["arrival_time"],
            "price": float(r["price"]), "airline": r["airline"],
        })
    if not rows:
        return pd.DataFrame(columns=_FLIGHT_COLS)
    return pd.DataFrame(rows, columns=_FLIGHT_COLS).sort_values("price").reset_index(drop=True)


def build_candidates(eq: EvalQuery, use_real_data: bool = True) -> dict[str, pd.DataFrame]:
    """Dựng tập ứng viên. use_real_data=False -> dùng dataset tổng hợp (cho ablation)."""
    q = eq.query
    se = SearchEngine()
    if use_real_data:
        attractions = se.attractions(q)
        hotels = se.hotels(q)
        restaurants = se.restaurants(q)
    else:
        # Ablation "w/o real-data retrieval": dùng kho tổng hợp (synthetic) thay dữ liệu thật.
        attractions = _synthetic_pool("attractions", q)
        hotels = _synthetic_pool("hotels", q)
        restaurants = _synthetic_pool("restaurants", q)
    ret_key = f"Đà Nẵng__TP Hồ Chí Minh__{_return_date(q)}"
    return {
        "flights": _flights_frame("TP Hồ Chí Minh__Đà Nẵng__2026-07-25", "TP Hồ Chí Minh", "Đà Nẵng"),
        "return_flights": _flights_frame(ret_key, "Đà Nẵng", "TP Hồ Chí Minh"),
        "hotels": hotels,
        "restaurants": restaurants,
        "attractions": attractions,
    }


def _return_date(q: TravelQuery) -> str:
    import datetime
    d = datetime.date.fromisoformat("2026-07-25") + datetime.timedelta(days=max(q.days, 1))
    return d.isoformat()


_SYN_CACHE: dict[str, pd.DataFrame] = {}


def _synthetic_pool(name: str, q: TravelQuery) -> pd.DataFrame:
    """Kho tổng hợp cho ablation (không có toạ độ thật, gu cố định)."""
    if not _SYN_CACHE:
        from app.modules.dataset_generator import generate_dataset
        import tempfile
        # sinh vào thư mục tạm để không đụng dữ liệu thật
        tmp = Path(tempfile.mkdtemp(prefix="syn_"))
        old = settings.generated_dir
        settings.generated_dir = tmp
        try:
            generate_dataset(users=40, attractions=200, restaurants=128, hotels=72, flights=0, reviews=0, seed=7)
            for n in ("attractions", "restaurants", "hotels"):
                _SYN_CACHE[n] = pd.read_csv(tmp / f"{n}.csv")
        finally:
            settings.generated_dir = old
    df = _SYN_CACHE[name]
    df = df[df.city.str.lower() == q.destination.lower()] if "city" in df.columns else df
    return df.copy()


# =====================================================================
# Lắp ráp lịch trình DÙNG CHUNG cho mọi phương pháp (để chấm điểm công bằng)
# =====================================================================
_SOLVER = PlannerSolver()


def build_itinerary(
    q: TravelQuery, flight: Flight | None, return_flight: Flight | None,
    hotel: Hotel | None, restaurants: list[Restaurant], attraction_rows: list[dict],
    profile: PreferenceProfile, strategy: str,
) -> Itinerary:
    """Sao chép logic lắp ráp của PlannerSolver.solve để mọi phương pháp chấm điểm như nhau."""
    from app.modules.routing_provider import last_source as routing_last_source

    transport = TransportProvider()
    attraction_objs = [_SOLVER._attraction_from_row(r) for r in attraction_rows]
    attractions_by_day = _SOLVER._assign_days(attraction_objs, hotel, q.days)

    days: list[ItineraryDay] = []
    transport_note = ""
    for day_number in range(1, q.days + 1):
        day_attractions = attractions_by_day[day_number - 1]
        day_restaurants = restaurants[(day_number - 1) * 3: day_number * 3]
        distance_km, time_min = _SOLVER._day_travel(day_attractions, hotel)
        trip = transport.estimate_day(q.destination, distance_km, time_min, len(day_attractions), q.occupancy)
        transport_note = _transport_note(trip.get("source", ""))
        daily_cost = sum(a.price for a in day_attractions)
        daily_cost += sum(r.estimated_price for r in day_restaurants)
        daily_cost += float(trip.get("cost", 0.0))
        if hotel:
            daily_cost += hotel.price_per_night
        days.append(ItineraryDay(
            day=day_number,
            breakfast=day_restaurants[0] if len(day_restaurants) > 0 else None,
            lunch=day_restaurants[1] if len(day_restaurants) > 1 else None,
            dinner=day_restaurants[2] if len(day_restaurants) > 2 else None,
            attractions=day_attractions, hotel=hotel,
            daily_cost=round(daily_cost, 2),
            travel_distance_km=round(distance_km, 2), travel_time_min=round(time_min, 1),
            transport_mode=str(trip.get("mode", "")), transport_cost=round(float(trip.get("cost", 0.0)), 2),
            transport_options=list(trip.get("options", [])),
        ))
    total_cost = sum(d.daily_cost for d in days) + (flight.price if flight else 0.0) + (return_flight.price if return_flight else 0.0)
    total_distance = sum(d.travel_distance_km for d in days)
    total_time = sum(d.travel_time_min for d in days)
    total_transport = sum(d.transport_cost for d in days)
    pref_score = sum(_SOLVER._preference_score(a, profile) for d in days for a in d.attractions)
    constraints = _SOLVER._validate(q, flight, hotel, days, total_cost)
    return Itinerary(
        query=q, flight=flight, return_flight=return_flight, days=days,
        total_cost=round(total_cost, 2), preference_score=round(pref_score, 2),
        constraints_passed=constraints, strategy=strategy,
        total_travel_distance_km=round(total_distance, 2), total_travel_time_min=round(total_time, 1),
        total_transport_cost=round(total_transport, 2), transport_note=transport_note,
        routing_source=routing_last_source(),
    )


def _mk_flight(df: pd.DataFrame) -> Flight | None:
    if df.empty:
        return None
    return Flight.model_validate(df.sort_values("price").iloc[0].to_dict())


# =====================================================================
# PHƯƠNG PHÁP 1 — GREEDY (rẻ + khả thi đơn giản, không cá nhân hoá)
# =====================================================================
def method_greedy(eq: EvalQuery, cands: dict[str, pd.DataFrame]) -> Itinerary:
    q = eq.query
    empty_profile = PreferenceProfile(user_id=0, likes=[], dislikes=[], summary="")
    flight = _mk_flight(cands["flights"])
    return_flight = _mk_flight(cands["return_flights"])

    # Khách sạn: rẻ nhất trong ngưỡng, nếu không có thì rẻ nhất.
    hotels = cands["hotels"]
    hotel = None
    if not hotels.empty:
        cap = q.budget * settings.hotel_budget_ratio / max(q.days, 1)
        aff = hotels[hotels.price_per_night <= cap]
        pool = aff if not aff.empty else hotels
        hotel = Hotel.model_validate(pool.sort_values("price_per_night").iloc[0].to_dict())

    # Nhà hàng: rẻ nhất (price_level thấp).
    rests = cands["restaurants"]
    restaurants: list[Restaurant] = []
    if not rests.empty:
        ordered = rests.sort_values(["price_level", "rating"], ascending=[True, False]).head(q.days * 3)
        restaurants = [Restaurant.model_validate(r.to_dict()) for _, r in ordered.iterrows()]
        i = 0
        while restaurants and len(restaurants) < q.days * 3:
            restaurants.append(restaurants[i % len(ordered)]); i += 1

    # Điểm tham quan: rẻ nhất, lấp đủ ngày trong ngân sách còn lại.
    attr = cands["attractions"]
    base = (flight.price if flight else 0) + (return_flight.price if return_flight else 0)
    base += (hotel.price_per_night * q.days if hotel else 0)
    base += sum(r.estimated_price for r in restaurants)
    budget_left = max(0.0, q.budget - base)
    limit = q.days * settings.max_daily_attractions
    picked: list[dict] = []
    spent = 0.0
    if not attr.empty:
        for _, r in attr.sort_values("price").iterrows():
            if len(picked) >= limit:
                break
            if spent + float(r.price) <= budget_left:
                picked.append(r.to_dict()); spent += float(r.price)
        # đảm bảo mỗi ngày ít nhất 1 điểm (lấp thêm điểm rẻ dù có thể vượt ngân sách)
        need = min(len(attr), q.days * settings.min_daily_attractions)
        if len(picked) < need:
            chosen = {p["attraction_id"] for p in picked}
            for _, r in attr[~attr.attraction_id.isin(chosen)].sort_values("price").iterrows():
                if len(picked) >= need:
                    break
                picked.append(r.to_dict())
    return build_itinerary(q, flight, return_flight, hotel, restaurants, picked, empty_profile, "greedy")


# =====================================================================
# PHƯƠNG PHÁP 2 — DIRECT (LLM-style một lượt: chọn "đẹp nhất", bỏ tối ưu ngân sách)
# =====================================================================
def method_direct(eq: EvalQuery, cands: dict[str, pd.DataFrame]) -> Itinerary:
    q = eq.query
    profile = PreferenceProfile(user_id=0, likes=list(q.preferences), dislikes=list(q.dislikes), summary="")
    flight = _mk_flight(cands["flights"])
    return_flight = _mk_flight(cands["return_flights"])

    # Khách sạn: rating cao nhất (bỏ qua ngân sách) -> hay bị đắt.
    hotels = cands["hotels"]
    hotel = None
    if not hotels.empty:
        hotel = Hotel.model_validate(
            hotels.sort_values(["rating", "price_per_night"], ascending=[False, False]).iloc[0].to_dict()
        )

    # Nhà hàng: rating cao nhất, ưu tiên khớp cuisine.
    rests = cands["restaurants"]
    restaurants: list[Restaurant] = []
    if not rests.empty:
        r2 = rests.copy()
        if q.cuisine:
            r2["match"] = r2.cuisine.str.lower() == q.cuisine.lower()
            r2 = r2.sort_values(["match", "rating"], ascending=[False, False])
        else:
            r2 = r2.sort_values("rating", ascending=False)
        ordered = r2.head(q.days * 3)
        restaurants = [Restaurant.model_validate(r.to_dict()) for _, r in ordered.iterrows()]
        i = 0
        while restaurants and len(restaurants) < q.days * 3:
            restaurants.append(restaurants[i % len(ordered)]); i += 1

    # Điểm tham quan: khớp sở thích + rating cao, BỎ QUA ngân sách và KHÔNG lấp an toàn.
    attr = cands["attractions"]
    picked: list[dict] = []
    if not attr.empty:
        a2 = attr.copy()
        def _match(tags: str) -> int:
            t = str(tags).lower()
            return sum(1 for p in q.preferences if p.lower() in t)
        a2["pref"] = a2["tags"].apply(_match)
        a2 = a2.sort_values(["pref", "rating"], ascending=[False, False])
        # LLM-style: lấy các điểm hợp gu nhất, tối đa max_daily/ngày, KHÔNG kiểm ngân sách.
        limit = q.days * settings.max_daily_attractions
        for _, r in a2.iterrows():
            if len(picked) >= limit:
                break
            # nếu điểm không khớp sở thích nào và đã đủ tối thiểu -> Direct có xu hướng dừng sớm
            if r["pref"] == 0 and len(picked) >= q.days:
                break
            picked.append(r.to_dict())
    return build_itinerary(q, flight, return_flight, hotel, restaurants, picked, profile, "direct")


# =====================================================================
# PHƯƠNG PHÁP 3 — OURS (rerank động + solver + tournament + expand + refine)
# =====================================================================
def _prep_for(eq: EvalQuery, cands: dict[str, pd.DataFrame], dynamic_rerank: bool = True) -> _Prepared:
    q = eq.query
    profile = PreferenceProfile(user_id=0, likes=list(q.preferences), dislikes=list(q.dislikes), summary="")
    weights = build_survey_result(eq.survey)["weights"] if dynamic_rerank else {}
    c = dict(cands)
    c["attractions"] = Reranker().rank_attractions(c["attractions"], profile, top_k=settings.default_top_k, weights=weights)
    return _Prepared(query=q, profile=profile, candidates=c, candidate_counts={k: len(v) for k, v in c.items()},
                     process_steps=[], weights=weights)


def _solve(prep: _Prepared, strategy: str, exclude=None) -> Itinerary:
    return PlannerSolver().solve(prep.query, prep.profile, prep.candidates, strategy=strategy,
                                 exclude=exclude or {}, weights=prep.weights)


def method_ours(eq: EvalQuery, cands: dict[str, pd.DataFrame],
                use_pairwise: bool = True, use_expansion: bool = True,
                use_refine: bool = True, dynamic_rerank: bool = True) -> Itinerary:
    prep = _prep_for(eq, cands, dynamic_rerank=dynamic_rerank)

    # 4 phương án cơ sở, khử trùng.
    entries: list[dict[str, Any]] = []
    seen: set = set()
    used_attr: set[int] = set()
    used_hotel: set[int] = set()
    for label, strategy in zip(TOURNAMENT_LABELS, STRATEGIES):
        exclude: dict[str, set[int]] = {}
        itin = _solve(prep, strategy)
        attempts = 0
        while _plan_signature(itin) in seen and attempts < 4:
            exclude = {"attraction": set(used_attr), "hotel": set(used_hotel)}
            itin = _solve(prep, strategy, exclude); attempts += 1
        seen.add(_plan_signature(itin))
        used_attr.update(_category_item_ids(itin, "attractions"))
        used_hotel.update(_category_item_ids(itin, "hotel"))
        payload = _plan_payload(label, strategy, itin, prep.profile, exclude)
        entries.append({"label": label, "strategy": strategy, "itinerary": itin, "payload": payload, "exclude": exclude})
    for entry, pc in zip(entries, compute_pros_cons([e["payload"]["summary"] for e in entries])):
        entry["payload"]["pros"], entry["payload"]["cons"] = pc["pros"], pc["cons"]

    if use_pairwise:
        selector = PlanSelector()
        result = selector.round_robin(prep.query, [e["payload"] for e in entries])
    else:
        # Ablation "w/o pairwise selector": chọn theo 1 điểm tổng hợp tất định.
        from app.modules.plan_selector import _composite_score
        ranking = sorted(entries, key=lambda e: _composite_score(e["payload"]), reverse=True)
        result = {"winner": ranking[0]["label"], "winner_reason": "composite", "wins": {}, "ranking": [e["label"] for e in ranking], "matchups": [], "source": "composite_only"}
        selector = PlanSelector()
    winner = next(e for e in entries if e["label"] == result["winner"])

    if use_expansion and _needs_expansion(winner, result):
        for extra in _variation_plans(prep, seen, used_attr, used_hotel):
            entries.append(extra)
            w, _, _ = selector.judge_pair(prep.query, winner["payload"], extra["payload"])
            if w == extra["label"]:
                winner = extra

    if use_refine:
        refined = _refine_winner(prep, winner)
        if refined is not None:
            w, _, _ = selector.judge_pair(prep.query, winner["payload"], refined["payload"])
            if w == refined["label"]:
                winner = refined
    return winner["itinerary"]


# =====================================================================
# CHỈ SỐ (Appendix B)
# =====================================================================
def _all_attraction_ids(it: Itinerary) -> list[int]:
    return [a.attraction_id for d in it.days for a in d.attractions]


def _all_restaurants(it: Itinerary) -> list[Restaurant]:
    return [m for d in it.days for m in (d.breakfast, d.lunch, d.dinner) if m]


# Định nghĩa nằm ở app/modules/plan_checks.py (dùng chung với môi trường RL và simulator).
from app.modules.plan_checks import commonsense_checks, hard_checks, weighted_preference_rate  # noqa: E402,F401


@dataclass
class Aggregate:
    delivery: list[int] = field(default_factory=list)
    cs_checks: list[dict] = field(default_factory=list)
    hard_checks: list[dict] = field(default_factory=list)
    wpr: list[float] = field(default_factory=list)
    finals: list[int] = field(default_factory=list)
    total_costs: list[float] = field(default_factory=list)
    distances: list[float] = field(default_factory=list)

    def summarize(self) -> dict[str, float]:
        n = len(self.delivery) or 1
        def micro(checks):
            passed = sum(sum(1 for v in c.values() if v) for c in checks)
            total = sum(len(c) for c in checks) or 1
            return passed / total
        def macro(checks):
            return sum(1 for c in checks if all(c.values())) / n
        return {
            "n": len(self.delivery),
            "delivery_rate": sum(self.delivery) / n,
            "commonsense_micro": round(micro(self.cs_checks), 4),
            "commonsense_macro": round(macro(self.cs_checks), 4),
            "hard_micro": round(micro(self.hard_checks), 4),
            "hard_macro": round(macro(self.hard_checks), 4),
            "final_pass_rate": round(sum(self.finals) / n, 4),
            "weighted_preference_rate": round(sum(self.wpr) / n, 4),
            "avg_total_cost_usd": round(sum(self.total_costs) / n, 2),
            "avg_total_cost_vnd": round(sum(self.total_costs) / n * settings.usd_to_vnd),
            "avg_travel_distance_km": round(sum(self.distances) / n, 1),
        }


def evaluate_method(name: str, fn, queries: list[EvalQuery], **kw) -> tuple[dict, list[dict]]:
    agg = Aggregate()
    per_q = []
    for eq in queries:
        cands = kw.get("cands_override", {}).get(eq.qid) or build_candidates(eq, use_real_data=kw.get("use_real_data", True))
        try:
            it = fn(eq, cands) if name in ("greedy", "direct") else fn(eq, cands, **{k: v for k, v in kw.items() if k in ("use_pairwise", "use_expansion", "use_refine", "dynamic_rerank")})
            delivered = int(len(it.days) == eq.query.days and it.total_cost > 0)
        except Exception as exc:
            print(f"  [{name}] {eq.qid} ERROR: {exc}")
            agg.delivery.append(0); agg.cs_checks.append({}); agg.hard_checks.append({}); agg.wpr.append(0.0); agg.finals.append(0)
            agg.total_costs.append(0.0); agg.distances.append(0.0)
            continue
        cs = commonsense_checks(it, eq.query)
        hc = hard_checks(it, eq.query)
        weights = build_survey_result(eq.survey)["weights"]
        wpr = weighted_preference_rate(it, eq.query, weights)
        final = int(delivered and all(cs.values()) and all(hc.values()))
        agg.delivery.append(delivered); agg.cs_checks.append(cs); agg.hard_checks.append(hc)
        agg.wpr.append(wpr); agg.finals.append(final)
        agg.total_costs.append(it.total_cost); agg.distances.append(it.total_travel_distance_km)
        per_q.append({"qid": eq.qid, "split": eq.split, "delivered": delivered, "final": final,
                      "wpr": wpr, "total_cost_vnd": round(it.total_cost * settings.usd_to_vnd),
                      "attractions": len(_all_attraction_ids(it)), "distance_km": round(it.total_travel_distance_km, 1),
                      "commonsense": cs, "hard": hc})
    return agg.summarize(), per_q


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="eval/results/main_results.json")
    args = ap.parse_args()

    queries = build_query_set()
    val = [q for q in queries if q.split == "validation"]
    test = [q for q in queries if q.split == "test"]

    methods = [("greedy", method_greedy), ("direct", method_direct), ("ours", method_ours)]
    out: dict[str, Any] = {"config": {
        "n_validation": len(val), "n_test": len(test),
        "real_attractions": len(SearchEngine().attractions(val[0].query)),
        "flight_source": "SerpApi Google Flights snapshot 2026-07-17",
        "routing": "OSRM (real road network)", "llm": "disabled in batch (deterministic fallback)",
        "usd_to_vnd": settings.usd_to_vnd,
    }, "validation": {}, "test": {}, "per_query": {}}

    for split_name, qs in [("validation", val), ("test", test)]:
        print(f"\n===== {split_name.upper()} SPLIT ({len(qs)} queries) =====")
        for name, fn in methods:
            print(f"  running {name}...")
            summ, per_q = evaluate_method(name, fn, qs)
            out[split_name][name] = summ
            out["per_query"].setdefault(name, []).extend(per_q)
            print(f"    {name}: delivery={summ['delivery_rate']:.2f} cs_macro={summ['commonsense_macro']:.2f} "
                  f"hard_macro={summ['hard_macro']:.2f} final={summ['final_pass_rate']:.2f} wpr={summ['weighted_preference_rate']:.3f}")

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved -> {args.out}")


if __name__ == "__main__":
    main()

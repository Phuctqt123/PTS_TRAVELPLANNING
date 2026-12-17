from __future__ import annotations

from dataclasses import dataclass
import json
from uuid import uuid4

import pandas as pd

from app.config import settings
from app.database.repository import TravelRepository
from app.modules.comparison import PlanComparer
from app.modules.dataset_generator import generate_dataset
from app.modules.evaluation import Evaluator
from app.modules.itinerary_generator import ItineraryGenerator
from app.modules.preference_encoder import PreferenceEncoder
from app.modules.preference_learner import PreferenceLearner
from app.modules.reranker import Reranker
from app.modules.search import SearchEngine
from app.modules.plan_metrics import compute_pros_cons, plan_summary
from app.modules.translator import Translator
from app.schemas.travel import Itinerary, PreferenceProfile, TravelQuery
from app.solver.planner_solver import STRATEGIES, STRATEGY_TITLES, PlannerSolver
from app.utils.money import format_vnd

# Các category mà người dùng có thể duyệt / từ chối (Partial Approval).
CATEGORIES = ["flight", "return_flight", "hotel", "restaurants", "attractions"]
CATEGORY_LABELS = {
    "flight": "Chuyến bay đi",
    "return_flight": "Chuyến bay về",
    "hotel": "Khách sạn",
    "restaurants": "Nhà hàng",
    "attractions": "Điểm tham quan",
}
# Ánh xạ tên category (UI) → khoá exclude của solver.
_CATEGORY_EXCLUDE_KEY = {
    "flight": "flight",
    "return_flight": "return_flight",
    "hotel": "hotel",
    "restaurants": "restaurant",
    "attractions": "attraction",
}
# Nhãn A/B/C/D cho 4 chiến lược trong tournament.
TOURNAMENT_LABELS = ["A", "B", "C", "D"]


@dataclass(frozen=True)
class PlanningResult:
    query: TravelQuery
    profile: PreferenceProfile
    itinerary: Itinerary
    rendered: str
    metrics: dict[str, float]
    candidate_counts: dict[str, int]
    process_steps: list[dict[str, object]]


@dataclass(frozen=True)
class PlanOption:
    label: str
    title: str
    itinerary: Itinerary
    rendered: str
    metrics: dict[str, float]


@dataclass(frozen=True)
class PlanOptionsResult:
    query: TravelQuery
    profile: PreferenceProfile
    options: list[PlanOption]
    comparison: dict[str, object]
    candidate_counts: dict[str, int]
    process_steps: list[dict[str, object]]


@dataclass(frozen=True)
class ChoiceResult:
    user_id: int
    chosen_label: str
    chosen_title: str
    rejected_label: str
    rejected_title: str
    rendered: str
    metrics: dict[str, float]
    learned: dict[str, object]
    updated_preferences: dict[str, list[str]]


# Hai chiến lược tạo phương án để người dùng so sánh và lựa chọn.
OPTION_A_TITLE = "Đậm sở thích"
OPTION_B_TITLE = "Khám phá"


def ensure_data() -> None:
    if not (settings.generated_dir / "users.csv").exists():
        # Kích thước đủ để MỖI trong 8 thành phố có ~25 điểm tham quan, 16 nhà hàng
        # (đủ mọi loại ẩm thực), 9 khách sạn (đủ loại phòng) -> không còn ngày trống/0km.
        generate_dataset(users=40, attractions=200, restaurants=128, hotels=72, flights=220, reviews=600)


@dataclass
class _Prepared:
    query: TravelQuery
    profile: PreferenceProfile
    candidates: dict[str, pd.DataFrame]
    candidate_counts: dict[str, int]
    process_steps: list[dict[str, object]]
    weights: dict[str, float]


def _prepare(query_text: str, user_id: int, top_k: int,
             query_override: TravelQuery | None = None,
             profile_override: PreferenceProfile | None = None,
             weights_override: dict[str, float] | None = None,
             query_source_override: str | None = None,
             profile_source_override: str | None = None) -> _Prepared:
    """Chạy phần pipeline dùng chung: dữ liệu -> parse -> sở thích -> tìm -> rerank."""
    process_steps: list[dict[str, object]] = []
    ensure_data()
    process_steps.append(
        {
            "name": "Kiểm tra dữ liệu",
            "status": "done",
            "detail": f"Dữ liệu CSV đã sẵn sàng trong {settings.generated_dir}.",
        }
    )

    translator = Translator()
    query = query_override or translator.parse(query_text)
    parse_error = f" Lỗi: {translator.client.last_error}" if translator.client.last_error else ""
    process_steps.append(
        {
            "name": "Parse yêu cầu",
            "status": "done",
            "detail": (
                f"Hiểu yêu cầu: {query.origin} -> {query.destination}, "
                f"{query.days} ngày, ngân sách {format_vnd(query.budget)}, "
                f"sở thích: {', '.join(query.preferences) or 'không nêu rõ'}, "
                f"ẩm thực: {query.cuisine or 'không nêu rõ'}. "
                f"Nguồn parse: {query_source_override or translator.last_source}.{parse_error}"
            ),
            "data": query.model_dump(),
        }
    )

    preference_encoder = PreferenceEncoder()
    profile = profile_override or preference_encoder.encode(user_id)
    profile_error = f" Lỗi: {preference_encoder.client.last_error}" if preference_encoder.client.last_error else ""
    process_steps.append(
        {
            "name": "Mã hóa sở thích",
            "status": "done",
            "detail": (
                f"User {user_id}: thích {', '.join(profile.likes) or 'chưa rõ'}; "
                f"tránh {', '.join(profile.dislikes) or 'chưa rõ'}. "
                f"Nguồn profile: {profile_source_override or preference_encoder.last_source}.{profile_error}"
            ),
            "data": profile.model_dump(),
        }
    )

    search_engine = SearchEngine()
    candidates = search_engine.all_candidates(query)
    candidate_counts = {name: len(frame) for name, frame in candidates.items()}
    process_steps.append(
        {
            "name": "Tìm ứng viên",
            "status": "done",
            "detail": (
                f"Tìm được {candidate_counts['flights']} chuyến bay, "
                f"{candidate_counts['hotels']} khách sạn, "
                f"{candidate_counts['restaurants']} nhà hàng, "
                f"{candidate_counts['attractions']} điểm tham quan. "
                f"Nguồn chuyến bay: {search_engine.last_flight_source}. "
                f"Nguồn điểm tham quan: {search_engine.last_attraction_source}. "
                f"Nguồn khách sạn: {search_engine.last_hotel_source}. "
                f"Nguồn nhà hàng: {search_engine.last_restaurant_source}."
            ),
            "data": candidate_counts,
        }
    )

    # Trọng số ĐỘNG từ khảo sát của user (nếu có) -> công thức re-rank phụ thuộc câu trả lời.
    from app.modules.onboarding_survey import load_survey

    survey = load_survey(user_id)
    weights = weights_override if weights_override is not None else (survey["weights"] if survey else {})
    reranker = Reranker()
    candidates["attractions"] = reranker.rank_attractions(candidates["attractions"], profile, top_k=top_k, weights=weights)
    rerank_error = f" Lỗi: {reranker.vector_store.client.last_error}" if reranker.vector_store.client.last_error else ""
    process_steps.append(
        {
            "name": "Rerank điểm tham quan",
            "status": "done",
            "detail": (
                f"Giữ lại {len(candidates['attractions'])} điểm tham quan tốt nhất theo profile và top_k={top_k}. "
                f"Nguồn vector: {reranker.last_source}.{rerank_error}"
            ),
        }
    )
    return _Prepared(query, profile, candidates, candidate_counts, process_steps, weights)


def plan_trip(query_text: str, user_id: int = 1, top_k: int | None = None,
              _prepared: _Prepared | None = None) -> PlanningResult:
    top_k = top_k or settings.default_top_k
    prep = _prepared or _prepare(query_text, user_id, top_k)
    process_steps = prep.process_steps

    # Nếu user (mới) đã làm khảo sát và chọn ưu tiên (Q2) -> dùng đúng chiến lược đó.
    from app.modules.onboarding_survey import preferred_strategy

    strategy = preferred_strategy(user_id) or "preference"
    itinerary = PlannerSolver().solve(prep.query, prep.profile, prep.candidates, strategy=strategy, weights=prep.weights)
    if settings.sandbox_mode and not itinerary.constraints_passed["budget"] and strategy != "cost_efficient":
        cheaper = PlannerSolver().solve(prep.query, prep.profile, prep.candidates,
                                        strategy="cost_efficient", weights=prep.weights)
        if cheaper.total_cost < itinerary.total_cost:
            itinerary = cheaper
            process_steps.append({"name": "Điều chỉnh ngân sách", "status": "done",
                                  "detail": "Đã chọn phương án tiết kiệm hơn trong sandbox để kiểm tra ngân sách."})
    passed = sum(1 for value in itinerary.constraints_passed.values() if value)
    total = len(itinerary.constraints_passed)
    process_steps.append(
        {
            "name": "Tối ưu lịch trình",
            "status": "done",
            "detail": (
                f"Tạo lịch {len(itinerary.days)} ngày, tổng chi phí {format_vnd(itinerary.total_cost)}, "
                f"đạt {passed}/{total} ràng buộc."
            ),
            "data": itinerary.constraints_passed,
        }
    )

    rendered = ItineraryGenerator().render(itinerary)
    metrics = Evaluator().evaluate(itinerary, prep.profile)
    process_steps.append(
        {
            "name": "Render và đánh giá",
            "status": "done",
            "detail": (
                f"Tỷ lệ đạt ràng buộc {metrics['ty_le_dat_rang_buoc']:.3f}, "
                f"phù hợp sở thích {metrics['do_phu_hop_so_thich']:.3f}, "
                f"đa dạng {metrics['diem_da_dang']:.3f}."
            ),
            "data": metrics,
        }
    )

    return PlanningResult(
        query=prep.query,
        profile=prep.profile,
        itinerary=itinerary,
        rendered=rendered,
        metrics=metrics,
        candidate_counts=prep.candidate_counts,
        process_steps=process_steps,
    )


def plan_trip_disc_fusion(query_text: str, user_id: int = 1, top_k: int | None = None,
                          *, requirements: list[dict] | None = None,
                          excluded_categories: list[str] | None = None,
                          budget_scope: str | None = None) -> dict[str, object]:
    """Explicit DISC-Fusion mode through the actual PTS retrieval and solver path."""
    from app.disc_fusion.integration import load_disc_profile, prepare_fusion, effective_pts_profile, merge_pts_memory
    from app.disc_fusion.session import create_session

    translator = Translator()
    query = translator.parse(query_text)
    preference_encoder = PreferenceEncoder()
    legacy_profile = merge_pts_memory(user_id, preference_encoder.encode(user_id))
    session_id = uuid4().hex
    fusion = prepare_fusion(query, user_id, legacy_profile,
                            requirements=requirements,
                            excluded_categories=excluded_categories,
                            budget_scope=budget_scope,
                            disc_profile=load_disc_profile(user_id), session_id=session_id, revision=0)
    if fusion["status"] in {"invalid_ir", "requires_clarification", "unsupported_legacy_execution"}:
        return {"mode": "disc_fusion", **fusion, "downstream_execution": "blocked"}
    # Pending soft references remain visible in the IR. The compatibility gate
    # has already blocked every mandatory candidate it cannot enforce.
    ir = fusion["ir"]
    effective_profile, weights = effective_pts_profile(ir, legacy_profile)
    prep = _prepare(query_text, user_id, top_k or settings.default_top_k,
                    query_override=query, profile_override=effective_profile,
                    weights_override=weights,
                    query_source_override=translator.last_source,
                    profile_source_override=preference_encoder.last_source)
    if not any(prep.candidate_counts[name] for name in ("hotels", "restaurants", "attractions")):
        return {"mode": "disc_fusion", **fusion, "downstream_execution": "blocked_missing_candidates",
                "error": f"No local hotels, restaurants, or attractions for {query.destination}.",
                "candidate_counts": prep.candidate_counts, "process_steps": prep.process_steps}
    result = plan_trip(query_text, user_id, top_k, _prepared=prep)
    execution = ("completed" if all(result.itinerary.constraints_passed.values())
                 else "constraint_violation")
    session = create_session(session_id=session_id, user_id=user_id, request_id=ir["request_id"], query_text=query_text,
        query=query.model_dump(mode="json"), persistent_profile_snapshot=legacy_profile.model_dump(mode="json"),
        persistent_profile_reference=f"disc_profiles/{user_id}.json" if load_disc_profile(user_id) else None,
        structured_request=fusion["request"], fused_ir=ir,
        handoff_status=fusion["handoff"]["readiness_status"],
        legacy_execution_status=fusion["compatibility"]["readiness"],
        explicit_requirements=requirements or [], excluded_categories=excluded_categories or [],
        budget_scope=budget_scope or (query.budget_evidence or {}).get("scope"),
        top_k=top_k or settings.default_top_k,
        current_plan=result.itinerary.model_dump(mode="json"),
        status="planned" if execution == "completed" else "constraint_violation")
    return {"mode": "disc_fusion", **fusion, "downstream_execution": execution,
            "session": session.model_dump(mode="json"),
            "plan": {"query": result.query.model_dump(mode="json"),
                     "profile": result.profile.model_dump(mode="json"),
                     "itinerary": result.itinerary.model_dump(mode="json"),
                     "metrics": result.metrics, "candidate_counts": result.candidate_counts,
                     "rendered": result.rendered, "process_steps": result.process_steps}}


def _build_two_options(prep: _Prepared) -> tuple[Itinerary, Itinerary]:
    """Tạo 2 lịch trình tương phản từ cùng tập ứng viên (đã chuẩn bị)."""
    solver = PlannerSolver()
    option_a = solver.solve(prep.query, prep.profile, prep.candidates, strategy="preference")
    used_ids = {a.attraction_id for day in option_a.days for a in day.attractions}
    option_b = solver.solve(
        prep.query,
        prep.profile,
        prep.candidates,
        strategy="discovery",
        exclude_attraction_ids=used_ids,
    )
    return option_a, option_b


def plan_options(query_text: str, user_id: int = 1, top_k: int | None = None) -> PlanOptionsResult:
    """Vòng 1: tạo 2 phương án lịch trình và bản so sánh để người dùng lựa chọn."""
    top_k = top_k or settings.default_top_k
    prep = _prepare(query_text, user_id, top_k)
    process_steps = prep.process_steps

    itin_a, itin_b = _build_two_options(prep)
    generator = ItineraryGenerator()
    evaluator = Evaluator()
    options = [
        PlanOption("A", OPTION_A_TITLE, itin_a, generator.render(itin_a), evaluator.evaluate(itin_a, prep.profile)),
        PlanOption("B", OPTION_B_TITLE, itin_b, generator.render(itin_b), evaluator.evaluate(itin_b, prep.profile)),
    ]
    process_steps.append(
        {
            "name": "Tạo 2 phương án",
            "status": "done",
            "detail": (
                f"Phương án A ({OPTION_A_TITLE}) {format_vnd(itin_a.total_cost)} và "
                f"phương án B ({OPTION_B_TITLE}) {format_vnd(itin_b.total_cost)}."
            ),
        }
    )

    comparer = PlanComparer()
    comparison = comparer.compare(itin_a, itin_b)
    process_steps.append(
        {
            "name": "AI so sánh khác biệt",
            "status": "done",
            "detail": f"Đã nêu {len(comparison.get('differences', []))} điểm khác biệt. Nguồn: {comparer.last_source}.",
            "data": comparison,
        }
    )

    return PlanOptionsResult(
        query=prep.query,
        profile=prep.profile,
        options=options,
        comparison=comparison,
        candidate_counts=prep.candidate_counts,
        process_steps=process_steps,
    )


def apply_choice(query_text: str, user_id: int, chosen_label: str, top_k: int | None = None) -> ChoiceResult:
    """Vòng 2: học từ lựa chọn của người dùng và ghi vĩnh viễn vào users.csv.

    Hai phương án được tái dựng tất định từ cùng đầu vào, nên không cần gửi lại
    toàn bộ lịch trình từ phía client; chỉ cần nhãn 'A' hoặc 'B'.
    """
    label = (chosen_label or "A").strip().upper()
    if label not in {"A", "B"}:
        raise ValueError("chosen_label phải là 'A' hoặc 'B'.")
    top_k = top_k or settings.default_top_k

    prep = _prepare(query_text, user_id, top_k)
    itin_a, itin_b = _build_two_options(prep)
    if label == "A":
        chosen, rejected = itin_a, itin_b
        title, rejected_label, rejected_title = OPTION_A_TITLE, "B", OPTION_B_TITLE
    else:
        chosen, rejected = itin_b, itin_a
        title, rejected_label, rejected_title = OPTION_B_TITLE, "A", OPTION_A_TITLE

    learner = PreferenceLearner()
    learned = learner.learn(chosen, rejected, prep.profile)
    learned["source"] = learner.last_source

    updated = TravelRepository().update_user_preferences(
        user_id,
        add_likes=learned.get("new_likes", []),
        add_dislikes=learned.get("new_dislikes", []),
    )

    return ChoiceResult(
        user_id=user_id,
        chosen_label=label,
        chosen_title=title,
        rejected_label=rejected_label,
        rejected_title=rejected_title,
        rendered=ItineraryGenerator().render(chosen),
        metrics=Evaluator().evaluate(chosen, prep.profile),
        learned=learned,
        updated_preferences=updated,
    )


# =====================================================================
# W2 nâng cấp — Tournament + Partial Approval + Plan Repair
# =====================================================================

def _category_item_ids(itinerary: Itinerary, category: str) -> list[int]:
    """Id các phần tử của một category trong lịch trình (để loại trừ khi repair)."""
    if category == "flight":
        return [itinerary.flight.flight_id] if itinerary.flight else []
    if category == "return_flight":
        return [itinerary.return_flight.flight_id] if itinerary.return_flight else []
    if category == "hotel":
        for day in itinerary.days:
            if day.hotel:
                return [day.hotel.hotel_id]
        return []
    if category == "restaurants":
        ids = []
        for day in itinerary.days:
            for meal in (day.breakfast, day.lunch, day.dinner):
                if meal:
                    ids.append(meal.restaurant_id)
        return sorted(set(ids))
    if category == "attractions":
        return sorted({a.attraction_id for day in itinerary.days for a in day.attractions})
    return []


def _category_summary(itinerary: Itinerary, category: str) -> str:
    """Mô tả ngắn gọn nội dung một category để hiển thị khi duyệt."""
    if category == "flight":
        f = itinerary.flight
        return f"{f.airline} #{f.flight_id} - {format_vnd(f.price)}" if f else "—"
    if category == "return_flight":
        rf = itinerary.return_flight
        return f"{rf.airline} #{rf.flight_id} - {format_vnd(rf.price)}" if rf else "—"
    if category == "hotel":
        for day in itinerary.days:
            if day.hotel:
                return f"{day.hotel.name} - {format_vnd(day.hotel.price_per_night)}/đêm"
        return "—"
    if category == "restaurants":
        names = []
        for day in itinerary.days:
            for meal in (day.breakfast, day.lunch, day.dinner):
                if meal and meal.name not in names:
                    names.append(meal.name)
        return ", ".join(names[:4]) + ("..." if len(names) > 4 else "")
    if category == "attractions":
        names = [a.name for day in itinerary.days for a in day.attractions]
        return ", ".join(names[:4]) + ("..." if len(names) > 4 else "")
    return "—"


def _plan_signature(itinerary: Itinerary) -> tuple:
    """Chữ ký nhận dạng một plan để phát hiện 2 phương án trùng khít."""
    flight_id = itinerary.flight.flight_id if itinerary.flight else 0
    hotel_id = next((d.hotel.hotel_id for d in itinerary.days if d.hotel), 0)
    attractions = tuple(sorted({a.attraction_id for d in itinerary.days for a in d.attractions}))
    return (flight_id, hotel_id, attractions)


def _plan_payload(
    label: str,
    strategy: str,
    itinerary: Itinerary,
    profile: PreferenceProfile,
    exclude: dict[str, set[int]] | None = None,
) -> dict[str, object]:
    return {
        "label": label,
        "strategy": strategy,
        "title": STRATEGY_TITLES.get(strategy, strategy),
        "itinerary": itinerary.model_dump(),
        "rendered": ItineraryGenerator().render(itinerary),
        "summary": plan_summary(itinerary, profile),
        # exclude đã dùng để tạo plan này → client gửi lại khi duyệt/chốt để tái dựng đúng.
        "exclude": {k: sorted(v) for k, v in (exclude or {}).items()},
        "categories": {
            cat: {"label": CATEGORY_LABELS[cat], "summary": _category_summary(itinerary, cat)}
            for cat in CATEGORIES
        },
    }


def _solve_strategy(prep: _Prepared, strategy: str, exclude: dict[str, set[int]] | None = None,
                    astor: dict | None = None) -> Itinerary:
    return PlannerSolver().solve(
        prep.query, prep.profile, prep.candidates, strategy=strategy, exclude=exclude or {}, weights=prep.weights,
        astor=astor,
    )


def _parse_exclude(raw: dict | None) -> dict[str, set[int]]:
    """Chuyển exclude dạng JSON (khoá solver: flight/hotel/restaurant/attraction) thành set int."""
    result: dict[str, set[int]] = {}
    for key, ids in (raw or {}).items():
        try:
            result[key] = {int(i) for i in ids}
        except (TypeError, ValueError):
            continue
    return result


def generate_tournament_options(query_text: str, user_id: int = 1, top_k: int | None = None,
                                _prepared: _Prepared | None = None) -> dict[str, object]:
    """Vòng tournament: tạo 4 phương án (mỗi chiến lược một plan) + metrics + ưu/nhược điểm."""
    top_k = top_k or settings.default_top_k
    prep = _prepared or _prepare(query_text, user_id, top_k)

    plans = []
    summaries = []
    seen_signatures: set[tuple] = set()
    used_attractions: set[int] = set()
    used_hotels: set[int] = set()
    for label, strategy in zip(TOURNAMENT_LABELS, STRATEGIES):
        exclude: dict[str, set[int]] = {}
        itin = _solve_strategy(prep, strategy)
        # Khử trùng: nếu plan trùng plan đã có, giải lại với loại trừ điểm/khách sạn đã dùng.
        attempts = 0
        while _plan_signature(itin) in seen_signatures and attempts < 4:
            exclude = {"attraction": set(used_attractions), "hotel": set(used_hotels)}
            itin = _solve_strategy(prep, strategy, exclude)
            attempts += 1
        seen_signatures.add(_plan_signature(itin))
        used_attractions.update(_category_item_ids(itin, "attractions"))
        used_hotels.update(_category_item_ids(itin, "hotel"))
        payload = _plan_payload(label, strategy, itin, prep.profile, exclude)
        plans.append(payload)
        summaries.append(payload["summary"])

    pros_cons = compute_pros_cons(summaries)
    for payload, pc in zip(plans, pros_cons):
        payload["pros"] = pc["pros"]
        payload["cons"] = pc["cons"]

    prep.process_steps.append(
        {
            "name": "Tạo 4 phương án (Tournament)",
            "status": "done",
            "detail": "; ".join(f"{p['label']}={p['title']} {format_vnd(p['summary']['total_cost'])}" for p in plans),
        }
    )

    return {
        "query": prep.query.model_dump(),
        "profile": prep.profile.model_dump(),
        "options": plans,
        "candidate_counts": prep.candidate_counts,
        "process_steps": prep.process_steps,
        "bracket": "A vs B → winner vs C → winner vs D",
    }


# Tiến trình thật cho các tác vụ dài (smart-select), đọc qua /api/progress?job=<id>.
_PROGRESS: dict[str, dict[str, object]] = {}


def get_progress(job_id: str) -> dict[str, object]:
    return _PROGRESS.get(job_id, {})


def _set_progress(job_id: str | None, stage: str, pct: int) -> None:
    if job_id:
        _PROGRESS[job_id] = {"stage": stage, "pct": pct}


def smart_tournament(query_text: str, user_id: int = 1, top_k: int | None = None, job_id: str | None = None,
                     _prepared: _Prepared | None = None, selector_context: dict | None = None) -> dict[str, object]:
    """Tournament Selection: tạo 4 phương án -> trọng tài LLM đấu vòng tròn chọn winner ->
    nếu winner mơ hồ/yếu thì SINH THÊM ứng viên (Pass@k theo nhu cầu) -> TINH CHỈNH winner 1 lần."""
    from app.modules.plan_selector import PlanSelector

    top_k = top_k or settings.default_top_k
    _set_progress(job_id, "Chuẩn bị dữ liệu & tìm ứng viên...", 10)
    prep = _prepared or _prepare(query_text, user_id, top_k)
    _set_progress(job_id, "Tạo 4 phương án...", 30)

    # ----- (Bước tạo) 4 phương án cơ sở, khử trùng -----
    entries: list[dict[str, object]] = []
    seen: set[tuple] = set()
    used_attr: set[int] = set()
    used_hotel: set[int] = set()
    for label, strategy in zip(TOURNAMENT_LABELS, STRATEGIES):
        exclude: dict[str, set[int]] = {}
        itin = _solve_strategy(prep, strategy)
        attempts = 0
        while _plan_signature(itin) in seen and attempts < 4:
            exclude = {"attraction": set(used_attr), "hotel": set(used_hotel)}
            itin = _solve_strategy(prep, strategy, exclude)
            attempts += 1
        seen.add(_plan_signature(itin))
        used_attr.update(_category_item_ids(itin, "attractions"))
        used_hotel.update(_category_item_ids(itin, "hotel"))
        payload = _plan_payload(label, strategy, itin, prep.profile, exclude)
        entries.append({"label": label, "strategy": strategy, "itinerary": itin, "payload": payload, "exclude": exclude})

    for entry, pc in zip(entries, compute_pros_cons([e["payload"]["summary"] for e in entries])):
        entry["payload"]["pros"] = pc["pros"]
        entry["payload"]["cons"] = pc["cons"]

    # ----- (Bước chọn) Trọng tài LLM đấu vòng tròn -----
    _set_progress(job_id, "Trọng tài AI đấu loại từng cặp...", 50)
    selector = PlanSelector()
    selector.context = selector_context
    result = selector.round_robin(prep.query, [e["payload"] for e in entries])
    _set_progress(job_id, "Xét bổ sung & tinh chỉnh phương án thắng...", 80)
    winner = next(e for e in entries if e["label"] == result["winner"])

    # ----- (① Pass@k) Chỉ sinh thêm ứng viên KHI CẦN (winner yếu/mơ hồ) -----
    expanded = False
    if _needs_expansion(winner, result):
        for extra in _variation_plans(prep, seen, used_attr, used_hotel):
            entries.append(extra)
            w, reason, _ = selector.judge_pair(prep.query, winner["payload"], extra["payload"])
            result["matchups"].append({"a": winner["label"], "b": extra["label"], "winner": w, "reason": reason})
            if w == extra["label"]:
                winner, result["winner"], result["winner_reason"] = extra, extra["label"], reason
            expanded = True

    # ----- (③ Tinh chỉnh winner 1 lần) -----
    refined_applied = False
    refined = _refine_winner(prep, winner)
    if refined is not None:
        w, reason, _ = selector.judge_pair(prep.query, winner["payload"], refined["payload"])
        result["matchups"].append({"a": winner["label"], "b": refined["label"], "winner": w, "reason": reason})
        if w == refined["label"]:
            entries.append(refined)
            winner, result["winner"], result["winner_reason"] = refined, refined["label"], reason
            refined_applied = True

    prep.process_steps.append(
        {
            "name": "Tournament Selection (AI đấu loại)",
            "status": "done",
            "detail": (
                f"Trọng tài: {result['source']}. Xếp hạng: {' > '.join(result['ranking'])}. "
                f"Đề xuất: {result['winner']}."
                + (" Đã sinh thêm ứng viên." if expanded else "")
                + (" Đã tinh chỉnh winner." if refined_applied else "")
            ),
        }
    )

    _set_progress(job_id, "Hoàn tất", 100)
    return {
        "query": prep.query.model_dump(),
        "profile": prep.profile.model_dump(),
        "options": [e["payload"] for e in entries],
        "recommended": result["winner"],
        "recommended_reason": result["winner_reason"],
        "tournament": {
            "wins": result["wins"],
            "ranking": result["ranking"],
            "matchups": result["matchups"],
            "source": result["source"],
        },
        "expanded": expanded,
        "refined": refined_applied,
        "candidate_counts": prep.candidate_counts,
        "process_steps": prep.process_steps,
    }


def _needs_expansion(winner: dict[str, object], result: dict[str, object]) -> bool:
    """Cần sinh thêm ứng viên khi: winner chưa đạt hết ràng buộc, HOẶC hai hạng đầu hòa điểm."""
    s = winner["payload"]["summary"]
    weak = float(s.get("constraint_pass_rate", 1.0) or 1.0) < 1.0
    wins = sorted((result["wins"] or {}).values(), reverse=True)
    ambiguous = len(wins) >= 2 and wins[0] == wins[1]
    return weak or ambiguous


def _variation_plans(
    prep: _Prepared, seen: set[tuple], used_attr: set[int], used_hotel: set[int]
) -> list[dict[str, object]]:
    """Sinh tối đa 2 phương án MỚI (khác 4 cái đầu) bằng cách loại các lựa chọn đã dùng."""
    out: list[dict[str, object]] = []
    for label, strategy in [("E", "preference"), ("F", "discovery")]:
        exclude = {"attraction": set(used_attr), "hotel": set(used_hotel)}
        itin = _solve_strategy(prep, strategy, exclude)
        sig = _plan_signature(itin)
        if sig in seen:
            continue
        seen.add(sig)
        used_attr.update(_category_item_ids(itin, "attractions"))
        used_hotel.update(_category_item_ids(itin, "hotel"))
        payload = _plan_payload(label, strategy, itin, prep.profile, exclude)
        payload["pros"], payload["cons"] = [], []
        payload["title"] = payload["title"] + " (bổ sung)"
        out.append({"label": label, "strategy": strategy, "itinerary": itin, "payload": payload, "exclude": exclude})
    return out


def _refine_winner(prep: _Prepared, winner: dict[str, object]) -> dict[str, object] | None:
    """Tinh chỉnh: thử ĐỔI khách sạn của winner (loại KS hiện tại, giải lại) -> phương án 'R'."""
    itin = winner["itinerary"]
    strategy = winner["strategy"]
    hotel_ids = _category_item_ids(itin, "hotel")
    if not hotel_ids:
        return None
    new_exclude = {k: set(v) for k, v in winner["exclude"].items()}
    new_exclude.setdefault("hotel", set()).update(hotel_ids)
    refined_itin = _solve_strategy(prep, strategy, new_exclude)
    if _plan_signature(refined_itin) == _plan_signature(itin):
        return None
    payload = _plan_payload("R", strategy, refined_itin, prep.profile, new_exclude)
    payload["pros"], payload["cons"] = [], []
    payload["title"] = STRATEGY_TITLES.get(strategy, strategy) + " (tinh chỉnh)"
    return {"label": "R", "strategy": strategy, "itinerary": refined_itin, "payload": payload, "exclude": new_exclude}


def submit_partial_approval(
    query_text: str,
    user_id: int,
    final_strategy: str,
    approved: list[str],
    rejected: list[str],
    exclude: dict | None = None,
    top_k: int | None = None,
    _prepared: _Prepared | None = None,
    current_override: Itinerary | None = None,
    specific_rejections: dict[str, list[int]] | None = None,
    astor: dict | None = None,
) -> dict[str, object]:
    """Người dùng duyệt/không duyệt từng category. Học sở thích, lưu lịch sử,
    và nếu có category bị từ chối thì sửa plan (Iterative Plan Repair).

    ``astor``: chỉ thị ASTOR (``AstorDirectives.solver_view()``) để bản sửa vẫn giữ điều kiện bắt buộc."""
    if final_strategy not in STRATEGIES:
        raise ValueError(f"final_strategy không hợp lệ: {final_strategy}")
    top_k = top_k or settings.default_top_k
    approved = [c for c in approved if c in CATEGORIES]
    rejected = [c for c in rejected if c in CATEGORIES]
    if any(key not in _CATEGORY_EXCLUDE_KEY.values() for key in (specific_rejections or {})):
        raise ValueError("Unsupported specific rejection category")
    specific_rejections = {key: [int(value) for value in ids]
                           for key, ids in (specific_rejections or {}).items()}

    prep = _prepared or _prepare(query_text, user_id, top_k)
    exclude_map = _parse_exclude(exclude)
    current = current_override or _solve_strategy(prep, final_strategy, exclude_map)

    learner = PreferenceLearner()
    learned = learner.learn_from_partial_approval(current, approved, rejected, prep.profile)

    # Lưu lịch sử feedback từng category.
    repo = TravelRepository()
    repo.append_row(
        "feedback_history",
        {
            "user_id": user_id,
            "strategy": final_strategy,
            "approved": "|".join(approved),
            "rejected": "|".join(rejected),
            "learned_likes": "|".join(learned.get("new_likes", [])),
            "learned_dislikes": "|".join(learned.get("new_dislikes", [])),
            "specific_rejections": json.dumps(specific_rejections or {}, ensure_ascii=False),
        },
    )

    # Iterative Plan Repair: loại các phần tử của category bị từ chối rồi giải lại.
    new_exclude = {k: set(v) for k, v in exclude_map.items()}
    repaired_payload = None
    if rejected or specific_rejections:
        for cat in rejected:
            key = _CATEGORY_EXCLUDE_KEY[cat]
            new_exclude.setdefault(key, set()).update(_category_item_ids(current, cat))
        for key, ids in specific_rejections.items():
            new_exclude.setdefault(key, set()).update(int(value) for value in ids)
        repaired = _solve_strategy(prep, final_strategy, new_exclude, astor=astor)
        repaired_payload = _plan_payload(final_strategy[:1].upper(), final_strategy, repaired, prep.profile)

    return {
        "learned": learned,
        "ready": not rejected,
        "current_plan": _plan_payload(final_strategy[:1].upper(), final_strategy, current, prep.profile),
        "repaired_plan": repaired_payload,
        "exclude": {k: sorted(v) for k, v in new_exclude.items()},
    }


def accept_final_plan(
    query_text: str,
    user_id: int,
    final_strategy: str,
    learned_likes: list[str],
    learned_dislikes: list[str],
    exclude: dict | None = None,
    top_k: int | None = None,
    _prepared: _Prepared | None = None,
    final_override: Itinerary | None = None,
) -> dict[str, object]:
    """Chốt plan: ghi sở thích vào users.csv và lưu final plan vào final_plans.csv."""
    if final_strategy not in STRATEGIES:
        raise ValueError(f"final_strategy không hợp lệ: {final_strategy}")
    top_k = top_k or settings.default_top_k

    prep = _prepared or _prepare(query_text, user_id, top_k)
    final = final_override or _solve_strategy(prep, final_strategy, _parse_exclude(exclude))

    repo = TravelRepository()
    updated = repo.update_user_preferences(user_id, add_likes=learned_likes, add_dislikes=learned_dislikes)

    summary = plan_summary(final, prep.profile)
    approved_tags = sorted({t for day in final.days for a in day.attractions for t in a.tags})
    repo.append_row(
        "final_plans",
        {
            "user_id": user_id,
            "strategy": final_strategy,
            "destination": prep.query.destination,
            "days": prep.query.days,
            "total_cost": summary["total_cost"],
            "total_travel_time_min": summary["total_travel_time_min"],
            "total_travel_distance_km": summary["total_travel_distance_km"],
            "approved_tags": "|".join(approved_tags),
            "rejected_tags": "|".join(learned_dislikes),
        },
    )

    return {
        "rendered": ItineraryGenerator().render(final),
        "summary": summary,
        "updated_preferences": updated,
    }

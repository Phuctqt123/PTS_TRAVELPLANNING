from __future__ import annotations

"""Snapshot dữ liệu OFFLINE + bộ lập kế hoạch có nhớ (memo) cho môi trường RL và benchmark mô phỏng.

Mục tiêu: mỗi ``step()`` phải rẻ để chạy được hàng chục nghìn transition.
- Ứng viên (bay, khách sạn, nhà hàng, điểm tham quan) được chụp một lần cho mỗi request.
- Độ tương đồng embedding + điểm tag của re-ranker được tính MỘT LẦN cho mỗi (request, hồ sơ ước lượng);
  đổi trọng số / top-K chỉ cần tính lại ``rank_score`` bằng đúng công thức của ``Reranker``.
- Kết quả giải được nhớ theo (chiến lược, exclude, trọng số, top-K, phần bị khoá, trần điểm/ngày).
- Tắt OSRM (dùng ước lượng chim bay × hệ số đường bộ) và hạ giới hạn thời gian CP-SAT khi huấn luyện.
"""

import datetime
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from app.config import settings
from app.modules.plan_metrics import plan_summary
from app.modules.plan_selector import _composite_score
from app.modules.reranker import Reranker
from app.modules.search import SearchEngine
from app.schemas.travel import Itinerary, PreferenceProfile, TravelQuery
from app.solver.planner_solver import STRATEGIES, PlannerSolver

ROOT = Path(__file__).resolve().parents[2]
FLIGHT_SNAPSHOT = ROOT / "eval" / "flights_snapshot.json"
DEPART_DATE = "2026-07-25"          # ngày đi của snapshot chuyến bay đã đóng băng
DEFAULT_TOP_K = 30

_FLIGHT_COLS = ["flight_id", "origin", "destination", "departure_time", "arrival_time", "price", "airline"]
_SNAPSHOT_CACHE: dict[str, Any] = {}


def configure_offline(use_osrm: bool = False, cpsat_time_limit_s: float = 1.0) -> None:
    """Cấu hình chạy batch tất định: tắt CLI + mọi nguồn live; tuỳ chọn tắt OSRM và hạ giới hạn CP-SAT."""
    settings.ai_cli_cmd = "___no_cli_in_batch___"
    settings.use_live_flights = False
    settings.use_live_attractions = False
    settings.use_live_hotels = False
    settings.use_live_restaurants = False
    settings.use_live_transport = False
    settings.use_osrm = bool(use_osrm)
    settings.cpsat_time_limit_s = float(cpsat_time_limit_s)


def _snapshot_routes() -> dict[str, list[dict[str, Any]]]:
    if not _SNAPSHOT_CACHE:
        _SNAPSHOT_CACHE.update(json.loads(FLIGHT_SNAPSHOT.read_text(encoding="utf-8"))["routes"])
    return _SNAPSHOT_CACHE


def _flights_frame(origin: str, destination: str, date: str) -> pd.DataFrame:
    rows = [
        {
            "flight_id": i, "origin": origin, "destination": destination,
            "departure_time": r["departure_time"], "arrival_time": r["arrival_time"],
            "price": float(r["price"]), "airline": r["airline"],
        }
        for i, r in enumerate(_snapshot_routes().get(f"{origin}__{destination}__{date}", []), start=1)
    ]
    if not rows:
        return pd.DataFrame(columns=_FLIGHT_COLS)
    return pd.DataFrame(rows, columns=_FLIGHT_COLS).sort_values("price").reset_index(drop=True)


def build_pools(query: TravelQuery) -> dict[str, pd.DataFrame]:
    """Tập ứng viên của một request (kho thật đã thu thập + snapshot chuyến bay)."""
    engine = SearchEngine()
    depart = query.depart_date or DEPART_DATE
    back = (datetime.date.fromisoformat(depart) + datetime.timedelta(days=max(query.days, 1))).isoformat()
    return {
        "flights": _flights_frame(query.origin, query.destination, depart),
        "return_flights": _flights_frame(query.destination, query.origin, back),
        "hotels": engine.hotels(query).reset_index(drop=True),
        "restaurants": engine.restaurants(query).reset_index(drop=True),
        "attractions": engine.attractions(query).reset_index(drop=True),
    }


def _freeze(mapping: dict[str, Iterable[int]] | None) -> tuple:
    return tuple(sorted((k, tuple(sorted(int(i) for i in v))) for k, v in (mapping or {}).items() if v))


def _freeze_ordered(mapping: dict[str, list[int]] | None) -> tuple:
    return tuple(sorted((k, tuple(int(i) for i in v)) for k, v in (mapping or {}).items() if v))


def _freeze_weights(weights: dict[str, float] | None) -> tuple:
    return tuple(sorted((k, round(float(v), 3)) for k, v in (weights or {}).items() if abs(float(v)) > 1e-9))


@dataclass
class PlanConfig:
    """Toàn bộ "núm vặn" mà một hành động sửa có thể thay đổi."""

    strategy: str = "preference"
    exclude: dict[str, set[int]] = field(default_factory=dict)
    weights: dict[str, float] = field(default_factory=dict)
    top_k: int = DEFAULT_TOP_K
    daily_cap: int | None = None

    def copy(self) -> "PlanConfig":
        return PlanConfig(
            strategy=self.strategy,
            exclude={k: set(v) for k, v in self.exclude.items()},
            weights=dict(self.weights),
            top_k=self.top_k,
            daily_cap=self.daily_cap,
        )

    def key(self) -> tuple:
        return (self.strategy, _freeze(self.exclude), _freeze_weights(self.weights), int(self.top_k), self.daily_cap)


class RequestContext:
    """Một request + snapshot ứng viên + cache re-rank + memo kế hoạch."""

    def __init__(self, rid: str, query: TravelQuery, tier: str = "") -> None:
        self.rid = rid
        self.query = query
        self.tier = tier
        self.pools = build_pools(query)
        self._rank_base: dict[tuple, pd.DataFrame] = {}
        self._plans: dict[tuple, Itinerary] = {}
        self._solver = PlannerSolver()
        self.solve_calls = 0
        self.solve_hits = 0

    # ------------------------------------------------------------------
    @property
    def pool_size(self) -> int:
        return len(self.pools["attractions"])

    def _base_ranking(self, likes: tuple[str, ...], dislikes: tuple[str, ...]) -> pd.DataFrame:
        """Chạy re-ranker MỘT LẦN trên toàn bộ pool để lấy similarity + preference_bonus."""
        key = (likes, dislikes)
        if key not in self._rank_base:
            profile = PreferenceProfile(user_id=0, likes=list(likes), dislikes=list(dislikes), summary="")
            pool = self.pools["attractions"]
            self._rank_base[key] = Reranker().rank_attractions(pool, profile, top_k=max(len(pool), 1), weights={})
        return self._rank_base[key]

    def ranked_attractions(
        self,
        likes: tuple[str, ...],
        dislikes: tuple[str, ...],
        weights: dict[str, float],
        top_k: int,
        must_include: Iterable[int] = (),
    ) -> pd.DataFrame:
        """Top-K điểm tham quan theo ĐÚNG công thức của ``Reranker`` với trọng số động hiện tại."""
        base = self._base_ranking(likes, dislikes)
        if base.empty:
            return base
        w_pref = 1.0 + float(weights.get("preference", 0.0))
        w_rating = 1.0 + float(weights.get("rating", 0.0))
        w_cost = float(weights.get("cost", 0.0))
        ranked = base.sort_index().copy()   # về thứ tự gốc của pool để sắp xếp ra kết quả y hệt Reranker
        price = pd.to_numeric(ranked.get("price", 0.0), errors="coerce").fillna(0.0)
        ranked["rank_score"] = (
            w_pref * (ranked["similarity"] + ranked["preference_bonus"])
            + w_rating * (ranked["rating"] / 10.0)
            - w_cost * (price / 100.0)
        )
        ranked = ranked.sort_values("rank_score", ascending=False)
        top = ranked.head(int(top_k))
        keep = {int(i) for i in must_include}
        if keep:
            missing = ranked[ranked["attraction_id"].isin(keep) & ~ranked["attraction_id"].isin(top["attraction_id"])]
            if not missing.empty:
                top = pd.concat([top, missing])
        return top

    # ------------------------------------------------------------------
    def solve(
        self,
        config: PlanConfig,
        likes: Iterable[str],
        dislikes: Iterable[str],
        locked: dict[str, list[int]] | None = None,
    ) -> Itinerary:
        likes_t = tuple(sorted(t.lower() for t in likes))
        dislikes_t = tuple(sorted(t.lower() for t in dislikes))
        key = (config.key(), likes_t, dislikes_t, _freeze_ordered(locked))
        self.solve_calls += 1
        if key in self._plans:
            self.solve_hits += 1
            return self._plans[key]
        candidates = dict(self.pools)
        candidates["attractions"] = self.ranked_attractions(
            likes_t, dislikes_t, config.weights, config.top_k, must_include=(locked or {}).get("attractions", ())
        )
        profile = PreferenceProfile(user_id=0, likes=list(likes_t), dislikes=list(dislikes_t), summary="")
        plan = self._solver.solve(
            self.query, profile, candidates,
            strategy=config.strategy, exclude=config.exclude, weights=config.weights,
            locked=locked, max_daily_attractions=config.daily_cap,
        )
        self._plans[key] = plan
        return plan

    # ------------------------------------------------------------------
    def initial_plan(
        self, likes: Iterable[str], dislikes: Iterable[str], weights: dict[str, float], top_k: int = DEFAULT_TOP_K
    ) -> tuple[Itinerary, PlanConfig]:
        """Kế hoạch ban đầu P₀ theo đúng luồng PTS: 4 chiến lược (khử trùng) -> chọn bằng điểm tổng hợp tất định
        (nhánh fallback của trọng tài) -> mở rộng khi cần -> tinh chỉnh khách sạn. Trả kèm cấu hình đã sinh ra nó.
        """
        likes_l, dislikes_l = list(likes), list(dislikes)
        profile = PreferenceProfile(user_id=0, likes=likes_l, dislikes=dislikes_l, summary="")

        def score(plan: Itinerary) -> float:
            return _composite_score({"summary": plan_summary(plan, profile)})

        def signature(plan: Itinerary) -> tuple:
            return (
                plan.flight.flight_id if plan.flight else 0,
                next((d.hotel.hotel_id for d in plan.days if d.hotel), 0),
                tuple(sorted({a.attraction_id for d in plan.days for a in d.attractions})),
            )

        entries: list[tuple[Itinerary, PlanConfig]] = []
        seen: set[tuple] = set()
        used_attr: set[int] = set()
        used_hotel: set[int] = set()

        def remember(plan: Itinerary) -> None:
            seen.add(signature(plan))
            used_attr.update(a.attraction_id for d in plan.days for a in d.attractions)
            used_hotel.update(d.hotel.hotel_id for d in plan.days if d.hotel)

        for strategy in STRATEGIES:
            cfg = PlanConfig(strategy=strategy, weights=dict(weights), top_k=top_k)
            plan = self.solve(cfg, likes_l, dislikes_l)
            attempts = 0
            while signature(plan) in seen and attempts < 4:
                cfg = PlanConfig(strategy=strategy, weights=dict(weights), top_k=top_k,
                                 exclude={"attraction": set(used_attr), "hotel": set(used_hotel)})
                plan = self.solve(cfg, likes_l, dislikes_l)
                attempts += 1
            remember(plan)
            entries.append((plan, cfg))

        # Đấu vòng tròn với trọng tài fallback: thắng nhiều nhất, hoà thì theo điểm tổng hợp.
        scores = [score(p) for p, _ in entries]
        wins = [sum(1 for j in range(len(entries)) if j != i and (scores[i] > scores[j] or (scores[i] == scores[j] and i < j)))
                for i in range(len(entries))]
        order = sorted(range(len(entries)), key=lambda i: (wins[i], scores[i]), reverse=True)
        winner_plan, winner_cfg = entries[order[0]]

        weak = float(plan_summary(winner_plan, profile).get("constraint_pass_rate", 1.0) or 1.0) < 1.0
        ordered_wins = sorted(wins, reverse=True)
        ambiguous = len(ordered_wins) >= 2 and ordered_wins[0] == ordered_wins[1]
        if weak or ambiguous:
            for strategy in ("preference", "discovery"):
                cfg = PlanConfig(strategy=strategy, weights=dict(weights), top_k=top_k,
                                 exclude={"attraction": set(used_attr), "hotel": set(used_hotel)})
                plan = self.solve(cfg, likes_l, dislikes_l)
                if signature(plan) in seen:
                    continue
                remember(plan)
                if score(plan) > score(winner_plan):
                    winner_plan, winner_cfg = plan, cfg

        hotel_id = next((d.hotel.hotel_id for d in winner_plan.days if d.hotel), None)
        if hotel_id is not None:
            cfg = winner_cfg.copy()
            cfg.exclude.setdefault("hotel", set()).add(hotel_id)
            refined = self.solve(cfg, likes_l, dislikes_l)
            if signature(refined) != signature(winner_plan) and score(refined) > score(winner_plan):
                winner_plan, winner_cfg = refined, cfg
        return winner_plan, winner_cfg.copy()

    def cost_floor(self, likes: Iterable[str], dislikes: Iterable[str], weights: dict[str, float]) -> float:
        """Sàn chi phí thực nghiệm: chi phí kế hoạch tiết kiệm nhất khi ngân sách dư dả.

        Pool ứng viên không phụ thuộc ngân sách nên chỉ cần tạm nới ngân sách rồi giải bằng chiến lược tiết kiệm.
        """
        original, plans = self.query, self._plans
        self.query, self._plans = original.model_copy(update={"budget": 4000.0}), {}
        try:
            plan = self.solve(PlanConfig(strategy="cost_efficient", weights=dict(weights)), likes, dislikes)
        finally:
            self.query, self._plans = original, plans
        return float(plan.total_cost)

    def set_budget(self, budget: float) -> None:
        """Đặt ngân sách cho request (xoá memo vì kế hoạch phụ thuộc ngân sách)."""
        self.query = self.query.model_copy(update={"budget": float(budget)})
        self._plans.clear()


class ContextStore:
    """Giữ ``RequestContext`` theo rid để các phiên dùng lại snapshot và memo."""

    def __init__(self) -> None:
        self._items: dict[str, RequestContext] = {}

    def get(self, rid: str, query: TravelQuery, tier: str = "") -> RequestContext:
        if rid not in self._items:
            self._items[rid] = RequestContext(rid, query, tier)
        return self._items[rid]

    def stats(self) -> dict[str, float]:
        calls = sum(c.solve_calls for c in self._items.values())
        hits = sum(c.solve_hits for c in self._items.values())
        return {"contexts": len(self._items), "solve_calls": calls, "memo_hit_rate": round(hits / calls, 3) if calls else 0.0}

from __future__ import annotations

import time
from typing import Any

import pandas as pd

from app.config import settings
from app.modules.routing_provider import RoutingProvider, last_source as routing_last_source
from app.modules.transport_provider import TransportProvider
from app.schemas.travel import Attraction, Flight, Hotel, Itinerary, ItineraryDay, PreferenceProfile, Restaurant, TravelQuery
from app.utils.geo import CITY_CENTERS, flight_price_url, haversine_km, nearest_neighbor_order


def _transport_note(source: str) -> str:
    if source == "live_cli":
        return "Giá cước Grab tra cứu trực tuyến (web search)."
    if source == "cache":
        return "Giá cước Grab từ cache tra cứu gần đây."
    return "Giá cước Grab ước tính theo mặt bằng Việt Nam (chưa tra web)."

# Khi là một list, mỗi lần ``solve()`` ghi thêm thông tin bước chọn điểm tham quan (đường đi, trạng thái
# CP-SAT, thời gian) vào đây — benchmark khả năng mở rộng dùng để đo solver mà không đổi pipeline.
SOLVE_TRACE: list[dict[str, Any]] | None = None

# Các chiến lược tạo phương án dùng cho Tournament.
STRATEGIES = ["preference", "discovery", "cost_efficient", "time_distance_efficient"]
STRATEGY_TITLES = {
    "preference": "Đậm sở thích",
    "discovery": "Khám phá",
    "cost_efficient": "Tiết kiệm",
    "time_distance_efficient": "Đi lại tối ưu",
}


class PlannerSolver:
    def __init__(self) -> None:
        # Thông tin lần chọn điểm tham quan gần nhất (đường đi: cpsat / geo / greedy_fallback / locked,
        # trạng thái CP-SAT, thời gian giải) để benchmark đo được thay vì bị nuốt lỗi âm thầm.
        self.last_solver_info: dict[str, Any] = {}

    def solve(
        self,
        query: TravelQuery,
        profile: PreferenceProfile,
        candidates: dict[str, pd.DataFrame],
        strategy: str = "preference",
        exclude_attraction_ids: set[int] | None = None,
        exclude: dict[str, set[int]] | None = None,
        weights: dict[str, float] | None = None,
        locked: dict[str, list[int]] | None = None,
        max_daily_attractions: int | None = None,
        astor: dict | None = None,
    ) -> Itinerary:
        """Lập lịch trình.

        ``locked``: khoá TƯỜNG MINH các thành phần đã được duyệt — ``flight`` / ``return_flight`` /
        ``hotel`` (1 id), ``restaurants`` (danh sách id theo đúng thứ tự bữa), ``attractions`` (danh sách id).
        Thành phần bị khoá được giữ nguyên dù đổi chiến lược / trọng số / exclude.
        ``max_daily_attractions``: ghi đè trần số điểm tham quan mỗi ngày (mặc định lấy từ settings).
        ``astor``: chỉ thị ASTOR đã biên dịch (``AstorDirectives.solver_view()``). Mặc định ``None``
        để luồng cũ không đổi.
        """
        weights = weights or {}
        locked = {k: list(v) for k, v in (locked or {}).items() if v}
        daily_cap = int(max_daily_attractions or settings.max_daily_attractions)
        exclude = {k: set(v) for k, v in (exclude or {}).items()}
        if exclude_attraction_ids:
            exclude.setdefault("attraction", set()).update(exclude_attraction_ids)

        transport = TransportProvider()
        # Ước tính trước chi phí Grab cả chuyến để CHỪA ngân sách cho đi lại, tránh
        # việc cộng phí Grab xong lại vượt ngân sách. Dùng một ngày điển hình ~14km/3 điểm.
        transport_reserve = float(
            transport.estimate_day(query.destination, 14.0, 28.0, 3, query.occupancy).get("cost", 0.0)
        ) * query.days
        transport_note = ""

        flight = self._locked_flight(candidates.get("flights", pd.DataFrame()), locked.get("flight")) or self._pick_flight(
            candidates.get("flights", pd.DataFrame()), exclude.get("flight")
        )
        return_flight = self._locked_flight(
            candidates.get("return_flights", pd.DataFrame()), locked.get("return_flight")
        ) or self._pick_flight(candidates.get("return_flights", pd.DataFrame()), exclude.get("return_flight"))
        hotel = self._locked_hotel(candidates.get("hotels", pd.DataFrame()), locked.get("hotel")) or self._pick_hotel(
            candidates.get("hotels", pd.DataFrame()), query, strategy, exclude.get("hotel"), weights
        )
        restaurants = self._locked_restaurants(
            candidates.get("restaurants", pd.DataFrame()), locked.get("restaurants")
        ) or self._pick_restaurants(
            candidates.get("restaurants", pd.DataFrame()), query.days, query.cuisine, strategy, exclude.get("restaurant"), weights,
            profile=profile, astor=astor,
        )
        locked_attraction_rows = self._locked_attraction_rows(
            candidates.get("attractions", pd.DataFrame()), locked.get("attractions")
        )
        attraction_rows = locked_attraction_rows or self._pick_attractions(
            candidates.get("attractions", pd.DataFrame()),
            query,
            profile,
            flight,
            hotel,
            restaurants,
            strategy=strategy,
            exclude_ids=exclude.get("attraction") or set(),
            transport_reserve=transport_reserve,
            return_flight=return_flight,
            weights=weights,
            daily_cap=daily_cap,
            astor=astor,
        )
        if locked_attraction_rows:
            self.last_solver_info = {
                "path": "locked", "status": "LOCKED", "wall_time_s": 0.0, "n_vars": len(locked_attraction_rows),
            }

        if SOLVE_TRACE is not None:
            SOLVE_TRACE.append({**self.last_solver_info, "strategy": strategy})

        attraction_objs = [self._attraction_from_row(row) for row in attraction_rows]
        attractions_by_day = self._assign_days(attraction_objs, hotel, query.days, daily_cap)

        days: list[ItineraryDay] = []
        for day_number in range(1, query.days + 1):
            day_attractions = attractions_by_day[day_number - 1]
            day_restaurants = restaurants[(day_number - 1) * 3 : day_number * 3]
            distance_km, time_min = self._day_travel(day_attractions, hotel)
            trip = transport.estimate_day(
                query.destination, distance_km, time_min, len(day_attractions), query.occupancy
            )
            transport_note = _transport_note(trip.get("source", ""))
            daily_cost = sum(item.price for item in day_attractions) * query.occupancy
            daily_cost += sum(item.estimated_price for item in day_restaurants) * query.occupancy
            daily_cost += float(trip.get("cost", 0.0))
            if hotel and day_number < query.days:
                daily_cost += hotel.price_per_night
            days.append(
                ItineraryDay(
                    day=day_number,
                    breakfast=day_restaurants[0] if len(day_restaurants) > 0 else None,
                    lunch=day_restaurants[1] if len(day_restaurants) > 1 else None,
                    dinner=day_restaurants[2] if len(day_restaurants) > 2 else None,
                    attractions=day_attractions,
                    hotel=hotel,
                    daily_cost=round(daily_cost, 2),
                    travel_distance_km=round(distance_km, 2),
                    travel_time_min=round(time_min, 1),
                    transport_mode=str(trip.get("mode", "")),
                    transport_cost=round(float(trip.get("cost", 0.0)), 2),
                    transport_options=list(trip.get("options", [])),
                )
            )
        total_cost = sum(day.daily_cost for day in days) + query.occupancy * ((flight.price if flight else 0.0) + (return_flight.price if return_flight else 0.0))
        total_distance = sum(day.travel_distance_km for day in days)
        total_time = sum(day.travel_time_min for day in days)
        total_transport = sum(day.transport_cost for day in days)
        pref_score = sum(self._preference_score(attraction, profile) for day in days for attraction in day.attractions)
        constraints = self._validate(query, flight, return_flight, hotel, days, total_cost)
        return Itinerary(
            query=query,
            flight=flight,
            return_flight=return_flight,
            days=days,
            total_cost=round(total_cost, 2),
            preference_score=round(pref_score, 2),
            constraints_passed=constraints,
            notes=[] if all(constraints.values()) else ["Một số ràng buộc chưa thể thỏa mãn hoàn toàn với tập ứng viên hiện có."],
            strategy=strategy,
            total_travel_distance_km=round(total_distance, 2),
            total_travel_time_min=round(total_time, 1),
            total_transport_cost=round(total_transport, 2),
            transport_note=transport_note,
            routing_source=routing_last_source(),
        )

    def repair_plan(
        self,
        query: TravelQuery,
        profile: PreferenceProfile,
        candidates: dict[str, pd.DataFrame],
        strategy: str,
        exclude: dict[str, set[int]],
        astor: dict | None = None,
    ) -> Itinerary:
        """Tạo lại plan, giữ nguyên chiến lược nhưng loại bỏ các lựa chọn bị từ chối.

        Vì pipeline tất định, các category KHÔNG bị loại sẽ giữ nguyên như cũ
        (đã được người dùng duyệt), còn category bị từ chối sẽ được thay bằng
        lựa chọn tốt kế tiếp.
        """
        return self.solve(query, profile, candidates, strategy=strategy, exclude=exclude, astor=astor)

    # ----- Geo: gom điểm theo cụm & tính quãng đường -----

    @staticmethod
    def _has_coords(items: list[Attraction], hotel: Hotel | None) -> bool:
        if hotel is None or (hotel.lat == 0.0 and hotel.lon == 0.0):
            return False
        return all(not (a.lat == 0.0 and a.lon == 0.0) for a in items) and bool(items)

    def _assign_days(
        self, attractions: list[Attraction], hotel: Hotel | None, days: int, daily_cap: int | None = None
    ) -> list[list[Attraction]]:
        """Chia điểm tham quan vào từng ngày.

        Nếu có toạ độ: sắp theo lộ trình láng giềng gần nhất từ khách sạn rồi cắt
        thành các ngày liền mạch — điểm gần nhau rơi vào cùng ngày. Không có toạ độ:
        rải luân phiên như cũ.
        """
        buckets: list[list[Attraction]] = [[] for _ in range(days)]
        if not attractions:
            return buckets

        cap = int(daily_cap or settings.max_daily_attractions)
        if self._has_coords(attractions, hotel):
            points = [(a.lat, a.lon) for a in attractions]
            order = nearest_neighbor_order((hotel.lat, hotel.lon), points)
            ordered = [attractions[i] for i in order]
            # Chia thành các cụm liền mạch CÂN BẰNG: điểm gần nhau ở cùng ngày,
            # nhưng số ngày được rải đều (tránh dồn hết vào 1 ngày, để trống ngày khác).
            n = len(ordered)
            base, extra = divmod(n, days)
            idx = 0
            for d in range(days):
                size = min(base + (1 if d < extra else 0), cap)
                buckets[d] = ordered[idx : idx + size]
                idx += size
            # Nếu còn dư do trần cap, nhét vào ngày còn chỗ.
            for attraction in ordered[idx:]:
                for d in range(days):
                    if len(buckets[d]) < cap:
                        buckets[d].append(attraction)
                        break
            # Trong mỗi ngày, sắp lại theo lộ trình từ khách sạn để quãng đường gọn.
            for d in range(days):
                if len(buckets[d]) > 1:
                    pts = [(a.lat, a.lon) for a in buckets[d]]
                    sub = nearest_neighbor_order((hotel.lat, hotel.lon), pts)
                    buckets[d] = [buckets[d][i] for i in sub]
            return buckets

        for index, attraction in enumerate(attractions):
            target_day = index % days
            if len(buckets[target_day]) < cap:
                buckets[target_day].append(attraction)
        return buckets

    def _day_travel(self, attractions: list[Attraction], hotel: Hotel | None) -> tuple[float, float]:
        """Quãng đường (km) và thời gian (phút) cho lộ trình một ngày: KS → các điểm → KS.

        Dùng OSRM (đường bộ THẬT) nếu bật; lỗi/offline thì fallback chim bay × 1.35.
        """
        if not self._has_coords(attractions, hotel):
            return 0.0, 0.0
        route = [(hotel.lat, hotel.lon)] + [(a.lat, a.lon) for a in attractions] + [(hotel.lat, hotel.lon)]
        result = RoutingProvider().route(route)
        return result["distance_km"], result["time_min"]

    # ----- Chọn điểm tham quan theo chiến lược -----

    def _pick_attractions(
        self,
        attractions: pd.DataFrame,
        query: TravelQuery,
        profile: PreferenceProfile,
        flight: Flight | None,
        hotel: Hotel | None,
        restaurants: list[Restaurant],
        strategy: str = "preference",
        exclude_ids: set[int] | None = None,
        transport_reserve: float = 0.0,
        return_flight: Flight | None = None,
        weights: dict[str, float] | None = None,
        daily_cap: int | None = None,
        astor: dict | None = None,
    ) -> list[dict[str, Any]]:
        self.last_solver_info = {"path": "empty", "status": "EMPTY", "wall_time_s": 0.0, "n_vars": 0}
        if attractions.empty:
            return []
        daily_cap = int(daily_cap or settings.max_daily_attractions)
        weights = weights or {}
        exclude_ids = exclude_ids or set()
        astor = astor or {}
        require_tags = [str(tag).casefold() for tag in astor.get("require_tags", [])]
        forbid_tags = {str(tag).casefold() for tag in astor.get("forbid_tags", [])}
        soft_tag_tiers = astor.get("soft_tag_tiers", [])
        lexicographic = bool(require_tags or soft_tag_tiers or astor.get("price_first"))
        pool = attractions
        if exclude_ids and "attraction_id" in attractions.columns:
            filtered = attractions[~attractions["attraction_id"].isin(exclude_ids)]
            pool = filtered
        if forbid_tags and "tags" in pool.columns:
            # ASTOR must_not: loại hẳn khỏi tập ứng viên, kể cả khi bổ sung cho đủ ngày.
            pool = pool[~pool["tags"].map(lambda value: bool(self._row_tags(value) & forbid_tags))]
            if pool.empty:
                self.last_solver_info = {"path": "empty", "status": "EMPTY_AFTER_ASTOR_FILTER",
                                         "wall_time_s": 0.0, "n_vars": 0}
                return []
        base_cost = query.occupancy * ((flight.price if flight else 0.0) + (return_flight.price if return_flight else 0.0))
        base_cost += hotel.price_per_night * max(query.days - 1, 0) if hotel else 0.0
        base_cost += query.occupancy * sum(item.estimated_price for item in restaurants)
        base_cost += max(0.0, transport_reserve)  # chừa ngân sách cho chi phí Grab/taxi
        budget_left = max(0.0, query.budget - base_cost) / query.occupancy
        limit = min(len(pool), query.days * daily_cap)
        # Số điểm tối thiểu để KHÔNG có ngày nào trống (mỗi ngày >= min_daily_attractions),
        # miễn là còn đủ ứng viên trong pool.
        min_needed = min(len(pool), query.days * settings.min_daily_attractions)

        # Chiến lược "đi lại tối ưu": chọn cụm điểm gần nhau quanh khách sạn.
        # Khi ASTOR có điều kiện bắt buộc / ưu tiên về loại điểm, heuristic địa lý không bảo đảm được
        # các điều kiện đó nên mọi chiến lược đều đi qua CP-SAT.
        if (strategy == "time_distance_efficient" and not lexicographic
                and hotel is not None and not (hotel.lat == 0.0 and hotel.lon == 0.0)):
            started = time.perf_counter()
            geo = self._pick_attractions_geo(pool, hotel, budget_left, limit)
            if geo:
                self.last_solver_info = {
                    "path": "geo", "status": "HEURISTIC", "n_vars": len(pool),
                    "wall_time_s": round(time.perf_counter() - started, 5),
                }
                return self._fill_days(geo, pool, min_needed)

        try:
            from ortools.sat.python import cp_model

            model = cp_model.CpModel()
            rows = pool.reset_index(drop=True)
            xs = [model.NewBoolVar(f"a_{i}") for i in range(len(rows))]
            model.Add(sum(xs) <= limit)
            model.Add(sum(int(rows.loc[i, "price"] * 100) * xs[i] for i in range(len(rows))) <= int(budget_left * 100))
            model.Add(sum(xs) >= min(settings.min_daily_attractions * query.days, len(rows), limit))
            base_cw = settings.cost_weight_saving if strategy == "cost_efficient" else settings.cost_weight_default
            # Ưu tiên "giá rẻ" từ khảo sát (W_cost) khuếch đại mức phạt giá.
            cost_weight = int(round(base_cw * (1.0 + float(weights.get("cost", 0.0)))))
            objective_terms = []
            for i in range(len(rows)):
                row = rows.loc[i]
                score = int(self._attraction_value(row, profile, strategy) * 1000)
                cost_penalty = int(float(row.price) * cost_weight)
                objective_terms.append((score - cost_penalty) * xs[i])
            solver = cp_model.CpSolver()
            time_limit = float(settings.cpsat_time_limit_s)
            solver.parameters.max_time_in_seconds = time_limit
            started = time.perf_counter()
            astor_info: dict[str, Any] = {}
            if lexicographic:
                status, astor_info = self._solve_astor_lexicographic(
                    cp_model, model, solver, rows, xs, sum(objective_terms),
                    require_tags, soft_tag_tiers, bool(astor.get("price_first")),
                )
            else:
                model.Maximize(sum(objective_terms))
                status = solver.Solve(model)
            wall = time.perf_counter() - started
            self.last_solver_info = {
                "path": "cpsat_astor" if lexicographic else "cpsat", "status": solver.StatusName(status),
                "n_vars": len(rows), "wall_time_s": round(wall, 5), "time_limit_s": time_limit,
                # Hết giờ: không chứng minh được tối ưu trong giới hạn thời gian.
                "timeout": bool(status != cp_model.OPTIMAL and wall >= 0.98 * time_limit * max(1, len(astor_info.get("stages", [])))),
                **({"astor": astor_info} if lexicographic else {}),
            }
            if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                selected = [rows.loc[i].to_dict() for i, x in enumerate(xs) if solver.Value(x) == 1]
                selected = sorted(selected, key=lambda row: row.get("rank_score", row.get("rating", 0)), reverse=True)
                return self._fill_days(selected, pool, min_needed)
            self.last_solver_info["path"] = "greedy_fallback"  # CP-SAT không ra nghiệm (INFEASIBLE/UNKNOWN)
        except Exception as exc:  # thiếu OR-Tools hoặc lỗi mô hình -> ghi lại thay vì nuốt lỗi âm thầm
            self.last_solver_info = {
                "path": "greedy_fallback", "status": "ERROR", "n_vars": len(pool),
                "wall_time_s": 0.0, "error": f"{type(exc).__name__}: {exc}",
            }
        rows = pool.copy()
        rows["solver_score"] = rows.apply(lambda row: self._attraction_value(row, profile, strategy) - float(row.price) / 100.0, axis=1)
        selected: list[dict[str, Any]] = []
        spent = 0.0
        ranked = rows.sort_values("solver_score", ascending=False)
        # ASTOR must: lấy trước điểm tốt nhất mang mỗi loại bắt buộc (kể cả khi vượt ngân sách còn lại;
        # kiểm tra ngân sách sau khi giải sẽ báo trung thực).
        for tag in require_tags:
            if any(tag in self._row_tags(item.get("tags")) for item in selected):
                continue
            tagged = ranked[ranked["tags"].map(lambda value: tag in self._row_tags(value))] if "tags" in ranked.columns else ranked.iloc[0:0]
            if not tagged.empty and len(selected) < limit:
                row = tagged.iloc[0]
                selected.append(row.to_dict())
                spent += float(row.price)
        chosen = {item.get("attraction_id") for item in selected}
        for _, row in ranked.iterrows():
            price = float(row.price)
            if len(selected) >= limit:
                break
            if row.get("attraction_id") in chosen:
                continue
            if spent + price <= budget_left:
                selected.append(row.to_dict())
                spent += price
        return self._fill_days(selected, pool, min_needed)

    @staticmethod
    def _row_tags(value: Any) -> set[str]:
        if isinstance(value, str):
            return {tag.strip().casefold() for tag in value.split("|") if tag.strip()}
        if isinstance(value, (list, tuple, set, frozenset)):
            return {str(tag).strip().casefold() for tag in value if str(tag).strip()}
        return set()

    def _solve_astor_lexicographic(
        self, cp_model: Any, model: Any, solver: Any, rows: pd.DataFrame, xs: list[Any], pts_objective: Any,
        require_tags: list[str], soft_tag_tiers: list[list[dict]], price_first: bool,
    ) -> tuple[int, dict[str, Any]]:
        """Tối ưu từ điển (lexicographic) theo bậc ưu tiên ASTOR ngay trong CP-SAT.

        Thứ tự: (giá nếu ``price_first``) → bậc mềm 1 → bậc mềm 2 → … → mục tiêu PTS gốc.
        Sau mỗi bậc, giá trị tốt nhất tìm được được cố định thành ràng buộc ``≥`` rồi mới
        tối ưu bậc sau, nên bậc thấp không thể đánh đổi bậc cao hơn.
        """
        tag_sets = [self._row_tags(rows.loc[i, "tags"]) if "tags" in rows.columns else set() for i in range(len(rows))]
        info: dict[str, Any] = {"unsatisfiable_required_tags": [], "stages": []}
        for tag in require_tags:
            members = [xs[i] for i in range(len(rows)) if tag in tag_sets[i]]
            if members:
                model.Add(sum(members) >= 1)
            else:
                info["unsatisfiable_required_tags"].append(tag)
        stages: list[tuple[str, Any]] = []
        if price_first:
            stages.append(("attraction_cost", -sum(int(round(float(rows.loc[i, "price"]) * 100)) * xs[i] for i in range(len(rows)))))
        for index, tier in enumerate(soft_tag_tiers):
            indicators = []
            for item in tier:
                value = str(item["value"]).casefold()
                members = [xs[i] for i in range(len(rows)) if value in tag_sets[i]]
                satisfied = model.NewBoolVar(f"astor_{item['id']}")
                if item.get("negated"):
                    if members:
                        model.Add(sum(members) == 0).OnlyEnforceIf(satisfied)
                else:
                    if members:
                        model.Add(sum(members) >= 1).OnlyEnforceIf(satisfied)
                    else:
                        model.Add(satisfied == 0)
                indicators.append(satisfied)
            stages.append((f"soft_tier_{index + 1}", sum(indicators)))
        stages.append(("pts_objective", pts_objective))
        status = cp_model.UNKNOWN
        for position, (name, expression) in enumerate(stages):
            model.Maximize(expression)
            status = solver.Solve(model)
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                info["stages"].append({"stage": name, "status": solver.StatusName(status)})
                return status, info
            best = int(round(solver.ObjectiveValue()))
            info["stages"].append({"stage": name, "status": solver.StatusName(status), "value": best})
            if position < len(stages) - 1:
                model.Add(expression >= best)
        return status, info

    @staticmethod
    def _fill_days(selected: list[dict[str, Any]], pool: pd.DataFrame, min_needed: int) -> list[dict[str, Any]]:
        """Đảm bảo đủ tối thiểu điểm tham quan để không ngày nào trống (0km).

        Khi ngân sách quá chặt khiến solver chọn ít hơn ``min_needed`` điểm (dẫn tới
        ngày trống → 0km), ta bổ sung các điểm RẺ NHẤT còn lại cho đủ. Việc này có
        thể làm chi phí nhích lên; ràng buộc ngân sách sẽ báo CẢNH BÁO một cách trung
        thực thay vì trả về lịch trình rỗng vô nghĩa.
        """
        if min_needed <= 0 or len(selected) >= min_needed or pool.empty or "attraction_id" not in pool.columns:
            return selected
        chosen_ids = {item.get("attraction_id") for item in selected}
        remaining = pool[~pool["attraction_id"].isin(chosen_ids)]
        if remaining.empty:
            return selected
        for _, row in remaining.sort_values("price").iterrows():
            if len(selected) >= min_needed:
                break
            selected.append(row.to_dict())
        return selected

    @staticmethod
    def _pick_attractions_geo(pool: pd.DataFrame, hotel: Hotel, budget_left: float, limit: int) -> list[dict[str, Any]]:
        """Chọn cụm điểm gần nhau: bắt đầu từ điểm rating cao gần khách sạn,
        lần lượt thêm điểm gần cụm nhất mà vẫn trong ngân sách."""
        rows = pool.reset_index(drop=True)
        if "lat" not in rows.columns or "lon" not in rows.columns:
            return []
        # Hạt giống: điểm rating cao và gần khách sạn nhất (rating cao ưu tiên hơn).
        rows = rows.copy()
        rows["_dist_hotel"] = rows.apply(lambda r: haversine_km(hotel.lat, hotel.lon, float(r.lat), float(r.lon)), axis=1)
        rows["_seed_score"] = rows["rating"].astype(float) - rows["_dist_hotel"] * 0.3
        seed = rows.sort_values("_seed_score", ascending=False).iloc[0]
        selected: list[dict[str, Any]] = [seed.to_dict()]
        spent = float(seed.price)
        used = {int(seed.attraction_id)}
        anchor = (float(seed.lat), float(seed.lon))
        while len(selected) < limit:
            remaining = rows[~rows.attraction_id.isin(used)]
            if remaining.empty:
                break
            remaining = remaining.copy()
            remaining["_d"] = remaining.apply(lambda r: haversine_km(anchor[0], anchor[1], float(r.lat), float(r.lon)), axis=1)
            nxt = None
            for _, r in remaining.sort_values("_d").iterrows():
                if spent + float(r.price) <= budget_left:
                    nxt = r
                    break
            if nxt is None:
                break
            selected.append(nxt.to_dict())
            spent += float(nxt.price)
            used.add(int(nxt.attraction_id))
        for item in selected:
            item.pop("_dist_hotel", None)
            item.pop("_seed_score", None)
            item.pop("_d", None)
        return selected

    def _attraction_value(self, row: Any, profile: PreferenceProfile, strategy: str) -> float:
        """Giá trị mục tiêu mỗi điểm tham quan theo chiến lược."""
        rating = float(row.get("rating", 4.0))
        if strategy in ("discovery", "cost_efficient", "time_distance_efficient"):
            return rating
        return float(row.get("rank_score", rating)) + self._tag_score(str(row.tags), profile)

    # ----- Khoá tường minh thành phần đã duyệt -----

    @staticmethod
    def _locked_flight(flights: pd.DataFrame, ids: list[int] | None) -> Flight | None:
        if not ids or flights.empty:
            return None
        rows = flights[flights["flight_id"] == ids[0]]
        if rows.empty:
            return None
        flight = Flight.model_validate(rows.iloc[0].to_dict())
        if not flight.booking_url:
            flight = flight.model_copy(
                update={"booking_url": flight_price_url(flight.origin, flight.destination, flight.departure_time)}
            )
        return flight

    @staticmethod
    def _locked_hotel(hotels: pd.DataFrame, ids: list[int] | None) -> Hotel | None:
        if not ids or hotels.empty:
            return None
        rows = hotels[hotels["hotel_id"] == ids[0]]
        return Hotel.model_validate(rows.iloc[0].to_dict()) if not rows.empty else None

    @staticmethod
    def _locked_restaurants(restaurants: pd.DataFrame, ids: list[int] | None) -> list[Restaurant]:
        """Giữ đúng danh sách bữa ăn đã duyệt (theo thứ tự, cho phép lặp). Thiếu id nào -> coi như không khoá."""
        if not ids or restaurants.empty:
            return []
        by_id = {int(row["restaurant_id"]): row for row in restaurants.to_dict("records")}
        if any(int(i) not in by_id for i in ids):
            return []
        return [Restaurant.model_validate(by_id[int(i)]) for i in ids]

    @staticmethod
    def _locked_attraction_rows(attractions: pd.DataFrame, ids: list[int] | None) -> list[dict[str, Any]]:
        if not ids or attractions.empty or "attraction_id" not in attractions.columns:
            return []
        by_id = {int(row["attraction_id"]): row for row in attractions.to_dict("records")}
        if any(int(i) not in by_id for i in ids):
            return []
        return [by_id[int(i)] for i in ids]

    # ----- Chọn flight / hotel / restaurant -----

    @staticmethod
    def _pick_flight(flights: pd.DataFrame, exclude_ids: set[int] | None = None) -> Flight | None:
        if flights.empty:
            return None
        pool = flights
        if exclude_ids:
            filtered = flights[~flights["flight_id"].isin(exclude_ids)]
            if not filtered.empty:
                pool = filtered
        flight = Flight.model_validate(pool.sort_values("price").iloc[0].to_dict())
        # Luôn kèm link tra giá vé thật (giữ link do provider trả nếu đã có).
        if not flight.booking_url and not settings.sandbox_mode:
            flight = flight.model_copy(
                update={"booking_url": flight_price_url(flight.origin, flight.destination, flight.departure_time)}
            )
        return flight

    @staticmethod
    def _pick_hotel(
        hotels: pd.DataFrame,
        query: TravelQuery,
        strategy: str = "preference",
        exclude_ids: set[int] | None = None,
        weights: dict[str, float] | None = None,
    ) -> Hotel | None:
        weights = weights or {}
        if hotels.empty:
            return None
        pool = hotels
        if exclude_ids:
            filtered = hotels[~hotels["hotel_id"].isin(exclude_ids)]
            if not filtered.empty:
                pool = filtered
        # Chặn khách sạn quá đắt để luôn còn ngân sách cho điểm tham quan,
        # tránh phương án "cháy ngân sách" 0 điểm tham quan, 0 km.
        cap_per_night = query.budget * settings.hotel_budget_ratio / max(query.days, 1)
        affordable = pool[pool["price_per_night"] <= cap_per_night]
        if not affordable.empty:
            pool = affordable
        prefers_rating = float(weights.get("rating", 0.0)) >= 1.0
        if prefers_rating or strategy == "discovery":
            # User ưu tiên "rating cao" (Q4=D) hoặc chiến lược khám phá -> chọn rating trước.
            ordered = pool.sort_values(["rating", "price_per_night"], ascending=[False, True])
        elif strategy == "time_distance_efficient" and "lat" in pool.columns:
            # Ưu tiên khách sạn gần tâm thành phố để lộ trình ngắn.
            center = CITY_CENTERS.get(query.destination, (16.0, 108.0))
            tmp = pool.copy()
            tmp["_d"] = tmp.apply(lambda r: haversine_km(center[0], center[1], float(r.lat), float(r.lon)), axis=1)
            ordered = tmp.sort_values(["_d", "price_per_night"], ascending=[True, True])
        else:
            ordered = pool.sort_values(["price_per_night", "rating"], ascending=[True, False])
        return Hotel.model_validate(ordered.iloc[0].drop(labels=["_d"], errors="ignore").to_dict())

    @staticmethod
    def _pick_restaurants(
        restaurants: pd.DataFrame,
        days: int,
        cuisine: str | None = None,
        strategy: str = "preference",
        exclude_ids: set[int] | None = None,
        weights: dict[str, float] | None = None,
        profile: PreferenceProfile | None = None,
        astor: dict | None = None,
    ) -> list[Restaurant]:
        """Chọn 3 bữa/ngày.

        Hai núm SỬA (mặc định tắt, chỉ bật bởi hành động sửa kế hoạch nên pipeline mặc định không đổi):
        - ``weights["meal_preference"] ≥ 1``: ưu tiên nhà hàng có tag khớp sở thích của người dùng.
        - ``weights["meal_variety"] ≥ 1``   : xen kẽ ẩm thực — mỗi ngày một bữa đúng món yêu cầu, các bữa còn lại
          luân phiên giữa các nền ẩm thực khác (thay vì mọi bữa đều cùng một nền ẩm thực).
        """
        if restaurants.empty:
            return []
        weights = weights or {}
        meal_preference = float(weights.get("meal_preference", 0.0)) >= 1.0 and profile is not None and bool(profile.likes)
        meal_variety = float(weights.get("meal_variety", 0.0)) >= 1.0
        rating_mode = float(weights.get("rating", 0.0)) >= 1.0
        cost_mode = strategy == "cost_efficient" or float(weights.get("restaurant_cost", weights.get("cost", 0.0))) >= 1.0
        rows = restaurants.copy()
        if exclude_ids:
            filtered = rows[~rows["restaurant_id"].isin(exclude_ids)]
            rows = filtered
        astor = astor or {}
        forbid = {str(value).casefold() for value in astor.get("forbid_cuisines", [])}
        soft_cuisine_tiers = astor.get("soft_cuisine_tiers", [])
        avoid = {str(item["value"]).casefold() for tier in soft_cuisine_tiers for item in tier if item.get("negated")}
        if (forbid or avoid) and "cuisine" in rows.columns:
            folded = rows["cuisine"].astype(str).str.strip().str.casefold()
            rows = rows[~folded.isin(forbid)]  # ASTOR must_not: loại hẳn
            if avoid:
                kept = rows[~rows["cuisine"].astype(str).str.strip().str.casefold().isin(avoid)]
                if not kept.empty:  # should_not: chỉ tránh khi vẫn còn lựa chọn khác
                    rows = kept
        if rows.empty:
            return []
        astor_pool = rows.copy()
        if cuisine:
            rows["cuisine_match"] = rows.cuisine.str.lower() == cuisine.lower()
            if cost_mode and not rating_mode:
                rows = rows.sort_values(["cuisine_match", "price_level", "rating"], ascending=[False, True, False])
            else:
                rows = rows.sort_values(["cuisine_match", "rating", "price_level"], ascending=[False, False, True])
        elif cost_mode and not rating_mode:
            rows = rows.sort_values(["price_level", "rating"], ascending=[True, False])
        else:
            rows = rows.sort_values(["rating", "price_level"], ascending=[False, True])
        if meal_preference:
            likes = [like.lower() for like in profile.likes]
            rows["_pref_match"] = [
                sum(1 for like in likes if like in tags.lower()) if isinstance(tags, str) else 0 for tags in rows["tags"]
            ]
            # Sắp xếp ổn định: giữ thứ tự hiện có (rating / giá) trong từng mức khớp sở thích.
            keys = ["cuisine_match", "_pref_match"] if cuisine else ["_pref_match"]
            rows = rows.sort_values(keys, ascending=[False] * len(keys), kind="stable")
        if meal_variety:
            rows = PlannerSolver._interleave_cuisines(rows, days, cuisine)
        rows = rows.head(days * 3)
        picked = [Restaurant.model_validate(row.to_dict()) for _, row in rows.iterrows()]
        if picked and len(picked) < days * 3:
            index = 0
            while len(picked) < days * 3:
                picked.append(picked[index % len(rows)])
                index += 1
        wanted = [str(value).casefold() for value in astor.get("require_cuisines", [])]
        wanted += [str(item["value"]).casefold() for tier in soft_cuisine_tiers for item in tier if not item.get("negated")]
        if wanted and picked:
            picked = PlannerSolver._place_cuisines(picked, astor_pool, wanted, prefer_cheap=cost_mode and not rating_mode)
        return picked

    @staticmethod
    def _place_cuisines(picked: list[Restaurant], pool: pd.DataFrame, wanted: list[str],
                        prefer_cheap: bool = False) -> list[Restaurant]:
        """Bảo đảm mỗi nền ẩm thực ASTOR yêu cầu có ít nhất một bữa (bắt buộc trước, rồi theo bậc ưu tiên).

        Chỉ thay những bữa có nền ẩm thực không nằm trong danh sách cần giữ; bắt đầu từ bữa
        trưa ngày 1 để bữa sáng (thường là món địa phương) ít bị đổi nhất.
        """
        picked = list(picked)
        keep = set(wanted)
        folded = pool["cuisine"].astype(str).str.strip().str.casefold() if "cuisine" in pool.columns else None
        order = list(range(1, len(picked))) + [0]
        for cuisine in dict.fromkeys(wanted):
            if any(item.cuisine.strip().casefold() == cuisine for item in picked):
                continue
            if folded is None:
                continue
            options = pool[folded == cuisine]
            if options.empty:
                continue
            keys, ascending = (["price_level", "rating"], [True, False]) if prefer_cheap else (["rating", "price_level"], [False, True])
            best = options.sort_values(keys, ascending=ascending).iloc[0]
            slot = next((i for i in order if picked[i].cuisine.strip().casefold() not in keep), None)
            if slot is None:
                continue
            picked[slot] = Restaurant.model_validate(best.to_dict())
        return picked

    @staticmethod
    def _interleave_cuisines(rows: pd.DataFrame, days: int, cuisine: str | None) -> pd.DataFrame:
        """Xếp lại danh sách (đã theo thứ tự ưu tiên) để các bữa đa dạng ẩm thực.

        Có yêu cầu món: mỗi ngày đúng một bữa (bữa trưa) thuộc nền ẩm thực yêu cầu; các bữa còn lại lấy luân phiên
        từ các nền ẩm thực khác. Không yêu cầu món: luân phiên qua mọi nền ẩm thực.
        """
        need = days * 3
        records = rows.to_dict("records")
        if len(records) <= need:
            return rows
        target = cuisine.lower() if cuisine else None
        queues: dict[str, list[dict[str, Any]]] = {}
        for record in records:
            queues.setdefault(str(record["cuisine"]).lower(), []).append(record)
        anchors = queues.pop(target, [])[:days] if target else []
        others: list[dict[str, Any]] = []
        order = list(queues)
        while len(others) < need - len(anchors) and any(queues[c] for c in order):
            for name in order:
                if queues[name] and len(others) < need - len(anchors):
                    others.append(queues[name].pop(0))
        if len(anchors) + len(others) < need:
            return rows
        arranged: list[dict[str, Any]] = []
        for _day in range(days):
            lunch = anchors.pop(0) if anchors else others.pop(0)
            arranged.extend([others.pop(0), lunch, others.pop(0)])
        return pd.DataFrame(arranged)

    @staticmethod
    def _attraction_from_row(row: dict[str, Any]) -> Attraction:
        row = dict(row)
        if isinstance(row.get("tags"), str):
            row["tags"] = [tag for tag in row["tags"].split("|") if tag]
        return Attraction.model_validate(row)

    @staticmethod
    def _tag_score(tags: str, profile: PreferenceProfile) -> float:
        lowered = tags.lower()
        return sum(10 for like in profile.likes if like.lower() in lowered) - sum(20 for dislike in profile.dislikes if dislike.lower() in lowered)

    def _preference_score(self, attraction: Attraction, profile: PreferenceProfile) -> float:
        return self._tag_score("|".join(attraction.tags), profile) + attraction.rating

    @staticmethod
    def _validate(query: TravelQuery, flight: Flight | None, return_flight: Flight | None,
                  hotel: Hotel | None, days: list[ItineraryDay], total_cost: float) -> dict[str, bool]:
        attraction_ids = [a.attraction_id for day in days for a in day.attractions]
        meals = [meal for day in days for meal in (day.breakfast, day.lunch, day.dinner) if meal]
        flights_complete = query.origin.lower() == query.destination.lower() or (
            flight is not None and return_flight is not None
            and flight.origin.lower() == query.origin.lower()
            and flight.destination.lower() == query.destination.lower()
            and return_flight.origin.lower() == query.destination.lower()
            and return_flight.destination.lower() == query.origin.lower()
        )
        return {
            "budget": bool(flights_complete and total_cost <= query.budget),
            "flight": bool(flights_complete),
            "room_type": hotel is not None and (query.room_type is None or hotel.room_type.lower() == query.room_type.lower()),
            "cuisine": query.cuisine is None or any(meal.cuisine.lower() == query.cuisine.lower() for meal in meals),
            # Thời gian trong ngày = giờ tham quan + giờ di chuyển, không vượt giới hạn.
            "time": all(sum(a.duration for a in day.attractions) + day.travel_time_min / 60.0 <= settings.max_hours_per_day for day in days),
            "daily_attraction_count": all(len(day.attractions) <= settings.max_daily_attractions for day in days),
            "meal_scheduling": all(bool(day.breakfast and day.lunch and day.dinner) for day in days),
            "no_duplicate_poi": len(attraction_ids) == len(set(attraction_ids)),
            "opening_hours": all("-" in a.opening_hours for day in days for a in day.attractions),
        }

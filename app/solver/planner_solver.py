from __future__ import annotations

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

# Các chiến lược tạo phương án dùng cho Tournament.
STRATEGIES = ["preference", "discovery", "cost_efficient", "time_distance_efficient"]
STRATEGY_TITLES = {
    "preference": "Đậm sở thích",
    "discovery": "Khám phá",
    "cost_efficient": "Tiết kiệm",
    "time_distance_efficient": "Đi lại tối ưu",
}


class PlannerSolver:
    def solve(
        self,
        query: TravelQuery,
        profile: PreferenceProfile,
        candidates: dict[str, pd.DataFrame],
        strategy: str = "preference",
        exclude_attraction_ids: set[int] | None = None,
        exclude: dict[str, set[int]] | None = None,
        weights: dict[str, float] | None = None,
    ) -> Itinerary:
        weights = weights or {}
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

        flight = self._pick_flight(candidates.get("flights", pd.DataFrame()), exclude.get("flight"))
        return_flight = self._pick_flight(candidates.get("return_flights", pd.DataFrame()), exclude.get("return_flight"))
        hotel = self._pick_hotel(candidates.get("hotels", pd.DataFrame()), query, strategy, exclude.get("hotel"), weights)
        restaurants = self._pick_restaurants(
            candidates.get("restaurants", pd.DataFrame()), query.days, query.cuisine, strategy, exclude.get("restaurant"), weights
        )
        attraction_rows = self._pick_attractions(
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
        )

        attraction_objs = [self._attraction_from_row(row) for row in attraction_rows]
        attractions_by_day = self._assign_days(attraction_objs, hotel, query.days)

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
    ) -> Itinerary:
        """Tạo lại plan, giữ nguyên chiến lược nhưng loại bỏ các lựa chọn bị từ chối.

        Vì pipeline tất định, các category KHÔNG bị loại sẽ giữ nguyên như cũ
        (đã được người dùng duyệt), còn category bị từ chối sẽ được thay bằng
        lựa chọn tốt kế tiếp.
        """
        return self.solve(query, profile, candidates, strategy=strategy, exclude=exclude)

    # ----- Geo: gom điểm theo cụm & tính quãng đường -----

    @staticmethod
    def _has_coords(items: list[Attraction], hotel: Hotel | None) -> bool:
        if hotel is None or (hotel.lat == 0.0 and hotel.lon == 0.0):
            return False
        return all(not (a.lat == 0.0 and a.lon == 0.0) for a in items) and bool(items)

    def _assign_days(self, attractions: list[Attraction], hotel: Hotel | None, days: int) -> list[list[Attraction]]:
        """Chia điểm tham quan vào từng ngày.

        Nếu có toạ độ: sắp theo lộ trình láng giềng gần nhất từ khách sạn rồi cắt
        thành các ngày liền mạch — điểm gần nhau rơi vào cùng ngày. Không có toạ độ:
        rải luân phiên như cũ.
        """
        buckets: list[list[Attraction]] = [[] for _ in range(days)]
        if not attractions:
            return buckets

        cap = settings.max_daily_attractions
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
    ) -> list[dict[str, Any]]:
        if attractions.empty:
            return []
        weights = weights or {}
        exclude_ids = exclude_ids or set()
        pool = attractions
        if exclude_ids and "attraction_id" in attractions.columns:
            filtered = attractions[~attractions["attraction_id"].isin(exclude_ids)]
            pool = filtered
        base_cost = query.occupancy * ((flight.price if flight else 0.0) + (return_flight.price if return_flight else 0.0))
        base_cost += hotel.price_per_night * max(query.days - 1, 0) if hotel else 0.0
        base_cost += query.occupancy * sum(item.estimated_price for item in restaurants)
        base_cost += max(0.0, transport_reserve)  # chừa ngân sách cho chi phí Grab/taxi
        budget_left = max(0.0, query.budget - base_cost) / query.occupancy
        limit = min(len(pool), query.days * settings.max_daily_attractions)
        # Số điểm tối thiểu để KHÔNG có ngày nào trống (mỗi ngày >= min_daily_attractions),
        # miễn là còn đủ ứng viên trong pool.
        min_needed = min(len(pool), query.days * settings.min_daily_attractions)

        # Chiến lược "đi lại tối ưu": chọn cụm điểm gần nhau quanh khách sạn.
        if strategy == "time_distance_efficient" and hotel is not None and not (hotel.lat == 0.0 and hotel.lon == 0.0):
            geo = self._pick_attractions_geo(pool, hotel, budget_left, limit)
            if geo:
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
            model.Maximize(sum(objective_terms))
            solver = cp_model.CpSolver()
            solver.parameters.max_time_in_seconds = 5
            status = solver.Solve(model)
            if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                selected = [rows.loc[i].to_dict() for i, x in enumerate(xs) if solver.Value(x) == 1]
                selected = sorted(selected, key=lambda row: row.get("rank_score", row.get("rating", 0)), reverse=True)
                return self._fill_days(selected, pool, min_needed)
        except Exception:
            pass
        rows = pool.copy()
        rows["solver_score"] = rows.apply(lambda row: self._attraction_value(row, profile, strategy) - float(row.price) / 100.0, axis=1)
        selected: list[dict[str, Any]] = []
        spent = 0.0
        for _, row in rows.sort_values("solver_score", ascending=False).iterrows():
            price = float(row.price)
            if len(selected) >= limit:
                break
            if spent + price <= budget_left:
                selected.append(row.to_dict())
                spent += price
        return self._fill_days(selected, pool, min_needed)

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
    ) -> list[Restaurant]:
        if restaurants.empty:
            return []
        weights = weights or {}
        rating_mode = float(weights.get("rating", 0.0)) >= 1.0
        cost_mode = strategy == "cost_efficient" or float(weights.get("restaurant_cost", weights.get("cost", 0.0))) >= 1.0
        rows = restaurants.copy()
        if exclude_ids:
            filtered = rows[~rows["restaurant_id"].isin(exclude_ids)]
            rows = filtered
        if rows.empty:
            return []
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
        rows = rows.head(days * 3)
        picked = [Restaurant.model_validate(row.to_dict()) for _, row in rows.iterrows()]
        if picked and len(picked) < days * 3:
            index = 0
            while len(picked) < days * 3:
                picked.append(picked[index % len(rows)])
                index += 1
        return picked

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

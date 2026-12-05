from __future__ import annotations

import logging

import pandas as pd

from app.config import settings
from app.database.repository import TravelRepository
from app.modules.attraction_provider import AttractionProvider
from app.modules.flight_provider import FlightProvider
from app.modules.hotel_provider import HotelProvider
from app.modules.restaurant_provider import RestaurantProvider
from app.schemas.travel import TravelQuery

logger = logging.getLogger(__name__)


class SearchEngine:
    def __init__(
        self,
        repo: TravelRepository | None = None,
        flight_provider: FlightProvider | None = None,
        attraction_provider: AttractionProvider | None = None,
        hotel_provider: HotelProvider | None = None,
        restaurant_provider: RestaurantProvider | None = None,
    ) -> None:
        self.repo = repo or TravelRepository()
        self.flight_provider = flight_provider or FlightProvider()
        self.attraction_provider = attraction_provider or AttractionProvider()
        self.hotel_provider = hotel_provider or HotelProvider()
        self.restaurant_provider = restaurant_provider or RestaurantProvider()
        self.last_flight_source = "not_called"
        self.last_return_flight_source = "not_called"
        self.last_attraction_source = "not_called"
        self.last_hotel_source = "not_called"
        self.last_restaurant_source = "not_called"
        self._last_flight_src = "not_called"

    def flights(self, query: TravelQuery) -> pd.DataFrame:
        out = self._flights_for(query)
        self.last_flight_source = self._last_flight_src
        return out

    def return_flights(self, query: TravelQuery) -> pd.DataFrame:
        """Vé chiều VỀ: đảo tuyến destination -> origin, ngày về = ngày đi + số ngày."""
        import datetime

        from app.modules.flight_provider import _resolve_date

        ret_date = None
        try:
            out_date = datetime.date.fromisoformat(_resolve_date(query))
            ret_date = (out_date + datetime.timedelta(days=max(query.days - 1, 0))).isoformat()
        except ValueError:
            ret_date = None
        reverse = query.model_copy(
            update={"origin": query.destination, "destination": query.origin, "depart_date": ret_date}
        )
        out = self._flights_for(reverse)
        self.last_return_flight_source = self._last_flight_src
        return out

    def _flights_for(self, query: TravelQuery) -> pd.DataFrame:
        # Ưu tiên dữ liệu chuyến bay THẬT (web search qua CLI); rơi về CSV nếu không có.
        try:
            live = self.flight_provider.search_flights(query)
        except Exception as exc:  # phòng thủ: mọi lỗi provider không được làm hỏng pipeline
            logger.warning("FlightProvider lỗi, dùng CSV: %s", exc)
            live = pd.DataFrame()
        if live is not None and not live.empty:
            self._last_flight_src = self.flight_provider.last_source
            return live.sort_values(["price"]).head(25)

        self._last_flight_src = "sandbox_csv_synthetic" if settings.sandbox_mode else f"csv ({self.flight_provider.last_source})"
        df = self._safe_load("flights")
        if "origin" not in df.columns:
            return df  # không có flights.csv -> không có chuyến bay (solver để flight=None)
        out = df[(df.origin.str.lower() == query.origin.lower()) & (df.destination.str.lower() == query.destination.lower())]
        if settings.sandbox_mode and not out.empty:
            from app.modules.flight_provider import _resolve_date

            flight_date = _resolve_date(query)
            out = out[out.departure_time.astype(str).str.startswith(flight_date)]
        return out.sort_values(["price"]).head(25)

    def hotels(self, query: TravelQuery) -> pd.DataFrame:
        # Ưu tiên khách sạn THẬT (web); fallback CSV.
        try:
            live = self.hotel_provider.search_hotels(query.destination)
        except Exception as exc:
            logger.warning("HotelProvider lỗi, dùng CSV: %s", exc)
            live = pd.DataFrame()
        if live is not None and not live.empty:
            self.last_hotel_source = self.hotel_provider.last_source
            df = live
        else:
            self.last_hotel_source = "sandbox_csv_snapshot" if settings.sandbox_mode else f"csv ({self.hotel_provider.last_source})"
            df = self._safe_load("hotels")
        if "city" not in df.columns:
            return df
        out = df[df.city.str.lower() == query.destination.lower()]
        if query.room_type:
            filtered = out[out.room_type.str.lower() == query.room_type.lower()]
            if not filtered.empty:
                out = filtered
        occ = out[out.occupancy >= query.occupancy]
        out = occ
        return out.sort_values(["price_per_night", "rating"], ascending=[True, False]).head(60)

    def restaurants(self, query: TravelQuery) -> pd.DataFrame:
        # Ưu tiên nhà hàng THẬT (web); fallback CSV.
        try:
            live = self.restaurant_provider.search_restaurants(query.destination)
        except Exception as exc:
            logger.warning("RestaurantProvider lỗi, dùng CSV: %s", exc)
            live = pd.DataFrame()
        if live is not None and not live.empty:
            self.last_restaurant_source = self.restaurant_provider.last_source
            df = live
        else:
            self.last_restaurant_source = "sandbox_csv_snapshot" if settings.sandbox_mode else f"csv ({self.restaurant_provider.last_source})"
            df = self._safe_load("restaurants")
        if "city" not in df.columns:
            return df
        city_df = df[df.city.str.lower() == query.destination.lower()]
        out = city_df
        if query.cuisine:
            cuisine_matches = city_df[city_df.cuisine.str.lower() == query.cuisine.lower()]
            if not cuisine_matches.empty:
                fallback = city_df[~city_df.index.isin(cuisine_matches.index)]
                out = pd.concat(
                    [
                        cuisine_matches.sort_values(["rating"], ascending=False),
                        fallback.sort_values(["rating"], ascending=False),
                    ]
                )
                return out.head(100)
        return out.sort_values(["rating"], ascending=False).head(100)

    def attractions(self, query: TravelQuery) -> pd.DataFrame:
        # Ưu tiên POI THẬT + toạ độ thật (web/Google Maps); rơi về CSV nếu không có.
        try:
            live = self.attraction_provider.search_attractions(query.destination)
        except Exception as exc:
            logger.warning("AttractionProvider lỗi, dùng CSV: %s", exc)
            live = pd.DataFrame()
        if live is not None and not live.empty:
            self.last_attraction_source = self.attraction_provider.last_source
            out = live
        else:
            self.last_attraction_source = "sandbox_csv_snapshot" if settings.sandbox_mode else f"csv ({self.attraction_provider.last_source})"
            df = self._safe_load("attractions")
            if "city" not in df.columns:
                return df  # attractions.csv thiếu/không có -> để pipeline xử lý rỗng
            out = df[df.city.str.lower() == query.destination.lower()]
        if out.empty:
            return out
        per_item_cap = max(5, query.budget / max(query.days, 1) * 0.35)
        out = out[out.price <= per_item_cap]
        return out.sort_values(["rating"], ascending=False).head(200)

    def _safe_load(self, name: str) -> pd.DataFrame:
        """Đọc CSV, trả DataFrame rỗng nếu file không tồn tại (cho phép bỏ CSV fallback)."""
        try:
            return self.repo.load(name)
        except FileNotFoundError:
            return pd.DataFrame()

    def all_candidates(self, query: TravelQuery) -> dict[str, pd.DataFrame]:
        return {
            "flights": self.flights(query),
            "return_flights": self.return_flights(query),
            "hotels": self.hotels(query),
            "restaurants": self.restaurants(query),
            "attractions": self.attractions(query),
        }

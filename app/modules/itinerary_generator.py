from __future__ import annotations

from app.modules.routing_provider import RoutingProvider
from app.schemas.travel import Itinerary, ItineraryDay
from app.utils.money import format_vnd


class ItineraryGenerator:
    CONSTRAINT_LABELS = {
        "budget": "ngân sách",
        "flight": "chuyến bay",
        "room_type": "loại phòng",
        "time": "thời gian trong ngày",
        "daily_attraction_count": "số điểm tham quan mỗi ngày",
        "meal_scheduling": "lịch bữa ăn",
        "no_duplicate_poi": "không lặp điểm tham quan",
        "opening_hours": "giờ mở cửa",
    }

    @staticmethod
    def _transport_alt(day: ItineraryDay) -> str:
        """Chuỗi phương án phương tiện thay thế để so sánh, vd ' (hoặc GrabBike ~$2.80)'."""
        for option in day.transport_options:
            if option.get("mode") != day.transport_mode:
                return f" (hoặc {option.get('mode')} ~{format_vnd(float(option.get('cost', 0.0)))})"
        return ""

    @staticmethod
    def _route_legs(day: ItineraryDay) -> list[str]:
        """Liệt kê các chặng di chuyển trong ngày: KS -> điểm -> ... -> KS, kèm km."""
        hotel = day.hotel
        if not hotel or (hotel.lat == 0.0 and hotel.lon == 0.0) or not day.attractions:
            return []
        if any(a.lat == 0.0 and a.lon == 0.0 for a in day.attractions):
            return []
        stops = [("Khách sạn " + hotel.name, hotel.lat, hotel.lon)]
        for a in day.attractions:
            stops.append((a.name, a.lat, a.lon))
        stops.append(("Khách sạn " + hotel.name, hotel.lat, hotel.lon))
        # Cùng lộ trình đã tính ở solver -> lấy từ cache, không gọi mạng lại.
        coords = [(lat, lon) for _, lat, lon in stops]
        legs = RoutingProvider().route(coords).get("legs", [])
        lines = ["- Lộ trình di chuyển:"]
        for i in range(1, len(stops)):
            frm = stops[i - 1][0]
            to = stops[i][0]
            leg = legs[i - 1] if i - 1 < len(legs) else {"distance_km": 0.0, "time_min": 0.0}
            lines.append(f"    {frm} -> {to}: {leg['distance_km']:.1f} km (~{leg['time_min']:.0f} phút)")
        return lines

    def render(self, itinerary: Itinerary) -> str:
        lines = [
            f"Kế hoạch du lịch AI: {itinerary.query.origin} -> {itinerary.query.destination}",
            f"Ngân sách: {format_vnd(itinerary.query.budget)} | Tổng chi phí: {format_vnd(itinerary.total_cost)} | Điểm phù hợp sở thích: {itinerary.preference_score:.2f}",
            f"Tổng quãng đường di chuyển ({'đường bộ thật OSRM' if itinerary.routing_source == 'osrm' else 'ước tính chim bay ×1.35'}): "
            f"{itinerary.total_travel_distance_km:.1f} km | Tổng thời gian di chuyển: {itinerary.total_travel_time_min:.0f} phút",
            f"Chi phí đi lại nội thành (Grab/taxi): {format_vnd(itinerary.total_transport_cost)}"
            + (f" — {itinerary.transport_note}" if itinerary.transport_note else ""),
            "",
        ]
        if itinerary.query.origin != itinerary.query.destination and (itinerary.flight is None or itinerary.return_flight is None):
            missing = []
            if itinerary.flight is None:
                missing.append("chiều đi")
            if itinerary.return_flight is None:
                missing.append("chiều về")
            lines.insert(1, "CHƯA HOÀN CHỈNH: thiếu vé bay " + " và ".join(missing) + "; tổng chi phí chưa gồm các vé này.")
        if itinerary.flight:
            f = itinerary.flight
            lines.append(f"Chuyến bay ĐI: {f.airline} #{f.flight_id}, {f.departure_time} -> {f.arrival_time}, {format_vnd(f.price)}/người")
            if f.booking_url:
                lines.append(f"  🔗 Tra giá vé: {f.booking_url}")
        if itinerary.return_flight:
            rf = itinerary.return_flight
            lines.append(f"Chuyến bay VỀ: {rf.airline} #{rf.flight_id}, {rf.departure_time} -> {rf.arrival_time}, {format_vnd(rf.price)}/người")
            if rf.booking_url:
                lines.append(f"  🔗 Tra giá vé: {rf.booking_url}")
        if itinerary.flight or itinerary.return_flight:
            lines.append("")
        for day in itinerary.days:
            lines.append(f"NGÀY {day.day}")
            lines.append(f"- Bữa sáng: {day.breakfast.name if day.breakfast else 'Tự chọn'}")
            lines.append(f"- Bữa trưa: {day.lunch.name if day.lunch else 'Tự chọn'}")
            lines.append(f"- Bữa tối: {day.dinner.name if day.dinner else 'Tự chọn'}")
            lines.append("- Điểm tham quan:")
            for attraction in day.attractions:
                tags = ", ".join(attraction.tags)
                lines.append(f"  * {attraction.name} ({tags}) - {attraction.duration} giờ, {format_vnd(attraction.price)}, đánh giá {attraction.rating:.1f}")
            for leg in self._route_legs(day):
                lines.append(leg)
            if day.transport_mode:
                alt = self._transport_alt(day)
                lines.append(
                    f"- Phương tiện đề xuất: {day.transport_mode} ~{format_vnd(day.transport_cost)}" + alt
                )
            hotel_label = (day.hotel.name + (" (trả phòng)" if day.day == itinerary.query.days else "")) if day.hotel else 'Chưa tìm thấy khách sạn phù hợp'
            lines.append(f"- Khách sạn: {hotel_label}")
            lines.append(f"- Chi phí trong ngày: {format_vnd(day.daily_cost)} | Di chuyển: {day.travel_distance_km:.1f} km (~{day.travel_time_min:.0f} phút)")
            lines.append("")
        lines.append("Kiểm tra ràng buộc:")
        for name, passed in itinerary.constraints_passed.items():
            label = self.CONSTRAINT_LABELS.get(name, name)
            lines.append(f"- {label}: {'ĐẠT' if passed else 'CẢNH BÁO'}")
        if itinerary.notes:
            lines.append("")
            lines.extend(itinerary.notes)
        return "\n".join(lines)

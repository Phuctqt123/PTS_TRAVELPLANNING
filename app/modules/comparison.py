from __future__ import annotations

from collections import Counter

from app.schemas.travel import Itinerary
from app.services.llm import GeminiClient
from app.utils.money import format_vnd


class PlanComparer:
    """So sánh hai lịch trình ứng viên và nêu bật điểm khác biệt.

    Có Gemini thì nhờ LLM tóm tắt; không có key/lỗi thì rơi về phân tích tag local.
    """

    def __init__(self, client: GeminiClient | None = None) -> None:
        self.client = client or GeminiClient()
        self.last_source = "not_called"

    @staticmethod
    def _attraction_names(itinerary: Itinerary) -> list[str]:
        return [a.name for day in itinerary.days for a in day.attractions]

    @staticmethod
    def _tag_counter(itinerary: Itinerary) -> Counter:
        return Counter(
            tag.lower()
            for day in itinerary.days
            for a in day.attractions
            for tag in a.tags
        )

    @staticmethod
    def _hotel_name(itinerary: Itinerary) -> str:
        for day in itinerary.days:
            if day.hotel:
                return day.hotel.name
        return "—"

    def compare(self, option_a: Itinerary, option_b: Itinerary) -> dict[str, object]:
        tags_a = self._tag_counter(option_a)
        tags_b = self._tag_counter(option_b)
        # Tag chỉ nổi trội ở một bên là đặc trưng phân biệt của phương án đó.
        only_a = [tag for tag, _ in tags_a.most_common() if tag not in tags_b]
        only_b = [tag for tag, _ in tags_b.most_common() if tag not in tags_a]

        llm = self._compare_with_llm(option_a, option_b, only_a, only_b)
        if llm:
            self.last_source = self.client.last_json_source
            llm.setdefault("distinct_tags_a", only_a[:6])
            llm.setdefault("distinct_tags_b", only_b[:6])
            return llm

        self.last_source = self.client.last_json_source
        return self._fallback(option_a, option_b, only_a, only_b)

    def _compare_with_llm(
        self,
        option_a: Itinerary,
        option_b: Itinerary,
        only_a: list[str],
        only_b: list[str],
    ) -> dict[str, object] | None:
        prompt = (
            "Bạn là trợ lý du lịch. So sánh hai phương án lịch trình dưới đây và nêu bật điểm khác biệt "
            "để người dùng dễ chọn. Trả về JSON đúng dạng "
            '{"summary_a": "", "summary_b": "", "differences": ["", ""]}.\n'
            f"PHƯƠNG ÁN A — khách sạn {self._hotel_name(option_a)}, tổng chi phí {format_vnd(option_a.total_cost)}, "
            f"điểm tham quan: {', '.join(self._attraction_names(option_a)) or 'không có'}; "
            f"đặc trưng: {', '.join(only_a[:6]) or 'không rõ'}.\n"
            f"PHƯƠNG ÁN B — khách sạn {self._hotel_name(option_b)}, tổng chi phí {format_vnd(option_b.total_cost)}, "
            f"điểm tham quan: {', '.join(self._attraction_names(option_b)) or 'không có'}; "
            f"đặc trưng: {', '.join(only_b[:6]) or 'không rõ'}."
        )
        data = self.client.invoke_json(prompt)
        if not isinstance(data, dict):
            return None
        differences = data.get("differences")
        if not isinstance(differences, list):
            differences = [str(differences)] if differences else []
        return {
            "summary_a": str(data.get("summary_a", "")).strip(),
            "summary_b": str(data.get("summary_b", "")).strip(),
            "differences": [str(item).strip() for item in differences if str(item).strip()],
        }

    def _fallback(
        self,
        option_a: Itinerary,
        option_b: Itinerary,
        only_a: list[str],
        only_b: list[str],
    ) -> dict[str, object]:
        summary_a = (
            f"Phương án A bám sát sở thích đã biết, thiên về {', '.join(only_a[:3]) or 'các điểm phù hợp gu của bạn'}, "
            f"tổng chi phí {format_vnd(option_a.total_cost)}."
        )
        summary_b = (
            f"Phương án B mang tính khám phá, thiên về {', '.join(only_b[:3]) or 'trải nghiệm mới mẻ hơn'}, "
            f"tổng chi phí {format_vnd(option_b.total_cost)}."
        )
        differences: list[str] = []
        if only_a:
            differences.append(f"Chỉ A có: {', '.join(only_a[:5])}.")
        if only_b:
            differences.append(f"Chỉ B có: {', '.join(only_b[:5])}.")
        cost_gap = option_a.total_cost - option_b.total_cost
        if abs(cost_gap) >= 1:
            cheaper = "B" if cost_gap > 0 else "A"
            differences.append(f"Phương án {cheaper} rẻ hơn khoảng {format_vnd(abs(cost_gap))}.")
        if self._hotel_name(option_a) != self._hotel_name(option_b):
            differences.append(
                f"Khách sạn khác nhau: A ở {self._hotel_name(option_a)}, B ở {self._hotel_name(option_b)}."
            )
        return {
            "summary_a": summary_a,
            "summary_b": summary_b,
            "differences": differences,
            "distinct_tags_a": only_a[:6],
            "distinct_tags_b": only_b[:6],
        }

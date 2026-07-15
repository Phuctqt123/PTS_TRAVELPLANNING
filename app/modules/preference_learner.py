from __future__ import annotations

from collections import Counter

from app.schemas.travel import Itinerary, PreferenceProfile
from app.services.llm import GeminiClient


class PreferenceLearner:
    """Suy ra từ khóa sở thích mới từ việc người dùng chọn lịch trình này thay vì kia.

    Lựa chọn của người dùng là tín hiệu sở thích: đặc trưng nổi bật ở lịch trình
    ĐƯỢC chọn (mà không có ở lịch trình bị bỏ) gợi ý điều người dùng thích; ngược
    lại, đặc trưng chỉ có ở lịch trình BỊ bỏ gợi ý điều họ kém mặn mà.
    """

    def __init__(self, client: GeminiClient | None = None) -> None:
        self.client = client or GeminiClient()
        self.last_source = "not_called"

    @staticmethod
    def _tags(itinerary: Itinerary) -> Counter:
        return Counter(
            tag.lower()
            for day in itinerary.days
            for a in day.attractions
            for tag in a.tags
        )

    def learn(
        self,
        chosen: Itinerary,
        rejected: Itinerary,
        profile: PreferenceProfile,
    ) -> dict[str, object]:
        chosen_tags = self._tags(chosen)
        rejected_tags = self._tags(rejected)
        distinct_chosen = [tag for tag, _ in chosen_tags.most_common() if tag not in rejected_tags]
        distinct_rejected = [tag for tag, _ in rejected_tags.most_common() if tag not in chosen_tags]

        llm = self._learn_with_llm(distinct_chosen, distinct_rejected, profile)
        if llm:
            self.last_source = "gemini_json"
            result = llm
        else:
            self.last_source = self.client.last_json_source
            result = self._fallback(distinct_chosen, distinct_rejected, profile)

        # Kèm đặc trưng phân biệt để giao diện giải thích "vì sao học được từ khóa này".
        result["chosen_distinct"] = distinct_chosen[:6]
        result["rejected_distinct"] = distinct_rejected[:6]
        return result

    def _learn_with_llm(
        self,
        distinct_chosen: list[str],
        distinct_rejected: list[str],
        profile: PreferenceProfile,
    ) -> dict[str, object] | None:
        prompt = (
            "Người dùng vừa CHỌN một lịch trình và BỎ một lịch trình khác. "
            "Hãy suy ra sở thích ẩn của họ dưới dạng từ khóa ngắn gọn tiếng Việt. "
            "Trả về JSON đúng dạng "
            '{"new_likes": [], "new_dislikes": [], "rationale": ""}.\n'
            f"Đặc trưng chỉ có ở lịch trình ĐƯỢC chọn: {', '.join(distinct_chosen) or 'không rõ'}.\n"
            f"Đặc trưng chỉ có ở lịch trình BỊ bỏ: {', '.join(distinct_rejected) or 'không rõ'}.\n"
            f"Sở thích đã biết trước đó: thích {', '.join(profile.likes) or 'chưa rõ'}; "
            f"tránh {', '.join(profile.dislikes) or 'chưa rõ'}."
        )
        data = self.client.invoke_json(prompt)
        if not isinstance(data, dict):
            return None

        def _as_list(value: object) -> list[str]:
            if isinstance(value, list):
                return [str(item).strip().lower() for item in value if str(item).strip()]
            if value:
                return [str(value).strip().lower()]
            return []

        return {
            "new_likes": _as_list(data.get("new_likes")),
            "new_dislikes": _as_list(data.get("new_dislikes")),
            "rationale": str(data.get("rationale", "")).strip(),
        }

    # ----- Partial Approval learning (W2 nâng cấp) -----

    @staticmethod
    def category_tags(itinerary: Itinerary, category: str) -> list[str]:
        """Lấy các tag đặc trưng của một category trong lịch trình."""
        tags: list[str] = []
        if category == "attractions":
            tags = [t.lower() for day in itinerary.days for a in day.attractions for t in a.tags]
        elif category == "hotel":
            for day in itinerary.days:
                if day.hotel:
                    tags = [t.lower() for t in day.hotel.tags]
                    break
        elif category == "restaurants":
            tags = [
                t.lower()
                for day in itinerary.days
                for meal in (day.breakfast, day.lunch, day.dinner)
                if meal
                for t in meal.tags
            ]
        # flight không có tag
        return tags

    def learn_from_partial_approval(
        self,
        itinerary: Itinerary,
        approved: list[str],
        rejected: list[str],
        profile: PreferenceProfile,
    ) -> dict[str, object]:
        """Học từ việc duyệt/không duyệt từng category của plan đã chọn.

        Tag ở category ĐƯỢC duyệt → thích; tag ở category BỊ từ chối → tránh.
        Trả về thêm `repair_categories` để solver biết cần thay phần nào.
        """
        from collections import Counter

        approved_counter: Counter = Counter()
        for cat in approved:
            approved_counter.update(self.category_tags(itinerary, cat))
        rejected_counter: Counter = Counter()
        for cat in rejected:
            rejected_counter.update(self.category_tags(itinerary, cat))

        # Tag chỉ xuất hiện ở nhóm được duyệt mới tính là thích (loại nhiễu trùng).
        new_likes = [
            t for t, _ in approved_counter.most_common(6)
            if t not in profile.likes and t not in rejected_counter
        ][:5]
        new_dislikes = [
            t for t, _ in rejected_counter.most_common(6)
            if t not in profile.dislikes and t not in profile.likes and t not in approved_counter
        ][:5]

        rationale = (
            f"Bạn duyệt {', '.join(approved) or 'không có'} và từ chối "
            f"{', '.join(rejected) or 'không có'}. "
            f"Hệ thống ghi nhận thích {', '.join(new_likes) or 'không có tag mới'}"
            + (f"; tránh {', '.join(new_dislikes)}" if new_dislikes else "")
            + "."
        )
        return {
            "new_likes": new_likes,
            "new_dislikes": new_dislikes,
            "repair_categories": list(rejected),
            "rationale": rationale,
            "source": "partial_approval",
        }

    def _fallback(
        self,
        distinct_chosen: list[str],
        distinct_rejected: list[str],
        profile: PreferenceProfile,
    ) -> dict[str, object]:
        new_likes = [tag for tag in distinct_chosen[:5] if tag not in profile.likes]
        new_dislikes = [
            tag
            for tag in distinct_rejected[:3]
            if tag not in profile.dislikes and tag not in profile.likes
        ]
        rationale = (
            f"Bạn chọn lịch trình giàu yếu tố {', '.join(new_likes) or 'tương tự gu hiện tại'}"
            + (f" và bỏ qua lịch trình thiên về {', '.join(new_dislikes)}" if new_dislikes else "")
            + "."
        )
        return {
            "new_likes": new_likes,
            "new_dislikes": new_dislikes,
            "rationale": rationale,
        }

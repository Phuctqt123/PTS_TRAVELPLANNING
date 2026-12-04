from __future__ import annotations

from collections import Counter

from app.database.repository import TravelRepository
from app.schemas.travel import PreferenceProfile
from app.services.llm import GeminiClient


TAG_LEXICON = ["bảo tàng", "kiến trúc", "lịch sử", "yên tĩnh", "thiên nhiên", "gia đình", "đời sống đêm", "biển", "ẩm thực địa phương", "phiêu lưu"]
NEGATIVE_TERMS = ["đông đúc", "đắt đỏ", "ồn ào", "quá du lịch hóa", "xếp hàng lâu", "quá cay"]


class PreferenceEncoder:
    def __init__(self, repo: TravelRepository | None = None, client: GeminiClient | None = None) -> None:
        self.repo = repo or TravelRepository()
        self.client = client or GeminiClient()
        self.last_source = "not_called"

    def encode(self, user_id: int, top_n: int = 30) -> PreferenceProfile:
        # Ưu tiên hồ sơ từ KHẢO SÁT onboarding nếu user mới đã làm (null data).
        from app.modules.onboarding_survey import profile_from_survey

        survey_profile = profile_from_survey(user_id, self.repo)
        if survey_profile is not None:
            self.last_source = "survey"
            return survey_profile

        try:
            reviews = self.repo.load("reviews")
            subset = reviews[reviews.user_id == user_id].head(top_n)
        except FileNotFoundError:
            # Không còn reviews.csv (đã bỏ dữ liệu giả) -> suy sở thích từ cột users.csv.
            self.last_source = "no_reviews_fallback"
            return self._fallback(user_id, "")
        text = "\n".join(subset.review_text.astype(str).tolist())
        llm_profile = self.client.invoke_json(
            "Hãy trích xuất sở thích du lịch ẩn từ lịch sử review tiếng Việt. "
            "Trả về JSON đúng dạng {\"likes\": [], \"dislikes\": [], \"summary\": \"\"}.\n" + text
        )
        if llm_profile:
            self.last_source = self.client.last_json_source
            return PreferenceProfile(user_id=user_id, **llm_profile)
        self.last_source = self.client.last_json_source
        return self._fallback(user_id, text)

    def _fallback(self, user_id: int, text: str) -> PreferenceProfile:
        lowered = text.lower()
        likes = Counter(tag for tag in TAG_LEXICON if tag in lowered)
        dislikes = Counter(term for term in NEGATIVE_TERMS if term in lowered)
        if not likes:
            users = self.repo.load("users")
            row = users[users.user_id == user_id]
            if not row.empty:
                likes.update(tag for tag in str(row.iloc[0].preferences).split("|") if tag.strip() and tag.strip().lower() != "nan")
                dislikes.update(tag for tag in str(row.iloc[0].dislikes).split("|") if tag.strip() and tag.strip().lower() != "nan")
        like_list = [term for term, _ in likes.most_common(8)]
        dislike_list = [term for term, _ in dislikes.most_common(6)]
        return PreferenceProfile(
            user_id=user_id,
            likes=like_list,
            dislikes=dislike_list,
            summary=f"Người dùng thích {', '.join(like_list) or 'lịch trình cân bằng'} và muốn tránh {', '.join(dislike_list) or 'trải nghiệm kém giá trị'}.",
        )

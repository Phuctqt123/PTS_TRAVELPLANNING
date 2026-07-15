from __future__ import annotations

import pandas as pd

from app.embeddings.vector_store import VectorStore
from app.schemas.travel import PreferenceProfile


class Reranker:
    def __init__(self, vector_store: VectorStore | None = None) -> None:
        self.vector_store = vector_store or VectorStore()
        self.last_source = "not_called"

    def rank_attractions(
        self,
        candidates: pd.DataFrame,
        profile: PreferenceProfile,
        top_k: int = 30,
        weights: dict[str, float] | None = None,
    ) -> pd.DataFrame:
        if candidates.empty:
            self.last_source = "empty_candidates"
            return candidates.assign(similarity=[], rank_explanation=[])
        # Trọng số ĐỘNG từ khảo sát người dùng (không có khảo sát -> mặc định = công thức cũ).
        weights = weights or {}
        w_pref = 1.0 + float(weights.get("preference", 0.0))   # ưu tiên "hợp sở thích" -> khuếch đại similarity + tag
        w_rating = 1.0 + float(weights.get("rating", 0.0))     # ưu tiên "rating cao" -> tăng trọng số đánh giá
        w_cost = float(weights.get("cost", 0.0))               # ưu tiên "giá rẻ" -> phạt theo phí vào cửa
        texts = [
            f"{row['name']} {row['description']} tags {row['tags']} rating {row['rating']}"
            for _, row in candidates.iterrows()
        ]
        self.vector_store.build(texts)
        scores = self.vector_store.query(profile.as_text())
        self.last_source = (
            f"build={self.vector_store.build_source}; query={self.vector_store.query_source}; "
            f"w(pref={w_pref:.2f},rating={w_rating:.2f},cost={w_cost:.2f})"
        )
        ranked = candidates.copy().reset_index(drop=True)
        ranked["similarity"] = scores
        ranked["preference_bonus"] = ranked["tags"].apply(lambda tags: self._tag_bonus(str(tags), profile))
        price = pd.to_numeric(ranked.get("price", 0.0), errors="coerce").fillna(0.0)
        ranked["rank_score"] = (
            w_pref * (ranked["similarity"] + ranked["preference_bonus"])
            + w_rating * (ranked["rating"] / 10.0)
            - w_cost * (price / 100.0)
        )
        ranked["rank_explanation"] = ranked.apply(
            lambda row: (
                f"tương đồng={row.similarity:.3f}, tag={row.preference_bonus:.2f}, đánh giá={row.rating} "
                f"| trọng số pref×{w_pref:.2f}, rating×{w_rating:.2f}, cost×{w_cost:.2f}"
            ),
            axis=1,
        )
        return ranked.sort_values("rank_score", ascending=False).head(top_k)

    @staticmethod
    def _tag_bonus(tags: str, profile: PreferenceProfile) -> float:
        lowered = tags.lower()
        score = sum(0.15 for like in profile.likes if like.lower() in lowered)
        score -= sum(0.25 for dislike in profile.dislikes if dislike.lower() in lowered)
        return score

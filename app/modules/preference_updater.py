from __future__ import annotations

"""Học sở thích từ phản hồi theo từng thành phần (feedback learning).

Trước đây trọng số tiêu chí chỉ được đọc từ khảo sát onboarding và KHÔNG đổi theo tương tác; phản hồi chỉ sinh
thêm từ khoá thích / ghét. Module này cập nhật cả ba phần của ước lượng sở thích sau mỗi lượt phản hồi:

- Trọng số: thành phần bị từ chối kèm lý do thuộc tiêu chí j  ->  w_j tăng thêm ``step`` (chặn trên ``cap``).
- Thuộc tính thích: điểm tham quan được DUYỆT -> tag xuất hiện ở ít nhất nửa số điểm được thêm vào danh sách thích.
- Thuộc tính ghét: điểm tham quan bị từ chối vì "không hợp sở thích" -> tag phổ biến nhất chưa nằm trong danh sách
  thích được thêm vào danh sách ghét.

Chỉ dùng thông tin người dùng THẬT SỰ cung cấp (duyệt / từ chối + lý do nói ra); không đọc hồ sơ ẩn.
"""

from collections import Counter
from dataclasses import dataclass, field

from app.schemas.travel import Itinerary

# Lý do từ chối -> khoá trọng số của hệ thống.
REASON_TO_WEIGHT = {
    "attribute": "preference",
    "rating": "rating",
    "budget": "cost",
    "over_budget": "cost",
    "diversity": "diversity",
    "compactness": "distance",
}
# Tiêu chí ưu tiên cao nhất -> chiến lược lập kế hoạch tương ứng.
WEIGHT_TO_STRATEGY = {
    "preference": "preference",
    "rating": "discovery",
    "cost": "cost_efficient",
    "diversity": "discovery",
    "distance": "time_distance_efficient",
}


@dataclass
class PreferenceEstimate:
    """Ước lượng sở thích mà hệ thống đang giữ cho một người dùng (thứ được lưu vào bộ nhớ dài hạn)."""

    weights: dict[str, float] = field(default_factory=dict)
    likes: list[str] = field(default_factory=list)
    dislikes: list[str] = field(default_factory=list)

    def copy(self) -> "PreferenceEstimate":
        return PreferenceEstimate(dict(self.weights), list(self.likes), list(self.dislikes))

    def top_priority(self) -> str | None:
        """Tiêu chí có trọng số cao nhất (None nếu chưa có ưu tiên nào nổi trội)."""
        ranked = sorted(((v, k) for k, v in self.weights.items() if k in WEIGHT_TO_STRATEGY and v > 0), reverse=True)
        return ranked[0][1] if ranked else None

    def planning_weights(self) -> dict[str, float]:
        """Trọng số đưa vào solver: thêm các núm sửa bữa ăn khi tiêu chí tương ứng đã đủ mạnh."""
        weights = dict(self.weights)
        if weights.get("diversity", 0.0) >= 1.0:
            weights["meal_variety"] = 1.0
        if weights.get("preference", 0.0) >= 1.5:
            weights["meal_preference"] = 1.0
        return weights

    def strategy(self, default: str = "preference") -> str:
        top = self.top_priority()
        return WEIGHT_TO_STRATEGY[top] if top else default


def update_from_feedback(
    estimate: PreferenceEstimate,
    plan: Itinerary,
    approved: dict[str, bool],
    stated_reasons: dict[str, list[str]],
    step: float = 0.5,
    cap: float = 2.0,
) -> tuple[PreferenceEstimate, dict[str, object]]:
    """Trả về ước lượng MỚI sau một lượt phản hồi, kèm mô tả những gì vừa học được."""
    new = estimate.copy()
    learned: dict[str, object] = {"weights": {}, "likes": [], "dislikes": []}

    for category, ok in approved.items():
        if ok:
            continue
        for reason in stated_reasons.get(category, []):
            key = REASON_TO_WEIGHT.get(reason)
            if key is None:
                continue
            updated = min(cap, float(new.weights.get(key, 0.0)) + step)
            if updated != new.weights.get(key):
                new.weights[key] = round(updated, 3)
                learned["weights"][key] = new.weights[key]      # type: ignore[index]

    attractions = [a for d in plan.days for a in d.attractions]
    tag_counts = Counter(t.lower() for a in attractions for t in a.tags)
    if attractions and approved.get("attractions", False):
        for tag, count in tag_counts.most_common():
            if count * 2 >= len(attractions) and tag not in new.likes and tag not in new.dislikes:
                new.likes.append(tag)
                learned["likes"].append(tag)                     # type: ignore[union-attr]
    elif attractions and "attribute" in stated_reasons.get("attractions", []):
        for tag, _count in tag_counts.most_common():
            if tag not in new.likes and tag not in new.dislikes:
                new.dislikes.append(tag)
                learned["dislikes"].append(tag)                  # type: ignore[union-attr]
                break
    return new, learned

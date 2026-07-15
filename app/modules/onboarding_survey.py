from __future__ import annotations

"""Khảo sát onboarding (MCQ) cho NGƯỜI DÙNG MỚI (null data).

User mới chưa có lịch sử review nên không suy được sở thích. Ta cho họ trả lời 5 câu
trắc nghiệm; mỗi lựa chọn gắn sẵn:
- ``likes`` / ``dislikes``  → tag sở thích (dùng cho rerank + solver tag score),
- ``budget_level``          → mức ngân sách,
- ``strategy``              → chiến lược solver (ưu tiên chi phí / đi lại / sở thích / đa dạng),
- ``weights``               → trọng số dạng số để chấm điểm candidate về sau.

Kết quả được lưu vào ``users.csv`` (preferences/dislikes/budget_level) và
``user_surveys.csv`` (strategy + weights + đáp án gốc) để pipeline dùng lại.
"""

import json
from typing import Any, Optional

from app.database.repository import TravelRepository
from app.schemas.travel import PreferenceProfile

# Bộ câu hỏi + ánh xạ mỗi lựa chọn sang tín hiệu của hệ thống.
SURVEY: list[dict[str, Any]] = [
    {
        "id": "q1",
        "question": "Bạn thích kiểu du lịch nào nhất?",
        "options": {
            "A": {"label": "Nghỉ dưỡng, nhẹ nhàng", "likes": ["yên tĩnh", "biển"], "travel_style": "nghỉ dưỡng"},
            "B": {"label": "Văn hóa, lịch sử, bảo tàng", "likes": ["lịch sử", "bảo tàng", "kiến trúc"], "travel_style": "lịch sử"},
            "C": {"label": "Thiên nhiên, hoạt động ngoài trời", "likes": ["thiên nhiên", "phiêu lưu"], "travel_style": "phiêu lưu"},
            "D": {"label": "Mua sắm, giải trí, nightlife", "likes": ["đời sống đêm", "ẩm thực địa phương"], "travel_style": "đời sống đêm"},
        },
    },
    {
        "id": "q2",
        "question": "Khi chọn lịch trình, bạn ưu tiên điều gì nhất?",
        "options": {
            "A": {"label": "Chi phí thấp", "strategy": "cost_efficient", "weights": {"cost": 1.0}},
            "B": {"label": "Ít thời gian di chuyển", "strategy": "time_distance_efficient", "weights": {"distance": 1.0}},
            "C": {"label": "Phù hợp sở thích nhất", "strategy": "preference", "weights": {"preference": 1.0}},
            "D": {"label": "Đa dạng trải nghiệm nhất", "strategy": "discovery", "weights": {"diversity": 1.0}},
        },
    },
    {
        "id": "q3",
        "question": "Bạn muốn mức ngân sách như thế nào?",
        "options": {
            "A": {"label": "Tiết kiệm nhất có thể", "budget_level": "tiết kiệm", "weights": {"cost": 0.5}},
            "B": {"label": "Vừa phải, hợp lý", "budget_level": "trung bình"},
            "C": {"label": "Sẵn sàng chi thêm để trải nghiệm tốt hơn", "budget_level": "cao cấp", "weights": {"rating": 0.5}},
        },
    },
    {
        "id": "q4",
        "question": "Bạn thích nhà hàng / chỗ ở kiểu nào?",
        "options": {
            "A": {"label": "Giá rẻ, đủ tiện nghi", "weights": {"cost": 0.5}},
            "B": {"label": "Yên tĩnh, thoải mái", "likes": ["yên tĩnh"], "weights": {"quiet": 1.0}},
            "C": {"label": "Gần trung tâm, thuận tiện di chuyển", "weights": {"central": 1.0, "distance": 0.5}},
            "D": {"label": "Rating cao, dịch vụ tốt", "weights": {"rating": 1.0}},
        },
    },
    {
        "id": "q5",
        "question": "Bạn muốn tránh điều gì khi đi du lịch?",
        "options": {
            "A": {"label": "Nơi quá đông đúc", "dislikes": ["đông đúc"]},
            "B": {"label": "Di chuyển quá xa", "weights": {"distance": 0.5}},
            "C": {"label": "Chi phí quá cao", "dislikes": ["đắt đỏ"], "weights": {"cost": 0.5}},
            "D": {"label": "Lịch trình quá dày", "weights": {"light_schedule": 1.0}},
        },
    },
]

_SURVEY_TABLE = "user_surveys"


def questions_payload() -> list[dict[str, Any]]:
    """Dữ liệu câu hỏi cho giao diện (không lộ phần ánh xạ nội bộ)."""
    return [
        {
            "id": q["id"],
            "question": q["question"],
            "options": [{"key": k, "label": v["label"]} for k, v in q["options"].items()],
        }
        for q in SURVEY
    ]


def build_survey_result(answers: dict[str, str]) -> dict[str, Any]:
    """Tổng hợp đáp án -> likes/dislikes/budget_level/strategy/weights/summary."""
    likes: list[str] = []
    dislikes: list[str] = []
    weights: dict[str, float] = {}
    budget_level = "trung bình"
    strategy = "preference"
    travel_style = "nghỉ dưỡng"

    by_id = {q["id"]: q for q in SURVEY}
    for qid, choice in (answers or {}).items():
        question = by_id.get(qid)
        if not question:
            continue
        opt = question["options"].get(str(choice).strip().upper())
        if not opt:
            continue
        for tag in opt.get("likes", []):
            if tag not in likes:
                likes.append(tag)
        for tag in opt.get("dislikes", []):
            if tag not in dislikes:
                dislikes.append(tag)
        if "budget_level" in opt:
            budget_level = opt["budget_level"]
        if "strategy" in opt:
            strategy = opt["strategy"]
        if "travel_style" in opt:
            travel_style = opt["travel_style"]
        for key, val in opt.get("weights", {}).items():
            weights[key] = round(weights.get(key, 0.0) + float(val), 3)

    summary = (
        f"Người dùng mới (khảo sát): thích {', '.join(likes) or 'chưa rõ'}; "
        f"tránh {', '.join(dislikes) or 'chưa rõ'}; ngân sách {budget_level}; "
        f"ưu tiên {strategy}."
    )
    return {
        "likes": likes,
        "dislikes": dislikes,
        "budget_level": budget_level,
        "strategy": strategy,
        "travel_style": travel_style,
        "weights": weights,
        "summary": summary,
    }


def register_new_user(answers: dict[str, str], repo: TravelRepository | None = None) -> dict[str, Any]:
    """Tạo user mới từ khảo sát: ghi users.csv + user_surveys.csv, trả về user_id + profile."""
    repo = repo or TravelRepository()
    result = build_survey_result(answers)

    users = repo.load("users")
    new_id = int(users["user_id"].max()) + 1 if not users.empty else 1

    repo.append_row(
        "users",
        {
            "user_id": new_id,
            "age": 30,
            "country": "Việt Nam",
            "travel_style": result["travel_style"],
            "budget_level": result["budget_level"],
            "preferences": "|".join(result["likes"]),
            "dislikes": "|".join(result["dislikes"]),
        },
    )
    repo.append_row(
        _SURVEY_TABLE,
        {
            "user_id": new_id,
            "strategy": result["strategy"],
            "budget_level": result["budget_level"],
            "likes": "|".join(result["likes"]),
            "dislikes": "|".join(result["dislikes"]),
            "weights": json.dumps(result["weights"], ensure_ascii=False),
            "answers": json.dumps(answers, ensure_ascii=False),
        },
    )

    return {
        "user_id": new_id,
        "profile": {"likes": result["likes"], "dislikes": result["dislikes"], "summary": result["summary"]},
        "strategy": result["strategy"],
        "budget_level": result["budget_level"],
        "weights": result["weights"],
    }


def load_survey(user_id: int, repo: TravelRepository | None = None) -> Optional[dict[str, Any]]:
    """Đọc khảo sát của user (nếu có) từ user_surveys.csv."""
    repo = repo or TravelRepository()
    path = repo.path(_SURVEY_TABLE)
    if not path.exists():
        return None
    import pandas as pd

    df = pd.read_csv(path)
    rows = df[df["user_id"] == user_id]
    if rows.empty:
        return None
    row = rows.iloc[-1].to_dict()  # bản khảo sát mới nhất
    try:
        weights = json.loads(row.get("weights") or "{}")
    except (json.JSONDecodeError, TypeError):
        weights = {}
    return {
        "user_id": int(user_id),
        "strategy": str(row.get("strategy") or "preference"),
        "budget_level": str(row.get("budget_level") or "trung bình"),
        "likes": [t for t in str(row.get("likes") or "").split("|") if t],
        "dislikes": [t for t in str(row.get("dislikes") or "").split("|") if t],
        "weights": weights,
    }


def profile_from_survey(user_id: int, repo: TravelRepository | None = None) -> Optional[PreferenceProfile]:
    """Dựng PreferenceProfile trực tiếp từ khảo sát (ưu tiên hơn suy từ review rỗng)."""
    survey = load_survey(user_id, repo)
    if not survey or not (survey["likes"] or survey["dislikes"]):
        return None
    return PreferenceProfile(
        user_id=int(user_id),
        likes=survey["likes"],
        dislikes=survey["dislikes"],
        summary=(
            f"Sở thích từ khảo sát onboarding: thích {', '.join(survey['likes']) or 'chưa rõ'}; "
            f"tránh {', '.join(survey['dislikes']) or 'chưa rõ'}."
        ),
    )


def preferred_strategy(user_id: int, repo: TravelRepository | None = None) -> Optional[str]:
    survey = load_survey(user_id, repo)
    return survey["strategy"] if survey else None

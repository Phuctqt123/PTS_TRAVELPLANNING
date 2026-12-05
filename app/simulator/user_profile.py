from __future__ import annotations

"""Hồ sơ ẩn của người dùng mô phỏng: Z*_u = (θ*_u, L*_u, D*_u).

- θ*_u : trọng số THẬT trên 5 tiêu chí [attribute, rating, budget, diversity, compactness], tổng = 1.
- L*_u : tập thuộc tính người dùng thật sự thích (tag trong từ vựng của kho dữ liệu).
- D*_u : tập thuộc tính người dùng thật sự ghét.

Population = ARCHETYPE + nhiễu Dirichlet: θ*_u ~ Dirichlet(k · a), với a là vector trung bình của archetype.
Onboarding là một PHÉP QUAN SÁT CÓ NHIỄU: người dùng trả lời 5 câu khảo sát dựa trên hồ sơ ẩn, theo quy
tắc lựa chọn RIÊNG của simulator (độc lập với cách hệ thống ánh xạ đáp án -> trọng số), có nhiễu.
"""

from dataclasses import dataclass, field

import numpy as np

from app.modules.onboarding_survey import build_survey_result

CRITERIA = ["attribute", "rating", "budget", "diversity", "compactness"]
# Tiêu chí của hồ sơ ẩn  <->  khoá trọng số mà hệ thống đang dùng (khảo sát / re-rank / solver / WPR).
CRITERION_TO_WEIGHT_KEY = {
    "attribute": "preference",
    "rating": "rating",
    "budget": "cost",
    "diversity": "diversity",
    "compactness": "distance",
}
WEIGHT_KEYS = [CRITERION_TO_WEIGHT_KEY[c] for c in CRITERIA]

# Mỗi archetype: vector trung bình a (theo thứ tự CRITERIA) + nguồn tag thích / ghét (từ vựng của kho dữ liệu).
ARCHETYPES: dict[str, dict[str, object]] = {
    "budget_traveler": {
        "mean": [0.20, 0.10, 0.45, 0.10, 0.15],
        "like_pool": ["ẩm thực địa phương", "biển", "thiên nhiên", "yên tĩnh"],
        "dislike_pool": ["đời sống đêm", "phiêu lưu"],
    },
    "food_explorer": {
        "mean": [0.40, 0.10, 0.10, 0.30, 0.10],
        "like_pool": ["ẩm thực địa phương", "đời sống đêm", "gia đình"],
        "dislike_pool": ["bảo tàng", "yên tĩnh"],
    },
    "comfort_traveler": {
        "mean": [0.15, 0.45, 0.10, 0.10, 0.20],
        "like_pool": ["yên tĩnh", "biển", "kiến trúc"],
        "dislike_pool": ["phiêu lưu", "đời sống đêm"],
    },
    "efficient_traveler": {
        "mean": [0.15, 0.15, 0.15, 0.10, 0.45],
        "like_pool": ["kiến trúc", "lịch sử", "bảo tàng"],
        "dislike_pool": ["thiên nhiên", "phiêu lưu"],
    },
    "explorer": {
        "mean": [0.20, 0.15, 0.10, 0.45, 0.10],
        "like_pool": ["lịch sử", "thiên nhiên", "kiến trúc", "bảo tàng", "phiêu lưu"],
        "dislike_pool": ["gia đình"],
    },
}
DEFAULT_CONCENTRATION = 30.0  # k trong Dirichlet(k · a)


@dataclass(frozen=True)
class HiddenProfile:
    """Hồ sơ ẩn Z*_u. KHÔNG được truyền cho planner / agent."""

    user_id: int
    archetype: str
    theta: tuple[float, ...]            # θ*_u theo thứ tự CRITERIA, tổng = 1
    likes: tuple[str, ...]              # L*_u
    dislikes: tuple[str, ...]           # D*_u
    seed: int = 0                       # hạt giống cho nhiễu riêng của người dùng (ngưỡng duyệt, lý do)

    def weight(self, criterion: str) -> float:
        return float(self.theta[CRITERIA.index(criterion)])

    @property
    def dominant(self) -> str:
        return CRITERIA[int(np.argmax(self.theta))]


@dataclass
class SurveyObservation:
    """Những gì hệ thống THẤY sau onboarding: đáp án 5 câu + ước lượng suy ra từ đó."""

    answers: dict[str, str]
    weights: dict[str, float] = field(default_factory=dict)   # trọng số theo khoá của hệ thống
    likes: list[str] = field(default_factory=list)
    dislikes: list[str] = field(default_factory=list)
    strategy: str = "preference"


def sample_theta(archetype: str, rng: np.random.Generator, concentration: float = DEFAULT_CONCENTRATION) -> np.ndarray:
    """θ*_u ~ Dirichlet(k · a). Luôn không âm và tổng bằng 1; trung bình đúng bằng a."""
    mean = np.asarray(ARCHETYPES[archetype]["mean"], dtype=float)
    return rng.dirichlet(concentration * mean)


def sample_population(
    n_per_archetype: int,
    seed: int = 20261005,
    concentration: float = DEFAULT_CONCENTRATION,
    start_id: int = 1,
) -> list[HiddenProfile]:
    """Sinh quần thể người dùng: mỗi archetype ``n_per_archetype`` cá nhân."""
    rng = np.random.default_rng(seed)
    users: list[HiddenProfile] = []
    uid = start_id
    for name, spec in ARCHETYPES.items():
        like_pool = list(spec["like_pool"])  # type: ignore[arg-type]
        dislike_pool = list(spec["dislike_pool"])  # type: ignore[arg-type]
        for _ in range(n_per_archetype):
            theta = sample_theta(name, rng, concentration)
            n_likes = int(min(len(like_pool), rng.integers(2, 4)))
            likes = tuple(sorted(rng.choice(like_pool, size=n_likes, replace=False).tolist()))
            dislikes = tuple(sorted(rng.choice(dislike_pool, size=1, replace=False).tolist()))
            users.append(
                HiddenProfile(
                    user_id=uid,
                    archetype=name,
                    theta=tuple(round(float(v), 6) for v in theta),
                    likes=likes,
                    dislikes=dislikes,
                    seed=int(rng.integers(0, 2**31 - 1)),
                )
            )
            uid += 1
    return users


def dominant_shift_rate(users: list[HiddenProfile]) -> float:
    """Tỉ lệ cá nhân có tiêu chí trội KHÁC tiêu chí trội của archetype (Dirichlet không bảo đảm tuyệt đối)."""
    if not users:
        return 0.0
    shifted = 0
    for user in users:
        mean = ARCHETYPES[user.archetype]["mean"]
        expected = CRITERIA[int(np.argmax(mean))]  # type: ignore[arg-type]
        shifted += int(user.dominant != expected)
    return shifted / len(users)


# ----------------------------------------------------------------------
# Onboarding = quan sát có nhiễu của hồ sơ ẩn
# ----------------------------------------------------------------------
_Q1_LIKES = {
    "A": {"yên tĩnh", "biển"},
    "B": {"lịch sử", "bảo tàng", "kiến trúc"},
    "C": {"thiên nhiên", "phiêu lưu"},
    "D": {"đời sống đêm", "ẩm thực địa phương"},
}


def _choose(scores: dict[str, float], rng: np.random.Generator, noise: float, sharpness: float = 2.0) -> str:
    """Chọn đáp án: với xác suất ``noise`` chọn ngẫu nhiên đều; ngược lại chọn ∝ (điểm + ε)^sharpness."""
    keys = list(scores)
    if rng.random() < noise:
        return str(rng.choice(keys))
    raw = np.asarray([max(0.0, scores[k]) + 0.02 for k in keys], dtype=float) ** sharpness
    return str(rng.choice(keys, p=raw / raw.sum()))


def answer_survey(profile: HiddenProfile, rng: np.random.Generator, noise: float = 0.15) -> dict[str, str]:
    """Người dùng mô phỏng trả lời 5 câu onboarding dựa trên hồ sơ ẩn (có nhiễu).

    Quy tắc trả lời thuộc về simulator: người dùng chọn đáp án ngẫu nhiên theo xác suất tỉ lệ với mức
    quan tâm thật của họ — KHÔNG sao chép ánh xạ đáp án -> trọng số của hệ thống.
    """
    likes = set(profile.likes)
    w = {c: profile.weight(c) for c in CRITERIA}
    q1 = _choose({k: len(v & likes) / max(len(v), 1) for k, v in _Q1_LIKES.items()}, rng, noise, sharpness=3.0)
    # Q2 không có lựa chọn "chất lượng / rating" -> người coi trọng rating không thể bộc lộ ở câu này.
    q2 = _choose({"A": w["budget"], "B": w["compactness"], "C": w["attribute"], "D": w["diversity"]}, rng, noise)
    q3 = _choose({"A": w["budget"], "B": 0.20, "C": w["rating"]}, rng, noise)
    q4 = _choose(
        {
            "A": w["budget"],
            "B": 0.25 if "yên tĩnh" in likes else 0.03,
            "C": w["compactness"],
            "D": w["rating"],
        },
        rng,
        noise,
    )
    q5 = _choose({"A": 0.10, "B": w["compactness"], "C": w["budget"], "D": 0.10}, rng, noise)
    return {"q1": q1, "q2": q2, "q3": q3, "q4": q4, "q5": q5}


def observe_survey(answers: dict[str, str]) -> SurveyObservation:
    """Hệ thống suy ra ước lượng ban đầu từ đáp án khảo sát (dùng đúng ánh xạ hiện có của hệ thống)."""
    result = build_survey_result(answers)
    return SurveyObservation(
        answers=dict(answers),
        weights=dict(result["weights"]),
        likes=list(result["likes"]),
        dislikes=list(result["dislikes"]),
        strategy=str(result["strategy"]),
    )


def random_answers(rng: np.random.Generator) -> dict[str, str]:
    """Đáp án ngẫu nhiên đều (điều kiện đối chứng "random weights")."""
    return {
        "q1": str(rng.choice(list("ABCD"))),
        "q2": str(rng.choice(list("ABCD"))),
        "q3": str(rng.choice(list("ABC"))),
        "q4": str(rng.choice(list("ABCD"))),
        "q5": str(rng.choice(list("ABCD"))),
    }


def oracle_weights(profile: HiddenProfile, scale: float = 2.0) -> dict[str, float]:
    """Trọng số "biết trước" suy thẳng từ θ* (CHỈ dùng làm cận trên trong đánh giá, không dùng trong hệ thống)."""
    top = max(profile.theta)
    return {
        CRITERION_TO_WEIGHT_KEY[c]: round(scale * profile.weight(c) / top, 3) for c in CRITERIA
    }


def weights_to_theta(weights: dict[str, float] | None) -> np.ndarray:
    """Chuẩn hoá trọng số của hệ thống về vector 5 chiều θ̂ (tổng = 1), cùng cách WPR đang dùng: (1 + w_k)."""
    weights = weights or {}
    raw = np.asarray([1.0 + float(weights.get(key, 0.0)) for key in WEIGHT_KEYS], dtype=float)
    return raw / raw.sum()


def preference_error(weights: dict[str, float] | None, profile: HiddenProfile) -> float:
    """Sai số ước lượng sở thích: khoảng cách L1 giữa θ̂ và θ* (0 = đoán đúng hoàn toàn, tối đa 2)."""
    return float(np.abs(weights_to_theta(weights) - np.asarray(profile.theta, dtype=float)).sum())


def attribute_recall(estimated_likes: list[str], profile: HiddenProfile) -> float:
    """Tỉ lệ thuộc tính thích THẬT (L*) mà hệ thống đã biết."""
    truth = set(profile.likes)
    return len(truth & {t.lower() for t in estimated_likes}) / len(truth) if truth else 1.0

"""Thống kê dùng chung cho các benchmark B1/B2/B3 (dữ liệu GHÉP CẶP theo request ID).

- ``wilson_ci``           : khoảng tin cậy Wilson cho tỉ lệ (không suy biến thành [0, 0] khi 0/n như bootstrap).
- ``bootstrap_ci``        : khoảng tin cậy bootstrap cho trung bình (giữ để đối chiếu với bài báo).
- ``mcnemar_exact``       : kiểm định McNemar chính xác (nhị thức) cho chỉ số đạt/trượt ghép cặp.
- ``wilcoxon_signed_rank``: kiểm định Wilcoxon cho chỉ số liên tục ghép cặp.
- ``paired_bootstrap_diff``: CI bootstrap cho chênh lệch trung bình ghép cặp.
"""

from __future__ import annotations

import math
import random
from typing import Sequence


def _sig(p_value: float, digits: int = 4) -> float:
    """Giữ ``digits`` chữ số có nghĩa cho p-value (p rất nhỏ không bị làm tròn thành 0.0)."""
    return float(f"{float(p_value):.{digits}g}")


def wilson_ci(successes: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    """Khoảng tin cậy Wilson 95% cho tỉ lệ successes/n."""
    if n <= 0:
        return (0.0, 0.0)
    p = successes / n
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4))


def bootstrap_ci(values: Sequence[float], reps: int = 2000, seed: int = 7) -> tuple[float, float]:
    """CI bootstrap 95% (percentile) cho trung bình."""
    if not values:
        return (0.0, 0.0)
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(reps))
    return (round(means[int(0.025 * reps)], 4), round(means[int(0.975 * reps)], 4))


def paired_bootstrap_diff(a: Sequence[float], b: Sequence[float], reps: int = 2000, seed: int = 7) -> dict[str, float]:
    """Chênh lệch trung bình (b − a) trên dữ liệu ghép cặp, kèm CI bootstrap 95%."""
    if len(a) != len(b):
        raise ValueError("Hai dãy ghép cặp phải cùng độ dài.")
    n = len(a)
    if n == 0:
        return {"mean_diff": 0.0, "ci_low": 0.0, "ci_high": 0.0}
    diffs = [float(y) - float(x) for x, y in zip(a, b)]
    rng = random.Random(seed)
    means = sorted(sum(diffs[rng.randrange(n)] for _ in range(n)) / n for _ in range(reps))
    return {
        "mean_diff": round(sum(diffs) / n, 4),
        "ci_low": round(means[int(0.025 * reps)], 4),
        "ci_high": round(means[int(0.975 * reps)], 4),
    }


def mcnemar_exact(a: Sequence[int], b: Sequence[int]) -> dict[str, float]:
    """McNemar chính xác cho hai dãy nhị phân GHÉP CẶP (cùng request ID, cùng thứ tự).

    ``n01`` = số cặp a trượt / b đạt; ``n10`` = số cặp a đạt / b trượt. Chỉ các cặp BẤT ĐỒNG mang
    thông tin. p-value hai phía = 2 · P(X ≤ min(n01, n10)) với X ~ Binomial(n01 + n10, 0.5), chặn trên 1.
    """
    if len(a) != len(b):
        raise ValueError("Hai dãy ghép cặp phải cùng độ dài.")
    n01 = sum(1 for x, y in zip(a, b) if not x and y)
    n10 = sum(1 for x, y in zip(a, b) if x and not y)
    n = n01 + n10
    if n == 0:
        p_value = 1.0
    else:
        k = min(n01, n10)
        tail = sum(math.comb(n, i) for i in range(k + 1)) / (2 ** n)
        p_value = min(1.0, 2.0 * tail)
    return {"n01_a_fail_b_pass": n01, "n10_a_pass_b_fail": n10, "n_discordant": n, "p_value": _sig(p_value)}


def wilcoxon_signed_rank(a: Sequence[float], b: Sequence[float]) -> dict[str, float]:
    """Wilcoxon signed-rank hai phía cho chỉ số liên tục ghép cặp (b so với a)."""
    if len(a) != len(b):
        raise ValueError("Hai dãy ghép cặp phải cùng độ dài.")
    diffs = [float(y) - float(x) for x, y in zip(a, b)]
    nonzero = [d for d in diffs if abs(d) > 1e-12]
    out = {"n": len(diffs), "n_nonzero": len(nonzero), "median_diff": 0.0, "statistic": 0.0, "p_value": 1.0}
    if diffs:
        ordered = sorted(diffs)
        mid = len(ordered) // 2
        out["median_diff"] = round(ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2, 5)
    if not nonzero:
        return out  # mọi cặp bằng nhau -> không có bằng chứng khác biệt
    from scipy import stats

    res = stats.wilcoxon(nonzero, alternative="two-sided")
    out["statistic"] = round(float(res.statistic), 4)
    out["p_value"] = _sig(res.pvalue)
    return out


def mean(values: Sequence[float]) -> float:
    return float(sum(values) / len(values)) if values else 0.0


def std(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    m = mean(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / (len(values) - 1))

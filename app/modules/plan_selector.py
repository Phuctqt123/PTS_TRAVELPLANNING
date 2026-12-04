from __future__ import annotations

"""Chọn phương án tốt nhất theo kiểu TOURNAMENT SELECTION (cảm hứng Agentar-Scale-SQL).

Thay vì chọn theo một điểm số/luật cứng (dễ sai như "majority voting"), ta cho một
"Reasoning Selector" (LLM qua Claude CLI) **so từng cặp** phương án dựa trên đúng yêu
cầu của người dùng, cộng điểm thắng (round-robin), rồi chọn phương án thắng nhiều nhất.

Không có CLI -> fallback chấm bằng điểm tổng hợp (tất định) để vẫn chạy được offline.
"""

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.schemas.travel import PreferenceProfile, TravelQuery
from app.services.cli_llm import ClaudeCLIClient
from app.services.llm import AIClient
from app.utils.money import format_vnd

logger = logging.getLogger(__name__)


class PlanSelector:
    def __init__(self, cli: ClaudeCLIClient | None = None) -> None:
        self.cli = cli or AIClient()
        self.last_source = "not_called"
        self.context: dict[str, Any] | None = None

    # ------------------------------------------------------------------
    def round_robin(self, query: TravelQuery, plans: list[dict[str, Any]]) -> dict[str, Any]:
        """Đấu vòng tròn: mọi cặp so với nhau, cộng điểm thắng. Trả winner + xếp hạng + biên bản."""
        wins: dict[str, float] = {p["label"]: 0.0 for p in plans}
        pairs = [(plans[i], plans[j]) for i in range(len(plans)) for j in range(i + 1, len(plans))]

        def _judge(pair: tuple) -> dict[str, Any]:
            a, b = pair
            winner, reason, via_llm = self.judge_pair(query, a, b)
            return {"a": a["label"], "b": b["label"], "winner": winner, "reason": reason, "_llm": via_llm}

        # Chạy SONG SONG các trận (mỗi trận là 1 subprocess CLI độc lập) để giảm thời gian.
        if self.cli.available and len(pairs) > 1 and not (isinstance(self.cli, AIClient) and self.cli.config.llm_provider == "gemini_api"):
            with ThreadPoolExecutor(max_workers=min(6, len(pairs))) as pool:
                matchups = list(pool.map(_judge, pairs))
        else:
            matchups = [_judge(p) for p in pairs]

        used_llm = False
        for m in matchups:
            wins[m["winner"]] += 1.0
            used_llm = used_llm or m.pop("_llm", False)
        self.last_source = "llm" if used_llm else "fallback"
        ranking = sorted(plans, key=lambda p: (wins[p["label"]], _composite_score(p)), reverse=True)
        best = ranking[0]
        win_reason = next(
            (m["reason"] for m in matchups if m["winner"] == best["label"]),
            "Cân bằng tốt nhất giữa sở thích, ngân sách và đi lại.",
        )
        return {
            "winner": best["label"],
            "winner_reason": win_reason,
            "wins": wins,
            "ranking": [p["label"] for p in ranking],
            "matchups": matchups,
            "source": self.last_source,
        }

    def judge_pair(self, query: TravelQuery, a: dict[str, Any], b: dict[str, Any]) -> tuple[str, str, bool]:
        """So 1 cặp -> (label thắng, lý do, có dùng LLM không)."""
        data = None
        if self.cli.available:
            data = self.cli.invoke_json(_judge_prompt(query, a, b, self.context))
        if isinstance(data, dict):
            choice = str(data.get("winner", "")).strip().upper()
            reason = str(data.get("reason", "")).strip()
            if choice in (a["label"], b["label"]):
                return choice, reason or "LLM đánh giá phù hợp hơn.", True
            # LLM có thể trả 'A'/'B' theo vị trí
            if choice in ("A", "1"):
                return a["label"], reason or "LLM chọn phương án đầu.", True
            if choice in ("B", "2"):
                return b["label"], reason or "LLM chọn phương án sau.", True
        # Fallback tất định
        sa, sb = _composite_score(a), _composite_score(b)
        if sa >= sb:
            return a["label"], _fallback_reason(a, b), False
        return b["label"], _fallback_reason(b, a), False


# ----------------------------------------------------------------------
def _plan_brief(plan: dict[str, Any]) -> str:
    s = plan.get("summary", {})
    cats = plan.get("categories", {})
    hotel = cats.get("hotel", {}).get("summary", "—")
    attractions = cats.get("attractions", {}).get("summary", "—")
    return (
        f"Chiến lược: {plan.get('title')}; "
        f"tổng chi phí {format_vnd(s.get('total_cost', 0))}; "
        f"hợp sở thích {round((s.get('preference_match', 0) or 0) * 100)}%; "
        f"đi lại {s.get('total_travel_distance_km', 0):.0f}km/{s.get('total_travel_time_min', 0):.0f}phút; "
        f"đạt ràng buộc {round((s.get('constraint_pass_rate', 0) or 0) * 100)}%; "
        f"đa dạng {round((s.get('diversity', 0) or 0) * 100)}%; "
        f"khách sạn {hotel}; điểm tham quan: {attractions}"
    )


def _judge_prompt(query: TravelQuery, a: dict[str, Any], b: dict[str, Any],
                  context: dict[str, Any] | None = None) -> str:
    req = (
        f"{query.origin} -> {query.destination}, {query.days} ngày, ngân sách {format_vnd(query.budget)}, "
        f"sở thích: {', '.join(query.preferences) or 'không nêu'}, ẩm thực: {query.cuisine or 'không nêu'}, "
        f"{query.occupancy} người"
    )
    return (
        "Bạn là chuyên gia tư vấn du lịch. So sánh HAI phương án lịch trình và chọn phương án TỐT HƠN cho đúng "
        "nhu cầu người dùng (cân nhắc: hợp sở thích, trong ngân sách, đi lại ít, đa dạng, đạt ràng buộc). "
        'Chỉ trả về JSON đúng dạng {"winner": "' + a["label"] + '" hoặc "' + b["label"] + '", "reason": "ngắn gọn"}.\n'
        f"YÊU CẦU NGƯỜI DÙNG: {req}\n"
        f"TRIP SESSION: {context or {}}\n"
        f"PHƯƠNG ÁN {a['label']} — {_plan_brief(a)}\n"
        f"PHƯƠNG ÁN {b['label']} — {_plan_brief(b)}"
    )


def _composite_score(plan: dict[str, Any]) -> float:
    """Điểm tổng hợp tất định (fallback / tie-break): ưu tiên hợp gu + đạt ràng buộc + rẻ + đi lại ít."""
    s = plan.get("summary", {})
    pref = float(s.get("preference_match", 0) or 0)
    constraints = float(s.get("constraint_pass_rate", 0) or 0)
    budget_acc = float(s.get("budget_accuracy", 0) or 0)
    diversity = float(s.get("diversity", 0) or 0)
    dist = float(s.get("total_travel_distance_km", 0) or 0)
    travel_pen = min(dist / 200.0, 1.0)  # càng đi nhiều càng trừ (chuẩn hoá)
    return 2.0 * pref + 1.5 * constraints + 1.0 * budget_acc + 0.5 * diversity - 0.5 * travel_pen


def _fallback_reason(win: dict[str, Any], lose: dict[str, Any]) -> str:
    sw, sl = win.get("summary", {}), lose.get("summary", {})
    bits = []
    if (sw.get("preference_match", 0) or 0) > (sl.get("preference_match", 0) or 0):
        bits.append("hợp sở thích hơn")
    if (sw.get("total_cost", 0) or 0) < (sl.get("total_cost", 0) or 0):
        bits.append("chi phí thấp hơn")
    if (sw.get("total_travel_distance_km", 0) or 0) < (sl.get("total_travel_distance_km", 0) or 0):
        bits.append("đi lại ít hơn")
    if (sw.get("constraint_pass_rate", 0) or 0) > (sl.get("constraint_pass_rate", 0) or 0):
        bits.append("đạt nhiều ràng buộc hơn")
    return "Tốt hơn vì " + (", ".join(bits) if bits else "cân bằng tổng thể tốt hơn") + "."

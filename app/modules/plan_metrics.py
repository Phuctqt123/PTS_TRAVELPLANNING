from __future__ import annotations

from app.modules.evaluation import Evaluator
from app.schemas.travel import Itinerary, PreferenceProfile


def plan_summary(itinerary: Itinerary, profile: PreferenceProfile) -> dict[str, float]:
    """Các chỉ số tóm tắt của một phương án để hiển thị & so sánh."""
    metrics = Evaluator().evaluate(itinerary, profile)
    passed = sum(1 for v in itinerary.constraints_passed.values() if v)
    total = len(itinerary.constraints_passed) or 1
    attraction_count = sum(len(day.attractions) for day in itinerary.days)
    days = len(itinerary.days) or 1
    return {
        "total_cost": round(itinerary.total_cost, 2),
        "total_travel_distance_km": round(itinerary.total_travel_distance_km, 1),
        "total_travel_time_min": round(itinerary.total_travel_time_min, 0),
        "days": len(itinerary.days),
        "avg_travel_distance_km": round(itinerary.total_travel_distance_km / days, 1),
        "avg_travel_time_min": round(itinerary.total_travel_time_min / days, 0),
        "preference_match": metrics["do_phu_hop_so_thich"],
        "constraint_pass_rate": round(passed / total, 3),
        "diversity": metrics["diem_da_dang"],
        "budget_accuracy": metrics["do_chinh_xac_ngan_sach"],
        "attraction_count": attraction_count,
    }


def compute_pros_cons(summaries: list[dict[str, float]]) -> list[dict[str, list[str]]]:
    """Gán ưu điểm (+++) / nhược điểm (---) cho từng phương án dựa trên so sánh tương đối.

    Trả về danh sách cùng thứ tự với `summaries`, mỗi phần tử có `pros` và `cons`.
    """
    n = len(summaries)
    result = [{"pros": [], "cons": []} for _ in range(n)]
    if n == 0:
        return result

    def _argmin(key):
        return min(range(n), key=lambda i: summaries[i][key])

    def _argmax(key):
        return max(range(n), key=lambda i: summaries[i][key])

    # Chi phí
    cheap = _argmin("total_cost")
    pricey = _argmax("total_cost")
    if summaries[cheap]["total_cost"] != summaries[pricey]["total_cost"]:
        result[cheap]["pros"].append("Chi phí thấp nhất")
        result[pricey]["cons"].append("Chi phí cao nhất")

    # Quãng đường di chuyển — chỉ xét các phương án THỰC SỰ có điểm tham quan
    # (plan 0 điểm tham quan có 0 km nhưng không phải vì "đi lại ít").
    travel_idx = [i for i in range(n) if summaries[i].get("attraction_count", 0) > 0]
    if len(travel_idx) >= 2:
        near = min(travel_idx, key=lambda i: summaries[i]["total_travel_distance_km"])
        far = max(travel_idx, key=lambda i: summaries[i]["total_travel_distance_km"])
        if summaries[near]["total_travel_distance_km"] != summaries[far]["total_travel_distance_km"]:
            result[near]["pros"].append("Đi lại ít nhất")
            result[far]["cons"].append("Đi lại nhiều nhất")

    # Phương án không có điểm tham quan nào → cảnh báo rõ ràng.
    for i, s in enumerate(summaries):
        if s.get("attraction_count", 0) == 0:
            result[i]["cons"].append("Không có điểm tham quan (cháy ngân sách)")

    # Phù hợp sở thích
    best_pref = _argmax("preference_match")
    worst_pref = _argmin("preference_match")
    if summaries[best_pref]["preference_match"] != summaries[worst_pref]["preference_match"]:
        result[best_pref]["pros"].append("Hợp sở thích nhất")
        result[worst_pref]["cons"].append("Ít hợp sở thích nhất")

    # Đa dạng trải nghiệm
    best_div = _argmax("diversity")
    if summaries[best_div]["diversity"] != summaries[_argmin("diversity")]["diversity"]:
        result[best_div]["pros"].append("Đa dạng trải nghiệm nhất")

    # Ràng buộc
    for i, s in enumerate(summaries):
        if s["constraint_pass_rate"] >= 1.0:
            result[i]["pros"].append("Đạt mọi ràng buộc")
        else:
            result[i]["cons"].append("Còn ràng buộc chưa đạt")

    return result

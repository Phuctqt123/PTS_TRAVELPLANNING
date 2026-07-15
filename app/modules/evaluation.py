from __future__ import annotations

from app.schemas.travel import Itinerary, PreferenceProfile


class Evaluator:
    def evaluate(self, itinerary: Itinerary, profile: PreferenceProfile) -> dict[str, float]:
        total_checks = len(itinerary.constraints_passed) or 1
        pass_rate = sum(1 for value in itinerary.constraints_passed.values() if value) / total_checks
        budget_accuracy = min(1.0, itinerary.query.budget / max(itinerary.total_cost, 1.0))
        attraction_tags = [tag.lower() for day in itinerary.days for attraction in day.attractions for tag in attraction.tags]
        alignment = sum(1 for like in profile.likes if like.lower() in attraction_tags) / max(len(profile.likes), 1)
        unique_tags = len(set(attraction_tags))
        diversity = unique_tags / max(len(attraction_tags), 1)
        return {
            "ty_le_dat_rang_buoc": round(pass_rate, 3),
            "do_chinh_xac_ngan_sach": round(budget_accuracy, 3),
            "do_phu_hop_so_thich": round(alignment, 3),
            "diem_da_dang": round(diversity, 3),
        }

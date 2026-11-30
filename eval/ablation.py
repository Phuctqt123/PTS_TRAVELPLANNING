"""Ablation study (Table 4 của paper) — chạy trên TEST split, dùng lại harness.

Mỗi biến thể tắt ĐÚNG MỘT thành phần của "Ours" và đo lại các chỉ số để thấy đóng góp.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

import eval.harness as H  # noqa: E402
from app.config import settings  # noqa: E402
import app.modules.routing_provider as RP  # noqa: E402


def run_variant(name: str, queries, **kw) -> dict:
    summ, _ = H.evaluate_method("ours", H.method_ours, queries, **kw)
    return summ


def simulate_partial_approval_gain(queries) -> dict:
    """Đo WPR trước/sau 1 vòng partial-approval + plan repair (đóng góp của partial approval).

    Mô phỏng: người dùng TỪ CHỐI category kém hợp gu nhất (cuisine sai -> nhà hàng; nếu
    không có sở thích khớp -> điểm tham quan), hệ thống repair (loại phần bị từ chối, giải lại).
    """
    from app.planning_service import _category_item_ids
    before, after = [], []
    for eq in queries:
        cands = H.build_candidates(eq, use_real_data=True)
        prep = H._prep_for(eq, cands, dynamic_rerank=True)
        base = H._solve(prep, "preference")
        w = H.build_survey_result(eq.survey)["weights"]
        wpr_before = H.weighted_preference_rate(base, eq.query, w)
        # chọn category để "từ chối": nhà hàng nếu cuisine không khớp, ngược lại điểm tham quan
        rests = H._all_restaurants(base)
        cuisine_ok = (eq.query.cuisine is None) or any(r.cuisine.lower() == eq.query.cuisine.lower() for r in rests)
        reject_cat = "restaurants" if not cuisine_ok else "attractions"
        key = {"restaurants": "restaurant", "attractions": "attraction"}[reject_cat]
        exclude = {key: set(_category_item_ids(base, reject_cat))}
        repaired = H._solve(prep, "preference", exclude)
        wpr_after = H.weighted_preference_rate(repaired, eq.query, w)
        before.append(wpr_before); after.append(max(wpr_before, wpr_after))
    n = len(queries) or 1
    return {"wpr_before_repair": round(sum(before) / n, 4), "wpr_after_repair": round(sum(after) / n, 4),
            "gain": round((sum(after) - sum(before)) / n, 4)}


def main():
    queries = [q for q in H.build_query_set() if q.split == "test"]
    results = {}

    print("Full Ours (baseline)...")
    results["ours_full"] = run_variant("full", queries, use_pairwise=True, use_expansion=True, use_refine=True, dynamic_rerank=True)

    print("w/o real-data retrieval (synthetic pool)...")
    results["wo_real_data"] = run_variant("wo_real_data", queries, use_real_data=False,
                                          use_pairwise=True, use_expansion=True, use_refine=True, dynamic_rerank=True)

    print("w/o dynamic re-rank (fixed weights)...")
    results["wo_dynamic_rerank"] = run_variant("wo_rerank", queries, dynamic_rerank=False,
                                               use_pairwise=True, use_expansion=True, use_refine=True)

    print("w/o pairwise selector (composite score only)...")
    results["wo_pairwise"] = run_variant("wo_pairwise", queries, use_pairwise=False,
                                         use_expansion=True, use_refine=True, dynamic_rerank=True)

    print("w/o on-demand expansion...")
    results["wo_expansion"] = run_variant("wo_expansion", queries, use_expansion=False,
                                          use_pairwise=True, use_refine=True, dynamic_rerank=True)

    print("w/o route-based distance (haversine x1.35, OSRM off)...")
    RP._CACHE.clear()                 # xoá cache OSRM để không lẫn kết quả đường bộ thật
    settings.use_osrm = False
    try:
        results["wo_route_distance"] = run_variant("wo_route", queries, use_pairwise=True,
                                                   use_expansion=True, use_refine=True, dynamic_rerank=True)
    finally:
        settings.use_osrm = True
        RP._CACHE.clear()

    print("Partial approval contribution (1 repair round)...")
    results["partial_approval"] = simulate_partial_approval_gain(queries)

    out = Path("eval/results/ablation_results.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved -> {out}")
    for k, v in results.items():
        if "final_pass_rate" in v:
            print(f"  {k:22s} final={v['final_pass_rate']:.2f} cs_macro={v['commonsense_macro']:.2f} "
                  f"hard_macro={v['hard_macro']:.2f} wpr={v['weighted_preference_rate']:.3f} dist={v['avg_travel_distance_km']:.0f}km")
        else:
            print(f"  {k:22s} {v}")


if __name__ == "__main__":
    main()

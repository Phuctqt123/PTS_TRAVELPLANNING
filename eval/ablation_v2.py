"""Ablation trên BỘ TEST KHÓ (120 truy vấn phân tầng của harness_v2).

Tái dùng full-Ours từ main_results_v2.json (khỏi chạy lại 120 lần), chỉ chạy 5 biến thể
+ đo partial-approval. Báo cáo Final Pass (tổng + theo tầng, kèm 95% CI), Hard Macro, WPR,
quãng đường TB — để điền Table 4 nhất quán với Table 3 mở rộng.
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
import eval.harness_v2 as H2  # noqa: E402
from app.config import settings  # noqa: E402
import app.modules.routing_provider as RP  # noqa: E402

TIERS = ["easy", "tight", "stress"]


def run_variant(queries, **kw) -> dict:
    """Chạy method_ours với cờ ablation trên toàn tập; trả per-query + tổng hợp."""
    per = []
    for eq in queries:
        cands = H.build_candidates(eq, use_real_data=kw.get("use_real_data", True))
        try:
            it = H.method_ours(
                eq, cands,
                use_pairwise=kw.get("use_pairwise", True),
                use_expansion=kw.get("use_expansion", True),
                use_refine=kw.get("use_refine", True),
                dynamic_rerank=kw.get("dynamic_rerank", True),
            )
            cs = H.commonsense_checks(it, eq.query); hc = H.hard_checks(it, eq.query)
            w = H.build_survey_result(eq.survey)["weights"]
            final = int(len(it.days) == eq.query.days and it.total_cost > 0 and all(cs.values()) and all(hc.values()))
            per.append({"qid": eq.qid, "tier": eq.split, "final": final,
                        "hard_all": int(all(hc.values())), "wpr": H.weighted_preference_rate(it, eq.query, w),
                        "km": it.total_travel_distance_km})
        except Exception as exc:
            print(f"   {eq.qid} ERR {exc}")
            per.append({"qid": eq.qid, "tier": eq.split, "final": 0, "hard_all": 0, "wpr": 0.0, "km": 0.0})
    return _agg(per)


def _agg(per) -> dict:
    n = len(per) or 1
    finals = [r["final"] for r in per]
    lo, hi = H2.bootstrap_ci(finals)
    by_tier = {t: round(sum(r["final"] for r in per if r["tier"] == t) / max(sum(1 for r in per if r["tier"] == t), 1), 3) for t in TIERS}
    return {
        "final_pass": round(sum(finals) / n, 3), "final_ci95": [lo, hi],
        "hard_macro": round(sum(r["hard_all"] for r in per) / n, 3),
        "wpr": round(sum(r["wpr"] for r in per) / n, 3),
        "avg_km": round(sum(r["km"] for r in per) / n, 1),
        "by_tier": by_tier, "per": per,
    }


def main():
    queries = H2.generate_queries(40)   # ĐÚNG 120 truy vấn như Table 3 mở rộng
    print(f"Ablation on {len(queries)} stratified queries")

    # full Ours: tái dùng kết quả đã lưu (khỏi chạy lại)
    saved = json.load(open(ROOT / "eval/results/main_results_v2.json", encoding="utf-8"))
    ours_full_per = [{"qid": r["qid"], "tier": r["tier"], "final": r["final"],
                      "hard_all": r["hard_all"], "wpr": r["wpr"], "km": r["distance_km"] if "distance_km" in r else 0.0}
                     for r in saved["per_query"]["ours"]]
    # main_results_v2 per_query không lưu km/hard_all riêng -> tính lại full cho chắc chắn nhất quán:
    results = {}
    print("full (recompute for consistency)...")
    results["ours_full"] = run_variant(queries)
    print(f"   full: final={results['ours_full']['final_pass']} tiers={results['ours_full']['by_tier']}")

    print("w/o real-data retrieval...")
    results["wo_real_data"] = run_variant(queries, use_real_data=False)
    print(f"   final={results['wo_real_data']['final_pass']}")

    print("w/o dynamic re-rank...")
    results["wo_dynamic_rerank"] = run_variant(queries, dynamic_rerank=False)
    print(f"   final={results['wo_dynamic_rerank']['final_pass']}")

    print("w/o pairwise selector...")
    results["wo_pairwise"] = run_variant(queries, use_pairwise=False)
    print(f"   final={results['wo_pairwise']['final_pass']}")

    print("w/o on-demand expansion...")
    results["wo_expansion"] = run_variant(queries, use_expansion=False)
    print(f"   final={results['wo_expansion']['final_pass']}")

    print("w/o route-based distance (OSRM off)...")
    RP._CACHE.clear(); settings.use_osrm = False
    try:
        results["wo_route_distance"] = run_variant(queries)
    finally:
        settings.use_osrm = True; RP._CACHE.clear()
    print(f"   final={results['wo_route_distance']['final_pass']} km={results['wo_route_distance']['avg_km']}")

    # partial approval (đo trên toàn 120)
    print("partial approval repair...")
    from app.planning_service import _category_item_ids
    before, after = [], []
    for eq in queries:
        cands = H.build_candidates(eq); prep = H._prep_for(eq, cands, dynamic_rerank=True)
        base = H._solve(prep, "preference"); w = H.build_survey_result(eq.survey)["weights"]
        b = H.weighted_preference_rate(base, eq.query, w)
        rests = H._all_restaurants(base)
        ok = (eq.query.cuisine is None) or any(r.cuisine.lower() == eq.query.cuisine.lower() for r in rests)
        cat = "restaurants" if not ok else "attractions"
        key = {"restaurants": "restaurant", "attractions": "attraction"}[cat]
        rep = H._solve(prep, "preference", {key: set(_category_item_ids(base, cat))})
        a = H.weighted_preference_rate(rep, eq.query, w)
        before.append(b); after.append(max(b, a))
    nn = len(queries)
    results["partial_approval"] = {"wpr_before": round(sum(before) / nn, 3), "wpr_after": round(sum(after) / nn, 3),
                                   "gain": round((sum(after) - sum(before)) / nn, 3)}

    # strip per-query before saving summary table, keep in a separate key
    out = {k: {kk: vv for kk, vv in v.items() if kk != "per"} if isinstance(v, dict) and "per" in v else v
           for k, v in results.items()}
    Path(ROOT / "eval/results/ablation_results_v2.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    order = ["ours_full", "wo_real_data", "wo_dynamic_rerank", "wo_pairwise", "wo_expansion", "wo_route_distance"]
    full = results["ours_full"]
    print("\n===== ABLATION (hard test, n=120) =====")
    print(f"{'variant':22s} {'final':>5s} {'ci95':>13s} {'Δfull':>6s} {'hard':>5s} {'wpr':>5s} {'km':>5s} | easy tight vtight")
    for k in order:
        v = results[k]
        d = v["final_pass"] - full["final_pass"]
        bt = v["by_tier"]
        print(f"{k:22s} {v['final_pass']:5.2f} [{v['final_ci95'][0]:.2f},{v['final_ci95'][1]:.2f}] {d:+6.2f} "
              f"{v['hard_macro']:5.2f} {v['wpr']:5.3f} {v['avg_km']:5.0f} | {bt['easy']:.2f} {bt['tight']:.2f} {bt['stress']:.2f}")
    print("partial approval:", results["partial_approval"])
    print("\nSaved -> eval/results/ablation_results_v2.json")


if __name__ == "__main__":
    main()

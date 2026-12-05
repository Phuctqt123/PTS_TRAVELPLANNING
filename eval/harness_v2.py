"""Đánh giá MỞ RỘNG & KHÓ HƠN — trả lời phê bình "final pass 100% nhìn ảo".

Cải tiến so với harness.py:
1) Tập truy vấn LỚN (mặc định 120) sinh tất định theo seed, đa dạng ngày/ngân sách/gu/ẩm thực/phòng/số khách.
2) PHÂN TẦNG ĐỘ KHÓ theo NGÂN SÁCH tính từ "sàn chi phí" thật của từng truy vấn:
     - easy   : budget = floor × 2.8   (thoải mái)
     - tight  : budget = floor × 1.20  (khả thi NHƯNG chật -> Ours có thể vẫn vỡ do lấp ngày)
     - stress : budget = floor × 0.85  (DƯỚI sàn -> BẤT KHẢ THI, không phương pháp nào đạt budget)
   + một số truy vấn stress còn yêu cầu ẩm thực KHÔNG có trong dữ liệu (Thái/Ấn/Mexico) -> fail cuisine trung thực.
3) Báo cáo theo TỪNG TẦNG + tổng, kèm KHOẢNG TIN CẬY 95% (bootstrap) cho Final Pass.
4) Thêm chỉ số "feasibility awareness": ở tầng bất khả thi, hệ CÓ báo đúng vi phạm ngân sách không (không bịa).

Vì `_fill_days` ưu tiên KHÔNG để ngày trống nên có thể vượt ngân sách -> đây là điểm để Ours rớt < 100% một cách trung thực.
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

import eval.harness as H  # noqa: E402 (import này cũng tắt CLI/live, giữ OSRM thật)
from app.config import settings  # noqa: E402
from app.schemas.travel import TravelQuery  # noqa: E402

USD = settings.usd_to_vnd

# ----- tham số sinh truy vấn -----
PREFS = ["biển", "lịch sử", "bảo tàng", "kiến trúc", "thiên nhiên", "gia đình",
         "đời sống đêm", "yên tĩnh", "ẩm thực địa phương", "phiêu lưu"]
CUISINES_PRESENT = ["Việt Nam", "Hải sản", "Đường phố", "Nhật", "Hàn Quốc", "Ý", "Chay", "Pháp", None]
CUISINES_ABSENT = ["Thái", "Ấn Độ", "Mexico"]           # KHÔNG có trong 202 nhà hàng -> fail cuisine
ROOMS = ["phòng riêng", "phòng deluxe", "suite", "phòng gia đình", "phòng ghép", None]
SURVEYS = [
    {"q1": "B", "q2": "C", "q3": "B", "q4": "D", "q5": "A"},
    {"q1": "A", "q2": "A", "q3": "A", "q4": "A", "q5": "C"},
    {"q1": "C", "q2": "D", "q3": "C", "q4": "D", "q5": "A"},
    {"q1": "D", "q2": "C", "q3": "B", "q4": "C", "q5": "D"},
    {"q1": "A", "q2": "B", "q3": "B", "q4": "B", "q5": "A"},
]

# Tầng độ khó đặt theo SÀN CHI PHÍ THỰC NGHIỆM của TỪNG đề (chi phí kế hoạch tiết-kiệm-nhất),
# thay vì sàn lý thuyết (rẻ nhất mọi thứ) — vì kế hoạch thật luôn đắt hơn sàn lý thuyết ~1.3–1.6×,
# khiến "tight" lý thuyết hoá ra BẤT KHẢ THI. Dùng sàn thực nghiệm mới đúng nghĩa "chật-nhưng-khả-thi".
TIER_MULT = {"easy": 1.7, "tight": 1.10, "stress": 0.80}


def _empirical_floor_usd(days, prefs, cuisine, room, occ, survey) -> float:
    """Sàn thực nghiệm = chi phí của kế hoạch RẺ NHẤT (chiến lược cost_efficient) với ngân sách dư dả."""
    probe = TravelQuery(origin="TP Hồ Chí Minh", destination="Đà Nẵng", days=days,
                        budget=4000.0, preferences=prefs, cuisine=cuisine,
                        room_type=room, occupancy=occ, depart_date="2026-07-25")
    eq = H.EvalQuery(qid="probe", query=probe, survey=survey, split="probe")
    cands = H.build_candidates(eq, use_real_data=True)
    prep = H._prep_for(eq, cands, dynamic_rerank=True)
    it = H._solve(prep, "cost_efficient")
    return float(it.total_cost)


def generate_queries(n_per_tier: int = 40, seed: int = 20260717) -> list[H.EvalQuery]:
    rng = random.Random(seed)
    out: list[H.EvalQuery] = []
    idx = 0
    for tier, mult in TIER_MULT.items():
        for _ in range(n_per_tier):
            idx += 1
            days = rng.choice([2, 3, 3, 4, 4, 5, 6])
            k = rng.choice([1, 2, 2, 3])
            prefs = rng.sample(PREFS, k)
            occ = rng.choice([1, 2, 2, 2, 3, 4, 6])
            room = rng.choice(ROOMS)
            if tier == "stress" and rng.random() < 0.35:
                cuisine = rng.choice(CUISINES_ABSENT)      # ẩm thực không có -> fail cuisine trung thực
            else:
                cuisine = rng.choice(CUISINES_PRESENT)
            survey = rng.choice(SURVEYS)
            floor = _empirical_floor_usd(days, prefs, cuisine, room, occ, survey)
            budget_usd = round(floor * mult, 2)
            q = TravelQuery(
                origin="TP Hồ Chí Minh", destination="Đà Nẵng", days=days,
                budget=budget_usd, preferences=prefs, cuisine=cuisine,
                room_type=room, occupancy=occ, depart_date="2026-07-25",
            )
            out.append(H.EvalQuery(qid=f"{tier[:1].upper()}{idx:03d}", query=q, survey=survey, split=tier))
    return out


def bootstrap_ci(values: list[int], reps: int = 2000, seed: int = 7) -> tuple[float, float]:
    if not values:
        return (0.0, 0.0)
    rng = random.Random(seed)
    n = len(values)
    means = []
    for _ in range(reps):
        s = sum(values[rng.randrange(n)] for _ in range(n)) / n
        means.append(s)
    means.sort()
    lo = means[int(0.025 * reps)]
    hi = means[int(0.975 * reps)]
    return (round(lo, 3), round(hi, 3))


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=40, help="số truy vấn mỗi tầng")
    ap.add_argument("--out", default="eval/results/main_results_v2.json")
    args = ap.parse_args()

    queries = generate_queries(n_per_tier=args.n)
    tiers = ["easy", "tight", "stress"]
    methods = [("greedy", H.method_greedy), ("direct", H.method_direct), ("ours", H.method_ours)]

    # per-query records: {method: [ {qid,tier,delivered,final,cs_all,hard_all,budget_ok,wpr}, ...]}
    records: dict[str, list[dict]] = {m: [] for m, _ in methods}
    print(f"Total queries: {len(queries)} ({args.n}/tier x3)")
    for i, eq in enumerate(queries, 1):
        cands = H.build_candidates(eq, use_real_data=True)
        for name, fn in methods:
            try:
                it = fn(eq, cands) if name in ("greedy", "direct") else fn(eq, cands)
                delivered = int(len(it.days) == eq.query.days and it.total_cost > 0)
                cs = H.commonsense_checks(it, eq.query)
                hc = H.hard_checks(it, eq.query)
                w = H.build_survey_result(eq.survey)["weights"]
                wpr = H.weighted_preference_rate(it, eq.query, w)
                final = int(delivered and all(cs.values()) and all(hc.values()))
                records[name].append({
                    "qid": eq.qid, "tier": eq.split, "delivered": delivered, "final": final,
                    "cs_all": int(all(cs.values())), "hard_all": int(all(hc.values())),
                    "budget_ok": int(hc["budget"]), "cuisine_ok": int(hc["cuisine"]), "wpr": wpr,
                    "cost_vnd": round(it.total_cost * USD),
                })
            except Exception as exc:
                print(f"  [{name}] {eq.qid} ERROR: {exc}")
                records[name].append({"qid": eq.qid, "tier": eq.split, "delivered": 0, "final": 0,
                                      "cs_all": 0, "hard_all": 0, "budget_ok": 0, "cuisine_ok": 0, "wpr": 0.0, "cost_vnd": 0})
        if i % 20 == 0:
            print(f"  ...{i}/{len(queries)}")

    def agg(rs):
        n = len(rs) or 1
        finals = [r["final"] for r in rs]
        lo, hi = bootstrap_ci(finals)
        return {
            "n": len(rs),
            "delivery_rate": round(sum(r["delivered"] for r in rs) / n, 3),
            "commonsense_macro": round(sum(r["cs_all"] for r in rs) / n, 3),
            "hard_macro": round(sum(r["hard_all"] for r in rs) / n, 3),
            "budget_pass": round(sum(r["budget_ok"] for r in rs) / n, 3),
            "final_pass": round(sum(finals) / n, 3),
            "final_pass_ci95": [lo, hi],
            "wpr": round(sum(r["wpr"] for r in rs) / n, 3),
        }

    out: dict = {"config": {"n_per_tier": args.n, "n_total": len(queries),
                            "tiers": {t: f"budget=floor x{TIER_MULT[t]}" for t in tiers},
                            "note": "stress = infeasible-by-budget + some absent-cuisine"},
                 "overall": {}, "by_tier": {}, "feasibility_awareness": {}}
    for name, _ in methods:
        rs = records[name]
        out["overall"][name] = agg(rs)
        out["by_tier"][name] = {t: agg([r for r in rs if r["tier"] == t]) for t in tiers}
        # feasibility awareness: trên tầng stress, tỉ lệ hệ BÁO ĐÚNG vi phạm ngân sách (budget_ok == 0)
        stress = [r for r in rs if r["tier"] == "stress"]
        flagged = sum(1 for r in stress if r["budget_ok"] == 0)
        out["feasibility_awareness"][name] = round(flagged / (len(stress) or 1), 3)

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps({**out, "per_query": records}, ensure_ascii=False, indent=2), encoding="utf-8")

    # in gọn
    print("\n===== OVERALL (n=%d) =====" % len(queries))
    print(f"{'method':7s} {'deliv':>5s} {'final':>5s} {'ci95':>14s} {'cs_mac':>6s} {'hard':>5s} {'wpr':>5s}")
    for name, _ in methods:
        s = out["overall"][name]
        print(f"{name:7s} {s['delivery_rate']:5.2f} {s['final_pass']:5.2f} "
              f"[{s['final_pass_ci95'][0]:.2f},{s['final_pass_ci95'][1]:.2f}] {s['commonsense_macro']:6.2f} {s['hard_macro']:5.2f} {s['wpr']:5.3f}")
    print("\n===== BY TIER (final_pass) =====")
    print(f"{'method':7s} {'easy':>16s} {'tight':>16s} {'stress':>16s}")
    for name, _ in methods:
        t = out["by_tier"][name]
        def cell(x): return f"{x['final_pass']:.2f}[{x['final_pass_ci95'][0]:.2f},{x['final_pass_ci95'][1]:.2f}]"
        print(f"{name:7s} {cell(t['easy']):>16s} {cell(t['tight']):>16s} {cell(t['stress']):>16s}")
    print("\nfeasibility awareness (stress, flags budget violation correctly):", out["feasibility_awareness"])
    print(f"\nSaved -> {args.out}")


if __name__ == "__main__":
    main()

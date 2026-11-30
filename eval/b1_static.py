"""B1 — Static System Benchmark: Original PTS vs Improved PTS (dữ liệu GHÉP CẶP theo request ID).

Hai thí nghiệm trên CÙNG 120 request (3 tầng ngân sách × 40):

1. Controlled-Core  : hai hệ thống nhận cùng request ĐÃ cấu trúc hoá và cùng snapshot ứng viên đóng băng.
                      Khác nhau duy nhất ở phần lõi (trọng số động, 4 chiến lược, đấu cặp, mở rộng, tinh chỉnh).
                      -> đo hiệu quả của KIẾN TRÚC / cơ chế cá nhân hoá.
2. Native End-to-End: mỗi hệ thống chạy pipeline của chính nó từ CÂU CHỮ tự nhiên. PTS gốc dùng kho tĩnh
                      (tổng hợp), PTS cải tiến dùng kho dữ liệu thật. -> đo hiệu quả TỔNG THỂ khi triển khai.
                      Lưu ý: batch tắt LLM nên bước dịch câu dùng nhánh luật (fallback) cho CẢ HAI hệ thống.

Chỉ số cho từng request i (mục 2.5 của giao thức):
    D_i  Delivery            : trả về lịch trình hoàn chỉnh
    H_i  Hard constraint     : đạt TẤT CẢ ràng buộc cứng (tích các g_ij)
    C_i  Commonsense         : đạt TẤT CẢ kiểm tra hợp lý (tích các c_ik)
    P_i  Preference          : WPR ≥ τ (ngưỡng cố định TRƯỚC khi chạy; mặc định 0.65)
    F_i  Final pass          : H_i ∧ C_i ∧ P_i (và D_i)
Kèm ``F_noP`` = D ∧ H ∧ C (định nghĩa Final Pass của bài báo, để đối chiếu), thời gian chạy và quãng đường.

Mọi chỉ số được chấm so với request GỐC (ý định của người dùng) bằng cùng một bộ mã đánh giá và cùng trọng số.
Kết quả thô giữ nguyên request ID -> tính chênh lệch ghép cặp, McNemar (đạt/trượt) và Wilcoxon (liên tục).

Chạy:  python eval/b1_static.py            (thêm --no-osrm để chạy offline tất định)
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

import eval.harness as H  # noqa: E402  (import này tắt CLI / nguồn live, giữ OSRM)
import eval.harness_v2 as H2  # noqa: E402
from app.config import settings  # noqa: E402
from app.modules.translator import Translator  # noqa: E402
from app.schemas.travel import Itinerary  # noqa: E402
from eval.stats import (  # noqa: E402
    bootstrap_ci, mcnemar_exact, mean, paired_bootstrap_diff, wilcoxon_signed_rank, wilson_ci,
)

PREF_THRESHOLD = 0.65          # τ của P_i — cố định trước khi chạy
THRESHOLD_SWEEP = [0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90]
TIERS = ["easy", "tight", "stress"]
TIER_LABEL = {"easy": "comfortable", "tight": "tight", "stress": "very-tight"}
BINARY = ["delivered", "hard", "commonsense", "pref", "final", "final_noP"]
CONTINUOUS = ["wpr", "distance_km", "runtime_s", "cost_vnd"]


# ----------------------------------------------------------------------
# Hai hệ thống
# ----------------------------------------------------------------------
def method_original(eq: H.EvalQuery, cands) -> Itinerary:
    """PTS gốc (dựng lại theo mô tả của [1]): Translator -> Search -> Preference -> Re-rank -> Planner.

    Không có trọng số động từ onboarding, không sinh nhiều chiến lược, không đấu cặp / mở rộng / tinh chỉnh,
    không duyệt từng phần. Một lần re-rank + một lần giải theo sở thích.
    """
    prep = H._prep_for(eq, cands, dynamic_rerank=False)
    return H._solve(prep, "preference")


def method_improved(eq: H.EvalQuery, cands) -> Itinerary:
    return H.method_ours(eq, cands)


# ----------------------------------------------------------------------
# Câu chữ tự nhiên cho thí nghiệm Native
# ----------------------------------------------------------------------
def to_natural_language(eq: H.EvalQuery) -> str:
    q = eq.query
    million = q.budget * settings.usd_to_vnd / 1_000_000
    parts = [
        f"Lên kế hoạch du lịch {q.days} ngày từ {q.origin} đến {q.destination} cho {q.occupancy} người",
        "khởi hành ngày 25/7/2026",
        f"ngân sách {million:.3f} triệu",
    ]
    if q.preferences:
        parts.append("thích " + ", ".join(q.preferences))
    if q.cuisine:
        parts.append(f"ẩm thực {q.cuisine}")
    if q.room_type:
        parts.append(f"ở {q.room_type}")
    return ", ".join(parts) + "."


def translate(eq: H.EvalQuery) -> tuple[H.EvalQuery, dict[str, bool]]:
    """Dịch câu chữ -> request có cấu trúc (nhánh luật). Trả kèm độ trung thực theo từng trường."""
    intended = eq.query
    parsed = Translator().parse(to_natural_language(eq))
    fidelity = {
        "route": parsed.origin == intended.origin and parsed.destination == intended.destination,
        "days": parsed.days == intended.days,
        "budget": abs(parsed.budget - intended.budget) <= 0.05,
        "occupancy": parsed.occupancy == intended.occupancy,
        "preferences": sorted(parsed.preferences) == sorted(intended.preferences),
        "cuisine": (parsed.cuisine or "").lower() == (intended.cuisine or "").lower(),
        "room_type": (parsed.room_type or "").lower() == (intended.room_type or "").lower(),
        "depart_date": parsed.depart_date == intended.depart_date,
    }
    return H.EvalQuery(qid=eq.qid, query=parsed, survey=eq.survey, split=eq.split), fidelity


# ----------------------------------------------------------------------
# Chấm một kế hoạch so với request GỐC
# ----------------------------------------------------------------------
def score(it: Itinerary | None, eq: H.EvalQuery, runtime_s: float, threshold: float) -> dict:
    q = eq.query
    weights = H.build_survey_result(eq.survey)["weights"]   # cùng trọng số đánh giá cho cả hai hệ thống
    if it is None:
        return {"delivered": 0, "hard": 0, "commonsense": 0, "pref": 0, "final": 0, "final_noP": 0,
                "wpr": 0.0, "distance_km": 0.0, "runtime_s": round(runtime_s, 4), "cost_vnd": 0,
                "hard_detail": {}, "commonsense_detail": {}}
    delivered = int(len(it.days) == q.days and it.total_cost > 0)
    hc = H.hard_checks(it, q)
    cs = H.commonsense_checks(it, q)
    wpr = H.weighted_preference_rate(it, q, weights)
    hard, common, pref = int(all(hc.values())), int(all(cs.values())), int(wpr >= threshold)
    return {
        "delivered": delivered, "hard": hard, "commonsense": common, "pref": pref,
        "final": int(delivered and hard and common and pref),
        "final_noP": int(delivered and hard and common),
        "wpr": wpr, "distance_km": round(it.total_travel_distance_km, 2),
        "runtime_s": round(runtime_s, 4), "cost_vnd": round(it.total_cost * settings.usd_to_vnd),
        "hard_detail": hc, "commonsense_detail": cs,
    }


def run_one(method, eq_run: H.EvalQuery, cands, eq_truth: H.EvalQuery, threshold: float) -> dict:
    started = time.perf_counter()
    try:
        it = method(eq_run, cands)
    except Exception as exc:  # không được làm hỏng cả batch; ghi nhận là không giao được kế hoạch
        print(f"   {eq_truth.qid} ERROR {type(exc).__name__}: {exc}")
        it = None
    return score(it, eq_truth, time.perf_counter() - started, threshold)


# ----------------------------------------------------------------------
# Tổng hợp + kiểm định ghép cặp
# ----------------------------------------------------------------------
def aggregate(rows: list[dict]) -> dict:
    n = len(rows)
    out: dict = {"n": n}
    for key in BINARY:
        values = [r[key] for r in rows]
        k = sum(values)
        out[key] = {
            "rate": round(k / n, 4) if n else 0.0, "passed": k,
            "wilson_ci95": wilson_ci(k, n), "bootstrap_ci95": bootstrap_ci(values),
        }
    for key in CONTINUOUS:
        out[key] = {"mean": round(mean([r[key] for r in rows]), 4)}
    return out


def paired_tests(orig: list[dict], impr: list[dict]) -> dict:
    assert [r["qid"] for r in orig] == [r["qid"] for r in impr], "Request ID phải khớp để ghép cặp."
    out: dict = {"n_pairs": len(orig)}
    for key in BINARY:
        a, b = [r[key] for r in orig], [r[key] for r in impr]
        test = mcnemar_exact(a, b)
        test["rate_diff_improved_minus_original"] = round(mean(b) - mean(a), 4)
        out[key] = test
    for key in CONTINUOUS:
        a, b = [r[key] for r in orig], [r[key] for r in impr]
        test = wilcoxon_signed_rank(a, b)
        test.update(paired_bootstrap_diff(a, b))
        out[key] = test
    return out


def summarize_mode(records: dict[str, list[dict]]) -> dict:
    orig, impr = records["original"], records["improved"]
    summary: dict = {"overall": {}, "by_tier": {}, "paired_tests": {"overall": paired_tests(orig, impr), "by_tier": {}}}
    for name, rows in records.items():
        summary["overall"][name] = aggregate(rows)
        summary["by_tier"][name] = {t: aggregate([r for r in rows if r["tier"] == t]) for t in TIERS}
    for t in TIERS:
        summary["paired_tests"]["by_tier"][t] = paired_tests(
            [r for r in orig if r["tier"] == t], [r for r in impr if r["tier"] == t]
        )
    return summary


def threshold_sensitivity(records: dict[str, list[dict]]) -> list[dict]:
    """Final Pass theo từng ngưỡng τ — để thấy kết luận không phụ thuộc vào việc chọn τ."""
    rows = []
    for tau in THRESHOLD_SWEEP:
        entry = {"tau": tau}
        finals = {}
        for name, recs in records.items():
            finals[name] = [int(r["final_noP"] and r["wpr"] >= tau) for r in recs]
            entry[f"final_{name}"] = round(mean(finals[name]), 4)
        entry["mcnemar_p"] = mcnemar_exact(finals["original"], finals["improved"])["p_value"]
        rows.append(entry)
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=40, help="số request mỗi tầng")
    ap.add_argument("--threshold", type=float, default=PREF_THRESHOLD)
    ap.add_argument("--no-osrm", action="store_true", help="tắt OSRM (ước lượng quãng đường, tất định, không cần mạng)")
    ap.add_argument("--out", default="eval/results/b1_static.json")
    ap.add_argument("--raw", default="eval/results/b1_static_raw.csv")
    args = ap.parse_args()
    if args.no_osrm:
        settings.use_osrm = False

    print(f"Sinh {args.n} request mỗi tầng (ngân sách neo theo sàn chi phí thực nghiệm)...")
    queries = H2.generate_queries(n_per_tier=args.n)
    print(f"Tổng: {len(queries)} request | OSRM: {'bật' if settings.use_osrm else 'tắt'} | τ(P) = {args.threshold}")

    records: dict[str, dict[str, list[dict]]] = {
        "controlled": {"original": [], "improved": []},
        "native": {"original": [], "improved": []},
    }
    fidelity_rows: list[dict[str, bool]] = []
    for i, eq in enumerate(queries, start=1):
        base = {"qid": eq.qid, "tier": eq.split}
        # ----- Controlled-Core: cùng request cấu trúc + cùng snapshot ứng viên -----
        cands = H.build_candidates(eq, use_real_data=True)
        records["controlled"]["original"].append({**base, **run_one(method_original, eq, cands, eq, args.threshold)})
        records["controlled"]["improved"].append({**base, **run_one(method_improved, eq, cands, eq, args.threshold)})
        # ----- Native End-to-End: câu chữ -> pipeline riêng của mỗi hệ thống -----
        parsed_eq, fidelity = translate(eq)
        fidelity_rows.append(fidelity)
        cands_static = H.build_candidates(parsed_eq, use_real_data=False)   # kho tĩnh của PTS gốc
        cands_real = H.build_candidates(parsed_eq, use_real_data=True)      # kho dữ liệu thật của PTS cải tiến
        records["native"]["original"].append({**base, **run_one(method_original, parsed_eq, cands_static, eq, args.threshold)})
        records["native"]["improved"].append({**base, **run_one(method_improved, parsed_eq, cands_real, eq, args.threshold)})
        if i % 20 == 0:
            print(f"  {i}/{len(queries)} request")

    out = {
        "config": {
            "n_per_tier": args.n, "n_total": len(queries),
            "tiers": {TIER_LABEL[t]: f"budget = floor x{H2.TIER_MULT[t]}" for t in TIERS},
            "pref_threshold_tau": args.threshold,
            "routing": "OSRM (đường bộ thật)" if settings.use_osrm else "ước lượng (OSRM tắt)",
            "llm": "tắt trong batch (trọng tài và translator chạy nhánh tất định)",
            "original_pts": "re-implementation: không trọng số động, 1 chiến lược, không đấu cặp/mở rộng/tinh chỉnh",
            "evaluator": "cùng mã đánh giá và cùng trọng số cho cả hai hệ thống; chấm so với request gốc",
        },
        "translation_fidelity": {
            field: round(mean([int(r[field]) for r in fidelity_rows]), 4) for field in fidelity_rows[0]
        },
        "controlled": summarize_mode(records["controlled"]),
        "native": summarize_mode(records["native"]),
        "threshold_sensitivity": {mode: threshold_sensitivity(records[mode]) for mode in records},
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    # ----- Kết quả thô theo request ID (để tái tính paired differences / kiểm định) -----
    fields = ["qid", "tier", "mode", "system"] + BINARY + CONTINUOUS + ["failed_hard", "failed_commonsense"]
    with open(args.raw, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for mode, systems in records.items():
            for system, rows in systems.items():
                for r in rows:
                    writer.writerow({
                        **{k: r[k] for k in ["qid", "tier"] + BINARY + CONTINUOUS},
                        "mode": mode, "system": system,
                        "failed_hard": "|".join(k for k, v in r["hard_detail"].items() if not v),
                        "failed_commonsense": "|".join(k for k, v in r["commonsense_detail"].items() if not v),
                    })

    for mode in ("controlled", "native"):
        s = out[mode]
        print(f"\n===== {mode.upper()} =====")
        print(f"{'system':9s} {'D':>5s} {'H':>5s} {'C':>5s} {'P':>5s} {'F':>5s} {'F_noP':>6s} {'WPR':>6s} {'km':>6s} {'s/req':>6s}")
        for name in ("original", "improved"):
            a = s["overall"][name]
            print(f"{name:9s} {a['delivered']['rate']:5.2f} {a['hard']['rate']:5.2f} {a['commonsense']['rate']:5.2f} "
                  f"{a['pref']['rate']:5.2f} {a['final']['rate']:5.2f} {a['final_noP']['rate']:6.2f} "
                  f"{a['wpr']['mean']:6.3f} {a['distance_km']['mean']:6.1f} {a['runtime_s']['mean']:6.2f}")
        t = s["paired_tests"]["overall"]
        print(f"McNemar F: n01={t['final']['n01_a_fail_b_pass']} n10={t['final']['n10_a_pass_b_fail']} p={t['final']['p_value']}"
              f" | F_noP p={t['final_noP']['p_value']} | Wilcoxon WPR p={t['wpr']['p_value']} km p={t['distance_km']['p_value']}")
    print(f"\nĐộ trung thực bước dịch câu (nhánh luật): {out['translation_fidelity']}")
    print(f"Saved -> {args.out}\nRaw   -> {args.raw}")


if __name__ == "__main__":
    main()

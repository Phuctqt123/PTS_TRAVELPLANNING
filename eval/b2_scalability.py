"""B2 — Candidate Scalability: điều chỉnh K cố định (top-K sau re-rank) và Adaptive-K.

Đơn vị đánh giá: Request × Cấu hình (K).  Hệ thống: PTS cải tiến, chỉ thay K.

Bối cảnh: CP-SAT chỉ nhận top-K điểm tham quan sau bước re-rank, nên kích thước bài toán của solver bị chặn
bởi K chứ không tăng theo mật độ dịch vụ của thành phố. K quá nhỏ có thể cắt mất ứng viên cần thiết; K quá
lớn làm bài toán lớn hơn. Benchmark trả lời: pass rate thay đổi thế nào theo K, và CP-SAT có hội tụ không.

Ba phần:
  A. Kho THẬT (Đà Nẵng, N = 50 điểm tham quan)       : K ∈ {10, 20, 30, 50} + Adaptive-K, trên 120 request.
  B. Kho PHÓNG TO (nhân bản + nhiễu, N = 1000)       : K ∈ {30, 100, 300, 1000} + Adaptive-K, trên tập con.
  C. Sức chịu của CP-SAT                              : kho N = số biến n ∈ {30 … 10000} (K = N), đo trạng thái +
                                                        thời gian giải và thời gian re-rank.

Chỉ số:
  pass rate          : D ∧ H ∧ C (Final Pass theo định nghĩa của bài báo)
  candidate coverage : |top-K ∩ S_ref| / |S_ref|, với S_ref = các điểm tham quan của kế hoạch khi K = N
  solver time        : thời gian giải mỗi lần gọi CP-SAT (trung bình / p95 / tối đa) + thời gian re-rank
  timeout            : tỉ lệ lần gọi CP-SAT không chứng minh được tối ưu trong giới hạn thời gian
  rescue rate        : trong các request TRƯỢT ở K = 30, tỉ lệ ĐẠT khi dùng cấu hình khác

Kho phóng to là dữ liệu tổng hợp CHỈ để đo tốc độ / độ ổn định của solver, không để đánh giá chất lượng kế hoạch.
OSRM được tắt trong benchmark này (toạ độ nhân bản không có đường đi thật; kết quả tất định).

Chạy:  python eval/b2_scalability.py
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

import eval.harness as H  # noqa: E402
import eval.harness_v2 as H2  # noqa: E402
import app.solver.planner_solver as PS  # noqa: E402
from app.config import settings  # noqa: E402
from app.modules.reranker import Reranker  # noqa: E402
from app.schemas.travel import PreferenceProfile  # noqa: E402
from eval.stats import mean, wilson_ci  # noqa: E402

settings.use_osrm = False   # tất định; toạ độ nhân bản không có lộ trình thật

REAL_KS = [10, 20, 30, 50]
SCALED_KS = [30, 100, 300, 1000]
ADAPTIVE_LADDER = [30, 100, 300, 1000]
STRESS_SIZES = [30, 100, 300, 1000, 3000, 10000]
TIERS = ["easy", "tight", "stress"]


# ----------------------------------------------------------------------
# Kho phóng to: nhân bản điểm tham quan thật + nhiễu (giữ phân bố giá / rating / tag / vị trí)
# ----------------------------------------------------------------------
def scale_pool(real: pd.DataFrame, n_total: int, seed: int = 42) -> pd.DataFrame:
    if n_total <= len(real):
        return real.copy().reset_index(drop=True)
    rng = np.random.default_rng(seed)
    extra = n_total - len(real)
    clones = real.sample(extra, replace=True, random_state=seed).reset_index(drop=True).copy()
    clones["attraction_id"] = np.arange(10_000, 10_000 + extra)
    clones["name"] = [f"{name} (bản sao {i + 1})" for i, name in enumerate(clones["name"])]
    clones["price"] = (clones["price"].astype(float) * rng.uniform(0.7, 1.3, extra)).round(2)
    clones["rating"] = (clones["rating"].astype(float) + rng.normal(0.0, 0.15, extra)).clip(3.5, 5.0).round(1)
    clones["lat"] = clones["lat"].astype(float) + rng.normal(0.0, 0.01, extra)
    clones["lon"] = clones["lon"].astype(float) + rng.normal(0.0, 0.01, extra)
    return pd.concat([real, clones], ignore_index=True)


# ----------------------------------------------------------------------
# Chạy một cấu hình (request, K)
# ----------------------------------------------------------------------
def ranked_ids(eq: H.EvalQuery, attractions: pd.DataFrame) -> tuple[list[int], float]:
    """Thứ tự re-rank trên TOÀN BỘ pool (top-K là tiền tố của danh sách này) + thời gian re-rank."""
    profile = PreferenceProfile(user_id=0, likes=list(eq.query.preferences), dislikes=list(eq.query.dislikes), summary="")
    weights = H.build_survey_result(eq.survey)["weights"]
    started = time.perf_counter()
    ranked = Reranker().rank_attractions(attractions, profile, top_k=len(attractions), weights=weights)
    return [int(i) for i in ranked["attraction_id"]], time.perf_counter() - started


def run_config(eq: H.EvalQuery, cands: dict[str, pd.DataFrame], k: int) -> dict:
    previous = settings.default_top_k
    settings.default_top_k = int(k)
    PS.SOLVE_TRACE = []
    started = time.perf_counter()
    try:
        it = H.method_ours(eq, cands)
    except Exception as exc:
        print(f"   {eq.qid} K={k} ERROR {type(exc).__name__}: {exc}")
        it = None
    runtime = time.perf_counter() - started
    trace, PS.SOLVE_TRACE = PS.SOLVE_TRACE or [], None
    settings.default_top_k = previous

    solved = [t for t in trace if t.get("path") == "cpsat"]     # các lần CP-SAT trả về nghiệm
    row = {
        "qid": eq.qid, "tier": eq.split, "k": int(k), "runtime_s": round(runtime, 4),
        "cpsat_calls": len(solved),
        "cpsat_time_mean_s": round(mean([t["wall_time_s"] for t in solved]), 5),
        "cpsat_time_max_s": round(max([t["wall_time_s"] for t in solved], default=0.0), 5),
        "cpsat_optimal": sum(1 for t in solved if t.get("status") == "OPTIMAL"),
        "cpsat_timeouts": sum(1 for t in trace if t.get("timeout")),
        "greedy_fallbacks": sum(1 for t in trace if t.get("path") == "greedy_fallback"),
        "solver_errors": sum(1 for t in trace if t.get("status") == "ERROR"),
        "_cpsat_times": [t["wall_time_s"] for t in solved],
    }
    if it is None:
        row.update({"delivered": 0, "hard": 0, "commonsense": 0, "budget_ok": 0, "passed": 0, "wpr": 0.0, "attraction_ids": []})
        return row
    hc, cs = H.hard_checks(it, eq.query), H.commonsense_checks(it, eq.query)
    delivered = int(len(it.days) == eq.query.days and it.total_cost > 0)
    row.update({
        "delivered": delivered, "hard": int(all(hc.values())), "commonsense": int(all(cs.values())),
        "budget_ok": int(hc["budget"]),
        "passed": int(delivered and all(hc.values()) and all(cs.values())),
        "wpr": H.weighted_preference_rate(it, eq.query, H.build_survey_result(eq.survey)["weights"]),
        "attraction_ids": sorted({a.attraction_id for d in it.days for a in d.attractions}),
    })
    return row


def run_adaptive(eq: H.EvalQuery, cands: dict[str, pd.DataFrame], n_pool: int, cache: dict[int, dict]) -> dict:
    """Adaptive-K: bắt đầu K nhỏ; kế hoạch trượt thì tăng K lên nấc kế tiếp và giải lại."""
    ladder = sorted({min(k, n_pool) for k in ADAPTIVE_LADDER})
    total_runtime, row = 0.0, {}
    for k in ladder:
        row = cache[k] if k in cache else run_config(eq, cands, k)
        cache.setdefault(k, row)
        total_runtime += row["runtime_s"]       # Adaptive-K trả giá bằng tổng thời gian của mọi nấc đã thử
        if row["passed"]:
            break
    out = dict(row)
    out.update({"k": "adaptive", "k_used": row["k"], "escalations": ladder.index(row["k"]),
                "runtime_s": round(total_runtime, 4)})
    return out


def run_pool(queries: list[H.EvalQuery], ks: list[int], n_pool: int | None, label: str) -> tuple[dict, list[dict]]:
    """Chạy mọi request × mọi K trên một kho (n_pool=None -> kho thật)."""
    rows: list[dict] = []
    per_request: dict[str, dict] = {}
    rerank_times: list[float] = []
    pool_sizes: list[int] = []
    for i, eq in enumerate(queries, start=1):
        cands = H.build_candidates(eq, use_real_data=True)
        if n_pool is not None:
            cands = dict(cands)
            cands["attractions"] = scale_pool(cands["attractions"], n_pool)
        n = len(cands["attractions"])
        pool_sizes.append(n)
        order, rerank_s = ranked_ids(eq, cands["attractions"])
        rerank_times.append(rerank_s)
        cache: dict[int, dict] = {}
        for k in sorted({min(k, n) for k in ks} | {n}):
            cache[k] = run_config(eq, cands, k)
        reference = set(cache[n]["attraction_ids"])      # S_ref: kế hoạch khi dùng toàn bộ pool
        for k, row in cache.items():
            row["coverage"] = round(len(set(order[:k]) & reference) / len(reference), 4) if reference else 1.0
            row["pool_size"] = n
        adaptive = run_adaptive(eq, cands, n, cache)
        adaptive["coverage"] = cache[adaptive["k_used"]]["coverage"]
        adaptive["pool_size"] = n
        # K danh nghĩa lớn hơn kích thước pool của request thì dùng toàn bộ pool (K hiệu dụng = n).
        nominal = {k: {**cache[min(k, n)], "k": k, "k_effective": min(k, n)} for k in ks}
        per_request[eq.qid] = {**nominal, "adaptive": adaptive}
        rows.extend([{**r, "pool": label} for r in nominal.values()])
        rows.append({**adaptive, "pool": label})
        if i % 20 == 0:
            print(f"  [{label}] {i}/{len(queries)} request")

    summary: dict = {
        "n_requests": len(queries), "pool_size_mean": round(mean(pool_sizes), 1),
        "rerank_time_mean_s": round(mean(rerank_times), 4), "by_k": {},
    }
    base_k = 30
    failed_at_base = [qid for qid, rs in per_request.items() if base_k in rs and not rs[base_k]["passed"]]
    for cfg in [*ks, "adaptive"]:
        sel = [rs[cfg] for rs in per_request.values() if cfg in rs]
        if not sel:
            continue
        times = [t for r in sel for t in r["_cpsat_times"]]
        calls = sum(r["cpsat_calls"] for r in sel)
        passed = sum(r["passed"] for r in sel)
        entry = {
            "n": len(sel),
            "pass_rate": round(passed / len(sel), 4), "pass_wilson_ci95": wilson_ci(passed, len(sel)),
            "hard_rate": round(mean([r["hard"] for r in sel]), 4),
            "budget_pass_rate": round(mean([r["budget_ok"] for r in sel]), 4),
            "wpr": round(mean([r["wpr"] for r in sel]), 4),
            "candidate_coverage": round(mean([r["coverage"] for r in sel]), 4),
            "cpsat_calls": calls,
            "cpsat_time_mean_s": round(mean(times), 5),
            "cpsat_time_p95_s": round(float(np.percentile(times, 95)), 5) if times else 0.0,
            "cpsat_time_max_s": round(max(times, default=0.0), 5),
            "cpsat_optimal_rate": round(sum(r["cpsat_optimal"] for r in sel) / calls, 4) if calls else 0.0,
            "timeout_rate": round(sum(r["cpsat_timeouts"] for r in sel) / calls, 4) if calls else 0.0,
            "greedy_fallbacks": sum(r["greedy_fallbacks"] for r in sel),
            "solver_errors": sum(r["solver_errors"] for r in sel),
            "runtime_mean_s": round(mean([r["runtime_s"] for r in sel]), 4),
            "by_tier_pass_rate": {t: round(mean([r["passed"] for r in sel if r["tier"] == t]), 4) for t in TIERS
                                  if any(r["tier"] == t for r in sel)},
        }
        if failed_at_base:
            rescued = sum(1 for qid in failed_at_base if per_request[qid].get(cfg, {}).get("passed"))
            entry["rescue_rate_vs_k30"] = round(rescued / len(failed_at_base), 4)
            entry["rescued"] = rescued
        if cfg == "adaptive":
            entry["k_used_distribution"] = {
                str(k): sum(1 for r in sel if r["k_used"] == k) for k in sorted({r["k_used"] for r in sel})
            }
            entry["escalations_mean"] = round(mean([r["escalations"] for r in sel]), 3)
        summary["by_k"][str(cfg)] = entry
    summary["failed_at_k30"] = len(failed_at_base)
    return summary, rows


# ----------------------------------------------------------------------
# Phần C: sức chịu của CP-SAT theo số biến
# ----------------------------------------------------------------------
def solver_stress(queries: list[H.EvalQuery], sizes: list[int]) -> list[dict]:
    """Mỗi cỡ n: phóng kho lên N = n điểm tham quan rồi đưa TOÀN BỘ vào CP-SAT (K = N = n).

    -> ``rerank_time`` là chi phí re-rank theo kích thước kho, ``solve_time`` là chi phí CP-SAT theo số biến.
    """
    out = []
    for n in sizes:
        records: list[dict] = []
        for eq in queries:
            cands = dict(H.build_candidates(eq, use_real_data=True))
            pool = scale_pool(cands["attractions"], n).head(n)
            profile = PreferenceProfile(user_id=0, likes=list(eq.query.preferences), dislikes=list(eq.query.dislikes), summary="")
            weights = H.build_survey_result(eq.survey)["weights"]
            started = time.perf_counter()
            cands["attractions"] = Reranker().rank_attractions(pool, profile, top_k=n, weights=weights)
            rerank_s = time.perf_counter() - started
            for strategy in ("preference", "cost_efficient"):
                solver = PS.PlannerSolver()
                solver.solve(eq.query, profile, cands, strategy=strategy, weights=weights)
                info = dict(solver.last_solver_info)
                info["rerank_s"] = rerank_s
                records.append(info)
        times = [r["wall_time_s"] for r in records if r.get("path") in ("cpsat", "greedy_fallback") and r.get("status") != "ERROR"]
        statuses: dict[str, int] = {}
        for r in records:
            statuses[str(r.get("status"))] = statuses.get(str(r.get("status")), 0) + 1
        out.append({
            "n_vars": n, "solves": len(records), "status_counts": statuses,
            "optimal_rate": round(statuses.get("OPTIMAL", 0) / len(records), 4),
            # Hội tụ = solver KẾT LUẬN được trong giới hạn thời gian: tìm ra nghiệm tối ưu, hoặc chứng minh vô nghiệm
            # (ngân sách còn lại không đủ cho số điểm tối thiểu -> hệ thống chuyển sang lấp bằng điểm rẻ nhất).
            "converged_rate": round((statuses.get("OPTIMAL", 0) + statuses.get("INFEASIBLE", 0)) / len(records), 4),
            "timeout_rate": round(sum(1 for r in records if r.get("timeout")) / len(records), 4),
            "solve_time_mean_s": round(mean(times), 5),
            "solve_time_p95_s": round(float(np.percentile(times, 95)), 5) if times else 0.0,
            "solve_time_max_s": round(max(times, default=0.0), 5),
            "rerank_time_mean_s": round(mean([r["rerank_s"] for r in records]), 4),
            "time_limit_s": settings.cpsat_time_limit_s,
        })
        print(f"  [stress] n={n}: converged={out[-1]['converged_rate']:.2f} optimal={out[-1]['optimal_rate']:.2f} mean={out[-1]['solve_time_mean_s']:.4f}s "
              f"max={out[-1]['solve_time_max_s']:.4f}s rerank={out[-1]['rerank_time_mean_s']:.3f}s")
    return out


def subset(queries: list[H.EvalQuery], per_tier: int) -> list[H.EvalQuery]:
    picked: list[H.EvalQuery] = []
    for tier in TIERS:
        picked.extend([q for q in queries if q.split == tier][:per_tier])
    return picked


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=40, help="số request mỗi tầng (kho thật)")
    ap.add_argument("--scaled-per-tier", type=int, default=10, help="số request mỗi tầng cho kho phóng to")
    ap.add_argument("--scaled-pool", type=int, default=1000)
    ap.add_argument("--stress-per-tier", type=int, default=4)
    ap.add_argument("--out", default="eval/results/b2_scalability.json")
    ap.add_argument("--raw", default="eval/results/b2_scalability_raw.csv")
    args = ap.parse_args()

    queries = H2.generate_queries(n_per_tier=args.n)
    print(f"A. Kho thật: {len(queries)} request × K ∈ {REAL_KS} + adaptive")
    real_summary, real_rows = run_pool(queries, REAL_KS, None, "real")

    scaled_queries = subset(queries, args.scaled_per_tier)
    print(f"B. Kho phóng to N={args.scaled_pool}: {len(scaled_queries)} request × K ∈ {SCALED_KS} + adaptive")
    scaled_summary, scaled_rows = run_pool(scaled_queries, SCALED_KS, args.scaled_pool, f"scaled_{args.scaled_pool}")

    stress_queries = subset(queries, args.stress_per_tier)
    print(f"C. Sức chịu CP-SAT: {len(stress_queries)} request × 2 chiến lược × n ∈ {STRESS_SIZES}")
    stress = solver_stress(stress_queries, STRESS_SIZES)

    out = {
        "config": {
            "system": "Improved PTS, chỉ thay K (top-K sau re-rank)",
            "routing": "ước lượng (OSRM tắt)", "cpsat_time_limit_s": settings.cpsat_time_limit_s,
            "adaptive_ladder": ADAPTIVE_LADDER, "pass": "D ∧ H ∧ C",
            "scaled_pool_note": "kho nhân bản + nhiễu, chỉ để đo tốc độ / độ ổn định solver",
        },
        "real_pool": real_summary,
        "scaled_pool": scaled_summary,
        "solver_stress": stress,
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    fields = ["pool", "qid", "tier", "k", "k_effective", "k_used", "pool_size", "passed", "hard", "commonsense", "budget_ok", "wpr",
              "coverage", "cpsat_calls", "cpsat_time_mean_s", "cpsat_time_max_s", "cpsat_optimal", "cpsat_timeouts",
              "greedy_fallbacks", "solver_errors", "escalations", "runtime_s"]
    with open(args.raw, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(real_rows + scaled_rows)

    for label, summary in (("KHO THẬT", real_summary), (f"KHO PHÓNG TO (N={args.scaled_pool})", scaled_summary)):
        print(f"\n===== {label}: {summary['n_requests']} request, trượt ở K=30: {summary['failed_at_k30']} =====")
        print(f"{'K':>9s} {'pass':>6s} {'cover':>6s} {'cpsat_ms':>9s} {'p95_ms':>8s} {'optimal':>8s} {'timeout':>8s} {'rescue':>7s} {'s/req':>6s}")
        for k, e in summary["by_k"].items():
            print(f"{k:>9s} {e['pass_rate']:6.3f} {e['candidate_coverage']:6.3f} {e['cpsat_time_mean_s'] * 1000:9.2f} "
                  f"{e['cpsat_time_p95_s'] * 1000:8.2f} {e['cpsat_optimal_rate']:8.3f} {e['timeout_rate']:8.3f} "
                  f"{e.get('rescue_rate_vs_k30', 0.0):7.3f} {e['runtime_mean_s']:6.2f}")
    print(f"\nSaved -> {args.out}\nRaw   -> {args.raw}")


if __name__ == "__main__":
    main()

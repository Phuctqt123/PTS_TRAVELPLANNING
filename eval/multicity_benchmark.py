"""Đánh giá đa thành phố: chạy lại đúng giao thức 120 yêu cầu của bài báo (harness_v2) cho một thành phố bất kỳ.

Khác harness_v2 ở ba điểm, đều là tham số:
  --city / --depart   : thành phố đến và ngày đi (chuyến bay lấy từ --snapshot, ngày về = ngày đi + số ngày)
  --data-dir          : thư mục CSV ứng viên (để so dữ liệu cũ / mới)
  --snapshot          : file snapshot chuyến bay (định dạng eval/flights_snapshot.json)
Cùng seed nên cùng chuỗi yêu cầu (số ngày, số người, sở thích, món ăn, loại phòng, khảo sát), chỉ khác điểm đến.
OSRM tắt (quãng đường ước lượng, tất định), LLM tắt — như các lượt đánh giá B1/B2/B3.

Chạy:  .venv/Scripts/python.exe eval/multicity_benchmark.py --city "Hà Nội" --depart 2026-12-05 \
           --snapshot eval/flights_snapshot_hanoi.json --tag hanoi_new
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

import eval.harness as H  # noqa: E402
import eval.harness_v2 as V  # noqa: E402
from app.config import settings  # noqa: E402
from app.modules.search import SearchEngine  # noqa: E402
from app.schemas.travel import TravelQuery  # noqa: E402

ORIGIN = "TP Hồ Chí Minh"
USD = settings.usd_to_vnd


class Bench:
    def __init__(self, city: str, depart: str, snapshot: Path) -> None:
        self.city, self.depart = city, depart
        self.routes = json.loads(snapshot.read_text(encoding="utf-8"))["routes"]

    def flights(self, origin: str, dest: str, day: str):
        import pandas as pd
        rows = self.routes.get(f"{origin}__{dest}__{day}", [])
        return pd.DataFrame(rows, columns=H._FLIGHT_COLS).sort_values("price").reset_index(drop=True)

    def return_day(self, days: int) -> str:
        return (datetime.date.fromisoformat(self.depart) + datetime.timedelta(days=max(days, 1))).isoformat()

    def candidates(self, eq) -> dict:
        q, se = eq.query, SearchEngine()
        return {"flights": self.flights(ORIGIN, self.city, self.depart),
                "return_flights": self.flights(self.city, ORIGIN, self.return_day(q.days)),
                "hotels": se.hotels(q), "restaurants": se.restaurants(q), "attractions": se.attractions(q)}

    def query(self, **kw) -> TravelQuery:
        return TravelQuery(origin=ORIGIN, destination=self.city, depart_date=self.depart, **kw)

    def floor_usd(self, days, prefs, cuisine, room, occ, survey) -> float:
        eq = H.EvalQuery(qid="probe", query=self.query(days=days, budget=4000.0, preferences=prefs, cuisine=cuisine,
                                                        room_type=room, occupancy=occ), survey=survey, split="probe")
        prep = H._prep_for(eq, self.candidates(eq), dynamic_rerank=True)
        return float(H._solve(prep, "cost_efficient").total_cost)

    def generate(self, n_per_tier: int, seed: int = 20260717) -> list:
        """Giống hệt V.generate_queries (cùng chuỗi ngẫu nhiên), chỉ đổi điểm đến / ngày / nguồn ứng viên."""
        rng, out, idx = random.Random(seed), [], 0
        for tier, mult in V.TIER_MULT.items():
            for _ in range(n_per_tier):
                idx += 1
                days = rng.choice([2, 3, 3, 4, 4, 5, 6])
                prefs = rng.sample(V.PREFS, rng.choice([1, 2, 2, 3]))
                occ = rng.choice([1, 2, 2, 2, 3, 4, 6])
                room = rng.choice(V.ROOMS)
                absent = tier == "stress" and rng.random() < 0.35
                cuisine = rng.choice(V.CUISINES_ABSENT) if absent else rng.choice(V.CUISINES_PRESENT)
                survey = rng.choice(V.SURVEYS)
                budget = round(self.floor_usd(days, prefs, cuisine, room, occ, survey) * mult, 2)
                q = self.query(days=days, budget=budget, preferences=prefs, cuisine=cuisine, room_type=room, occupancy=occ)
                out.append(H.EvalQuery(qid=f"{tier[:1].upper()}{idx:03d}", query=q, survey=survey, split=tier))
        return out


def summarize(recs: list[dict]) -> dict:
    def block(rs):
        fin = [r["final"] for r in rs]
        fails = collections.Counter(k for r in rs for k in r["fail_hard"] + r["fail_cs"])
        return {"n": len(rs), "final": round(sum(fin) / max(len(rs), 1), 3), "ci95": V.bootstrap_ci(fin),
                "delivery": round(sum(r["delivered"] for r in rs) / max(len(rs), 1), 3),
                "hard": round(sum(r["hard_all"] for r in rs) / max(len(rs), 1), 3),
                "wpr": round(sum(r["wpr"] for r in rs) / max(len(rs), 1), 3),
                "km": round(sum(r["km"] for r in rs) / max(len(rs), 1), 1),
                "fail_counts": dict(fails.most_common())}
    out = {"overall": block(recs)}
    for t in V.TIER_MULT:
        out[t] = block([r for r in recs if r["tier"] == t])
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", required=True)
    ap.add_argument("--depart", required=True)
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--data-dir", default="data/generated")
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--sample", default="T045", help="qid của yêu cầu dùng làm kế hoạch mẫu")
    args = ap.parse_args()

    settings.generated_dir = (ROOT / args.data_dir).resolve()
    settings.use_osrm = False
    b = Bench(args.city, args.depart, ROOT / args.snapshot)
    t0 = time.time()
    queries = b.generate(args.n)
    print(f"[{args.tag}] {len(queries)} yêu cầu, sinh xong sau {time.time() - t0:.0f}s", flush=True)

    methods = [("greedy", H.method_greedy), ("direct", H.method_direct), ("ours", H.method_ours)]
    records = {m: [] for m, _ in methods}
    sample = None
    for i, eq in enumerate(queries, 1):
        cands = b.candidates(eq)
        sizes = {k: len(v) for k, v in cands.items()}
        for name, fn in methods:
            try:
                it = fn(eq, cands)
                cs, hc = H.commonsense_checks(it, eq.query), H.hard_checks(it, eq.query)
                delivered = int(len(it.days) == eq.query.days and it.total_cost > 0)
                w = H.build_survey_result(eq.survey)["weights"]
                rec = {"qid": eq.qid, "tier": eq.split, "days": eq.query.days, "delivered": delivered,
                       "final": int(delivered and all(cs.values()) and all(hc.values())),
                       "hard_all": int(all(hc.values())), "fail_hard": [k for k, v in hc.items() if not v],
                       "fail_cs": [k for k, v in cs.items() if not v], "wpr": H.weighted_preference_rate(it, eq.query, w),
                       "km": round(sum(d.travel_distance_km for d in it.days), 1),
                       "cost_vnd": round(it.total_cost * USD), "budget_vnd": round(eq.query.budget * USD), "pool": sizes}
                if name == "ours" and eq.qid == args.sample:
                    from app.modules.itinerary_generator import ItineraryGenerator
                    sample = {"qid": eq.qid, "query": eq.query.model_dump(), "checks": {"hard": hc, "commonsense": cs},
                              "rendered": ItineraryGenerator().render(it)}
            except Exception as exc:  # một yêu cầu lỗi không làm hỏng cả lượt
                rec = {"qid": eq.qid, "tier": eq.split, "days": eq.query.days, "delivered": 0, "final": 0, "hard_all": 0,
                       "fail_hard": [f"error: {exc}"], "fail_cs": [], "wpr": 0.0, "km": 0.0, "cost_vnd": 0, "budget_vnd": 0, "pool": sizes}
            records[name].append(rec)
        if i % 10 == 0:
            ours = records["ours"]
            print(f"  {i}/{len(queries)} · ours final {sum(r['final'] for r in ours) / len(ours):.3f} · {time.time() - t0:.0f}s", flush=True)

    res = {"config": {"city": args.city, "depart": args.depart, "snapshot": args.snapshot, "data_dir": args.data_dir,
                      "n_per_tier": args.n, "tier_mult": V.TIER_MULT, "osrm": False, "llm": False,
                      "run_date": datetime.date.today().isoformat(), "seconds": round(time.time() - t0)},
           "summary": {m: summarize(r) for m, r in records.items()}, "per_query": records, "sample_plan": sample}
    out = ROOT / "eval" / "results" / f"multicity_{args.tag}.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    for m in records:
        s = res["summary"][m]
        print(f"[{args.tag}] {m:6s} final {s['overall']['final']:.3f} {s['overall']['ci95']} | "
              + " ".join(f"{t} {s[t]['final']:.3f}" for t in V.TIER_MULT))
    print("->", out)


if __name__ == "__main__":
    main()

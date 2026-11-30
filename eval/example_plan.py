"""Sinh phương án THẬT cho đúng truy vấn ví dụ của paper (Appendix C)."""
import sys, json
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")
sys.argv = ["x"]
import eval.harness as H
from app.utils.money import format_vnd

eq = [q for q in H.build_query_set() if q.qid == "T01"][0]
cands = H.build_candidates(eq)
it = H.method_ours(eq, cands)

lines = []
def p(*a):
    s = " ".join(str(x) for x in a); print(s); lines.append(s)

p("=== STRUCTURED REQUEST (real) ===")
p(json.dumps({"origin": "SGN", "destination": "DAD", "city": "Da Nang", "days": it.query.days,
              "departure_date": it.query.depart_date, "budget_vnd": round(it.query.budget * 25400),
              "room_type": it.query.room_type, "cuisine": it.query.cuisine,
              "preferences": it.query.preferences}, ensure_ascii=False, indent=2))
p("\n=== FLIGHTS ===")
p("Outbound:", it.flight.airline, it.flight.departure_time, format_vnd(it.flight.price))
p("Return:  ", it.return_flight.airline, it.return_flight.departure_time, format_vnd(it.return_flight.price))
p("Hotel:", it.days[0].hotel.name, "|", it.days[0].hotel.room_type, "|",
  format_vnd(it.days[0].hotel.price_per_night) + "/night", "| rating", it.days[0].hotel.rating)
for d in it.days:
    p(f"\n--- DAY {d.day} ---  travel {d.travel_distance_km:.1f}km / {d.travel_time_min:.0f}min "
      f"({d.transport_mode}, {format_vnd(d.transport_cost)})")
    p("  B:", d.breakfast.name if d.breakfast else "-", "| L:", d.lunch.name if d.lunch else "-",
      "| D:", d.dinner.name if d.dinner else "-")
    for a in d.attractions:
        p(f"    * {a.name}  [{'|'.join(a.tags)}] rating {a.rating} fee {format_vnd(a.price)} "
          f"({a.lat:.4f},{a.lon:.4f})")
p("\n=== TOTALS ===")
p("total cost:", format_vnd(it.total_cost), f"(budget {format_vnd(it.query.budget)})")
p(f"total travel: {it.total_travel_distance_km:.1f} km / {it.total_travel_time_min:.0f} min ({it.routing_source})")
p("constraints:", json.dumps(it.constraints_passed, ensure_ascii=False))
w = H.build_survey_result(eq.survey)["weights"]
p("weighted preference rate:", H.weighted_preference_rate(it, it.query, w))

Path("eval/results").mkdir(parents=True, exist_ok=True)
Path("eval/results/example_plan_T01.json").write_text(
    json.dumps({"query": it.query.model_dump(), "itinerary": it.model_dump(),
                "text": "\n".join(lines)}, ensure_ascii=False, indent=2), encoding="utf-8")
print("\nsaved eval/results/example_plan_T01.json")

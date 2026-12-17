"""Legacy generation + ASTOR ranking vs ASTOR generation + ranking, on the offline sandbox (Da Nang, 3 days).

Run from the repo root:
    python scripts/eval_astor_execution.py <out.json>
"""
import json, sys, tempfile, time
from datetime import date
from pathlib import Path
sys.path.insert(0, '.')
from app.config import settings
from scripts.init_local_sandbox import initialize
data = initialize(Path(tempfile.mkdtemp()) / 'sb', today=date(2026, 12, 5))
settings.sandbox_mode = True; settings.generated_dir = data; settings.google_api_key = None
# Same offline switches as tests/conftest.py: no AI CLI, no live providers, isolated cache.
settings.ai_cli_cmd = "__no_such_ai_cli__"
for flag in ("use_live_flights", "use_live_transport", "use_live_attractions", "use_live_restaurants",
             "use_live_hotels", "use_osrm"):
    setattr(settings, flag, False)
settings.cache_dir = data.parent / "cache"
from app.disc_fusion.astor_preview import AstorPreviewRequest, preview_astor_trip
from app.modules.translator import TAG_ALIASES

trip = {"origin": "Ho Chi Minh City", "destination": "Da Nang", "days": 3, "occupancy": 2, "depart_date": "2026-12-15"}
aliases = {}
for alias, tag in TAG_ALIASES.items():
    aliases.setdefault(tag, alias)
cases = []
for tag, alias in aliases.items():
    for modality, verb in (("must", "must include"), ("must_not", "must not include")):
        span = f"The itinerary {verb} {alias}"
        cases.append((f"{modality}:{alias}", f"The total budget cannot exceed VND 20 million. {span}.",
                      {"conditions": [{"id": "c", "target": "visit_type", "operator": "contains", "value": alias,
                                       "modality": modality, "evidence_span": span}]}))
rows = []
for name, text, ann in cases:
    row = {"case": name}
    for generation in ("legacy", "astor"):
        started = time.perf_counter()
        try:
            r = preview_astor_trip(AstorPreviewRequest(query=text, trip=trip, top_k=15, annotations=ann, generation=generation))
            row[generation] = {"status": r["status"], "winner": r["winner"], "n_options": len(r["options"]),
                               "n_valid": len(r["scores"]), "seconds": round(time.perf_counter() - started, 2)}
            if generation == "astor":
                row["astor"]["coverage"] = r["candidate_coverage"]
                row["astor"]["expansion"] = r["expansion"]["reason"]
        except Exception as exc:
            row[generation] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    rows.append(row)
    print(name, row["legacy"].get("status"), row["legacy"].get("n_valid"), "|", row["astor"].get("status"), row["astor"].get("n_valid"), flush=True)
summary = {g: {"selected": sum(r[g].get("status") == "selected" for r in rows),
               "valid_options": sum(r[g].get("n_valid", 0) for r in rows),
               "options": sum(r[g].get("n_options", 0) for r in rows),
               "mean_seconds": round(sum(r[g].get("seconds", 0) for r in rows) / len(rows), 2)} for g in ("legacy", "astor")}
summary["cases"] = len(rows)
print(json.dumps(summary))
Path(sys.argv[1]).write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")

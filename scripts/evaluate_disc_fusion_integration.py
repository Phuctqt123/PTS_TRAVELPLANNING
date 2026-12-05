"""Reproducible offline integration smoke evaluation; no historical data writes."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile

from app.config import settings
from app.modules.dataset_generator import generate_dataset
from app.planning_service import plan_trip, plan_trip_disc_fusion


def main() -> None:
    settings.ai_cli_cmd = "__no_such_ai_cli__"
    for name in ("use_live_flights", "use_live_transport", "use_live_attractions",
                 "use_live_restaurants", "use_live_hotels", "use_osrm"):
        setattr(settings, name, False)
    with tempfile.TemporaryDirectory(prefix="pts_disc_eval_") as workspace:
        settings.generated_dir = Path(workspace) / "generated"
        settings.cache_dir = Path(workspace) / "cache"
        generate_dataset(users=12, attractions=80, restaurants=50, hotels=25,
                         flights=120, reviews=120, seed=7)
        text = "3 days from Ha Noi to Da Nang under $1100"
        legacy = plan_trip(text, user_id=1, top_k=15)
        integrated = plan_trip_disc_fusion(text, user_id=1, top_k=15,
                                            budget_scope="per_group")
        if integrated["downstream_execution"] != "completed":
            raise RuntimeError(f"Integrated path did not execute: {integrated['status']}")
        record = {
            "evaluation_type": "offline_integration_smoke",
            "dataset": "seed=7, users=12, attractions=80, restaurants=50, hotels=25, flights=120, reviews=120",
            "request_text": text,
            "user_id": 1,
            "budget_scope_evidence": "evaluation input: per_group",
            "legacy": {"query": legacy.query.model_dump(mode="json"),
                       "profile": legacy.profile.model_dump(mode="json"),
                       "candidate_counts": legacy.candidate_counts,
                       "constraints_passed": legacy.itinerary.constraints_passed,
                       "metrics": legacy.metrics},
            "disc_fusion": {
                "status": integrated["status"],
                "handoff_status": integrated["handoff"]["readiness_status"],
                "legacy_execution_readiness": integrated["compatibility"],
                "initial_weights": integrated["ir"]["initial_category_weights"],
                "effective_weights": integrated["ir"]["effective_category_weights"],
                "preferences": integrated["ir"]["effective_preferences"],
                "constraint_candidates": integrated["ir"]["constraint_candidates"],
                "structured_request": integrated["request"],
                "profile_provenance": integrated["ir"]["profile_evidence"]["provenance"],
                "candidate_counts": integrated["plan"]["candidate_counts"],
                "constraints_passed": integrated["plan"]["itinerary"]["constraints_passed"],
                "metrics": integrated["plan"]["metrics"],
                "downstream_execution": integrated["downstream_execution"],
            },
            "limitations": ["Smoke test uses synthetic data and local fallbacks.",
                            "Legacy cost accounting and tag matching are retained.",
                            "No human satisfaction or learning improvement is measured."],
        }
    output = Path(__file__).resolve().parents[1] / "outputs" / "disc_fusion_integration_evaluation.json"
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(output.name)


if __name__ == "__main__":
    main()

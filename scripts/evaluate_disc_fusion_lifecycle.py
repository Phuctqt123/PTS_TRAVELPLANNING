"""Offline M2.3 lifecycle evaluation on isolated synthetic CSV data."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile

from app.config import settings
from app.disc_fusion.core.questionnaire import public_questions
from app.disc_fusion.integration import provision_disc_user, load_disc_profile
from app.disc_fusion.lifecycle import tournament, partial_approval, finalize, change_requirements
from app.disc_fusion.session import load_session
from app.modules.dataset_generator import generate_dataset
from app.planning_service import plan_trip, plan_trip_disc_fusion


def main() -> None:
    settings.ai_cli_cmd = "__no_such_ai_cli__"
    settings.max_hours_per_day = 24.0
    for name in ("use_live_flights", "use_live_transport", "use_live_attractions",
                 "use_live_restaurants", "use_live_hotels", "use_osrm"):
        setattr(settings, name, False)
    text = "3 days from Ha Noi to Da Nang under $2000"
    with tempfile.TemporaryDirectory(prefix="pts_m23_eval_") as workspace:
        settings.generated_dir = Path(workspace) / "generated"
        settings.cache_dir = Path(workspace) / "cache"
        generate_dataset(users=12, attractions=80, restaurants=128, hotels=25,
                         flights=120, reviews=120, seed=7)
        legacy = plan_trip(text, 1, 15)
        answers = {q["id"]: q["options"][0]["id"] for q in public_questions()}
        new_user = provision_disc_user(answers, {}, submission_id="m23-eval-user")
        initial = plan_trip_disc_fusion(text, new_user["user_id"], 15, budget_scope="per_group")
        if initial["downstream_execution"] != "completed":
            raise RuntimeError(str(initial["plan"]["itinerary"]["constraints_passed"]))
        session_id = initial["session"]["session_id"]
        selection = tournament(session_id, new_user["user_id"], 0)
        winner_plan = next(p for p in selection["options"] if p["label"] == selection["tournament"]["winner"])
        rejected_restaurant = winner_plan["itinerary"]["days"][0]["breakfast"]["restaurant_id"]
        feedback = partial_approval(session_id, new_user["user_id"], 1,
            selected_label=selection["tournament"]["winner"], approved=[], rejected=[],
            rejected_candidates={"restaurant": [rejected_restaurant]})
        finalized = finalize(session_id, new_user["user_id"], 2, learned_likes=["m23-evaluation-memory"])
        returning = plan_trip_disc_fusion(text, new_user["user_id"], 15, budget_scope="per_group")
        next_trip = plan_trip_disc_fusion("3 days from Ha Noi to Da Nang under $900",
                                        new_user["user_id"], 15, budget_scope="per_group")
        contradiction = change_requirements(returning["session"]["session_id"], new_user["user_id"], 0, [
            {"id": "minimum", "target": "total_cost", "operator": "gte", "value": 2000,
             "unit": "USD", "measurement_scope": "per_group", "period": "per_trip", "modality": "must"},
            {"id": "maximum", "target": "total_cost", "operator": "lte", "value": 1000,
             "unit": "USD", "measurement_scope": "per_group", "period": "per_trip", "modality": "must"}])
        record = {
            "evaluation_type": "offline_lifecycle_integration",
            "fixture": "seed=7; synthetic users=12, attractions=80, restaurants=128, hotels=25, flights=120, reviews=120; max_hours_per_day=24 for feasibility smoke",
            "query": text,
            "new_user": {"id": new_user["user_id"], "replayed": new_user["replayed"],
                         "initial_category_weights": new_user["profile"]["initial_state"]["category_weights"],
                         "profile_reloaded": load_disc_profile(new_user["user_id"]) == new_user["profile"]},
            "legacy": {"candidate_counts": legacy.candidate_counts,
                       "constraints_passed": legacy.itinerary.constraints_passed,
                       "metrics": legacy.metrics},
            "initial_plan": {"session_id": session_id, "revision": initial["session"]["revision"],
                             "ir_schema": initial["ir"]["schema_version"],
                             "handoff": initial["handoff"]["readiness_status"],
                             "legacy_readiness": initial["compatibility"],
                             "downstream": initial["downstream_execution"],
                             "candidate_counts": initial["plan"]["candidate_counts"],
                             "constraints_passed": initial["plan"]["itinerary"]["constraints_passed"]},
            "tournament": {"revision": selection["session"]["revision"],
                           "source": selection["tournament"]["source"],
                           "winner": selection["tournament"]["winner"],
                           "options": len(selection["options"]),
                           "active_preference_count": sum(p["status"] == "active" for p in selection["session"]["fused_ir"]["effective_preferences"])},
            "feedback_repair": {"revision": feedback["session"]["revision"],
                                "status": feedback["status"], "rejected_candidates": {"restaurant": [rejected_restaurant]},
                                "lock_conflicts": feedback["lock_conflicts"],
                                "fused_ir_preserved": feedback["session"]["fused_ir"] == initial["ir"]},
            "finalization": {"revision": finalized["session"]["revision"],
                             "status": finalized["session"]["status"],
                             "stored_profile": finalized["final"]["updated_preferences"]},
            "returning_user": {"memory_tag_loaded": "m23-evaluation-memory" in returning["session"]["persistent_profile_snapshot"]["likes"],
                               "disc_profile_reference": returning["session"]["persistent_profile_reference"]},
            "second_trip": {"distinct_session": next_trip["session"]["session_id"] != session_id,
                            "original_budget_usd": load_session(session_id, new_user["user_id"]).query["budget"],
                            "new_budget_usd": next_trip["session"]["query"]["budget"]},
            "contradictory_update": {"status": contradiction["status"],
                                     "handoff": contradiction["fusion"].get("handoff", {}).get("readiness_status"),
                                     "revision": contradiction["session"]["revision"],
                                     "mandatory_candidates_preserved": [c["constraint_id"] for c in contradiction["fusion"]["ir"]["constraint_candidates"] if c["modality_evidence"] == "must"]},
            "integration_metrics": {
                "profile_mutation_count": int(load_disc_profile(new_user["user_id"]) != new_user["profile"]),
                "session_revisions": [initial["session"]["revision"], selection["session"]["revision"],
                                      feedback["session"]["revision"], finalized["session"]["revision"]],
                "mapped_active_preference_count": len(initial["compatibility"]["mapped_preferences"]),
                "unsupported_active_preference_count": len(initial["compatibility"]["unsupported_preferences"]),
                "session_isolation_observed": next_trip["session"]["session_id"] != session_id,
                "repair_ir_preserved": feedback["session"]["fused_ir"] == initial["ir"],
            },
            "limitations": ["Synthetic offline data and fallback selector only.",
                            "Legacy candidate retrieval is repeated for session operations.",
                            "No live provider accuracy or human satisfaction measured."],
        }
    output = Path(__file__).resolve().parents[1] / "outputs" / "disc_fusion_lifecycle_evaluation.json"
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(output.name)


if __name__ == "__main__":
    main()

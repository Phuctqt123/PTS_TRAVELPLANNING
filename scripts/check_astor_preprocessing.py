"""Reproducible ASTOR handoff smoke check without plan retrieval or flight data."""

from __future__ import annotations

import argparse
import json

from app.config import settings
from app.disc_fusion.astor_preview import AstorPreviewRequest, prepare_astor_preview
from app.disc_fusion.core.astor_english import JsonModel
from app.disc_fusion.core.astor_lexicographic import rank_completed_plans
from app.services.llm import AIClient


_TRIP = {
    "origin": "Ho Chi Minh City", "destination": "Da Nang", "days": 2,
    "occupancy": 2, "depart_date": "2026-12-15",
}
_SEAFOOD_OPTIONAL = "Seafood is optional."
_SEAFOOD_REQUIRED = "The itinerary must include at least one seafood meal."
_CASES = {
    "around": {
        "text": "I'm thinking around VND 8 million.",
        "constraints": {("total_cost", "8000000", "prefer")},
        "soft_tiers": [[("total_cost", "8000000", "prefer")]],
    },
    "two_amounts": {
        "text": "The total cost cannot exceed VND 8.5 million. Ideally, I'd keep it within VND 7.5 million.",
        "constraints": {("total_cost", "8500000", "must"), ("total_cost", "7500000", "prefer")},
        "soft_tiers": [[("total_cost", "7500000", "prefer")]],
    },
    "seafood_optional": {
        "text": _SEAFOOD_OPTIONAL,
        "constraints": {("cuisine", "Hải sản", "prefer")},
        "soft_tiers": [[("cuisine", "Hải sản", "prefer")]],
        "annotation": {"id": "seafood", "target": "cuisine", "operator": "contains", "value": "seafood",
                       "modality": "prefer", "evidence_span": _SEAFOOD_OPTIONAL},
    },
    "seafood_required": {
        "text": _SEAFOOD_REQUIRED,
        "constraints": {("cuisine", "Hải sản", "must")},
        "soft_tiers": [],
        "annotation": {"id": "seafood", "target": "cuisine", "operator": "contains", "value": "seafood",
                       "modality": "must", "evidence_span": _SEAFOOD_REQUIRED},
    },
    "hotel_exception": {
        "text": ("The total budget must not exceed VND 8 million, "
                 "but we can go up to VND 9 million if the hotel is within 2 km of the city center."),
        "constraints": {("total_cost", "8000000", "must")},
        "soft_tiers": [],
        "guard": {"kind": "hotel_center_budget_exception", "max_cost_vnd": 9_000_000,
                  "max_center_distance_km": "2"},
    },
}


def check_case(name: str, model: JsonModel | None) -> dict:
    case = _CASES[name]
    annotations = None if model is not None else {
        "conditions": [case["annotation"]] if "annotation" in case else [],
    }
    request = AstorPreviewRequest.model_validate({
        "query": case["text"], "trip": _TRIP, "search_budget_vnd": 20_000_000,
        "user_id": 2_147_483_647,  # Reserved for this local smoke fixture, with neutral profile evidence.
        "use_model": model is not None,
        "annotations": annotations,
    })
    try:
        prepared = prepare_astor_preview(request, model=model)
        handoff = prepared.handoff
        rank = rank_completed_plans(handoff, [], **prepared.ranking_arguments)
    except ValueError as exc:
        return {"case": name, "pass": False, "error": str(exc)}

    candidates = handoff.constraint_candidates
    signature = {candidate["constraint_id"]: (
        candidate["target"], str(candidate["normalized_value"]), candidate["modality_evidence"],
    ) for candidate in candidates}
    guards = [candidate["guard"] for candidate in candidates if "guard" in candidate]
    soft_tiers = [[signature[identifier] for identifier in tier] for tier in rank.soft_tiers]
    matched = (
        len(signature) == len(case["constraints"])
        and set(signature.values()) == case["constraints"]
        and all(
            (candidate["operator"], candidate["original_measurement_scope"], candidate["period"])
            == ("lte", "per_group", "per_trip") if candidate["target"] == "total_cost"
            else candidate["operator"] == "contains"
            for candidate in candidates
        )
        and soft_tiers == case["soft_tiers"]
        and guards == ([case["guard"]] if "guard" in case else [])
        and not prepared.annotations.ambiguous_modalities()
        and not prepared.annotations.price_first
    )
    return {
        "case": name, "pass": matched, "handoff_status": handoff.readiness_status,
        "constraints": candidates, "soft_tiers": rank.soft_tiers,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", choices=_CASES, help="Run only the specified smoke case(s)")
    parser.add_argument("--use-model", action="store_true", help="Call the configured text provider once per case")
    args = parser.parse_args()
    model = AIClient() if args.use_model else None
    if model is not None and not model.available:
        parser.error(f"The configured text provider ({settings.llm_provider}) is unavailable")
    results = [check_case(name, model) for name in args.case or _CASES]
    summary = {
        "kind": "preprocessing_smoke",
        "source": settings.llm_provider if model is not None else "supplied_annotations",
        "model": settings.gemini_llm_model if model is not None and settings.llm_provider == "gemini_api" else None,
        "passed": sum(case["pass"] for case in results),
        "total": len(results),
        "cases": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if summary["passed"] != summary["total"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

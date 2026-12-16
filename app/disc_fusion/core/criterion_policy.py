"""Shared semantic applicability and feature capability policy for IR 1.2.

Fusion uses only applicability to project global criterion priors. Candidate
availability never changes these weights. Feature status is shared with the
shadow registry so the IR cannot claim a bound pair the evaluator lacks.
"""
from __future__ import annotations

from app.disc_fusion.models.schemas import CRITERION_ORDER


PROJECTION_POLICY_VERSION = "fusion_global_applicability/1.0"
NOT_APPLICABLE = {
    ("flights", "diversity"),
    ("accommodation", "diversity"),
    ("local_mobility", "diversity"),
}
UNAVAILABLE = {("flights", "rating"), ("local_mobility", "rating")}
BOUND = {
    ("attractions", "attribute_match"), ("attractions", "rating"),
    ("attractions", "budget"), ("accommodation", "rating"),
    ("restaurants", "rating"), ("restaurants", "diversity"),
}


def binding_capability(category: str, criterion: str) -> str:
    pair = (category, criterion)
    if pair in NOT_APPLICABLE:
        return "not_applicable"
    if pair in UNAVAILABLE:
        return "unavailable"
    if pair in BOUND:
        return "bound"
    return "pending_binding"


def project_global_criteria(category: str, global_weights: dict[str, float]) -> tuple[dict[str, float] | None, dict]:
    """Mask only structural non-applicability; never mask unbound features."""
    excluded = [criterion for criterion in CRITERION_ORDER
        if (category, criterion) in NOT_APPLICABLE]
    denominator = sum(global_weights[criterion] for criterion in CRITERION_ORDER
        if criterion not in excluded)
    metadata = {"policy_version": PROJECTION_POLICY_VERSION,
        "source_reference": "initial_state.criterion_weights",
        "source_global_weights": dict(global_weights),
        "excluded_criteria": excluded,
        "exclusion_reasons": {criterion: "not_applicable_to_category_scope"
            for criterion in excluded},
        "denominator": denominator}
    if denominator <= 0:
        return None, {**metadata, "status": "unresolved_zero_denominator",
            "projected_weights": None}
    projected = {criterion: (0.0 if criterion in excluded
        else global_weights[criterion] / denominator) for criterion in CRITERION_ORDER}
    return projected, {**metadata, "status": "projected",
        "projected_weights": dict(projected)}

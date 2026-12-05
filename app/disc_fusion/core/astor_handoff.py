"""Validation-only ASTOR handoff; no formal priority classification or AST creation."""
from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR
from app.disc_fusion.core.fusion_numeric import DISTANCE_TARGETS, DURATION_TARGETS, MONEY_TARGETS, UNITS


class AstorInput(BaseModel):
    schema_version: str = "1.0"
    user_id: str | None = None
    request_id: str | None = None
    normalized_trip_context: dict[str, Any] = Field(default_factory=dict)
    effective_category_weights: dict[str, float] = Field(default_factory=dict)
    global_criterion_weights: dict[str, float] | None = None
    effective_category_criterion_weights: dict[str, dict[str, float]] = Field(default_factory=dict)
    criterion_resolution: dict[str, str] = Field(default_factory=dict)
    active_preferences: list[dict[str, Any]] = Field(default_factory=list)
    constraint_candidates: list[dict[str, Any]] = Field(default_factory=list)
    priority_evidence: list[dict[str, Any]] = Field(default_factory=list)
    conflict_report: dict[str, Any] = Field(default_factory=dict)
    unresolved_references: list[str] = Field(default_factory=list)
    decision_trace: list[dict[str, Any]] = Field(default_factory=list)
    readiness_status: str
    validation_errors: list[str] = Field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)


def prepare_astor_input(fused_ir: FusedPreferenceConstraintIR | dict[str, Any] | str) -> AstorInput:
    try:
        ir = (FusedPreferenceConstraintIR.from_json(fused_ir) if isinstance(fused_ir, str)
              else FusedPreferenceConstraintIR.model_validate(fused_ir))
    except (ValidationError, ValueError) as exc:
        return AstorInput(readiness_status="invalid_ir", validation_errors=[str(exc)])
    errors: list[str] = []
    known_ids = {c.get("constraint_id") for c in ir.constraint_candidates}
    evidence_ids = {f"requirement:{c}" for c in known_ids}
    for candidate in ir.constraint_candidates:
        for ref in candidate.get("evidence_references", []):
            if ref.startswith("requirement:") and ref not in evidence_ids:
                errors.append(f"Dangling evidence reference: {ref}")
        if not candidate.get("source") or not candidate.get("scope"):
            errors.append(f"Missing source/scope: {candidate.get('constraint_id')}")
        if candidate.get("modality_evidence") in {"must", "must_not"} and candidate.get("original_value", candidate.get("value")) is None and candidate.get("operator") != "eq":
            errors.append(f"Mandatory value missing: {candidate.get('constraint_id')}")
        target, unit = candidate.get("target"), candidate.get("unit")
        if target in DISTANCE_TARGETS and (unit not in UNITS or UNITS[unit][0] != "distance"):
            errors.append(f"Invalid distance unit: {candidate.get('constraint_id')}")
        if target in DURATION_TARGETS and (unit not in UNITS or UNITS[unit][0] != "duration"):
            errors.append(f"Invalid duration unit: {candidate.get('constraint_id')}")
        if target in MONEY_TARGETS and (not isinstance(unit, str) or len(unit) != 3 or not unit.isupper()):
            errors.append(f"Invalid monetary unit: {candidate.get('constraint_id')}")
        if target in MONEY_TARGETS and candidate.get("original_measurement_scope") not in (None, "per_person", "per_group"):
            errors.append(f"Invalid budget scope: {candidate.get('constraint_id')}")
    objective_keys = set()
    for preference in ir.effective_preferences:
        for ref in preference.get("evidence_references", []):
            if ref.startswith("requirement:") and ref not in evidence_ids:
                errors.append(f"Dangling preference evidence: {ref}")
        if preference.get("status") != "active":
            continue
        key = (preference.get("category"), preference.get("target"), str(preference.get("effective_value")), preference.get("polarity"))
        if key in objective_keys:
            errors.append(f"Duplicate semantic objective: {key}")
        objective_keys.add(key)
    if errors:
        status = "invalid_ir"
    elif ir.conflict_report.get("requires_clarification") or ir.formalization_status == "blocked_semantic_conflict":
        status = "requires_clarification"
    elif any(c.get("normalization_status", "").startswith("unresolved") or c.get("normalization_status") == "pending_semantic_validation" for c in ir.constraint_candidates):
        status = "requires_clarification"
    elif any(c.get("binding_status") == "pending" for c in ir.constraint_candidates):
        status = "ready_with_pending_data_binding"
    else:
        status = "ready_for_formalization"
    unresolved = [str(c.get("constraint_id")) for c in ir.constraint_candidates if c.get("binding_status") == "pending" or str(c.get("normalization_status", "")).startswith("unresolved")]
    return AstorInput(user_id=ir.user_id, request_id=ir.request_id, normalized_trip_context=ir.trip_context,
        effective_category_weights=ir.effective_category_weights, global_criterion_weights=ir.global_criterion_weights,
        effective_category_criterion_weights=ir.effective_criterion_weights, criterion_resolution=ir.criterion_resolution,
        active_preferences=[p for p in ir.effective_preferences if p.get("status") == "active"],
        constraint_candidates=ir.constraint_candidates, priority_evidence=ir.priority_evidence,
        conflict_report=ir.conflict_report, unresolved_references=unresolved,
        decision_trace=ir.decision_trace, readiness_status=status, validation_errors=errors)

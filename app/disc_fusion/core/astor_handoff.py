"""Validation-only ASTOR handoff; no formal priority classification or AST creation."""
from __future__ import annotations

import json
from hashlib import sha256
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR, HotelCenterBudgetException
from app.disc_fusion.core.fusion_numeric import DISTANCE_TARGETS, DURATION_TARGETS, MONEY_TARGETS, UNITS, decimal_value


class AstorInput(BaseModel):
    model_config = ConfigDict(frozen=True)
    schema_version: str = "1.0"
    user_id: str | None = None
    request_id: str | None = None
    normalized_trip_context: dict[str, Any] = Field(default_factory=dict)
    effective_category_weights: dict[str, float] = Field(default_factory=dict)
    global_criterion_weights: dict[str, float] | None = None
    effective_category_criterion_weights: dict[str, dict[str, float]] = Field(default_factory=dict)
    criterion_resolution: dict[str, str] = Field(default_factory=dict)
    snapshot_context: dict[str, Any] = Field(default_factory=dict)
    normalization_metadata: dict[str, Any] = Field(default_factory=dict)
    category_exclusion_reasons: dict[str, str] = Field(default_factory=dict)
    criterion_binding: dict[str, dict[str, str]] = Field(default_factory=dict)
    candidate_feature_status: str = "not_evaluated"
    weight_provenance: dict[str, Any] = Field(default_factory=dict)
    priority_policy: dict[str, Any] = Field(default_factory=dict)
    preference_requirement_overlaps: list[dict[str, str]] = Field(default_factory=list)
    active_preferences: list[dict[str, Any]] = Field(default_factory=list)
    constraint_candidates: list[dict[str, Any]] = Field(default_factory=list)
    priority_evidence: list[dict[str, Any]] = Field(default_factory=list)
    conflict_report: dict[str, Any] = Field(default_factory=dict)
    unresolved_references: list[str] = Field(default_factory=list)
    decision_trace: list[dict[str, Any]] = Field(default_factory=list)
    readiness_status: str
    validation_errors: list[str] = Field(default_factory=list)
    handoff_digest: str | None = None

    def _content_hash(self) -> str:
        payload = BaseModel.model_dump(self, mode="json")
        payload["handoff_digest"] = None
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return sha256(canonical.encode("utf-8")).hexdigest()

    @model_validator(mode="after")
    def valid_handoff_digest(self) -> "AstorInput":
        if (self.snapshot_context.get("snapshot_id") is not None or self.handoff_digest is not None) and (
            self.handoff_digest != self._content_hash()
        ):
            raise ValueError("handoff content changed or digest missing")
        return self

    def verify_handoff(self) -> None:
        if (self.snapshot_context.get("snapshot_id") is not None or self.handoff_digest is not None) and (
            self.handoff_digest != self._content_hash()
        ):
            raise ValueError("handoff content changed")

    def model_dump(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.verify_handoff()
        return BaseModel.model_dump(self, *args, **kwargs)

    def to_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)


def bind_budget_exception(candidate: dict[str, Any]) -> HotelCenterBudgetException | None:
    guard = candidate.get("guard")
    if not isinstance(guard, dict) or guard.get("kind") != "hotel_center_budget_exception":
        return None
    identifier = candidate["constraint_id"]
    exception = HotelCenterBudgetException.model_validate(guard)
    if (
        candidate.get("target") != "total_cost" or candidate.get("operator") != "lte"
        or candidate.get("modality_evidence") != "must" or candidate.get("original_unit") != "VND"
        or candidate.get("normalized_unit") != "VND"
        or candidate.get("original_measurement_scope") not in {"per_group", "total"}
        or candidate.get("period") != "per_trip"
    ):
        raise ValueError(f"{identifier}: exception requires an inclusive VND group-trip hard cap")
    base = decimal_value(candidate.get("normalized_value"), identifier)
    if exception.max_cost_vnd <= base:
        raise ValueError(f"{identifier}: exception cap must exceed the base cap")
    return exception


def prepare_astor_input(fused_ir: FusedPreferenceConstraintIR | dict[str, Any] | str) -> AstorInput:
    try:
        ir = (FusedPreferenceConstraintIR.from_json(fused_ir) if isinstance(fused_ir, str)
              else FusedPreferenceConstraintIR.model_validate(fused_ir))
        ir.verify_snapshot()
    except (ValidationError, ValueError) as exc:
        return AstorInput(readiness_status="invalid_ir", validation_errors=[str(exc)])
    errors: list[str] = []
    unsupported_guards: list[str] = []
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
        uncertain = candidate.get("modality_uncertainty")
        if uncertain is not None and (
            (uncertain, candidate.get("modality_evidence"))
            not in (("hard_or_soft", "prefer"), ("avoid_hard_or_soft", "should_not"))
            or target not in {"visit_type", "cuisine"} or candidate.get("operator") != "contains"
            or candidate.get("guard") is not None
        ):
            errors.append(f"Invalid provisional modality: {candidate.get('constraint_id')}")
        if candidate.get("guard") is not None:
            try:
                exception = bind_budget_exception(candidate)
            except ValueError as exc:
                errors.append(str(exc))
            else:
                if exception is None:
                    unsupported_guards.append(candidate["constraint_id"])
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
    elif unsupported_guards or ir.conflict_report.get("requires_clarification") or ir.formalization_status == "blocked_semantic_conflict":
        status = "requires_clarification"
    elif any(c.get("normalization_status", "").startswith("unresolved") or c.get("normalization_status") == "pending_semantic_validation" for c in ir.constraint_candidates):
        status = "requires_clarification"
    elif any(c.get("binding_status") == "pending" or c.get("modality_uncertainty") is not None
             for c in ir.constraint_candidates):
        status = "ready_with_pending_data_binding"
    else:
        status = "ready_for_formalization"
    unresolved = [str(c.get("constraint_id")) for c in ir.constraint_candidates if c.get("guard") is not None
                  or c.get("modality_uncertainty") is not None or c.get("binding_status") == "pending"
                  or str(c.get("normalization_status", "")).startswith("unresolved")]
    payload = ir.to_dict()
    draft = AstorInput.model_construct(user_id=ir.user_id, request_id=ir.request_id, normalized_trip_context=payload["trip_context"],
        effective_category_weights=payload["effective_category_weights"], global_criterion_weights=payload["global_criterion_weights"],
        effective_category_criterion_weights=payload["effective_criterion_weights"], criterion_resolution=payload["criterion_resolution"],
        snapshot_context=payload["snapshot_context"], normalization_metadata=payload["normalization_metadata"],
        category_exclusion_reasons=payload["category_exclusion_reasons"], criterion_binding=payload["criterion_binding"],
        candidate_feature_status=payload["candidate_feature_status"], weight_provenance=payload["weight_provenance"],
        priority_policy=payload["priority_policy"], preference_requirement_overlaps=payload["preference_requirement_overlaps"],
        active_preferences=[p for p in payload["effective_preferences"] if p.get("status") == "active"],
        constraint_candidates=payload["constraint_candidates"], priority_evidence=payload["priority_evidence"],
        conflict_report=payload["conflict_report"], unresolved_references=unresolved,
        decision_trace=[*payload["decision_trace"], *(
            {"decision": "unresolved", "requirement": identifier, "reason": "Guard needs evaluation"}
            for identifier in unsupported_guards
        )], readiness_status=status, validation_errors=errors)
    return AstorInput.model_validate({**BaseModel.model_dump(draft, mode="json"),
        "handoff_digest": draft._content_hash()})

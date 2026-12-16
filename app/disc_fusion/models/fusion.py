from __future__ import annotations

import json
import math
from hashlib import sha256
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.disc_fusion.models.schemas import CATEGORY_ORDER, CRITERION_ORDER

MODALITIES = Literal["must", "must_not", "should", "should_not", "prefer", "optional", "inferred", "unspecified"]
SCHEMA_VERSION = "1.2"


class FusionValidationError(ValueError):
    def __init__(self, code: str, field: str, message: str):
        self.detail = {"code": code, "field": field, "message": message}
        super().__init__(f"{field}: {message}")


class FusionModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class HotelCenterBudgetException(BaseModel):
    """A group trip may use a higher VND cap when its hotel is close enough."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["hotel_center_budget_exception"] = "hotel_center_budget_exception"
    max_cost_vnd: int = Field(ge=0, strict=True)
    max_center_distance_km: Decimal = Field(ge=0, allow_inf_nan=False)


class Budget(FusionModel):
    amount: int | str
    currency: str
    scope: Literal["total", "per_group", "per_person"] = "total"
    period: Literal["per_trip", "per_day", "per_night", "per_meal", "per_service"] = "per_trip"

    @field_validator("amount")
    @classmethod
    def valid_amount(cls, value: int | str) -> int | str:
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            raise ValueError("invalid monetary amount") from None
        if not number.is_finite() or number < 0 or (number != number.to_integral_value() and isinstance(value, int)):
            raise ValueError("invalid monetary amount")
        if number != number.to_integral_value() and value != str(number):
            raise ValueError("fractional monetary amount must be an exact decimal string")
        return value

    @field_validator("currency")
    @classmethod
    def currency_supported(cls, value: str) -> str:
        if len(value) != 3 or not value.isalpha() or not value.isupper():
            raise ValueError("Expected uppercase currency code")
        return value


class TripContext(FusionModel):
    destination: str | None = None
    duration_days: int | None = Field(default=None, ge=1)
    duration_nights: int | None = Field(default=None, ge=0)
    party_size: int | None = Field(default=None, ge=1)
    budget: Budget | None = None
    travel_region: Literal["domestic", "international"] | None = None
    flight_based: bool | None = None
    excluded_categories: list[str] = Field(default_factory=list)
    start_date: date | None = None
    end_date: date | None = None

    @field_validator("excluded_categories")
    @classmethod
    def categories_supported(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value) or any(c not in CATEGORY_ORDER for c in value):
            raise ValueError("excluded_categories must be distinct supported categories")
        return value

    @model_validator(mode="after")
    def consistent_duration(self) -> "TripContext":
        if self.start_date and self.end_date:
            if self.end_date < self.start_date:
                raise ValueError("end_date precedes start_date")
            if self.duration_days is not None and self.duration_days != (self.end_date - self.start_date).days + 1:
                raise ValueError("duration_days conflicts with inclusive calendar dates")
        return self


class Requirement(FusionModel):
    id: str = Field(min_length=1)
    category: str | None = None
    target: str = Field(min_length=1)
    operator: str | None = None
    value: Any = None
    unit: str | None = None
    direction: Literal["maximize", "minimize"] | None = None
    modality: MODALITIES
    source: str = "explicit_request"
    scope: Literal["long_term", "current_trip", "current_repair"] = "current_trip"
    evidence_references: list[str] = Field(default_factory=list)
    entity_reference: str | None = None
    aggregation_scope: str | None = None
    temporal_scope: str | None = None
    measurement_scope: Literal["per_person", "per_group"] | None = None
    period: Literal["per_trip", "per_day", "per_night", "per_meal", "per_service"] | None = None
    rating_scale: str | None = None

    @field_validator("category")
    @classmethod
    def category_supported(cls, value: str | None) -> str | None:
        if value is not None and value not in CATEGORY_ORDER:
            raise ValueError("unsupported category")
        return value

    @model_validator(mode="after")
    def expression(self) -> "Requirement":
        if not self.operator and self.value is None and not self.direction:
            raise ValueError("requirement needs operator/value or direction")
        if self.operator is not None and self.operator not in {"gte", "gt", "lte", "lt", "eq", "neq", "contains"}:
            raise ValueError("unsupported operator")
        return self


class PriorityPolicy(BaseModel):
    """Explicit ASTOR ordering; empty fields mean no established priority."""

    model_config = ConfigDict(extra="forbid")
    policy_version: str = "1.0"
    ordered_tiers: list[list[str]] = Field(default_factory=list)
    weak_tier: list[str] = Field(default_factory=list)
    price_first: bool = False
    evidence_references: list[str] = Field(default_factory=list)
    status: Literal["explicit", "unspecified", "legacy_unavailable"] = "unspecified"


class SourceProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_type: str
    source_reference: str | None = None
    evidence_references: list[str] = Field(default_factory=list)
    transformation: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    value_origin: Literal["explicit", "inferred", "defaulted", "derived", "migrated", "unknown"] = "unknown"
    profile_revision: int | None = Field(default=None, ge=0)


class WeightProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    initial_category: SourceProvenance
    initial_global_criterion: SourceProvenance | None = None
    initial_category_criteria: dict[str, SourceProvenance] = Field(default_factory=dict)
    effective_category: SourceProvenance
    effective_category_criteria: dict[str, SourceProvenance] = Field(default_factory=dict)


class NormalizationMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policy: Literal["applicable_renormalization", "multiplicative_then_renormalization", "legacy_unverified"]
    applicable_categories: list[str]
    denominator: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    tolerance: float = Field(gt=0, allow_inf_nan=False)
    category_multipliers: dict[str, float] = Field(default_factory=dict)
    adjustment_source: str | None = None
    adjustment_reason: str | None = None


class SnapshotContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    session_id: str | None = None
    revision: int | None = Field(default=None, ge=0)
    snapshot_id: str | None = None
    identity_status: Literal["complete", "pre_session", "legacy_incomplete"]


class StructuredTravelRequest(FusionModel):
    request_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    session_id: str | None = None
    revision: int | None = Field(default=None, ge=0)
    trip_context: TripContext
    requirements: list[Requirement] = Field(default_factory=list)
    priority_policy: PriorityPolicy | None = None

    @model_validator(mode="after")
    def unique_ids(self) -> "StructuredTravelRequest":
        ids = [r.id for r in self.requirements]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate requirement identifiers")
        if any(id == "CTX_BUDGET" or id.startswith(("CTX_EXCLUDE_", "PREF_")) for id in ids):
            raise ValueError("requirement identifier uses reserved fusion prefix")
        return self


class FusionConfig(FusionModel):
    category_strategy: Literal["identity", "multiplicative"] = "identity"
    category_multipliers: dict[str, float] = Field(default_factory=dict)
    criterion_multipliers: dict[str, dict[str, float]] = Field(default_factory=dict)
    category_criterion_overrides: dict[str, dict[str, float]] = Field(default_factory=dict)
    exchange_rates: dict[str, dict[str, str]] = Field(default_factory=dict)
    adjustment_source: str | None = None
    adjustment_reason: str | None = None
    normalization_tolerance: float = Field(default=1e-6, gt=0)

    @model_validator(mode="after")
    def validate_multipliers(self) -> "FusionConfig":
        if self.category_multipliers or self.criterion_multipliers or self.category_criterion_overrides:
            if not self.adjustment_source or not self.adjustment_reason:
                raise ValueError("multiplier source and reason are required")
        for category, value in self.category_multipliers.items():
            if category not in CATEGORY_ORDER or not math.isfinite(value) or value < 0:
                raise ValueError("invalid category multiplier")
        for category, vector in self.criterion_multipliers.items():
            if category not in CATEGORY_ORDER or any(not isinstance(k, str) or not k.strip() or not math.isfinite(v) or v < 0 for k, v in vector.items()):
                raise ValueError("invalid criterion multiplier")
        if self.category_multipliers and self.category_strategy != "multiplicative":
            raise ValueError("category multipliers require multiplicative strategy")
        for currency, rate in self.exchange_rates.items():
            if len(currency) != 3 or not rate.get("source"):
                raise ValueError("exchange rate requires currency and provenance")
            try:
                value = Decimal(rate["rate"])
            except (KeyError, InvalidOperation):
                raise ValueError("invalid exchange rate") from None
            if not value.is_finite() or value <= 0:
                raise ValueError("invalid exchange rate")
        return self


class FusedPreferenceConstraintIR(FusionModel):
    model_config = ConfigDict(extra="allow", frozen=True)
    schema_version: str = SCHEMA_VERSION
    representation_type: str = "fused_preference_constraint_ir"
    user_id: str
    request_id: str
    trip_context: dict[str, Any]
    initial_category_weights: dict[str, float]
    effective_category_weights: dict[str, float]
    initial_criterion_weights: dict[str, dict[str, float]]
    effective_criterion_weights: dict[str, dict[str, float]]
    global_criterion_weights: dict[str, float] | None = None
    criterion_resolution: dict[str, str] = Field(default_factory=dict)
    category_applicability: dict[str, str]
    effective_preferences: list[dict[str, Any]]
    constraint_candidates: list[dict[str, Any]]
    conflict_report: dict[str, Any]
    priority_evidence: list[dict[str, Any]]
    decision_trace: list[dict[str, Any]]
    profile_evidence: dict[str, Any]
    snapshot_context: SnapshotContext
    normalization_metadata: NormalizationMetadata
    category_exclusion_reasons: dict[str, str]
    criterion_binding: dict[str, dict[str, Literal["bound", "pending_binding", "unavailable", "not_applicable"]]]
    candidate_feature_status: Literal["not_evaluated"] = "not_evaluated"
    weight_provenance: WeightProvenance
    priority_policy: PriorityPolicy
    preference_requirement_overlaps: list[dict[str, str]] = Field(default_factory=list)
    profile_mutation: bool = False
    formalization_status: str = "pending_astor"

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        value = dict(value)
        if "schema_version" not in value:
            raise ValueError("IR schema version is required")
        version = value["schema_version"]
        if version == "1.0":
            value.setdefault("legacy_schema_version", "1.0")
            value.setdefault("criterion_resolution", {c: "legacy_unverified" for c in value.get("effective_criterion_weights", {})})
        elif version not in {"1.1", SCHEMA_VERSION}:
            raise ValueError("unsupported IR schema version")
        if version in {"1.0", "1.1"}:
            value["schema_version"] = SCHEMA_VERSION
            value.setdefault("legacy_schema_version", version)
            unknown = {"source_type": "unknown", "value_origin": "migrated"}
            value["snapshot_context"] = {"identity_status": "legacy_incomplete"}
            value.setdefault("normalization_metadata", {"policy": "legacy_unverified",
                "applicable_categories": [c for c in CATEGORY_ORDER if value.get("category_applicability", {}).get(c) == "active"],
                "denominator": None, "tolerance": 1e-6})
            value.setdefault("category_exclusion_reasons", {c: "legacy_reason_unavailable" for c, s in
                value.get("category_applicability", {}).items() if s == "not_applicable"})
            value.setdefault("criterion_binding", {c: {k: "unavailable" for k in CRITERION_ORDER}
                for c in CATEGORY_ORDER})
            value.setdefault("weight_provenance", {"initial_category": unknown,
                "initial_global_criterion": unknown if value.get("global_criterion_weights") else None,
                "effective_category": unknown})
            value.setdefault("priority_policy", {"status": "legacy_unavailable"})
        return value

    @model_validator(mode="after")
    def validate_ir(self) -> "FusedPreferenceConstraintIR":
        if not self.user_id or not self.request_id or self.representation_type != "fused_preference_constraint_ir":
            raise ValueError("invalid IR identity")
        if self.snapshot_context.identity_status == "complete" and (
                not self.snapshot_context.session_id or self.snapshot_context.revision is None):
            raise ValueError("complete snapshot needs session identity and revision")
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError("unsupported IR schema version")
        if len({c.get("constraint_id") for c in self.constraint_candidates}) != len(self.constraint_candidates):
            raise ValueError("duplicate candidate identifiers")
        if len({p.get("id") for p in self.effective_preferences}) != len(self.effective_preferences):
            raise ValueError("duplicate preference identifiers")
        valid_modalities = {"must", "must_not", "should", "should_not", "prefer", "optional", "inferred", "unspecified"}
        valid_statuses = {"active", "inactive", "overridden", "not_applicable", "unresolved"}
        if any(c.get("modality_evidence") not in valid_modalities for c in self.constraint_candidates):
            raise ValueError("invalid candidate modality")
        if any(s not in {"active", "not_applicable"} for s in self.category_applicability.values()):
            raise ValueError("invalid applicability status")
        if set(self.category_applicability) != set(CATEGORY_ORDER):
            raise ValueError("missing category applicability")
        if any(p.get("status") not in valid_statuses for p in self.effective_preferences):
            raise ValueError("invalid preference status")
        if any(not c.get("constraint_id") or not c.get("evidence_references") for c in self.constraint_candidates):
            raise ValueError("candidate identity/evidence missing")
        if any(not p.get("id") or not p.get("evidence_references") for p in self.effective_preferences):
            raise ValueError("preference identity/evidence missing")
        if any(s not in {"native", "explicit_override", "inherited_global", "projected_global", "documented_default", "unavailable", "legacy_unverified"} for s in self.criterion_resolution.values()):
            raise ValueError("invalid criterion resolution")
        if set(self.initial_category_weights) != set(CATEGORY_ORDER) or set(self.effective_category_weights) != set(CATEGORY_ORDER):
            raise ValueError("invalid IR category identifiers")
        if any(c not in CATEGORY_ORDER for c in [*self.initial_criterion_weights,
               *self.effective_criterion_weights, *self.criterion_resolution]):
            raise ValueError("invalid IR criterion category")
        if self.global_criterion_weights is not None and set(self.global_criterion_weights) != set(CRITERION_ORDER):
            raise ValueError("invalid global criterion identifiers")
        tolerance = self.normalization_metadata.tolerance
        for vector in [self.initial_category_weights, self.effective_category_weights,
                       *(self.initial_criterion_weights.values()), *(self.effective_criterion_weights.values()),
                       *([self.global_criterion_weights] if self.global_criterion_weights is not None else [])]:
            if any(isinstance(x, bool) or not isinstance(x, (float, int)) or not math.isfinite(x) or x < 0 for x in vector.values()) or abs(sum(vector.values()) - 1) > tolerance:
                raise ValueError("invalid IR weight vector")
        applicable = [c for c in CATEGORY_ORDER if self.category_applicability[c] == "active"]
        if self.normalization_metadata.applicable_categories != applicable:
            raise ValueError("normalization applicability mismatch")
        for category in CATEGORY_ORDER:
            if self.category_applicability[category] == "not_applicable":
                if self.effective_category_weights[category] != 0 or not self.category_exclusion_reasons.get(category):
                    raise ValueError("excluded category needs zero weight and reason")
        multipliers = self.normalization_metadata.category_multipliers
        if any(c not in CATEGORY_ORDER or isinstance(v, bool) or not isinstance(v, (int, float))
               or not math.isfinite(v) or v < 0 for c, v in multipliers.items()):
            raise ValueError("invalid normalization multipliers")
        if self.normalization_metadata.policy != "legacy_unverified":
            raw = {c: self.initial_category_weights[c] * (
                multipliers.get(c, 1.0) if self.normalization_metadata.policy == "multiplicative_then_renormalization" else 1.0)
                for c in applicable}
            denominator = sum(raw.values())
            if denominator <= 0 or self.normalization_metadata.denominator is None or abs(
                    denominator - self.normalization_metadata.denominator) > tolerance:
                raise ValueError("invalid normalization denominator")
            if any(abs(self.effective_category_weights[c] - raw[c] / denominator) > tolerance for c in applicable):
                raise ValueError("effective category weight violates normalization policy")
        if set(self.criterion_binding) != set(CATEGORY_ORDER):
            raise ValueError("criterion binding needs every category")
        if self.normalization_metadata.policy != "legacy_unverified":
            for category in CATEGORY_ORDER:
                if not set(CRITERION_ORDER).issubset(self.criterion_binding[category]):
                    raise ValueError("criterion binding is incomplete")
                statuses = self.criterion_binding[category]
                if self.category_applicability[category] == "not_applicable" and any(
                        status != "not_applicable" for status in statuses.values()):
                    raise ValueError("inactive category has active criterion binding")
                if self.category_applicability[category] == "active" and category not in self.effective_criterion_weights and any(
                        status not in {"unavailable", "not_applicable"} for status in statuses.values()):
                    raise ValueError("missing category criteria must be unavailable or structurally not applicable")
        if not (self.model_extra or {}).get("legacy_schema_version"):
            for candidate in self.constraint_candidates:
                SourceProvenance.model_validate(candidate.get("provenance"))
            for preference in self.effective_preferences:
                if not preference.get("provenance"):
                    raise ValueError("preference provenance is required")
                for source in preference["provenance"]:
                    SourceProvenance.model_validate(source)
        soft_ids = {c["constraint_id"] for c in self.constraint_candidates
                    if c["modality_evidence"] in {"should", "should_not", "prefer", "optional"}}
        policy = self.priority_policy
        tier_ids = [item for tier in [*policy.ordered_tiers, policy.weak_tier] for item in tier]
        if any(not tier for tier in policy.ordered_tiers) or len(tier_ids) != len(set(tier_ids)) or not set(tier_ids) <= soft_ids:
            raise ValueError("invalid priority tier references")
        by_id = {c["constraint_id"]: c for c in self.constraint_candidates}
        placements: dict[tuple[Any, ...], int] = {}
        for tier_index, tier in enumerate([*policy.ordered_tiers, policy.weak_tier]):
            for identifier in tier:
                candidate = by_id[identifier]
                target = candidate.get("target")
                value = candidate.get("normalized_value") if target in {"total_cost", "travel_distance"} else candidate.get("value")
                if target in {"total_cost", "travel_distance"} and value is not None:
                    value = Decimal(str(value))
                elif target in {"visit_type", "cuisine"} and isinstance(value, str):
                    value = value.strip().casefold()
                else:
                    value = json.dumps(value, sort_keys=True, default=str)
                key = (target, candidate.get("operator"), value,
                       candidate.get("modality_evidence") == "should_not")
                if key in placements and placements[key] != tier_index:
                    raise ValueError("equivalent soft constraints have conflicting explicit tiers")
                placements[key] = tier_index
        if (policy.ordered_tiers or policy.price_first) and not policy.evidence_references:
            raise ValueError("explicit priority needs evidence")
        if (policy.ordered_tiers or policy.price_first) and policy.status != "explicit":
            raise ValueError("explicit priority needs explicit status")
        if self.snapshot_context.snapshot_id is None:
            object.__setattr__(self, "snapshot_context", self.snapshot_context.model_copy(
                update={"snapshot_id": self._content_hash()}))
        elif self.snapshot_context.snapshot_id != self._content_hash():
            raise ValueError("IR snapshot content changed")
        return self

    def _content_hash(self) -> str:
        payload = BaseModel.model_dump(self, mode="json")
        payload["snapshot_context"]["snapshot_id"] = None
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return sha256(canonical.encode("utf-8")).hexdigest()

    def verify_snapshot(self) -> None:
        if self.snapshot_context.snapshot_id != self._content_hash():
            raise ValueError("IR snapshot content changed")

    def to_dict(self) -> dict[str, Any]:
        self.verify_snapshot()
        return BaseModel.model_dump(self, mode="json")

    def model_dump(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.verify_snapshot()
        return BaseModel.model_dump(self, *args, **kwargs)

    def model_dump_json(self, *args: Any, **kwargs: Any) -> str:
        self.verify_snapshot()
        return BaseModel.model_dump_json(self, *args, **kwargs)

    def to_json(self, **kwargs: Any) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, allow_nan=False, **kwargs)

    @classmethod
    def from_json(cls, value: str) -> "FusedPreferenceConstraintIR":
        return cls.model_validate_json(value)

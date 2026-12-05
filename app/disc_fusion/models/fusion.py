from __future__ import annotations

import json
import math
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.disc_fusion.models.schemas import CATEGORY_ORDER, CRITERION_ORDER

MODALITIES = Literal["must", "must_not", "should", "should_not", "prefer", "optional", "inferred", "unspecified"]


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


class StructuredTravelRequest(FusionModel):
    request_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    trip_context: TripContext
    requirements: list[Requirement] = Field(default_factory=list)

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
    schema_version: str = "1.1"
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
            value["schema_version"] = "1.1"
            value.setdefault("legacy_schema_version", "1.0")
            value.setdefault("criterion_resolution", {c: "legacy_unverified" for c in value.get("effective_criterion_weights", {})})
        elif version != "1.1":
            raise ValueError("unsupported IR schema version")
        return value

    @model_validator(mode="after")
    def validate_ir(self) -> "FusedPreferenceConstraintIR":
        if not self.user_id or not self.request_id or self.representation_type != "fused_preference_constraint_ir":
            raise ValueError("invalid IR identity")
        if len({c.get("constraint_id") for c in self.constraint_candidates}) != len(self.constraint_candidates):
            raise ValueError("duplicate candidate identifiers")
        if len({p.get("id") for p in self.effective_preferences}) != len(self.effective_preferences):
            raise ValueError("duplicate preference identifiers")
        valid_modalities = {"must", "must_not", "should", "should_not", "prefer", "optional", "inferred", "unspecified"}
        valid_statuses = {"active", "inactive", "overridden", "not_applicable", "unresolved"}
        if any(c.get("modality_evidence") not in valid_modalities for c in self.constraint_candidates):
            raise ValueError("invalid candidate modality")
        if any(s not in valid_statuses for s in self.category_applicability.values()):
            raise ValueError("invalid applicability status")
        if set(self.category_applicability) != set(CATEGORY_ORDER):
            raise ValueError("missing category applicability")
        if any(p.get("status") not in valid_statuses for p in self.effective_preferences):
            raise ValueError("invalid preference status")
        if any(not c.get("constraint_id") or not c.get("evidence_references") for c in self.constraint_candidates):
            raise ValueError("candidate identity/evidence missing")
        if any(not p.get("id") or not p.get("evidence_references") for p in self.effective_preferences):
            raise ValueError("preference identity/evidence missing")
        if any(s not in {"native", "explicit_override", "inherited_global", "documented_default", "unavailable", "legacy_unverified"} for s in self.criterion_resolution.values()):
            raise ValueError("invalid criterion resolution")
        for vector in [self.initial_category_weights, self.effective_category_weights, *(self.effective_criterion_weights.values())]:
            if any(not math.isfinite(x) or x < 0 for x in vector.values()) or abs(sum(vector.values()) - 1) > 1e-6:
                raise ValueError("invalid IR weight vector")
        return self

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    def to_json(self, **kwargs: Any) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, allow_nan=False, **kwargs)

    @classmethod
    def from_json(cls, value: str) -> "FusedPreferenceConstraintIR":
        return cls.model_validate_json(value)

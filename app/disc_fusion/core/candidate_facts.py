"""Validated, opt-in fact view of an existing PTS itinerary.

PTS models keep numeric values but generally discard provider provenance. This
adapter records unknown origin unless an explicit parser-boundary evidence
record accompanies a value. Hashes protect identity/integrity, not authenticity.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR
from app.schemas.travel import Itinerary


FACT_POLICY_VERSION = "pts_candidate_facts/1.0"
Quality = Literal["observed", "provider_reported", "derived", "estimated",
                  "default_imputed", "unknown_origin", "missing"]
Availability = Literal["available", "missing", "invalid"]


def _digest(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _meal_pricing() -> tuple[float, float]:
    from app.config import settings
    return float(settings.restaurant_meal_base_usd), float(settings.restaurant_meal_per_level_usd)


class FactEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    quality_status: Quality
    source_type: str = Field(min_length=1)
    source_reference: str = Field(min_length=1)
    source_value: Any = None
    source_currency: str | None = None
    conversion_rate: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    conversion_reference: str | None = None
    derivation: str | None = None


class CandidateFact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    fact_id: str
    category: str
    entity_id: str
    fact_type: str
    value: Any = None
    unit: str | None = None
    currency: str | None = None
    scope: str
    quality_status: Quality
    availability_status: Availability
    provenance: FactEvidence
    reference_context: dict[str, Any] = Field(default_factory=dict)
    missing_reason: str | None = None

    @model_validator(mode="after")
    def validate_fact(self) -> "CandidateFact":
        if not self.fact_id or not self.entity_id or not self.fact_type:
            raise ValueError("Fact identity is required")
        if self.availability_status == "available" and self.value is None:
            raise ValueError("Available fact needs a value")
        if self.availability_status != "available" and self.value is not None:
            raise ValueError("Missing/invalid fact cannot carry a value")
        if isinstance(self.value, float) and not math.isfinite(self.value):
            raise ValueError("Fact number must be finite")
        if self.quality_status != self.provenance.quality_status:
            raise ValueError("Fact and provenance quality disagree")
        return self


class CandidateFactSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal["1.0"] = "1.0"
    candidate_id: str = Field(min_length=1)
    candidate_revision: int | None = Field(default=None, ge=0)
    ir_snapshot_id: str = Field(min_length=1)
    itinerary_digest: str = Field(min_length=64, max_length=64)
    fact_snapshot_id: str | None = None
    extraction_policy_version: str = FACT_POLICY_VERSION
    facts: tuple[CandidateFact, ...]
    validation_warnings: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_identity(self) -> "CandidateFactSnapshot":
        ids = [fact.fact_id for fact in self.facts]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate fact ID")
        expected = _digest(self.model_dump(mode="json", exclude={"fact_snapshot_id"}))
        if self.fact_snapshot_id is None:
            object.__setattr__(self, "fact_snapshot_id", expected)
        elif self.fact_snapshot_id != expected:
            raise ValueError("Candidate fact snapshot content changed")
        return self

    def verify(self, ir: FusedPreferenceConstraintIR, candidate_id: str,
               itinerary: Itinerary) -> None:
        ir.verify_snapshot()
        if self.ir_snapshot_id != ir.snapshot_context.snapshot_id or self.candidate_id != candidate_id:
            raise ValueError("Candidate fact snapshot IR or candidate identity mismatch")
        if self.itinerary_digest != _digest(itinerary.model_dump(mode="json")):
            raise ValueError("Stale candidate fact snapshot for changed itinerary")
        if self.fact_snapshot_id != _digest(self.model_dump(mode="json", exclude={"fact_snapshot_id"})):
            raise ValueError("Candidate fact snapshot content changed")
        baseline = extract_candidate_fact_snapshot(ir, candidate_id, itinerary,
            candidate_revision=self.candidate_revision)
        current = [(f.fact_id, f.value, f.unit, f.currency, f.scope) for f in self.facts]
        expected = [(f.fact_id, f.value, f.unit, f.currency, f.scope) for f in baseline.facts]
        if current != expected:
            raise ValueError("Candidate facts differ from the supplied itinerary")

    def by_id(self) -> dict[str, CandidateFact]:
        return {fact.fact_id: fact for fact in self.facts}


def parser_boundary_evidence(category: str, raw: dict[str, Any], normalized: Any,
                             path: str, source_type: str = "provider_response") -> dict[str, FactEvidence]:
    """Capture supplied/default status before a lossy provider parser drops it.

    The caller must pair the raw row with its normalized entity. This function
    is intentionally separate from the production DataFrame/cache path.
    """
    if category not in {"attractions", "accommodation", "restaurants"}:
        raise ValueError("Unsupported parser evidence category")
    fields = {"attractions": ("rating", "price", "tags"),
        "accommodation": ("rating", "price_per_night"),
        "restaurants": ("rating", "cuisine", "price_level")}[category]
    aliases = {"price": ("entry_fee_usd", "price"),
        "price_per_night": ("price_per_night_usd", "price_per_night")}
    result = {}
    for field in fields:
        keys = aliases.get(field, (field,))
        key = next((item for item in keys if item in raw), keys[0])
        original = raw.get(key)
        actual = getattr(normalized, field)
        present = original is not None and original != ""
        if field in {"rating", "price", "price_per_night", "price_level"}:
            try:
                numeric = float(original)
                valid = present and math.isfinite(numeric) and (
                    1 <= numeric <= 5 if field in {"rating", "price_level"} else
                    0 <= numeric <= 500 if field == "price" else 0 < numeric)
                matches = valid and math.isclose(float(actual), numeric, abs_tol=.011)
            except (TypeError, ValueError):
                matches = False
        else:
            matches = present and (str(original).strip().casefold() == str(actual).strip().casefold()
                if field == "cuisine" else original == actual)
        quality = "provider_reported" if matches else "default_imputed" if not present else "unknown_origin"
        result[f"{path}.{field}"] = FactEvidence(quality_status=quality,
            source_type=source_type, source_reference=f"raw.{key}",
            source_value=original, source_currency="USD" if field in {"price", "price_per_night"}
                and key.endswith("_usd") else None,
            derivation=None if matches else "provider_parser_substitution_or_normalization")
    return result


def flight_conversion_evidence(*, raw_vnd: float, usd_to_vnd: float,
                               normalized_usd: float, path: str,
                               source_reference: str) -> dict[str, FactEvidence]:
    """Record the actual configured conversion when the original fare survives."""
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) or value <= 0
           for value in (raw_vnd, usd_to_vnd, normalized_usd)):
        raise ValueError("Invalid flight conversion inputs")
    if not math.isclose(raw_vnd / usd_to_vnd, normalized_usd, abs_tol=.011):
        raise ValueError("Flight conversion does not match model price")
    return {path: FactEvidence(quality_status="derived", source_type="flight_provider",
        source_reference=source_reference, source_value=raw_vnd,
        source_currency="VND", conversion_rate=usd_to_vnd,
        conversion_reference="settings.usd_to_vnd",
        derivation="raw_vnd / usd_to_vnd -> internal USD per flight leg")}


def extract_candidate_fact_snapshot(ir: FusedPreferenceConstraintIR,
                                    candidate_id: str, itinerary: Itinerary, *,
                                    candidate_revision: int | None = None,
                                    evidence: dict[str, FactEvidence | dict[str, Any]] | None = None) -> CandidateFactSnapshot:
    """Extract available model facts; never infer historical provider origin."""
    ir.verify_snapshot()
    if not candidate_id or not candidate_id.strip():
        raise ValueError("Stable candidate ID is required")
    candidate = Itinerary.model_validate(itinerary.model_dump(mode="json"))
    supplied = {path: FactEvidence.model_validate(value) for path, value in (evidence or {}).items()}
    facts = []
    used = set()

    def add(path: str, category: str, entity_id: str, field: str, value: Any,
            unit: str | None, scope: str, *, currency: str | None = None,
            context: dict[str, Any] | None = None,
            default_quality: Quality = "unknown_origin") -> None:
        item = supplied.get(path)
        if item is not None:
            used.add(path)
            # Explicit evidence must refer to the value that reached the model.
            if item.quality_status == "provider_reported" and item.source_value is not None:
                if isinstance(value, (int, float)) and isinstance(item.source_value, (int, float)):
                    if not math.isclose(float(value), float(item.source_value), abs_tol=.011):
                        raise ValueError(f"Evidence/model value mismatch: {path}")
            provenance = item
        else:
            provenance = FactEvidence(quality_status=default_quality,
                source_type="pts_model", source_reference=path)
        status: Availability = "available" if value is not None else "missing"
        if isinstance(value, float) and not math.isfinite(value):
            status, value = "invalid", None
        facts.append(CandidateFact(fact_id=path, category=category,
            entity_id=entity_id, fact_type=field, value=deepcopy(value),
            unit=unit, currency=currency, scope=scope,
            quality_status=provenance.quality_status if status == "available" else "missing",
            availability_status=status, provenance=provenance if status == "available"
                else provenance.model_copy(update={"quality_status": "missing"}),
            reference_context=context or {}, missing_reason=None if status == "available"
                else "Model fact is absent or invalid"))

    for day_index, day in enumerate(candidate.days):
        for item_index, attraction in enumerate(day.attractions):
            path = f"days[{day_index}].attractions[{item_index}]"
            entity = f"attraction:{attraction.attraction_id}"
            add(f"{path}.tags", "attractions", entity, "tags", attraction.tags,
                "tag_list", "per_attraction")
            add(f"{path}.rating", "attractions", entity, "rating", attraction.rating,
                "rating_0_to_5", "per_attraction")
            add(f"{path}.price", "attractions", entity, "price", attraction.price,
                "USD_per_entry", "per_attraction_entry", currency="USD",
                context={"party_scope": "solver_multiplies_by_occupancy"})
        if day.hotel is not None:
            path = f"days[{day_index}].hotel"
            entity = f"hotel:{day.hotel.hotel_id}"
            add(f"{path}.rating", "accommodation", entity, "rating", day.hotel.rating,
                "rating_1_to_5", "per_hotel")
            add(f"{path}.price_per_night", "accommodation", entity, "price_per_night",
                day.hotel.price_per_night, "USD_per_room_night_assumed", "per_night",
                currency="USD", context={"room_count": "not_stored",
                    "party_scope": "solver_adds_once_per_day"})
            add(f"{path}.occupancy", "accommodation", entity, "occupancy",
                day.hotel.occupancy, "persons_capacity", "per_room")
        for meal in ("breakfast", "lunch", "dinner"):
            restaurant = getattr(day, meal)
            if restaurant is None:
                continue
            path = f"days[{day_index}].{meal}"
            entity = f"restaurant:{restaurant.restaurant_id}"
            add(f"{path}.rating", "restaurants", entity, "rating", restaurant.rating,
                "rating_1_to_5", "per_meal_visit")
            add(f"{path}.cuisine", "restaurants", entity, "cuisine", restaurant.cuisine,
                "cuisine_label", "per_restaurant")
            add(f"{path}.price_level", "restaurants", entity, "price_level", restaurant.price_level,
                "ordinal_1_to_5", "per_restaurant")
            add(f"{path}.estimated_price", "restaurants", entity, "estimated_price",
                restaurant.estimated_price, "USD_per_person_meal_estimate", "per_person_meal",
                currency="USD", default_quality="estimated",
                context={"formula": "restaurant_meal_base_usd + price_level * restaurant_meal_per_level_usd",
                    "source_fact": f"{path}.price_level",
                    "restaurant_meal_base_usd": _meal_pricing()[0],
                    "restaurant_meal_per_level_usd": _meal_pricing()[1],
                    "estimation_policy_version": "pts_restaurant_price_level/1.0"})
        add(f"days[{day_index}].travel_time_min", "local_mobility", f"day:{day.day}",
            "travel_time_min", day.travel_time_min, "minutes", "daily_total_route",
            context={"routing_source": candidate.routing_source or "unknown"})
        add(f"days[{day_index}].transport_cost", "local_mobility", f"day:{day.day}",
            "transport_cost", day.transport_cost, "USD_estimate", "daily_total_route",
            currency="USD", default_quality="estimated",
            context={"transport_options": day.transport_options})
    for leg, flight in (("flight", candidate.flight), ("return_flight", candidate.return_flight)):
        if flight is None:
            continue
        entity = f"flight:{flight.flight_id}"
        add(f"{leg}.price", "flights", entity, "price", flight.price,
            "USD_per_traveler_leg_assumed", "flight_leg", currency="USD",
            context={"party_scope": "solver_multiplies_by_occupancy",
                "original_currency": "not_stored"})
        for field in ("departure_time", "arrival_time"):
            add(f"{leg}.{field}", "flights", entity, field, getattr(flight, field),
                "local_time_string", "flight_leg",
                context={"timezone": "not_stored"})
    if used != set(supplied):
        raise ValueError(f"Evidence paths not in candidate: {sorted(set(supplied) - used)}")
    return CandidateFactSnapshot(candidate_id=candidate_id,
        candidate_revision=candidate_revision, ir_snapshot_id=ir.snapshot_context.snapshot_id,
        itinerary_digest=_digest(candidate.model_dump(mode="json")), facts=tuple(facts),
        validation_warnings=("Model-only origins are unknown; hash is not source authenticity",))

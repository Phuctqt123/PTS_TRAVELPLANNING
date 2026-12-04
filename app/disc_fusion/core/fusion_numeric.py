"""Scalar measurement normalization and exact interval intersection for Fusion."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
from typing import Any

from app.disc_fusion.models.fusion import FusionValidationError

UNITS = {"m": ("distance", Decimal("0.001"), "km"), "km": ("distance", Decimal(1), "km"),
         "seconds": ("duration", Decimal(1), "seconds"), "minutes": ("duration", Decimal(60), "seconds"),
         "hours": ("duration", Decimal(3600), "seconds")}
NONNEGATIVE = {"total_cost", "daily_cost", "travel_distance", "daily_travel_distance", "transfer_minutes", "duration", "hotel_rating", "restaurant_rating", "attraction_count", "party_size"}
COUNT_TARGETS = {"attraction_count", "party_size", "food_experience_count"}
DISTANCE_TARGETS = {"travel_distance", "daily_travel_distance", "elevation_change"}
DURATION_TARGETS = {"transfer_minutes", "duration", "travel_duration", "route_leg_duration"}
MONEY_TARGETS = {"total_cost", "daily_cost", "dining_budget", "hotel_budget"}


def decimal_value(value: Any, field: str) -> Decimal:
    if isinstance(value, bool):
        raise FusionValidationError("invalid_numeric", field, "Boolean is not a numeric quantity")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise FusionValidationError("invalid_numeric", field, "Expected a finite number") from None
    if not number.is_finite():
        raise FusionValidationError("invalid_numeric", field, "Expected a finite number")
    return number


def normalize_requirement(req: Any, *, party_size: int | None, exchange_rates: dict[str, Any]) -> dict[str, Any]:
    """Return non-lossy original and normalized measurement fields."""
    result = {"original_value": req.value, "original_unit": req.unit, "normalized_value": req.value,
              "normalized_unit": req.unit, "original_measurement_scope": req.measurement_scope,
              "normalized_measurement_scope": req.measurement_scope, "period": req.period,
              "aggregation_scope": req.aggregation_scope, "temporal_scope": req.temporal_scope,
              "entity_reference": req.entity_reference, "rating_scale": req.rating_scale,
              "normalization_status": "identity", "normalization_evidence": []}
    if req.operator not in {"gte", "gt", "lte", "lt", "eq", "neq"} or req.value is None or isinstance(req.value, bool):
        return result
    if req.target not in (MONEY_TARGETS | DISTANCE_TARGETS | DURATION_TARGETS | COUNT_TARGETS) and not req.target.endswith("rating"):
        result["normalization_status"] = "pending_semantic_validation"
        return result
    value = decimal_value(req.value, f"requirements.{req.id}.value")
    if req.target in NONNEGATIVE and value < 0:
        raise FusionValidationError("invalid_numeric", f"requirements.{req.id}.value", "Negative value is invalid for this target")
    if req.target in COUNT_TARGETS and value != value.to_integral_value():
        raise FusionValidationError("invalid_numeric", f"requirements.{req.id}.value", "Count must be integral")
    unit = req.unit
    if req.target in DISTANCE_TARGETS or req.target in DURATION_TARGETS:
        dimension = "distance" if req.target in DISTANCE_TARGETS else "duration"
        if unit not in UNITS or UNITS[unit][0] != dimension:
            raise FusionValidationError("invalid_unit", f"requirements.{req.id}.unit", f"Expected {dimension} unit")
        _, multiplier, normalized_unit = UNITS[unit]
        value *= multiplier
        result.update(normalized_value=str(value), normalized_unit=normalized_unit,
                      normalization_status="converted" if multiplier != 1 else "identity")
        if multiplier != 1:
            result["normalization_evidence"].append({"source": "unit_registry", "factor": str(multiplier)})
    elif req.target in MONEY_TARGETS:
        if isinstance(req.value, float):
            raise FusionValidationError("invalid_numeric", f"requirements.{req.id}.value", "Currency value must be integer or exact decimal string")
        if not isinstance(unit, str) or len(unit) != 3 or not unit.isalpha() or not unit.isupper():
            raise FusionValidationError("invalid_unit", f"requirements.{req.id}.unit", "Expected ISO-like uppercase currency code")
        if value != value.to_integral_value() and unit == "VND":
            raise FusionValidationError("invalid_numeric", f"requirements.{req.id}.value", "VND amount must be integral")
        scope = req.measurement_scope
        if req.target == "total_cost" and scope is None:
            scope = "per_group"
            result["normalized_measurement_scope"] = scope
            result["normalization_status"] = "documented_default"
            result["normalization_evidence"].append({"source": "target_ontology.total_cost", "note": "total_cost denotes group trip total unless a measurement scope is explicit"})
        if req.target == "total_cost" and req.period is None:
            result["period"] = "per_trip"
        if scope == "per_person":
            if party_size is None:
                result["normalization_status"] = "unresolved_party_size"
            else:
                result["normalized_value"] = str(value * party_size)
                result["normalized_measurement_scope"] = "per_group"
                result["normalization_status"] = "converted"
                result["normalization_evidence"].append({"source": "trip_context.party_size", "factor": str(party_size), "note": "aggregate cap retains individual semantics"})
        if unit != "VND":
            rate = exchange_rates.get(unit)
            if rate is None:
                result["normalization_status"] = "unresolved_currency_conversion"
            else:
                amount = Decimal(str(result["normalized_value"])) * decimal_value(rate["rate"], f"exchange_rates.{unit}")
                result["normalized_value"] = str(amount)
                result["normalized_unit"] = "VND"
                result["normalization_status"] = "converted"
                result["normalization_evidence"].append({"source": rate["source"], "factor": str(rate["rate"])})
        if result["normalization_status"] in {"identity", "documented_default"}:
            result["normalized_value"] = str(value)
    elif req.target.endswith("rating"):
        rating_scales = {"0-5": (Decimal(0), Decimal(5)), "0-10": (Decimal(0), Decimal(10)),
                         "1-5": (Decimal(1), Decimal(5)), "1-10": (Decimal(1), Decimal(10))}
        if not req.rating_scale or req.rating_scale not in rating_scales:
            result["normalization_status"] = "unresolved_rating_scale"
        else:
            minimum, maximum = rating_scales[req.rating_scale]
            if value < minimum or value > maximum:
                raise FusionValidationError("invalid_numeric", f"requirements.{req.id}.value", "Rating is outside declared scale")
            result["normalized_value"] = str(value)
            result["normalized_unit"] = req.rating_scale
    elif req.target in COUNT_TARGETS:
        if unit not in (None, "count"):
            raise FusionValidationError("invalid_unit", f"requirements.{req.id}.unit", "Expected count")
        result["normalized_value"] = str(value)
        result["normalized_unit"] = "count"
    else:
        result["normalization_status"] = "pending_semantic_validation"
    return result


def _identity(req: Any, normalized: dict[str, Any]) -> tuple[Any, ...] | None:
    if normalized["normalization_status"].startswith("unresolved") or normalized["normalization_status"] == "pending_semantic_validation":
        return None
    if req.entity_reference is None and req.target not in MONEY_TARGETS | DISTANCE_TARGETS | DURATION_TARGETS | COUNT_TARGETS:
        return None
    return (req.target, req.category, req.entity_reference, req.aggregation_scope,
            req.temporal_scope, normalized["normalized_unit"], normalized["normalized_measurement_scope"], normalized["period"], req.rating_scale)


def _empty(bounds: list[tuple[str, Decimal]], *, integer_domain: bool = False) -> tuple[bool, dict[str, Any]]:
    lower, upper = None, None
    lower_strict = upper_strict = False
    excluded: set[Decimal] = set()
    for op, value in bounds:
        if op in {"gte", "gt", "eq"}:
            strict = op == "gt"
            if lower is None or value > lower or (value == lower and strict):
                lower, lower_strict = value, strict
        if op in {"lte", "lt", "eq"}:
            strict = op == "lt"
            if upper is None or value < upper or (value == upper and strict):
                upper, upper_strict = value, strict
        if op == "neq":
            excluded.add(value)
    contradiction = lower is not None and upper is not None and (lower > upper or (lower == upper and (lower_strict or upper_strict or lower in excluded)))
    if integer_domain and lower is not None and upper is not None and not contradiction:
        first = int(lower.to_integral_value(rounding=ROUND_CEILING))
        last = int(upper.to_integral_value(rounding=ROUND_FLOOR))
        if lower_strict and Decimal(first) == lower:
            first += 1
        if upper_strict and Decimal(last) == upper:
            last -= 1
        contradiction = first > last or (last - first + 1 <= len(excluded) and
                                         all(Decimal(value) in excluded for value in range(first, last + 1)))
    interval = {"lower": str(lower) if lower is not None else None, "lower_inclusive": not lower_strict,
                "upper": str(upper) if upper is not None else None, "upper_inclusive": not upper_strict,
                "excluded_values": sorted(str(x) for x in excluded)}
    return contradiction, interval


def numeric_conflicts(requirements: list[Any], normalized: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    hard: dict[tuple, list[Any]] = defaultdict(list)
    soft: dict[tuple, list[Any]] = defaultdict(list)
    pending = []
    for req in requirements:
        if req.operator not in {"gte", "gt", "lte", "lt", "eq", "neq"} or isinstance(req.value, bool) or req.target not in (MONEY_TARGETS | DISTANCE_TARGETS | DURATION_TARGETS | COUNT_TARGETS) and not req.target.endswith("rating"):
            continue
        norm = normalized[req.id]
        identity = _identity(req, norm)
        if identity is None:
            pending.append({"status": "pending_data_validation", "requirement": req.id, "reason": norm["normalization_status"]})
            continue
        (hard if req.modality in {"must", "must_not"} else soft)[identity].append(req)
    contradictions, intervals = [], []
    for identity, group in hard.items():
        invert = {"gte": "lt", "gt": "lte", "lte": "gt", "lt": "gte", "eq": "neq", "neq": "eq"}
        values = [(invert[r.operator] if r.modality == "must_not" else r.operator,
                   Decimal(str(normalized[r.id]["normalized_value"]))) for r in group]
        integer_domain = identity[0] in COUNT_TARGETS
        contradictory, interval = _empty(values, integer_domain=integer_domain)
        record = {"identity": list(identity), "requirements": [r.id for r in group], "effective_interval": interval}
        if contradictory:
            contradictions.append({"status": "numeric_mandatory_contradiction", **record})
        else:
            intervals.append(record)
        for soft_req in soft.get(identity, []):
            soft_bounds = values + [(invert[soft_req.operator] if soft_req.modality == "should_not" else soft_req.operator,
                                     Decimal(str(normalized[soft_req.id]["normalized_value"]))) ]
            if not contradictory and _empty(soft_bounds, integer_domain=integer_domain)[0]:
                pending.append({"status": "mandatory_soft_conflict", "requirements": [*[r.id for r in group], soft_req.id]})
    return contradictions, intervals, pending

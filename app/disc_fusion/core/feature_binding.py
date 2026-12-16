"""Opt-in, non-authoritative feature diagnostics for completed PTS itineraries.

No function in this module is called by the production selector. All weights come
from a verified IR; missing support retains its original preference mass.
"""
from __future__ import annotations

from copy import deepcopy
import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR
from app.disc_fusion.models.schemas import CATEGORY_ORDER, CRITERION_ORDER
from app.disc_fusion.core.criterion_policy import (
    PROJECTION_POLICY_VERSION, binding_capability,
)
from app.disc_fusion.core.candidate_facts import (
    CandidateFactSnapshot, extract_candidate_fact_snapshot,
)
from app.schemas.travel import Itinerary


FEATURE_POLICY_VERSION = "pts_itinerary_cross_category/2.0"
CONSERVATIVE_QUALITY_POLICY = "conservative_fact_quality/1.0"
HISTORICAL_QUALITY_POLICY = "historical_compatibility/1.0"
CATEGORY_RATING_POLICY = "category_specific_rating/1.0"
COMMON_RATING_POLICY = "common_fixed_rating_1_to_5/1.0"
RATING_REFERENCE_MIN = 3.0  # Inherited attraction DISC heuristic, not calibrated.
RATING_REFERENCE_SPAN = 2.0
ADMISSION_REFERENCE_USD = 40.0  # Inherited attraction DISC heuristic.
_CAPABILITY = Literal["bound", "pending_binding", "unavailable", "not_applicable"]
_EVALUATION = Literal["available", "missing", "invalid", "not_applicable", "pending_binding"]


class BindingDefinition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    category: str
    criterion: str
    semantic: str
    applicability: str
    binding_status: _CAPABILITY
    required_facts: tuple[str, ...]
    evaluation_scope: str
    direction: str
    normalization: str
    overlap_note: str
    policy_version: str = FEATURE_POLICY_VERSION


_DEFINITIONS: dict[str, tuple[tuple[str, _CAPABILITY, tuple[str, ...], str, str, str], ...]] = {
    "flights": (
        ("Flight attribute preference", "pending_binding", ("flight.airline",), "flight_leg", "unresolved", "No verified attribute preference rule"),
        ("Flight provider rating", "unavailable", (), "flight_leg", "none", "No rating fact"),
        ("Flight price suitability", "pending_binding", ("flight.price",), "flight_leg", "unresolved", "No flight cost reference"),
        ("Flight diversity", "not_applicable", (), "flight_leg", "none", "One leg is not a diversity collection"),
        ("Flight duration suitability", "pending_binding", ("flight.departure_time", "flight.arrival_time"), "flight_leg", "unresolved", "No verified duration or timezone policy"),
    ),
    "accommodation": (
        ("Lodging attribute preference", "pending_binding", ("days[].hotel.room_type", "days[].hotel.tags"), "hotel", "unresolved", "No verified preference match"),
        ("Hotel rating", "bound", ("days[].hotel.rating",), "distinct_hotel_collection", "mean_rating_1_to_5", "May overlap a hotel-rating requirement"),
        ("Hotel cost suitability", "pending_binding", ("days[].hotel.price_per_night",), "hotel", "unresolved", "No hotel cost reference"),
        ("Hotel diversity", "not_applicable", (), "hotel", "none", "Repeated nights at one hotel are not variety"),
        ("Hotel location suitability", "pending_binding", ("days[].hotel.lat", "days[].hotel.lon"), "hotel", "unresolved", "No verified location reference"),
    ),
    "restaurants": (
        ("Cuisine preference", "pending_binding", ("days[].lunch.cuisine",), "meal_collection", "unresolved", "No verified cuisine match policy"),
        ("Restaurant rating", "bound", ("days[].breakfast/lunch/dinner.rating",), "meal_visit_collection", "mean_rating_1_to_5", "May overlap restaurant-rating requirement"),
        ("Dining cost suitability", "pending_binding", ("days[].lunch.price_level",), "meal_collection", "unresolved", "Price level is not an observed bill"),
        ("Cuisine diversity", "bound", ("days[].breakfast/lunch/dinner.cuisine",), "distinct_restaurant_collection", "normalized_simpson_cuisine", "Repeated restaurant IDs are one identity"),
        ("Dining route suitability", "pending_binding", ("days[].lunch.lat", "days[].lunch.lon"), "meal_collection", "unresolved", "No verified meal-route allocation"),
    ),
    "attractions": (
        ("Positive visit-type match", "bound", ("effective_preferences.visit_type", "days[].attractions[].tags"), "attraction_collection", "mean_item_match", "May overlap visit-type requirements"),
        ("Attraction rating", "bound", ("days[].attractions[].rating",), "attraction_collection", "mean_clipped_rating", "May overlap existing PTS rating term"),
        ("Admission affordability", "bound", ("days[].attractions[].price",), "attraction_collection", "mean_clipped_admission", "May overlap total-cost requirements and price_first"),
        ("Attraction theme diversity", "pending_binding", ("days[].attractions[].tags",), "attraction_collection", "unresolved", "No approved itinerary-level variety binding"),
        ("Attraction route compactness", "pending_binding", ("days[].travel_time_min",), "attraction_collection", "unresolved", "Routing source and day reference differ"),
    ),
    "local_mobility": (
        ("Transport mode preference", "pending_binding", ("days[].transport_mode",), "route_collection", "unresolved", "No verified mode preference binding"),
        ("Transport provider rating", "unavailable", (), "route_collection", "none", "No rating fact"),
        ("Transport cost suitability", "pending_binding", ("days[].transport_cost",), "route_collection", "unresolved", "Cost can be estimated; no reference"),
        ("Transport diversity", "not_applicable", (), "route_collection", "none", "Mode variety is not established preference"),
        ("Travel time suitability", "pending_binding", ("days[].travel_time_min",), "route_collection", "unresolved", "No approved time reference"),
    ),
}


def binding_registry() -> dict[tuple[str, str], BindingDefinition]:
    """All 25 policy entries, including deliberately unsupported semantics."""
    registry = {}
    for category in CATEGORY_ORDER:
        for criterion, entry in zip(CRITERION_ORDER, _DEFINITIONS[category], strict=True):
            semantic, declared_status, facts, scope, normalization, overlap = entry
            status = binding_capability(category, criterion)
            if declared_status != status:
                raise ValueError(f"Binding policy drift: {category}.{criterion}")
            registry[(category, criterion)] = BindingDefinition(
                category=category, criterion=criterion, semantic=semantic,
                applicability="applicable" if status != "not_applicable" else "not_applicable",
                binding_status=status, required_facts=facts, evaluation_scope=scope,
                direction="higher_is_better" if status == "bound" else "not_defined",
                normalization=normalization, overlap_note=overlap)
    return registry


class CandidateFeatureEvaluation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    candidate_id: str = Field(min_length=1)
    ir_snapshot_id: str
    fact_snapshot_id: str | None = None
    quality_policy_version: str = CONSERVATIVE_QUALITY_POLICY
    normalization_policy_version: str = CATEGORY_RATING_POLICY
    projection_policy_version: str = PROJECTION_POLICY_VERSION
    feature_policy_version: str = FEATURE_POLICY_VERSION
    category: str
    criterion: str
    binding_status: _CAPABILITY
    evaluation_status: _EVALUATION
    raw_value: float | None = None
    raw_unit: str | None = None
    currency: str | None = None
    fact_scope: str | None = None
    fact_origin: str | None = None
    normalized_value: float | None = None
    source_fact_references: tuple[str, ...] = ()
    fact_quality_statuses: tuple[str, ...] = ()
    normalization_metadata: dict[str, Any] = Field(default_factory=dict)
    missing_reason: str | None = None
    overlap_references: tuple[str, ...] = ()

    @model_validator(mode="after")
    def valid_score(self) -> "CandidateFeatureEvaluation":
        if self.evaluation_status == "available":
            if (self.normalized_value is None or not math.isfinite(self.normalized_value)
                    or not 0 <= self.normalized_value <= 1):
                raise ValueError("Available feature requires a finite score in [0,1]")
        elif self.normalized_value is not None:
            raise ValueError("Unresolved feature cannot have a normalized score")
        if self.raw_value is not None and not math.isfinite(self.raw_value):
            raise ValueError("Raw feature value must be finite")
        return self


class CandidateFactContext(BaseModel):
    """PTS internal fact contract; external currency/scope requires adaptation first."""
    model_config = ConfigDict(frozen=True, extra="forbid")
    price_currency: Literal["USD"] = "USD"
    attraction_price_scope: Literal["entry_fee"] = "entry_fee"


class UtilityEvaluation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    candidate_id: str
    ir_snapshot_id: str
    fact_snapshot_id: str | None = None
    quality_policy_version: str = CONSERVATIVE_QUALITY_POLICY
    normalization_policy_version: str = CATEGORY_RATING_POLICY
    projection_policy_version: str = PROJECTION_POLICY_VERSION
    feature_policy_version: str = FEATURE_POLICY_VERSION
    features: tuple[CandidateFeatureEvaluation, ...]
    category_contributions: dict[str, float]
    criterion_contributions: dict[str, dict[str, float]]
    applicable_mass: float
    evaluated_mass: float
    unresolved_mass: float
    known_contribution: float
    lower_bound: float
    upper_bound: float
    utility_score: float | None
    completeness: Literal["complete", "partial"]
    comparison_eligible: bool
    unresolved_reasons: tuple[str, ...]


class CommonSupportComparison(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    candidate_ids: tuple[str, str]
    quality_policy_version: str = CONSERVATIVE_QUALITY_POLICY
    normalization_policy_version: str = CATEGORY_RATING_POLICY
    common_support: tuple[tuple[str, str], ...]
    common_mass: float
    partial_scores: dict[str, float]
    discarded_mass: float
    bound_dominance: str | None
    status: Literal["complete", "partial"]


class CandidateSetEligibility(BaseModel):
    """Research-only candidate-set decision gate, downstream of hard feasibility."""
    model_config = ConfigDict(frozen=True, extra="forbid")
    candidate_ids: tuple[str, ...]
    status: Literal["complete_comparable", "strict_interval_dominance",
        "partial_common_support", "unresolved_comparison",
        "invalid_comparison_context", "unsupported_feature_policy",
        "incompatible_fact_quality"]
    winner_id: str | None = None
    common_support_mass: float = 0.0
    numerical_tolerance: float
    reason: str


def _verified_ir(raw: FusedPreferenceConstraintIR | dict[str, Any]) -> FusedPreferenceConstraintIR:
    ir = FusedPreferenceConstraintIR.model_validate(raw)
    ir.verify_snapshot()
    return ir


def projected_criterion_weights(ir: FusedPreferenceConstraintIR | dict[str, Any]) -> dict[str, dict[str, float]]:
    """Read Fusion's canonical effective vectors; absent categories stay absent."""
    verified = _verified_ir(ir)
    return deepcopy(verified.effective_criterion_weights)


OVERLAP_REGISTRY = {
    ("attractions", "attribute_match"): {"visit_type"},
    ("attractions", "rating"): {"attraction_rating", "rating"},
    ("attractions", "budget"): {"total_cost", "daily_cost", "attraction_cost"},
    ("accommodation", "rating"): {"hotel_rating", "rating"},
    ("restaurants", "rating"): {"restaurant_rating", "rating"},
    ("restaurants", "diversity"): {"cuisine"},
    # Both route features would consume shared daily travel time if activated.
    ("attractions", "compactness"): {"travel_time", "transfer_minutes"},
    ("local_mobility", "compactness"): {"travel_time", "transfer_minutes"},
}


def _overlaps(ir: FusedPreferenceConstraintIR, category: str, criterion: str) -> tuple[str, ...]:
    targets = OVERLAP_REGISTRY.get((category, criterion), set())
    references = [f"constraint:{candidate['constraint_id']}" for candidate in ir.constraint_candidates
        if candidate.get("target") in targets and candidate.get("category") in {None, category}]
    if criterion == "budget" and ir.priority_policy.price_first:
        references.append("priority:price_first")
    if (category, criterion) in {("attractions", "compactness"), ("local_mobility", "compactness")}:
        references.append("shared_fact:days[].travel_time_min")
    return tuple(sorted(set(references)))


def _attraction_feature(ir: FusedPreferenceConstraintIR, candidate_id: str,
                        itinerary: Itinerary, criterion: str,
                        normalization_policy: str) -> CandidateFeatureEvaluation:
    paths = [(f"days[{day_index}].attractions[{item_index}]", item)
        for day_index, day in enumerate(itinerary.days)
        for item_index, item in enumerate(day.attractions)]
    snapshot_id = ir.snapshot_context.snapshot_id
    base = {"candidate_id": candidate_id, "ir_snapshot_id": snapshot_id,
        "category": "attractions", "criterion": criterion, "binding_status": "bound",
        "fact_scope": "attraction_visit_collection",
        "fact_origin": "candidate_model_provider_origin_unverified",
        "overlap_references": _overlaps(ir, "attractions", criterion)}
    if not paths:
        return CandidateFeatureEvaluation(**base, evaluation_status="missing",
            missing_reason="No observed attractions")
    field = {"attribute_match": "tags", "rating": "rating", "budget": "price"}[criterion]
    references = tuple(f"{path}.{field}" for path, _ in paths)
    if criterion == "attribute_match":
        positive = {str(pref["effective_value"]).strip().casefold() for pref in ir.effective_preferences
            if pref["status"] == "active" and pref["category"] == "attractions"
            and pref["target"] == "visit_type" and pref["polarity"] == "positive"
            and isinstance(pref["effective_value"], str)}
        negative = [pref for pref in ir.effective_preferences
            if pref["status"] == "active" and pref["category"] == "attractions"
            and pref["target"] == "visit_type" and pref["polarity"] == "negative"]
        scopes = {str(pref["effective_value"]) for pref in ir.effective_preferences
            if pref["status"] == "active" and pref["category"] == "attractions"
            and pref["target"] == "preference_scope"}
        if negative:
            return CandidateFeatureEvaluation(**base, evaluation_status="pending_binding",
                source_fact_references=references, missing_reason="Negative visit-type scoring is not bound")
        if not positive or len(scopes) != 1 or next(iter(scopes)) not in {"specialized", "general"}:
            return CandidateFeatureEvaluation(**base, evaluation_status="missing",
                source_fact_references=references, missing_reason="Positive visit types or preference scope unavailable")
        scope = next(iter(scopes))
        values = []
        for _, item in paths:
            if not isinstance(item.tags, list) or any(not isinstance(tag, str) for tag in item.tags):
                return CandidateFeatureEvaluation(**base, evaluation_status="invalid",
                    source_fact_references=references, missing_reason="Invalid attraction tags")
            observed = {tag.strip().casefold() for tag in item.tags}
            overlap = len(positive & observed)
            values.append(overlap / len(positive) if scope == "specialized" else min(1.0, overlap / 2.0))
        score = sum(values) / len(values)
        return CandidateFeatureEvaluation(**base, evaluation_status="available",
            raw_value=score, raw_unit="match_fraction", normalized_value=score,
            source_fact_references=references,
            normalization_metadata={"formula": "mean item match; specialized=overlap/liked_count; general=min(1,overlap/2)",
                "liked_count": len(positive), "item_count": len(values), "bounds": [0, 1],
                "clipping": "per_item", "policy_version": FEATURE_POLICY_VERSION})
    raw = [getattr(item, field) for _, item in paths]
    if any(value is None for value in raw):
        return CandidateFeatureEvaluation(**base, evaluation_status="missing",
            source_fact_references=references, missing_reason=f"Missing attraction {field}")
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) or value < 0 or (criterion == "rating" and value > 5)
           for value in raw):
        return CandidateFeatureEvaluation(**base, evaluation_status="invalid",
            source_fact_references=references, missing_reason=f"Invalid attraction {field}")
    average = sum(raw) / len(raw)
    if criterion == "rating":
        if normalization_policy == COMMON_RATING_POLICY:
            if any(value < 1 for value in raw):
                return CandidateFeatureEvaluation(**base, evaluation_status="invalid",
                    source_fact_references=references,
                    missing_reason="Common 1..5 rating policy excludes values below 1")
            scores = [(value - 1.0) / 4.0 for value in raw]
            reference = "(rating-1)/4 per item"
        else:
            scores = [min(1.0, max(0.0, (value - RATING_REFERENCE_MIN) / RATING_REFERENCE_SPAN)) for value in raw]
            reference = "clip((rating-3)/2,0,1) per item"
        unit = "rating_0_to_5"
    else:
        scores = [min(1.0, max(0.0, 1.0 - value / ADMISSION_REFERENCE_USD)) for value in raw]
        unit, reference = "USD_per_attraction_entry", "clip(1-price_usd/40,0,1) per item"
    return CandidateFeatureEvaluation(**base, evaluation_status="available", raw_value=average,
        raw_unit=unit, currency="USD" if criterion == "budget" else None,
        normalized_value=sum(scores) / len(scores), source_fact_references=references,
        normalization_metadata={"formula": f"mean({reference})", "item_count": len(raw),
            "reference": ("1..5 common rating" if normalization_policy == COMMON_RATING_POLICY
                else "3..5 rating") if criterion == "rating" else "40 USD admission",
            "reference_origin": "DISC heuristic, not empirically calibrated",
            "bounds": [0, 1], "clipping": "per_item",
            "policy_version": FEATURE_POLICY_VERSION})


def _category_feature(ir: FusedPreferenceConstraintIR, candidate_id: str,
                      itinerary: Itinerary, category: str,
                      criterion: str) -> CandidateFeatureEvaluation:
    """Read PTS hotel and meal facts without inferring missing provider metadata."""
    if category == "accommodation":
        paths = [(f"days[{i}].hotel", day.hotel) for i, day in enumerate(itinerary.days)
            if day.hotel is not None]
        # One hotel repeated across nights is one rating observation.
        unique = {}
        for path, hotel in paths:
            previous = unique.setdefault(hotel.hotel_id, (path, hotel))
            if previous[1].rating != hotel.rating:
                return CandidateFeatureEvaluation(candidate_id=candidate_id,
                    ir_snapshot_id=ir.snapshot_context.snapshot_id,
                    category=category, criterion=criterion, binding_status="bound",
                    evaluation_status="invalid", fact_scope="distinct_hotel_collection",
                    fact_origin="candidate_model_provider_reported_or_imputed",
                    source_fact_references=(f"{previous[0]}.rating", f"{path}.rating"),
                    missing_reason="Same hotel ID has conflicting ratings")
        paths = list(unique.values())
        field = "rating"
        scope = "distinct_hotel_collection"
    else:
        paths = [(f"days[{i}].{meal}", restaurant)
            for i, day in enumerate(itinerary.days)
            for meal in ("breakfast", "lunch", "dinner")
            if (restaurant := getattr(day, meal)) is not None]
        field = "cuisine" if criterion == "diversity" else "rating"
        scope = "distinct_restaurant_collection" if criterion == "diversity" else "meal_visit_collection"
    base = {"candidate_id": candidate_id,
        "ir_snapshot_id": ir.snapshot_context.snapshot_id,
        "category": category, "criterion": criterion,
        "binding_status": "bound", "fact_scope": scope,
        "fact_origin": "candidate_model_provider_reported_or_imputed",
        "overlap_references": _overlaps(ir, category, criterion)}
    if not paths:
        return CandidateFeatureEvaluation(**base, evaluation_status="missing",
            missing_reason=f"No {category} candidate facts")
    refs = tuple(f"{path}.{field}" for path, _ in paths)
    if criterion == "rating":
        ratings = [item.rating for _, item in paths]
        if any(value is None for value in ratings):
            return CandidateFeatureEvaluation(**base, evaluation_status="missing",
                source_fact_references=refs, missing_reason="Rating absent")
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) or not 1 <= value <= 5 for value in ratings):
            return CandidateFeatureEvaluation(**base, evaluation_status="invalid",
                source_fact_references=refs, missing_reason="Rating outside provider 1..5 scale")
        values = [(value - 1.0) / 4.0 for value in ratings]
        return CandidateFeatureEvaluation(**base, evaluation_status="available",
            raw_value=sum(ratings) / len(ratings), raw_unit="rating_1_to_5",
            normalized_value=sum(values) / len(values),
            source_fact_references=refs,
            normalization_metadata={"formula": "mean((rating-1)/4)",
                "reference": "provider rating scale 1..5", "item_count": len(ratings),
                "bounds": [0, 1], "clipping": "none", "policy_version": FEATURE_POLICY_VERSION})
    # Cuisine is a single provider category string, not a semantic embedding.
    by_id = {}
    for _, restaurant in paths:
        cuisine = restaurant.cuisine.strip().casefold() if isinstance(restaurant.cuisine, str) else ""
        if not cuisine:
            return CandidateFeatureEvaluation(**base, evaluation_status="missing",
                source_fact_references=refs, missing_reason="Cuisine absent")
        if "|" in cuisine or "," in cuisine:
            return CandidateFeatureEvaluation(**base, evaluation_status="pending_binding",
                source_fact_references=refs, missing_reason="Multiple cuisine labels have no policy")
        previous = by_id.setdefault(restaurant.restaurant_id, cuisine)
        if previous != cuisine:
            return CandidateFeatureEvaluation(**base, evaluation_status="invalid",
                source_fact_references=refs, missing_reason="Same restaurant ID has conflicting cuisine")
    n = len(by_id)
    counts = {label: list(by_id.values()).count(label) for label in set(by_id.values())}
    score = 0.0 if n == 1 else n / (n - 1) * (1 - sum((count / n) ** 2 for count in counts.values()))
    score = min(1.0, max(0.0, score))
    return CandidateFeatureEvaluation(**base, evaluation_status="available",
        raw_value=float(len(counts)), raw_unit="distinct_cuisine_count",
        normalized_value=score, source_fact_references=refs,
        normalization_metadata={"formula": "n/(n-1)*(1-sum((count/n)^2)); n=1 -> 0",
            "deduplication": "restaurant_id", "distinct_restaurants": n,
            "cuisine_counts": counts, "bounds": [0, 1],
            "policy_version": FEATURE_POLICY_VERSION})


def _quality_gate(feature: CandidateFeatureEvaluation,
                  snapshot: CandidateFactSnapshot,
                  policy: str) -> CandidateFeatureEvaluation:
    facts = snapshot.by_id()
    references = feature.source_fact_references
    qualities = tuple(facts[ref].quality_status if ref in facts else "missing"
        for ref in references)
    data = feature.model_dump(mode="python")
    data.update(fact_snapshot_id=snapshot.fact_snapshot_id,
        quality_policy_version=policy, fact_quality_statuses=qualities)
    if feature.evaluation_status == "available" and policy == CONSERVATIVE_QUALITY_POLICY:
        ineligible = [ref for ref in references if ref not in facts or
            facts[ref].availability_status != "available" or
            facts[ref].quality_status not in {"observed", "provider_reported", "derived"} or
            (facts[ref].currency is not None and
                facts[ref].quality_status == "provider_reported" and
                facts[ref].provenance.source_currency != facts[ref].currency)]
        if ineligible:
            data.update(evaluation_status="missing", normalized_value=None,
                missing_reason="Ineligible fact quality: " + ", ".join(ineligible))
    return CandidateFeatureEvaluation.model_validate(data)


def evaluate_shadow_candidate(ir: FusedPreferenceConstraintIR | dict[str, Any],
                              candidate_id: str, itinerary: Itinerary,
                              fact_context: CandidateFactContext | dict[str, Any] | None = None,
                              *, fact_snapshot: CandidateFactSnapshot | dict[str, Any] | None = None,
                              quality_policy: str = CONSERVATIVE_QUALITY_POLICY,
                              normalization_policy: str = CATEGORY_RATING_POLICY) -> UtilityEvaluation:
    """Evaluate validated PTS facts under an explicit shadow quality policy."""
    verified = _verified_ir(ir)
    CandidateFactContext.model_validate(fact_context or {})
    if quality_policy not in {CONSERVATIVE_QUALITY_POLICY, HISTORICAL_QUALITY_POLICY}:
        raise ValueError("Unsupported feature quality policy")
    if normalization_policy not in {CATEGORY_RATING_POLICY, COMMON_RATING_POLICY}:
        raise ValueError("Unsupported rating normalization policy")
    if not isinstance(candidate_id, str) or not candidate_id.strip():
        raise ValueError("A stable candidate ID is required")
    observed = Itinerary.model_validate(itinerary.model_dump(mode="json"))
    snapshot = (CandidateFactSnapshot.model_validate(fact_snapshot)
        if fact_snapshot is not None else extract_candidate_fact_snapshot(verified, candidate_id, observed))
    snapshot.verify(verified, candidate_id, observed)
    registry = binding_registry()
    features: list[CandidateFeatureEvaluation] = []
    category_contributions = {category: 0.0 for category in CATEGORY_ORDER}
    criterion_contributions = {category: {} for category in CATEGORY_ORDER}
    unresolved_reasons = []
    evaluated_mass = known = 0.0
    for category in CATEGORY_ORDER:
        category_weight = verified.effective_category_weights[category]
        vector = verified.effective_criterion_weights.get(category)
        if category_weight > 0 and vector is None:
            unresolved_reasons.append(f"{category}:criterion_vector_unavailable")
        if category_weight > 0 and vector:
            for unknown in sorted(set(vector) - set(CRITERION_ORDER)):
                if vector[unknown] > 0:
                    unresolved_reasons.append(f"{category}:{unknown}:unregistered_criterion")
        for criterion in CRITERION_ORDER:
            definition = registry[(category, criterion)]
            base = {"candidate_id": candidate_id,
                "ir_snapshot_id": verified.snapshot_context.snapshot_id,
                "category": category, "criterion": criterion,
                "binding_status": definition.binding_status}
            if category_weight == 0 or verified.category_applicability[category] == "not_applicable":
                feature = CandidateFeatureEvaluation(**base, evaluation_status="not_applicable",
                    missing_reason="Category excluded for this request")
            elif definition.binding_status != "bound" or vector is None:
                feature = CandidateFeatureEvaluation(**base,
                    evaluation_status="not_applicable" if definition.binding_status == "not_applicable" else "pending_binding",
                    missing_reason=definition.overlap_note if vector is not None else "Criterion vector unavailable")
            elif category == "attractions":
                feature = _attraction_feature(verified, candidate_id, observed, criterion,
                    normalization_policy)
            else:
                feature = _category_feature(verified, candidate_id, observed, category, criterion)
            feature = _quality_gate(feature, snapshot, quality_policy)
            feature = CandidateFeatureEvaluation.model_validate({**feature.model_dump(mode="python"),
                "normalization_policy_version": normalization_policy})
            features.append(feature)
            weight = category_weight * (vector or {}).get(criterion, 0.0)
            if weight > 0:
                if feature.evaluation_status == "available":
                    contribution = weight * feature.normalized_value
                    criterion_contributions[category][criterion] = contribution
                    category_contributions[category] += contribution
                    evaluated_mass += weight
                    known += contribution
                elif vector is not None:
                    unresolved_reasons.append(f"{category}:{criterion}:{feature.evaluation_status}")
    applicable_mass = sum(verified.effective_category_weights.values())
    unresolved_mass = max(0.0, applicable_mass - evaluated_mass)
    complete = unresolved_mass <= verified.normalization_metadata.tolerance
    return UtilityEvaluation(candidate_id=candidate_id,
        ir_snapshot_id=verified.snapshot_context.snapshot_id,
        fact_snapshot_id=snapshot.fact_snapshot_id,
        quality_policy_version=quality_policy,
        normalization_policy_version=normalization_policy,
        features=tuple(features),
        category_contributions=category_contributions,
        criterion_contributions=criterion_contributions, applicable_mass=applicable_mass,
        evaluated_mass=evaluated_mass, unresolved_mass=unresolved_mass,
        known_contribution=known, lower_bound=known,
        upper_bound=min(1.0, known + unresolved_mass),
        utility_score=known if complete else None,
        completeness="complete" if complete else "partial",
        comparison_eligible=complete, unresolved_reasons=tuple(unresolved_reasons))


def compare_shadow_candidates(ir: FusedPreferenceConstraintIR | dict[str, Any],
                              candidates: list[tuple[str, Itinerary]],
                              fact_contexts: dict[str, CandidateFactContext | dict[str, Any]] | None = None,
                              *, fact_snapshots: dict[str, CandidateFactSnapshot | dict[str, Any]] | None = None,
                              quality_policy: str = CONSERVATIVE_QUALITY_POLICY,
                              normalization_policy: str = CATEGORY_RATING_POLICY) -> CommonSupportComparison:
    """Keep the same original mass on common support; never renormalize per plan."""
    if len(candidates) != 2 or len({label for label, _ in candidates}) != 2:
        raise ValueError("Comparison requires two distinct candidate IDs")
    verified = _verified_ir(ir)
    contexts = {label: CandidateFactContext.model_validate((fact_contexts or {}).get(label, {}))
        for label, _ in candidates}
    if len(set(contexts.values())) != 1:
        raise ValueError("Candidate fact currency or scope differs")
    results = {label: evaluate_shadow_candidate(verified, label, plan, contexts[label],
        fact_snapshot=(fact_snapshots or {}).get(label), quality_policy=quality_policy,
        normalization_policy=normalization_policy)
        for label, plan in candidates}
    labels = tuple(sorted(results))
    available = [{(f.category, f.criterion): f.normalized_value for f in results[label].features
        if f.evaluation_status == "available"} for label in labels]
    support = tuple(sorted(key for key in set(available[0]) & set(available[1])
        if verified.effective_category_weights[key[0]]
        * verified.effective_criterion_weights.get(key[0], {}).get(key[1], 0.0) > 0))
    weights = {key: verified.effective_category_weights[key[0]]
        * verified.effective_criterion_weights.get(key[0], {}).get(key[1], 0.0) for key in support}
    common_mass = sum(weights.values())
    scores = {label: sum(weights[key] * available[index][key] for key in support)
        for index, label in enumerate(labels)}
    left, right = (results[label] for label in labels)
    dominance = (labels[0] if left.lower_bound > right.upper_bound
        else labels[1] if right.lower_bound > left.upper_bound else None)
    return CommonSupportComparison(candidate_ids=labels,
        quality_policy_version=quality_policy,
        normalization_policy_version=normalization_policy,
        common_support=support,
        common_mass=common_mass, partial_scores=scores,
        discarded_mass=max(0.0, 1.0 - common_mass), bound_dominance=dominance,
        status="complete" if 1.0 - common_mass <= verified.normalization_metadata.tolerance else "partial")


def shadow_evaluate_options(ir: FusedPreferenceConstraintIR | dict[str, Any],
                            options: list[dict[str, Any]], *,
                            quality_policy: str = CONSERVATIVE_QUALITY_POLICY,
                            normalization_policy: str = CATEGORY_RATING_POLICY) -> dict[str, UtilityEvaluation]:
    """Explicit opt-in for existing tournament option payloads; never selects a winner."""
    verified = _verified_ir(ir)
    labels = [option["label"] for option in options]
    if len(labels) != len(set(labels)):
        raise ValueError("Duplicate candidate ID")
    return {option["label"]: evaluate_shadow_candidate(verified, option["label"],
        Itinerary.model_validate(option["itinerary"]), option.get("fact_context"),
        fact_snapshot=option.get("fact_snapshot"), quality_policy=quality_policy,
        normalization_policy=normalization_policy)
        for option in options}


def assess_shadow_candidate_set(ir: FusedPreferenceConstraintIR | dict[str, Any],
        candidates: list[tuple[str, Itinerary]], *,
        fact_snapshots: dict[str, CandidateFactSnapshot | dict[str, Any]] | None = None,
        fact_contexts: dict[str, CandidateFactContext | dict[str, Any]] | None = None,
        quality_policy: str = CONSERVATIVE_QUALITY_POLICY,
        normalization_policy: str = CATEGORY_RATING_POLICY) -> CandidateSetEligibility:
    """Order-independent eligibility; never falls back pairwise on overlap."""
    verified = _verified_ir(ir)
    labels = tuple(sorted(label for label, _ in candidates))
    tolerance = verified.normalization_metadata.tolerance
    base = {"candidate_ids": labels, "numerical_tolerance": tolerance}
    if len(labels) < 2 or len(set(labels)) != len(labels):
        return CandidateSetEligibility(**base, status="invalid_comparison_context",
            reason="At least two distinct candidate IDs are required")
    if quality_policy not in {CONSERVATIVE_QUALITY_POLICY, HISTORICAL_QUALITY_POLICY} or \
            normalization_policy not in {CATEGORY_RATING_POLICY, COMMON_RATING_POLICY}:
        return CandidateSetEligibility(**base, status="unsupported_feature_policy",
            reason="Unknown quality or normalization policy")
    try:
        contexts = {label: CandidateFactContext.model_validate((fact_contexts or {}).get(label, {}))
            for label in labels}
        if len(set(contexts.values())) != 1:
            raise ValueError("Incompatible currency or pricing scope")
        results = {label: evaluate_shadow_candidate(verified, label, plan, contexts[label],
            fact_snapshot=(fact_snapshots or {}).get(label), quality_policy=quality_policy,
            normalization_policy=normalization_policy) for label, plan in candidates}
    except (ValueError, TypeError):
        return CandidateSetEligibility(**base, status="invalid_comparison_context",
            reason="Candidate identity, fact snapshot, currency, or scope is incompatible")
    if all(result.completeness == "complete" for result in results.values()):
        ordered = sorted(results, key=lambda label: (-results[label].utility_score, label))
        if results[ordered[0]].utility_score > results[ordered[1]].utility_score + tolerance:
            return CandidateSetEligibility(**base, status="complete_comparable",
                winner_id=ordered[0], common_support_mass=1.0,
                reason="Unique maximum complete utility")
        return CandidateSetEligibility(**base, status="unresolved_comparison",
            common_support_mass=1.0, reason="Complete utilities tie within tolerance")
    dominant = [label for label in labels if all(
        results[label].lower_bound > results[other].upper_bound + tolerance
        for other in labels if other != label)]
    if len(dominant) == 1:
        return CandidateSetEligibility(**base, status="strict_interval_dominance",
            winner_id=dominant[0], reason="One lower bound exceeds all other upper bounds")
    support_sets = [{(feature.category, feature.criterion) for feature in results[label].features
        if feature.evaluation_status == "available"} for label in labels]
    common = set.intersection(*support_sets)
    common_mass = sum(verified.effective_category_weights[category]
        * verified.effective_criterion_weights.get(category, {}).get(criterion, 0)
        for category, criterion in common)
    if common_mass > tolerance:
        return CandidateSetEligibility(**base, status="partial_common_support",
            common_support_mass=common_mass,
            reason="Common-support scores are diagnostic; utility bounds overlap")
    if any(feature.missing_reason and feature.missing_reason.startswith("Ineligible fact quality")
           for result in results.values() for feature in result.features):
        return CandidateSetEligibility(**base, status="incompatible_fact_quality",
            reason="No common eligible facts under conservative quality policy")
    return CandidateSetEligibility(**base, status="unresolved_comparison",
        reason="No common positive-weight feature support")

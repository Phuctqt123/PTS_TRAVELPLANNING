"""Offline ASTOR-inspired ranking over completed plans with known facts."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from operator import eq, ge, gt, le, lt, ne

from pydantic import BaseModel, ConfigDict, Field

from app.disc_fusion.core.astor_handoff import AstorInput, bind_budget_exception
from app.disc_fusion.core.fusion_numeric import decimal_value
from app.disc_fusion.models.fusion import HotelCenterBudgetException

_COMPARISONS = {"lt": lt, "lte": le, "eq": eq, "neq": ne, "gte": ge, "gt": gt}
_NUMERIC_TARGETS = {"total_cost": ("total_cost_vnd", "VND"), "travel_distance": ("distance_km", "km")}
_MEMBERSHIP_TARGETS = {"visit_type": "visit_types", "cuisine": "cuisines"}


class CandidateFacts(BaseModel):
    """Observed whole-trip facts. An absent observation is distinct from an empty set."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidate_id: str = Field(min_length=1)
    total_cost_vnd: Decimal = Field(ge=0, allow_inf_nan=False)
    distance_km: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    hotel_center_distance_km: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    visit_types: frozenset[str] | None = None
    cuisines: frozenset[str] | None = None


@dataclass(frozen=True)
class Condition:
    id: str
    field: str
    operator: str
    value: Decimal | str
    negated: bool
    budget_exception: HotelCenterBudgetException | None = None

    def predicate_key(self) -> tuple[str, str, Decimal | str, bool]:
        return self.field, self.operator, self.value, self.negated

    def violation(self, facts: CandidateFacts) -> bool | None:
        observed = getattr(facts, self.field)
        if observed is None:
            return None
        if self.operator == "contains":
            holds = self.value in {value.strip().casefold() for value in observed}
        else:
            holds = _COMPARISONS[self.operator](observed, self.value)
        if self.budget_exception is not None:
            if holds:
                return False
            if observed > self.budget_exception.max_cost_vnd:
                return True
            center_distance = facts.hotel_center_distance_km
            if center_distance is None:
                return None
            return center_distance > self.budget_exception.max_center_distance_km
        return holds if self.negated else not holds


@dataclass(frozen=True)
class RankedPlans:
    winner: str | None
    soft_tiers: tuple[tuple[str, ...], ...]
    scores: dict[str, tuple[int | Decimal, ...]]
    rejected: dict[str, tuple[str, ...]]
    violated_soft: dict[str, tuple[str, ...]]


def _bind(candidate: dict) -> Condition:
    identifier = candidate["constraint_id"]
    target, operator = candidate.get("target"), candidate.get("operator")
    modality = candidate.get("modality_evidence")
    if modality not in {"must", "must_not", "should", "should_not", "prefer", "optional"}:
        raise ValueError(f"{identifier}: expected an established hard or soft modality")
    if candidate.get("scope") not in {"current_trip", "current_repair"} or any(
        candidate.get(key) is not None
        for key in ("entity_reference", "aggregation_scope", "temporal_scope")
    ):
        raise ValueError(f"{identifier}: unsupported constraint scope")
    if target in _NUMERIC_TARGETS and operator in _COMPARISONS:
        field, unit = _NUMERIC_TARGETS[target]
        if target == "total_cost" and (
            candidate.get("original_measurement_scope") not in {"per_group", "total"}
            or candidate.get("period") != "per_trip"
        ):
            raise ValueError(f"{identifier}: expected an explicit group trip budget")
        if target == "travel_distance" and candidate.get("period") not in {None, "per_trip"}:
            raise ValueError(f"{identifier}: expected whole-trip distance")
        if candidate.get("normalized_unit") != unit:
            raise ValueError(f"{identifier}: expected normalized unit {unit}")
        value = decimal_value(candidate.get("normalized_value"), identifier)
    elif target in _MEMBERSHIP_TARGETS and operator == "contains":
        field = _MEMBERSHIP_TARGETS[target]
        raw_value = candidate.get("value")
        if not isinstance(raw_value, str) or not raw_value.strip():
            raise ValueError(f"{identifier}: expected a non-empty category value")
        value = raw_value.strip().casefold()
    else:
        raise ValueError(f"{identifier}: unsupported target or operator")
    exception = bind_budget_exception(candidate) if candidate.get("guard") is not None else None
    if exception is None and candidate.get("guard") is not None:
        raise ValueError(f"{identifier}: unsupported guard")
    return Condition(identifier, field, operator, value, modality in {"must_not", "should_not"}, exception)


def rank_completed_plans(
    handoff: AstorInput,
    candidates: list[CandidateFacts],
    *,
    soft_tiers: list[list[str]] | None = None,
    weak_tier: list[str] | None = None,
    price_first: bool | None = None,
    allow_provisional_modalities: bool = False,
) -> RankedPlans:
    """Use one tier by default for known soft constraints with no supplied order."""
    handoff.verify_handoff()
    if handoff.readiness_status not in {"ready_for_formalization", "ready_with_pending_data_binding"}:
        raise ValueError(f"ASTOR handoff is {handoff.readiness_status}")

    policy = handoff.priority_policy
    if policy.get("status") == "explicit":
        canonical_tiers = policy.get("ordered_tiers", [])
        canonical_weak = policy.get("weak_tier", [])
        canonical_price_first = policy.get("price_first", False)
        if ((soft_tiers is not None and soft_tiers != canonical_tiers)
                or (weak_tier is not None and weak_tier != canonical_weak)
                or (price_first is not None and price_first != canonical_price_first)):
            raise ValueError("priority policy conflict between IR and ranking arguments")
        soft_tiers = canonical_tiers
        weak_tier = canonical_weak
        price_first = canonical_price_first
    elif price_first is None:
        price_first = False

    hard: list[Condition] = []
    soft: dict[str, Condition] = {}
    for candidate in handoff.constraint_candidates:
        if candidate.get("modality_uncertainty") is not None and not allow_provisional_modalities:
            raise ValueError(f"{candidate['constraint_id']}: hard/soft modality is unresolved")
        condition = _bind(candidate)
        if candidate["modality_evidence"] in {"must", "must_not"}:
            hard.append(condition)
        else:
            soft[condition.id] = condition

    tiers = _resolve_soft_tiers(soft, soft_tiers, weak_tier)

    labels = [plan.candidate_id for plan in candidates]
    if len(labels) != len(set(labels)):
        raise ValueError("Duplicate candidate ID")

    rejected: dict[str, tuple[str, ...]] = {}
    scores: dict[str, tuple[int | Decimal, ...]] = {}
    violated_soft: dict[str, tuple[str, ...]] = {}
    for plan in candidates:
        violations = {condition.id: condition.violation(plan) for condition in hard}
        reasons = [f"missing:{identifier}" if value is None else f"hard:{identifier}"
                   for identifier, value in violations.items() if value is not False]
        if not reasons:
            soft_violations = {name: condition.violation(plan) for name, condition in soft.items()}
            reasons = [f"missing:{name}" for name, value in soft_violations.items() if value is None]
        if reasons:
            rejected[plan.candidate_id] = tuple(reasons)
            continue
        penalty = tuple(sum(soft_violations[name] is True for name in tier) for tier in tiers)
        scores[plan.candidate_id] = ((plan.total_cost_vnd, *penalty) if price_first
                                     else (*penalty, plan.total_cost_vnd))
        violated_soft[plan.candidate_id] = tuple(name for name, violated in soft_violations.items() if violated is True)
    winner = min(scores, key=lambda label: (scores[label], label), default=None)
    return RankedPlans(winner, tiers, scores, rejected, violated_soft)


def _resolve_soft_tiers(
    soft: dict[str, Condition],
    ordered_tiers: list[list[str]] | None,
    weak_tier: list[str] | None,
) -> tuple[tuple[str, ...], ...]:
    """Keep explicit priorities and place unranked predicates in the weak tier."""
    explicit = list(ordered_tiers or [])
    if any(not tier for tier in explicit):
        raise ValueError("Explicit priority tiers cannot be empty")
    use_weak_fallback = ordered_tiers is None or weak_tier is not None
    if use_weak_fallback:
        explicit.append(weak_tier or [])
    identifiers = [name for tier in explicit for name in tier]
    if len(identifiers) != len(set(identifiers)) or not set(identifiers) <= soft.keys():
        raise ValueError("Soft tiers contain an unknown or repeated constraint ID")
    if not use_weak_fallback and set(identifiers) != soft.keys():
        raise ValueError("Explicit soft tiers must cover each soft constraint exactly once")

    placements: dict[tuple, int] = {}
    resolved: list[list[str]] = [[] for _ in explicit]
    for index, tier in enumerate(explicit):
        for name in tier:
            key = soft[name].predicate_key()
            if key not in placements:
                placements[key] = index
                resolved[index].append(name)
            elif placements[key] != index:
                raise ValueError("Equivalent soft constraints have conflicting explicit tiers")
    if use_weak_fallback:
        for name, condition in soft.items():
            key = condition.predicate_key()
            if key not in placements:
                placements[key] = len(resolved) - 1
                resolved[-1].append(name)
    return tuple(tuple(tier) for tier in resolved if tier)

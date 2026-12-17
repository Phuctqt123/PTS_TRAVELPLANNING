"""Compile a verified ASTOR handoff into planner directives and post-solve checks.

The ranking pilot in ``astor_lexicographic`` compares completed plans. This module
moves the supported part of the same conditions into plan generation:

* hard attraction-type conditions become CP-SAT constraints or pool filters;
* soft attraction-type conditions become lexicographic CP-SAT objectives, tier by tier;
* cuisine conditions steer the restaurant picker (filter, required meal, preferred meal);
* whole-trip cost and distance cannot be decided inside the attraction model, so they
  stay "ranking only" and are checked on the completed plan.

Every condition keeps its identifier, so a caller can report exactly which part was
compiled and which part is only verified after solving.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from app.disc_fusion.core.astor_handoff import AstorInput
from app.disc_fusion.core.astor_lexicographic import (
    CandidateFacts,
    Condition,
    _bind,
    _resolve_soft_tiers,
)

_HARD = {"must", "must_not"}


@dataclass(frozen=True)
class SoftTarget:
    """One soft membership condition placed in a priority tier (0 = highest)."""

    id: str
    value: str
    negated: bool
    tier: int


@dataclass(frozen=True)
class AstorDirectives:
    """What the planner can enforce or optimize for one verified handoff."""

    require_visit_types: tuple[tuple[str, str], ...] = ()  # (condition id, tag)
    forbid_visit_types: tuple[tuple[str, str], ...] = ()
    soft_visit_types: tuple[SoftTarget, ...] = ()
    require_cuisines: tuple[tuple[str, str], ...] = ()
    forbid_cuisines: tuple[tuple[str, str], ...] = ()
    soft_cuisines: tuple[SoftTarget, ...] = ()
    hard_cost_cap_vnd: Decimal | None = None
    soft_cost_targets_vnd: tuple[tuple[str, Decimal], ...] = ()
    distance_conditions: tuple[str, ...] = ()
    price_first: bool = False
    soft_tiers: tuple[tuple[str, ...], ...] = ()
    ranking_only: tuple[str, ...] = ()
    compiled: tuple[str, ...] = ()

    @property
    def shapes_attractions(self) -> bool:
        return bool(self.require_visit_types or self.forbid_visit_types or self.soft_visit_types)

    def solver_view(self) -> dict:
        """Plain values for ``PlannerSolver.solve(astor=...)``."""
        return {
            "require_tags": [tag for _, tag in self.require_visit_types],
            "forbid_tags": [tag for _, tag in self.forbid_visit_types],
            "soft_tag_tiers": _tiers(self.soft_visit_types),
            "require_cuisines": [value for _, value in self.require_cuisines],
            "forbid_cuisines": [value for _, value in self.forbid_cuisines],
            "soft_cuisine_tiers": _tiers(self.soft_cuisines),
            "price_first": self.price_first,
        }

    def summary(self) -> dict:
        return {
            "compiled_into_generation": list(self.compiled),
            "checked_after_generation": list(self.ranking_only),
            "soft_tiers": [list(tier) for tier in self.soft_tiers],
            "price_first": self.price_first,
            "hard_cost_cap_vnd": str(self.hard_cost_cap_vnd) if self.hard_cost_cap_vnd is not None else None,
            "soft_cost_targets_vnd": {name: str(value) for name, value in self.soft_cost_targets_vnd},
        }


def _tiers(targets: tuple[SoftTarget, ...]) -> list[list[dict]]:
    if not targets:
        return []
    depth = max(target.tier for target in targets) + 1
    tiers: list[list[dict]] = [[] for _ in range(depth)]
    for target in targets:
        tiers[target.tier].append({"id": target.id, "value": target.value, "negated": target.negated})
    return [tier for tier in tiers if tier]


@dataclass(frozen=True)
class CompiledAstor:
    handoff: AstorInput
    hard: tuple[Condition, ...]
    soft: dict[str, Condition] = field(default_factory=dict)
    directives: AstorDirectives = field(default_factory=AstorDirectives)


def ranking_arguments_from_handoff(handoff: AstorInput, *, allow_provisional_modalities: bool = False) -> dict:
    """Ordering arguments taken only from the canonical IR priority policy."""
    policy = handoff.priority_policy or {}
    if policy.get("status") == "explicit":
        return {"soft_tiers": policy.get("ordered_tiers", []), "weak_tier": policy.get("weak_tier", []),
                "price_first": policy.get("price_first", False),
                "allow_provisional_modalities": allow_provisional_modalities}
    return {"allow_provisional_modalities": allow_provisional_modalities}


def compile_astor(
    handoff: AstorInput,
    *,
    soft_tiers: list[list[str]] | None = None,
    weak_tier: list[str] | None = None,
    price_first: bool | None = None,
    allow_provisional_modalities: bool = False,
) -> CompiledAstor:
    """Bind every constraint candidate exactly as the ranker does, then derive directives.

    Raises ``ValueError`` for the same inputs the ranker rejects, so generation never
    runs on a handoff that the final comparison could not evaluate.
    """
    handoff.verify_handoff()
    if handoff.readiness_status not in {"ready_for_formalization", "ready_with_pending_data_binding"}:
        raise ValueError(f"ASTOR handoff is {handoff.readiness_status}")
    policy = handoff.priority_policy or {}
    if policy.get("status") == "explicit":
        soft_tiers = policy.get("ordered_tiers", [])
        weak_tier = policy.get("weak_tier", [])
        price_first = policy.get("price_first", False)

    hard: list[Condition] = []
    soft: dict[str, Condition] = {}
    for candidate in handoff.constraint_candidates:
        if candidate.get("modality_uncertainty") is not None and not allow_provisional_modalities:
            raise ValueError(f"{candidate['constraint_id']}: hard/soft modality is unresolved")
        condition = _bind(candidate)
        if candidate["modality_evidence"] in _HARD:
            hard.append(condition)
        else:
            soft[condition.id] = condition
    tiers = _resolve_soft_tiers(soft, soft_tiers, weak_tier)
    tier_of = {name: index for index, tier in enumerate(tiers) for name in tier}

    require_tags, forbid_tags, require_cuisines, forbid_cuisines = [], [], [], []
    soft_tags, soft_cuisines, cost_targets, distance = [], [], [], []
    compiled, ranking_only = [], []
    cap: Decimal | None = None
    for condition in hard:
        if condition.field == "visit_types":
            (forbid_tags if condition.negated else require_tags).append((condition.id, str(condition.value)))
            compiled.append(condition.id)
        elif condition.field == "cuisines":
            (forbid_cuisines if condition.negated else require_cuisines).append((condition.id, str(condition.value)))
            compiled.append(condition.id)
        elif condition.field == "total_cost_vnd" and condition.operator in {"lte", "lt"} and not condition.negated:
            limit = condition.budget_exception.max_cost_vnd if condition.budget_exception else condition.value
            cap = Decimal(limit) if cap is None else min(cap, Decimal(limit))
            # The cap bounds the search budget; a guarded exception and the strict operator
            # are still decided by the post-solve check.
            ranking_only.append(condition.id)
        else:
            if condition.field == "distance_km":
                distance.append(condition.id)
            ranking_only.append(condition.id)
    for name, condition in soft.items():
        tier = tier_of.get(name)
        if tier is None:  # equivalent predicate already placed in another tier
            continue
        if condition.field == "visit_types":
            soft_tags.append(SoftTarget(name, str(condition.value), condition.negated, tier))
            compiled.append(name)
        elif condition.field == "cuisines":
            soft_cuisines.append(SoftTarget(name, str(condition.value), condition.negated, tier))
            compiled.append(name)
        elif condition.field == "total_cost_vnd" and condition.operator in {"lte", "lt"} and not condition.negated:
            cost_targets.append((name, Decimal(condition.value)))
            ranking_only.append(name)
        else:
            if condition.field == "distance_km":
                distance.append(name)
            ranking_only.append(name)

    directives = AstorDirectives(
        require_visit_types=tuple(require_tags), forbid_visit_types=tuple(forbid_tags),
        soft_visit_types=tuple(soft_tags), require_cuisines=tuple(require_cuisines),
        forbid_cuisines=tuple(forbid_cuisines), soft_cuisines=tuple(soft_cuisines),
        hard_cost_cap_vnd=cap, soft_cost_targets_vnd=tuple(cost_targets),
        distance_conditions=tuple(distance), price_first=bool(price_first), soft_tiers=tiers,
        ranking_only=tuple(ranking_only), compiled=tuple(compiled),
    )
    _check_contradictions(directives)
    return CompiledAstor(handoff, tuple(hard), soft, directives)


def _check_contradictions(directives: AstorDirectives) -> None:
    for kind, required, forbidden in (
        ("visit type", directives.require_visit_types, directives.forbid_visit_types),
        ("cuisine", directives.require_cuisines, directives.forbid_cuisines),
    ):
        clash = {value for _, value in required} & {value for _, value in forbidden}
        if clash:
            raise ValueError(f"Contradictory hard {kind} conditions: {sorted(clash)}")


def hard_violations(compiled: CompiledAstor, facts: CandidateFacts) -> list[str]:
    """Reasons a completed plan fails hard conditions (``hard:`` or ``missing:``)."""
    reasons = []
    for condition in compiled.hard:
        violated = condition.violation(facts)
        if violated is None:
            reasons.append(f"missing:{condition.id}")
        elif violated:
            reasons.append(f"hard:{condition.id}")
    return reasons

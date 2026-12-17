"""ASTOR-driven generation, selection, and verification on the real PTS planner.

Pipeline for one verified handoff:

1. ``compile_astor`` turns the handoff into planner directives (hard tags and cuisines,
   soft tiers) plus the conditions that can only be checked on a completed plan.
2. The four PTS strategies are solved with those directives; CP-SAT optimizes the soft
   attraction tiers lexicographically before the original PTS objective.
3. ``rank_completed_plans`` filters hard conditions and compares the survivors by tier
   violations and cost, exactly as in the offline pilot.
4. When no option survives, or the best one misses a soft budget target, at most two
   extra options are generated (a tighter-budget variant and a variant that avoids
   attractions and hotels already used) and the ranking is repeated once.

``hard_check`` gives repair and finalization the same post-solve verdict.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.config import settings
from app.disc_fusion.core.astor_execution import CompiledAstor, compile_astor, hard_violations
from app.disc_fusion.core.astor_lexicographic import CandidateFacts, RankedPlans, rank_completed_plans
from app.schemas.travel import Itinerary
from app.utils.geo import CITY_CENTERS, haversine_km

DISTANCE_METRIC = "pts_sightseeing_route_estimate"
HOTEL_CENTER_METRIC = "pts_straight_line"


def exchange_rate() -> Decimal:
    rate = Decimal(str(settings.usd_to_vnd))
    if not rate.is_finite() or rate <= 0:
        raise ValueError("The configured USD/VND conversion must be positive and finite")
    return rate


def _known_coordinates(lat: float, lon: float) -> bool:
    return -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0, 0)


def itinerary_facts(
    label: str,
    itinerary: Itinerary,
    rate: Decimal,
    *,
    distance_metric: str | None,
    hotel_center_metric: str | None,
) -> CandidateFacts:
    """Observed whole-trip facts of a PTS itinerary, in the units the ASTOR ranker expects."""
    attractions = [attraction for day in itinerary.days for attraction in day.attractions]
    hotels = [day.hotel for day in itinerary.days]
    hotel_distance = None
    center = CITY_CENTERS.get(itinerary.query.destination)
    if hotel_center_metric == HOTEL_CENTER_METRIC and center is not None and hotels and all(hotels):
        locations = {(h.hotel_id, h.lat, h.lon) for h in hotels}
        if len(locations) == 1:
            _, lat, lon = next(iter(locations))
            if _known_coordinates(lat, lon):
                hotel_distance = haversine_km(*center, lat, lon)
    distance = None
    if distance_metric == DISTANCE_METRIC and hotels and all(hotels) and all(
        _known_coordinates(item.lat, item.lon) for item in [*hotels, *attractions]
    ):
        distance = itinerary.total_travel_distance_km
    return CandidateFacts(
        candidate_id=label, total_cost_vnd=Decimal(str(itinerary.total_cost)) * rate,
        distance_km=distance, hotel_center_distance_km=hotel_distance,
        visit_types={tag for item in attractions for tag in item.tags},
        cuisines={meal.cuisine for day in itinerary.days
                  for meal in (day.breakfast, day.lunch, day.dinner) if meal is not None},
    )


def pts_rejections(itinerary: Itinerary, days: int) -> list[str]:
    """PTS checks other than the budget, which ASTOR decides with its own cost conditions."""
    errors = [f"pts:{name}" for name, passed in itinerary.constraints_passed.items() if name != "budget" and not passed]
    if [day.day for day in itinerary.days] != list(range(1, days + 1)):
        errors.append("pts:incomplete_days")
    if any(not day.attractions for day in itinerary.days):
        errors.append("pts:day_without_attractions")
    return errors


def resolve_ambiguous_winner(ranked: RankedPlans, pending: dict[str, str]) -> tuple[str | None, list[dict[str, str]]]:
    winner = ranked.winner
    if winner is None or not pending:
        return winner, []
    best_score = ranked.scores[winner]
    shared = [label for label, score in ranked.scores.items()
              if score == best_score and not pending.keys() & set(ranked.violated_soft[label])]
    if shared:
        return min(shared), []
    questions = [
        {"constraint_id": identifier, "evidence_span": pending[identifier],
         "question": f"Is this mandatory or a preference? “{pending[identifier]}”"}
        for identifier in ranked.violated_soft[winner] if identifier in pending
    ]
    return None, questions


@dataclass
class _Generated:
    label: str
    strategy: str
    itinerary: Itinerary
    payload: dict
    solver_info: dict
    origin: str


def _solve(prep, strategy: str, astor: dict, exclude: dict | None = None, query=None):
    from app.solver.planner_solver import PlannerSolver

    solver = PlannerSolver()
    itinerary = solver.solve(query or prep.query, prep.profile, prep.candidates, strategy=strategy,
                             exclude=exclude or {}, weights=prep.weights, astor=astor)
    return itinerary, dict(solver.last_solver_info)


def generate_astor_options(
    prep,
    compiled: CompiledAstor,
    ranking_arguments: dict,
    *,
    distance_metric: str | None = DISTANCE_METRIC,
    hotel_center_metric: str | None = HOTEL_CENTER_METRIC,
    pending: dict[str, str] | None = None,
    allow_expansion: bool = True,
) -> dict:
    """Generate the four strategies under ASTOR directives, rank, and expand once if needed."""
    from app.modules.plan_selector import _composite_score
    from app.planning_service import (
        STRATEGIES, TOURNAMENT_LABELS, _category_item_ids, _plan_payload, _plan_signature,
    )
    from app.modules.plan_metrics import compute_pros_cons

    rate = exchange_rate()
    directives = compiled.directives
    astor = directives.solver_view()
    prep, coverage = cover_required_types(prep, directives)
    generated: list[_Generated] = []
    seen: set[tuple] = set()
    used_attractions: set[int] = set()
    used_hotels: set[int] = set()

    def add(label: str, strategy: str, origin: str, query=None, base_exclude: dict | None = None) -> None:
        base = {key: set(value) for key, value in (base_exclude or {}).items()}
        # A repeated plan is retried with a different hotel first, then also with unused attractions.
        retries = [base,
                   {**base, "hotel": base.get("hotel", set()) | used_hotels},
                   {"hotel": base.get("hotel", set()) | used_hotels,
                    "attraction": base.get("attraction", set()) | used_attractions}]
        for exclude in retries:
            itinerary, info = _solve(prep, strategy, astor, exclude, query)
            if _plan_signature(itinerary) not in seen and all(day.attractions for day in itinerary.days):
                break
        else:
            return
        seen.add(_plan_signature(itinerary))
        used_attractions.update(_category_item_ids(itinerary, "attractions"))
        used_hotels.update(_category_item_ids(itinerary, "hotel"))
        payload = _plan_payload(label, strategy, itinerary, prep.profile, exclude)
        payload["astor_origin"] = origin
        generated.append(_Generated(label, strategy, itinerary, payload, info, origin))

    for label, strategy in zip(TOURNAMENT_LABELS, STRATEGIES):
        add(label, strategy, "strategy")

    def rank() -> tuple[RankedPlans, dict[str, tuple[str, ...]], list[CandidateFacts]]:
        facts, base_rejections = [], {}
        for item in generated:
            errors = pts_rejections(item.itinerary, prep.query.days)
            if errors:
                base_rejections[item.label] = tuple(errors)
                continue
            facts.append(itinerary_facts(item.label, item.itinerary, rate, distance_metric=distance_metric,
                                         hotel_center_metric=hotel_center_metric))
        return rank_completed_plans(compiled.handoff, facts, **ranking_arguments), base_rejections, facts

    ranked, base_rejections, facts = rank()
    expansion: list[dict] = []
    reason = _expansion_reason(ranked, directives)
    if allow_expansion and reason:
        targets = [value for _, value in directives.soft_cost_targets_vnd]
        if directives.hard_cost_cap_vnd is not None:
            targets.append(directives.hard_cost_cap_vnd)
        if targets:
            ceiling = float((min(targets) / rate) * Decimal("0.97"))
            tight = prep.query.model_copy(update={"budget": min(float(prep.query.budget), ceiling)})
            add("E", "cost_efficient", "expansion:tighter_budget", query=tight)
        pool = prep.candidates.get("attractions")
        remaining = 0 if pool is None or pool.empty else int((~pool["attraction_id"].isin(used_attractions)).sum())
        needed = prep.query.days * settings.min_daily_attractions
        add("F", "preference", "expansion:new_attractions_and_hotel" if remaining >= needed else "expansion:new_hotel",
            base_exclude={"attraction": set(used_attractions) if remaining >= needed else set(),
                          "hotel": set(used_hotels)})
        expansion = [{"label": item.label, "origin": item.origin} for item in generated if item.origin != "strategy"]
        ranked, base_rejections, facts = rank()

    winner, clarifications = resolve_ambiguous_winner(ranked, pending or {})
    payloads = [item.payload for item in generated]
    for payload, pros_cons in zip(payloads, compute_pros_cons([p["summary"] for p in payloads])):
        payload["pros"], payload["cons"] = pros_cons["pros"], pros_cons["cons"]
    baseline = [item.payload for item in generated if all(item.itinerary.constraints_passed.values())]
    legacy_winner = max(baseline, key=_composite_score, default=None)
    return {
        "status": ("requires_clarification" if clarifications else "selected" if winner else "no_verified_candidate"),
        "generation": "astor",
        "winner": winner,
        "clarifications": clarifications,
        "legacy_score_winner": legacy_winner["label"] if legacy_winner else None,
        "soft_tiers": [list(tier) for tier in ranked.soft_tiers],
        "scores": {label: [str(v) if isinstance(v, Decimal) else v for v in score]
                   for label, score in ranked.scores.items()},
        "rejected": {**base_rejections, **ranked.rejected},
        "violated_soft": {label: list(names) for label, names in ranked.violated_soft.items()},
        "expansion": {"reason": reason, "added": expansion},
        "candidate_coverage": coverage,
        "directives": directives.summary(),
        "solver": {item.label: item.solver_info for item in generated},
        "candidate_facts": [fact.model_dump(mode="json") for fact in facts],
        "usd_to_vnd": str(rate),
        "distance_metric": distance_metric,
        "hotel_center_metric": hotel_center_metric,
        "options": payloads,
    }


def cover_required_types(prep, directives):
    """Re-admit attractions that retrieval cut off when ASTOR names their type.

    PTS keeps only the top-k reranked attractions. A hard ``must`` visit type, or a soft
    preferred one, can vanish at that step before the solver ever sees it. For each such
    type missing from the pool, the best-ranked attractions of that type from the full
    destination search are added back (at most one per trip day). When ``must_not``
    removes part of the pool, it is refilled with the next best allowed attractions.
    """
    import dataclasses

    import pandas as pd

    from app.modules.reranker import Reranker
    from app.modules.search import SearchEngine
    from app.solver.planner_solver import PlannerSolver

    wanted = [(name, tag, True) for name, tag in directives.require_visit_types]
    wanted += [(target.id, target.value, False) for target in directives.soft_visit_types if not target.negated]
    pool = prep.candidates.get("attractions", pd.DataFrame())
    forbidden = {tag.casefold() for _, tag in directives.forbid_visit_types}

    def usable(value) -> bool:
        return not (PlannerSolver._row_tags(value) & forbidden)

    present = set()
    if not pool.empty and "tags" in pool.columns:
        present = set().union(*(PlannerSolver._row_tags(value) for value in pool["tags"] if usable(value)))
    missing = [(name, tag, hard) for name, tag, hard in wanted if tag.casefold() not in present]
    report = {"added": {}, "unavailable": []}
    usable_count = int(pool["tags"].map(usable).sum()) if forbidden and not pool.empty and "tags" in pool.columns else len(pool)
    shortfall = len(pool) - usable_count
    if not missing and not shortfall:
        return prep, report
    full = SearchEngine().attractions(prep.query)
    if full is None or full.empty or "tags" not in full.columns:
        report["unavailable"] = [name for name, _, _ in missing]
        return prep, report
    ranked = Reranker().rank_attractions(full, prep.profile, top_k=len(full), weights=prep.weights)
    known = set(pool["attraction_id"]) if not pool.empty else set()
    extra = []
    for name, tag, _ in missing:
        tagged = ranked[ranked["tags"].map(lambda value: tag.casefold() in PlannerSolver._row_tags(value) and usable(value))]
        tagged = tagged[~tagged["attraction_id"].isin(known)].head(max(1, prep.query.days))
        if tagged.empty:
            report["unavailable"].append(name)
            continue
        report["added"][name] = [int(value) for value in tagged["attraction_id"]]
        known.update(tagged["attraction_id"])
        extra.append(tagged)
    if shortfall > 0:
        # must_not removed part of the top-k pool: refill it with the next best allowed attractions,
        # so the forbidden type does not also shrink the choice PTS needs for its time windows.
        refill = ranked[ranked["tags"].map(usable) & ~ranked["attraction_id"].isin(known)].head(shortfall)
        if not refill.empty:
            report["added"]["refill_after_must_not"] = [int(value) for value in refill["attraction_id"]]
            known.update(refill["attraction_id"])
            extra.append(refill)
    if not extra:
        return prep, report
    merged = pd.concat([pool, *extra], ignore_index=True) if not pool.empty else pd.concat(extra, ignore_index=True)
    candidates = {**prep.candidates, "attractions": merged}
    counts = {**prep.candidate_counts, "attractions": len(merged)}
    return dataclasses.replace(prep, candidates=candidates, candidate_counts=counts), report


def _expansion_reason(ranked: RankedPlans, directives) -> str | None:
    if ranked.winner is None:
        return "no_option_passed_hard_conditions"
    missed = set(ranked.violated_soft.get(ranked.winner, ()))
    if missed & {name for name, _ in directives.soft_cost_targets_vnd}:
        return "best_option_misses_soft_budget_target"
    return None


def hard_check(
    compiled: CompiledAstor,
    itinerary: Itinerary,
    *,
    distance_metric: str | None = DISTANCE_METRIC,
    hotel_center_metric: str | None = HOTEL_CENTER_METRIC,
    label: str = "current",
) -> list[str]:
    """Hard-condition verdict for one completed plan (empty list means it passes)."""
    facts = itinerary_facts(label, itinerary, exchange_rate(), distance_metric=distance_metric,
                            hotel_center_metric=hotel_center_metric)
    return hard_violations(compiled, facts)


def compile_for_session(fused_ir: dict) -> CompiledAstor:
    """Rebuild the verified handoff from a trip session's canonical IR and compile it."""
    from app.disc_fusion.core.astor_execution import ranking_arguments_from_handoff
    from app.disc_fusion.core.astor_handoff import prepare_astor_input
    from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR

    handoff = prepare_astor_input(FusedPreferenceConstraintIR.model_validate(fused_ir))
    arguments = ranking_arguments_from_handoff(handoff)
    arguments.pop("allow_provisional_modalities", None)
    return compile_astor(handoff, **arguments)

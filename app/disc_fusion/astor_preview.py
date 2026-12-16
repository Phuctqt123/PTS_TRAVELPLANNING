"""ASTOR comparison on candidates from the PTS planner, without trip sessions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_CEILING
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.config import settings
from app.disc_fusion.core.astor_budget import read_group_trip_budget
from app.disc_fusion.core.astor_english import EnglishAnnotations, JsonModel, extract_english_annotations
from app.disc_fusion.core.astor_handoff import AstorInput, prepare_astor_input
from app.disc_fusion.core.astor_lexicographic import CandidateFacts, RankedPlans, rank_completed_plans
from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion
from app.disc_fusion.integration import effective_pts_profile, load_disc_profile, merge_pts_memory, profile_for_fusion
from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR, StructuredTravelRequest
from app.modules.plan_selector import _composite_score
from app.schemas.travel import Itinerary, PreferenceProfile, TravelQuery
from app.utils.geo import CITY_CENTERS, haversine_km


class PreviewTrip(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    origin: str = Field(min_length=1)
    destination: str = Field(min_length=1)
    days: int = Field(ge=1, le=30)
    occupancy: int = Field(ge=1, le=8)
    depart_date: date
    room_type: str | None = None


class AstorPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=8_000)
    trip: PreviewTrip
    user_id: int = Field(default=1, ge=1)
    top_k: int = Field(default=30, ge=1, le=100)
    search_budget_vnd: int | None = Field(default=None, gt=0, strict=True)
    annotations: EnglishAnnotations | None = None
    use_model: bool = False
    distance_metric: Literal["pts_sightseeing_route_estimate"] | None = None
    hotel_center_metric: Literal["pts_straight_line"] | None = None

    @model_validator(mode="after")
    def one_annotation_source(self) -> "AstorPreviewRequest":
        if (self.annotations is None) == (not self.use_model):
            raise ValueError("Provide annotations or opt in to model extraction")
        return self


@dataclass(frozen=True)
class PreparedAstorPreview:
    query: TravelQuery
    annotations: EnglishAnnotations
    legacy_profile: PreferenceProfile
    fused: FusedPreferenceConstraintIR
    handoff: AstorInput
    search_budget_vnd: int
    exchange_rate: Decimal

    @property
    def ranking_arguments(self) -> dict:
        self.handoff.verify_handoff()
        policy = self.handoff.priority_policy
        legacy = {"soft_tiers": self.annotations.higher_soft_tiers,
                  "weak_tier": self.annotations.weak_tier,
                  "price_first": self.annotations.price_first}
        if not policy or policy.get("status") == "legacy_unavailable":
            ordering = legacy
        else:
            ordering = {"soft_tiers": policy.get("ordered_tiers", []),
                        "weak_tier": policy.get("weak_tier", []),
                        "price_first": policy.get("price_first", False)}
            evidence = policy.get("evidence_references", [])
            cited = self.annotations.priority_evidence
            if ordering != legacy or ((ordering["soft_tiers"] or ordering["price_first"])
                    and cited not in evidence and f"text:{cited}" not in evidence):
                raise ValueError("priority policy conflict between IR and legacy annotations")
        return {
            **ordering,
            "allow_provisional_modalities": bool(self.annotations.ambiguous_modalities()),
        }


def _known_coordinates(lat: float, lon: float) -> bool:
    return -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0, 0)


def _candidate_facts(
    label: str,
    itinerary: Itinerary,
    exchange_rate: Decimal,
    request: AstorPreviewRequest,
) -> CandidateFacts:
    attractions = [attraction for day in itinerary.days for attraction in day.attractions]
    hotels = [day.hotel for day in itinerary.days]
    hotel_distance = None
    center = CITY_CENTERS.get(itinerary.query.destination)
    if request.hotel_center_metric == "pts_straight_line" and center is not None and all(hotels):
        locations = {(h.hotel_id, h.lat, h.lon) for h in hotels}
        if len(locations) == 1:
            _, lat, lon = next(iter(locations))
            if _known_coordinates(lat, lon):
                hotel_distance = haversine_km(*center, lat, lon)
    distance = None
    if request.distance_metric == "pts_sightseeing_route_estimate" and all(hotels) and all(
        _known_coordinates(item.lat, item.lon) for item in [*hotels, *attractions]
    ):
        distance = itinerary.total_travel_distance_km
    return CandidateFacts(
        candidate_id=label, total_cost_vnd=Decimal(str(itinerary.total_cost)) * exchange_rate,
        distance_km=distance, hotel_center_distance_km=hotel_distance,
        visit_types={tag for item in attractions for tag in item.tags},
        cuisines={meal.cuisine for day in itinerary.days
                  for meal in (day.breakfast, day.lunch, day.dinner) if meal is not None},
    )


def _resolve_ambiguous_winner(
    ranked: RankedPlans, pending: dict[str, str],
) -> tuple[str | None, list[dict[str, str]]]:
    winner = ranked.winner
    if winner is None or not pending:
        return winner, []
    best_score = ranked.scores[winner]
    shared = [
        label for label, score in ranked.scores.items()
        if score == best_score and not pending.keys() & set(ranked.violated_soft[label])
    ]
    if shared:
        return min(shared), []
    questions = [
        {"constraint_id": identifier, "evidence_span": pending[identifier],
         "question": f"Is this mandatory or a preference? “{pending[identifier]}”"}
        for identifier in ranked.violated_soft[winner] if identifier in pending
    ]
    return None, questions


def prepare_astor_preview(request: AstorPreviewRequest, *, model: JsonModel | None = None) -> PreparedAstorPreview:
    """Validate English annotations and Fusion handoff without retrieving plans."""
    budget = read_group_trip_budget(request.query).confirmed_requirements()
    if request.use_model:
        if model is None:
            from app.services.llm import AIClient
            model = AIClient()
        annotations = extract_english_annotations(request.query, [r.id for r in budget], model)
    else:
        annotations = request.annotations
    if annotations is None:
        raise ValueError("English annotations are missing")
    requirements = [*budget, *annotations.to_requirements(request.query)]

    rate = Decimal(str(settings.usd_to_vnd))
    if not rate.is_finite() or rate <= 0:
        raise ValueError("The configured USD/VND conversion must be positive and finite")
    cap = next((r for r in budget if r.modality == "must"), None)
    upper = None
    if cap is not None:
        exception = (cap.model_extra or {}).get("guard")
        upper = exception["max_cost_vnd"] if exception else cap.value
    envelope = request.search_budget_vnd
    if upper is not None:
        envelope = min(envelope, upper) if envelope is not None else upper
    if not envelope:
        raise ValueError("A positive candidate search budget is required when the request has no hard cap")
    query = TravelQuery(
        **request.trip.model_dump(mode="json"),
        budget=float((Decimal(envelope) / rate).quantize(Decimal("0.01"), rounding=ROUND_CEILING)),
    )
    structured = StructuredTravelRequest(
        request_id=uuid4().hex, user_id=str(request.user_id),
        trip_context={"destination": query.destination, "duration_days": query.days,
                      "party_size": query.occupancy, "start_date": query.depart_date},
        requirements=requirements,
        priority_policy={"ordered_tiers": annotations.higher_soft_tiers,
            "weak_tier": annotations.weak_tier, "price_first": annotations.price_first,
            "evidence_references": [f"text:{annotations.priority_evidence}"] if annotations.priority_evidence else [],
            "status": "explicit" if annotations.higher_soft_tiers or annotations.price_first else "unspecified"},
    )
    legacy = merge_pts_memory(request.user_id, PreferenceProfile(user_id=request.user_id))
    profile = profile_for_fusion(request.user_id, legacy, load_disc_profile(request.user_id))
    fused = PreferenceConstraintFusion({"exchange_rates": {
        "USD": {"rate": str(rate), "source": "pts_settings.usd_to_vnd"},
    }}).fuse(profile, structured)
    handoff = prepare_astor_input(fused)
    prepared = PreparedAstorPreview(query, annotations, legacy, fused, handoff, envelope, rate)
    rank_completed_plans(handoff, [], **prepared.ranking_arguments)
    if any(r.target == "travel_distance" for r in requirements) and request.distance_metric is None:
        raise ValueError("An explicit sightseeing distance metric is required for distance comparison")
    return prepared


def preview_astor_trip(request: AstorPreviewRequest, *, model: JsonModel | None = None) -> dict:
    """Generate once and compare two selectors on the same four strategies."""
    from app.planning_service import _prepare, generate_tournament_options

    if not (settings.generated_dir / "users.csv").is_file():
        raise ValueError("Initialize the PTS data store before running the ASTOR preview")
    prepared = prepare_astor_preview(request, model=model)
    query = prepared.query
    annotations = prepared.annotations
    handoff = prepared.handoff
    pending = annotations.ambiguous_modalities()
    effective, weights = effective_pts_profile(prepared.fused.to_dict(), prepared.legacy_profile)
    prep = _prepare(request.query, request.user_id, request.top_k, query_override=query,
                    profile_override=effective, weights_override=weights,
                    query_source_override="structured preview trip", profile_source_override="stored memory")
    options = generate_tournament_options(request.query, request.user_id, request.top_k, _prepared=prep)["options"]
    facts = []
    baseline_rejections = {}
    baseline = []
    for option in options:
        label = option["label"]
        itinerary = Itinerary.model_validate(option["itinerary"])
        checks = itinerary.constraints_passed
        base_errors = [f"pts:{name}" for name, passed in checks.items() if name != "budget" and not passed]
        if [day.day for day in itinerary.days] != list(range(1, query.days + 1)):
            base_errors.append("pts:incomplete_days")
        if any(not day.attractions for day in itinerary.days):
            base_errors.append("pts:day_without_attractions")
        if base_errors:
            baseline_rejections[label] = tuple(base_errors)
            continue
        if checks["budget"]:
            baseline.append(option)
        facts.append(_candidate_facts(label, itinerary, prepared.exchange_rate, request))
    selected = rank_completed_plans(handoff, facts, **prepared.ranking_arguments)
    winner, clarifications = _resolve_ambiguous_winner(selected, pending)
    legacy_winner = max(baseline, key=_composite_score, default=None)
    return {
        "status": ("requires_clarification" if clarifications else
                   "selected" if winner else "no_verified_candidate"),
        "winner": winner,
        "ambiguous_modalities": pending,
        "clarifications": clarifications,
        "legacy_score_winner": legacy_winner["label"] if legacy_winner else None,
        "soft_tiers": selected.soft_tiers,
        "scores": {label: [str(value) if isinstance(value, Decimal) else value for value in score]
                   for label, score in selected.scores.items()},
        "rejected": {**baseline_rejections, **selected.rejected},
        "handoff": handoff.model_dump(mode="json"),
        "annotation_source": "model" if request.use_model else "supplied",
        "priority_evidence": annotations.priority_evidence,
        "price_first": annotations.price_first,
        "search_budget_vnd": prepared.search_budget_vnd,
        "usd_to_vnd": str(prepared.exchange_rate),
        "distance_metric": request.distance_metric,
        "hotel_center_metric": request.hotel_center_metric,
        "candidate_facts": [candidate.model_dump(mode="json") for candidate in facts],
        "options": options,
    }

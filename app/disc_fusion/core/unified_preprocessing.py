"""Evidence-led DISC/ASTOR preprocessing; no candidate generation or ranking.

The grammar below is deliberately narrow. Unrecognized text remains unresolved
instead of becoming an invented hard or soft constraint.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import json
import re
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.config import settings
from app.disc_fusion.core.astor_handoff import prepare_astor_input
from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion
from app.disc_fusion.core.profile_contract import canonicalize_profile
from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR, Requirement, StructuredTravelRequest
from app.disc_fusion.models.schemas import CATEGORY_ORDER, CRITERION_ORDER, PTSOnboardingProfile


_AMOUNT = re.compile(r"(?:VND\s*)?(\d+(?:[,.]\d+)?)(?:\s*million)?\s*(?:VND)?", re.I)
_CLAUSE = re.compile(r"(?<=[.!?;])\s+|;\s*")
_MODALITY = {"must": "deontic", "must_not": "deontic", "should": "teleological",
             "should_not": "teleological", "prefer": "bouletic", "optional": "bouletic",
             "unspecified": "unresolved"}
_ASSOCIATIONS = {"visit_type": ("attractions", "attribute_match"),
    "place_inclusion": ("attractions", "attribute_match"),
    "rating": ("accommodation", "rating"),
    "hotel_location": ("accommodation", "attribute_match"),
    "cuisine": ("restaurants", "attribute_match"),
    "travel_time": ("local_mobility", "compactness")}


class AtomicRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    requirement_id: str
    evidence_span: str
    canonical_requirement: dict[str, Any]
    criterion: str | None = None
    tier: Literal["deontic", "teleological", "bouletic", "unresolved", "objective"]
    condition: dict[str, Any]
    guard: dict[str, Any] | None = None
    violation_definition: str | None = None
    resolution_status: Literal["resolved", "pending_binding", "clarification_required"]
    classification_reason: str


class PlanningFactor(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    factor_id: str
    requirement_ids: tuple[str, ...] = ()
    category: str | None = None
    criterion: str | None = None
    tier: str
    assigned_weight: float | None = None
    inferred_importance: float | None = None
    priority_source: str
    evidence: tuple[str, ...]
    resolution_status: str
    planning_guidance: str


class PreprocessingResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    session_id: str
    request_id: str
    revision: int = Field(ge=0)
    profile_revision: int | None = None
    preprocessing_status: Literal["ready", "ready_with_warnings", "clarification_required",
                                  "conflicting_requirements", "invalid_input", "processing_failed"]
    ir_snapshot_id: str
    ir: dict[str, Any]
    structured_request: dict[str, Any]
    atomic_requirements: tuple[AtomicRequirement, ...]
    soft_constraint_weights: dict[str, float]
    mass_accounting: dict[str, Any]
    priority_graph: dict[str, Any]
    important_planning_factors: dict[str, tuple[PlanningFactor, ...]]
    detected_conflicts: tuple[dict[str, Any], ...]
    unresolved_requirements: tuple[str, ...]
    planning_context: dict[str, Any]
    preprocessing_digest: str | None = None

    @model_validator(mode="after")
    def consistent_snapshot(self) -> "PreprocessingResult":
        ir = FusedPreferenceConstraintIR.model_validate(self.ir)
        ir.verify_snapshot()
        if (ir.snapshot_context.snapshot_id != self.ir_snapshot_id or
            ir.snapshot_context.session_id != self.session_id or
            ir.snapshot_context.revision != self.revision or
            ir.request_id != self.request_id):
            raise ValueError("Preprocessing and IR snapshot identity mismatch")
        if self.planning_context.get("ir_snapshot_id") != self.ir_snapshot_id:
            raise ValueError("Planning context and IR snapshot identity mismatch")
        content = self.model_dump(mode="json", exclude={"preprocessing_digest"})
        expected = sha256(json.dumps(content, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
        if self.preprocessing_digest is None:
            object.__setattr__(self, "preprocessing_digest", expected)
        elif self.preprocessing_digest != expected:
            raise ValueError("Preprocessing content changed")
        return self


class PreprocessingFailure(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    preprocessing_status: Literal["invalid_input", "processing_failed"]
    session_id: str | None = None
    request_id: str | None = None
    revision: int | None = None
    reasons: tuple[str, ...]


def _money(raw: str) -> int:
    match = _AMOUNT.search(raw)
    if match is None:
        raise ValueError("Missing monetary amount")
    amount = Decimal(match.group(1).replace(",", ""))
    if "million" in raw.casefold():
        amount *= 1_000_000
    if amount != amount.to_integral_value():
        raise ValueError("VND amount is not integral")
    return int(amount)


def _requirement(identifier: str, span: str, *, category: str | None, target: str,
                 operator: str, value: Any, modality: str, criterion: str | None,
                 unit: str | None = None, **extra: Any) -> tuple[Requirement, str | None]:
    req = Requirement(id=identifier, category=category, target=target, operator=operator,
        value=value, unit=unit, modality=modality, evidence_references=[f"text:{span}"],
        **extra)
    return req, criterion


def _extract(text: str) -> tuple[list[tuple[Requirement, str | None, str]], list[str], dict[str, Any], list[tuple[str, str, str]]]:
    requirements: list[tuple[Requirement, str | None, str]] = []
    unresolved: list[str] = []
    context: dict[str, Any] = {}
    relations: list[tuple[str, str, str]] = []
    count = 0
    def add(span: str, **kwargs: Any) -> None:
        nonlocal count
        count += 1
        req, criterion = _requirement(f"PP{count:03d}", span, **kwargs)
        requirements.append((req, criterion, span))
    for clause in _CLAUSE.split(text.strip()):
        span = clause.strip()
        if not span:
            continue
        low = span.casefold()
        recognized = False
        route = re.search(r"\bfrom\s+([A-Za-zÀ-ỹ ]+?)\s+to\s+([A-Za-zÀ-ỹ ]+?)(?=\s+with\b|\s+for\b|\s+and\b|$)", span, re.I)
        if route:
            context["origin"] = route.group(1).strip()
            context["destination"] = route.group(2).strip()
            add(route.group(0), category=None, target="origin", operator="eq",
                value=context["origin"], modality="must", criterion=None)
            add(route.group(0), category=None, target="destination", operator="eq",
                value=context["destination"], modality="must", criterion=None)
            recognized = True
        travelers = re.search(r"\b(?:for|with)\s+(\d+)\s+(?:travelers|travellers|people|persons)\b", span, re.I)
        if travelers:
            context["party_size"] = int(travelers.group(1))
            add(travelers.group(0), category=None, target="party_size", operator="eq",
                value=context["party_size"], modality="must", criterion=None)
            recognized = True
        dates = re.search(r"\bfrom\s+(\d{4}-\d{2}-\d{2})\s+to\s+(\d{4}-\d{2}-\d{2})\b", span)
        if dates:
            context["start_date"], context["end_date"] = dates.group(1), dates.group(2)
            for field in ("start_date", "end_date"):
                add(dates.group(0), category=None, target=field, operator="eq",
                    value=context[field], modality="must", criterion=None)
            recognized = True
        days = re.search(r"\b(?:a|for a|plan a)\s+(\d+|one|two|three|four|five|six|seven)[- ]day\b", low)
        if days:
            token = days.group(1)
            number = int(token) if token.isdigit() else {"one": 1, "two": 2, "three": 3,
                "four": 4, "five": 5, "six": 6, "seven": 7}[token]
            context["duration_days"] = number
            add(span, category=None, target="duration", operator="eq", value=number,
                modality="must", criterion=None, unit="days")
            recognized = True
        destination = re.search(r"\b(?:trip to|travel to|visit)\s+([A-Za-zÀ-ỹ ]+?)(?=\s+with\b|\s+for\b|\s+and\b|\s+where\b|$)", span, re.I)
        if destination and ("trip to" in low or "travel to" in low):
            value = destination.group(1).strip()
            context["destination"] = value
            add(span, category=None, target="destination", operator="eq", value=value,
                modality="must", criterion=None)
            recognized = True
        for budget in re.finditer(r"(?:(?:maximum|strict|total) budget(?:\s+must\s+be\s+(?:below|at least|under))?|(?:must not|cannot) exceed|(?:at least|minimum)\s+budget|around|about|ideally|prefer(?:red)?[^.;]*?under)\s+(?:of\s+)?(?:VND\s*)?\d[\d,.]*(?:\s*million)?\s*(?:VND)?", span, re.I):
            phrase = budget.group(0)
            if "vnd" not in phrase.casefold():
                unresolved.append(span)
                continue
            bound = "gte" if re.search(r"at least|minimum", phrase, re.I) else "lt" if re.search(r"\bbelow\b|\bunder\b", phrase, re.I) else "lte"
            hard = bool(re.search(r"maximum|strict|must not|cannot|minimum|at least|must be", phrase, re.I))
            add(phrase, category=None, target="total_cost", operator=bound,
                value=_money(phrase), modality="must" if hard else "prefer",
                criterion=None, unit="VND", measurement_scope="per_group", period="per_trip")
            recognized = True
        inclusion = re.search(r"\b([A-Za-zÀ-ỹ ]+?)\s+must be included\b", span, re.I)
        if inclusion:
            value = inclusion.group(1).strip()
            if re.search(r"\bseafood\s+meal\b", value, re.I):
                add(inclusion.group(0), category="restaurants", target="cuisine",
                    operator="contains", value="seafood", modality="must", criterion="attribute_match")
                recognized = True
            elif not re.search(r"\b(?:meal|hotel|restaurant)\b", value, re.I):
                add(inclusion.group(0), category="attractions", target="place_inclusion",
                    operator="contains", value=value, modality="must", criterion="attribute_match")
                recognized = True
        history = re.search(r"(?:strongly prefer|really want|prefer)\s+(?:historical|history)(?:\s+attractions|\s+sites)?", span, re.I)
        if history:
            add(history.group(0), category="attractions", target="visit_type",
                operator="contains", value="history", modality="should" if "strongly" in history.group(0).lower() else "prefer",
                criterion="attribute_match")
            recognized = True
        hotel = re.search(r"(?:hotels?|accommodation)\s+with\s+(?:customer\s+)?ratings?\s+of\s+at\s+least\s+(\d+(?:\.\d+)?)\s+out\s+of\s+(\d+)", span, re.I)
        if hotel:
            scale = int(hotel.group(2))
            add(hotel.group(0), category="accommodation", target="rating", operator="gte",
                value=float(hotel.group(1)), modality="should" if "strongly" in low else "prefer",
                criterion="rating", rating_scale=f"0-{scale}")
            recognized = True
        vague = re.search(r"\bmust (?:have|be|stay)\s+(?:a\s+)?hotel\s+(?:nearby|in a good location|close to everything)\b", span, re.I)
        if vague:
            add(vague.group(0), category="accommodation", target="hotel_location",
                operator="contains", value="unspecified_location", modality="must",
                criterion="attribute_match", modality_uncertainty="operational_predicate_missing")
            recognized = True
        seafood = re.search(r"(?:if possible,?\s*)?(?:include|have)\s+(?:a\s+)?seafood\s+meal", span, re.I)
        if seafood:
            add(seafood.group(0), category="restaurants", target="cuisine",
                operator="contains", value="seafood", modality="prefer" if "if possible" not in low else "optional",
                criterion="attribute_match",
                **({"guard": {"kind": "availability", "expression": "if possible"}}
                    if "if possible" in low else {}))
            recognized = True
        if "minimize unnecessary travel" in low:
            add("minimize unnecessary travel", category="local_mobility", target="travel_time",
                operator="lte", value="unnecessary_travel", modality="prefer",
                criterion="compactness", direction="minimize")
            recognized = True
        priority = re.search(r"(hotel quality|accommodation quality|sightseeing|historical attractions|cost|price|budget)\s+is\s+more important than\s+(hotel quality|accommodation quality|sightseeing|historical attractions|other preferences)", span, re.I)
        if priority:
            relations.append((priority.group(1).lower(), priority.group(2).lower(), priority.group(0)))
            recognized = True
        no_flight = re.search(r"\bno flights?\b|\b(?:avoid|exclude) flights?\b", span, re.I)
        if no_flight:
            context["flight_based"] = False
            add(no_flight.group(0), category="flights", target="category_use",
                operator="eq", value=False, modality="must_not", criterion=None)
            recognized = True
        if not recognized:
            unresolved.append(span)
    return requirements, list(dict.fromkeys(unresolved)), context, relations


def _atomic(req: Requirement, criterion: str | None, span: str) -> AtomicRequirement:
    extra = req.model_extra or {}
    unresolved = extra.get("modality_uncertainty") is not None or (
        req.target == "rating" and req.rating_scale not in {"0-5", "1-5"})
    tier = _MODALITY.get(req.modality, "unresolved")
    return AtomicRequirement(requirement_id=req.id, evidence_span=span,
        canonical_requirement=req.model_dump(mode="json"), criterion=criterion, tier=tier,
        condition={"target": req.target, "operator": req.operator, "value": req.value,
            "unit": req.unit, "scope": req.measurement_scope, "period": req.period},
        guard=extra.get("guard"),
        violation_definition=f"{req.target} {req.operator} {req.value}" if not unresolved else None,
        resolution_status="clarification_required" if unresolved else
            "pending_binding" if req.target in {"place_inclusion", "travel_time", "hotel_location"}
                or extra.get("guard") is not None else "resolved",
        classification_reason="explicit mandatory wording" if tier == "deontic" else
            "explicit strong preference" if tier == "teleological" else "explicit flexible wording")


def _weights(ir: FusedPreferenceConstraintIR, atoms: tuple[AtomicRequirement, ...]) -> tuple[dict[str, float], dict[str, Any]]:
    cells: dict[tuple[str, str], list[str]] = defaultdict(list)
    unresolved: list[str] = []
    for atom in atoms:
        req = atom.canonical_requirement
        if atom.tier not in {"teleological", "bouletic"}:
            continue
        category, criterion = req.get("category"), atom.criterion
        if category not in CATEGORY_ORDER or criterion not in CRITERION_ORDER or category not in ir.effective_criterion_weights:
            unresolved.append(atom.requirement_id)
            continue
        cells[(category, criterion)].append(atom.requirement_id)
    weights: dict[str, float] = {}
    allocated: dict[str, float] = {}
    for (category, criterion), ids in cells.items():
        joint = ir.effective_category_weights[category] * ir.effective_criterion_weights[category].get(criterion, 0)
        share = joint / len(ids)
        for identifier in ids:
            weights[identifier] = share
        allocated[f"{category}.{criterion}"] = joint
    return weights, {"policy": "equal_share_distinct_requirements/1.0",
        "allocated_by_cell": allocated, "unmapped_requirement_ids": unresolved,
        "total_allocated": sum(weights.values()),
        "unallocated_preference_mass": max(0.0, 1.0 - sum(allocated.values()))}


def preprocess_trip_request(user_prompt: str, validated_disc_profile: PTSOnboardingProfile | dict[str, Any],
                            session_context: dict[str, Any], *,
                            annotated_requirements: list[dict[str, Any]] | None = None) -> PreprocessingResult:
    """Compile one request revision; callers may persist the result in a Trip Session."""
    if not isinstance(user_prompt, str) or not user_prompt.strip():
        raise ValueError("Trip prompt is required")
    profile = canonicalize_profile(validated_disc_profile)
    session_id = session_context["session_id"]
    revision = session_context["revision"]
    request_id = session_context.get("request_id") or uuid4().hex
    if not isinstance(session_id, str) or not session_id or not isinstance(revision, int) or revision < 0:
        raise ValueError("Valid session identity and revision required")
    parsed, unresolved_text, extracted_context, relations = _extract(user_prompt)
    if annotated_requirements:
        for row in annotated_requirements:
            span = row.get("evidence_span")
            if not isinstance(span, str) or span not in user_prompt:
                raise ValueError("Annotation evidence must occur verbatim in prompt")
            if row.get("modality") in {"must", "must_not"} and not re.search(
                r"\b(?:must|mandatory|required|cannot|do not|don't|maximum|minimum|at least)\b", span, re.I):
                raise ValueError("Hard annotation lacks mandatory evidence")
            payload = {k: v for k, v in row.items() if k not in {"evidence_span", "criterion"}}
            req = Requirement.model_validate({**payload, "evidence_references": [f"text:{span}"],
                "source": "explicit_request"})
            parsed = [item for item in parsed if not (
                item[2] in span and item[0].target == req.target and item[0].value == req.value)]
            parsed.append((req, row.get("criterion"), span))
            if span in unresolved_text:
                unresolved_text.remove(span)
    # Preserve duplicate evidence while keeping one canonical semantic requirement.
    dedup: dict[tuple[Any, ...], tuple[Requirement, str | None, str]] = {}
    for req, criterion, span in parsed:
        key = (req.category, req.target, req.operator, str(req.value), req.unit,
               req.modality in {"must_not", "should_not"}, str((req.model_extra or {}).get("guard")))
        if key in dedup:
            old, old_criterion, old_span = dedup[key]
            rank = {"must": 4, "must_not": 4, "should": 3, "should_not": 3,
                    "prefer": 2, "optional": 1, "unspecified": 0}
            if rank[req.modality] > rank[old.modality]:
                req.evidence_references = list(dict.fromkeys([*old.evidence_references, *req.evidence_references]))
                dedup[key] = (req, criterion or old_criterion, old_span)
            else:
                old.evidence_references.append(f"text:{span}")
        else:
            dedup[key] = (req, criterion, span)
    parsed = list(dedup.values())
    for req, criterion, _ in parsed:
        if criterion is not None and criterion not in CRITERION_ORDER:
            raise ValueError(f"Unsupported criterion association: {criterion}")
        expected = _ASSOCIATIONS.get(req.target)
        if expected is not None and (req.category, criterion) != expected:
            raise ValueError(f"Incompatible category/criterion association: {req.id}")
        if req.category is None and criterion is not None:
            raise ValueError(f"Global requirement cannot use a category criterion: {req.id}")
    context = deepcopy(session_context.get("trip_context") or {})
    for key, value in extracted_context.items():
        if key in context and context[key] is not None and context[key] != value:
            raise ValueError(f"Prompt and structured trip context disagree: {key}")
        context[key] = value
    atoms = tuple(_atomic(*item) for item in parsed)
    edges = []
    price_evidence = []
    for left, right, span in relations:
        if left in {"cost", "price", "budget"}:
            price_evidence.append(f"text:{span}")
            continue
        left_cat = "accommodation" if "hotel" in left or "accommodation" in left else "attractions"
        right_cat = "accommodation" if "hotel" in right or "accommodation" in right else "attractions"
        left_id = next((a.requirement_id for a in atoms if a.canonical_requirement["category"] == left_cat and a.tier != "deontic"), None)
        right_id = next((a.requirement_id for a in atoms if a.canonical_requirement["category"] == right_cat and a.tier != "deontic"), None)
        if left_id and right_id and left_id != right_id:
            edges.append((left_id, right_id, span))
        else:
            unresolved_text.append(span)
    if len(edges) != len(set((a, b) for a, b, _ in edges)):
        edges = list({(a, b): (a, b, span) for a, b, span in edges}.values())
    outgoing: dict[str, set[str]] = defaultdict(set)
    incoming: dict[str, set[str]] = defaultdict(set)
    for higher, lower, _ in edges:
        outgoing[higher].add(lower)
        incoming[lower].add(higher)
    vertices = set(outgoing) | set(incoming)
    sources = [v for v in vertices if not incoming[v]]
    chain = len(sources) == 1 and all(len(outgoing[v]) <= 1 and len(incoming[v]) <= 1 for v in vertices)
    ordered = []
    if chain:
        current = sources[0]
        while current not in ordered:
            ordered.append(current)
            next_items = outgoing[current]
            if not next_items:
                break
            current = next(iter(next_items))
        chain = len(ordered) == len(vertices)
    if edges and not chain:
        unresolved_text.append("Explicit priority graph cannot be represented as one ordered tier chain")
    policy = {"status": "explicit" if chain and edges or price_evidence else "unspecified",
        "ordered_tiers": [[item] for item in ordered] if chain else [],
        "price_first": bool(price_evidence),
        "evidence_references": ([f"text:{span}" for _, _, span in edges] if chain else [])
            + price_evidence}
    request = StructuredTravelRequest(request_id=request_id, user_id=profile.user_id,
        session_id=session_id, revision=revision, trip_context=context,
        requirements=[r for r, _, _ in parsed if r.target not in
            {"origin", "destination", "duration", "start_date", "end_date"}],
        priority_policy=policy)
    ir = PreferenceConstraintFusion({"exchange_rates": {"USD": {
        "rate": str(settings.usd_to_vnd), "source": "pts_settings.usd_to_vnd"}}}).fuse(profile, request)
    ir.verify_snapshot()
    handoff = prepare_astor_input(ir)
    weights, mass = _weights(ir, atoms)
    conflicts = list(ir.conflict_report.get("unresolved", []))
    graph = {"strict_edges": [{"higher": a, "lower": b, "evidence": f"text:{span}"}
        for a, b, span in edges], "price_first": bool(price_evidence),
        "price_evidence": price_evidence, "source": "explicit_request", "cycle": False}
    for node in vertices:
        pending = [node]
        seen = set()
        while pending:
            current = pending.pop()
            for higher, lower, _ in edges:
                if higher == current:
                    if lower == node:
                        graph["cycle"] = True
                    if lower not in seen:
                        seen.add(lower)
                        pending.append(lower)
    if graph["cycle"]:
        conflicts.append({"status": "priority_cycle", "requirements": sorted(vertices)})
    groups: dict[str, list[PlanningFactor]] = {k: [] for k in
        ("mandatory", "primary", "secondary", "profile_guidance", "unresolved")}
    for atom in atoms:
        req = atom.canonical_requirement
        group = "unresolved" if atom.resolution_status == "clarification_required" else (
            "mandatory" if atom.tier == "deontic" else "primary" if atom.tier == "teleological"
            else "secondary")
        groups[group].append(PlanningFactor(factor_id=f"factor:{atom.requirement_id}",
            requirement_ids=(atom.requirement_id,), category=req["category"], criterion=atom.criterion,
            tier=atom.tier, assigned_weight=weights.get(atom.requirement_id),
            inferred_importance=weights.get(atom.requirement_id),
            priority_source="explicit_request", evidence=(f"text:{atom.evidence_span}",),
            resolution_status=atom.resolution_status,
            planning_guidance=f"Respect {req['target']} {req['operator']} {req['value']} under {atom.tier} modality."))
    for pref in ir.effective_preferences:
        if pref.get("status") != "active" or pref.get("scope") != "long_term":
            continue
        groups["profile_guidance"].append(PlanningFactor(factor_id=f"profile:{pref['id']}",
            category=pref["category"], tier="inferred", priority_source="profile",
            evidence=tuple(pref.get("evidence_references", [])), resolution_status="resolved",
            planning_guidance=f"Consider {pref['target']}={pref['effective_value']} as long-term guidance."))
    blocking = [a.requirement_id for a in atoms if a.tier == "deontic" and a.resolution_status == "clarification_required"]
    blocking.extend(span for span in unresolved_text if re.search(
        r"\b(?:must|mandatory|required|cannot|do not|don't|maximum|minimum)\b", span, re.I)
        and not re.search(r"\b(?:do not|don't) necessarily need\b|\bnot (?:required|mandatory)\b", span, re.I))
    if conflicts:
        status = "conflicting_requirements"
    elif blocking or handoff.readiness_status == "invalid_ir" or any(
        c.get("modality_evidence") in {"must", "must_not"} and
        c.get("normalization_status") in {"pending_semantic_validation", "unresolved_scope", "unresolved_unit"}
        for c in ir.constraint_candidates):
        status = "clarification_required"
    elif unresolved_text or any(a.resolution_status != "resolved" for a in atoms):
        status = "ready_with_warnings"
    else:
        status = "ready"
    context_out = {"schema_version": "disc_astor_planning_context/1.0",
        "ir_snapshot_id": ir.snapshot_context.snapshot_id, "trip_context": ir.trip_context,
        "profile_revision": profile.profile_revision,
        "preference_provenance": deepcopy(profile.provenance),
        "mandatory": [a.model_dump(mode="json") for a in groups["mandatory"]],
        "strong_soft": [a.model_dump(mode="json") for a in groups["primary"]],
        "weak_soft": [a.model_dump(mode="json") for a in groups["secondary"]],
        "explicit_priority_relations": graph["strict_edges"],
        "priority_policy": ir.priority_policy.model_dump(mode="json"),
        "soft_importance": weights, "mass_accounting": mass,
        "allowed_soft_tradeoffs": list(ir.conflict_report.get("potential_tradeoffs", [])),
        "original_objectives": ([{"target": "total_cost", "direction": "minimize",
            "evidence": price_evidence, "source": "explicit_request"}] if price_evidence else []),
        "initial_category_weights": ir.initial_category_weights,
        "effective_category_weights": ir.effective_category_weights,
        "effective_criterion_weights": ir.effective_criterion_weights,
        "semantic_preferences": deepcopy(profile.initial_state.semantic_preferences),
        "specialization_attributes": (profile.initial_state.activity_preferences.model_dump(mode="json")
            if profile.initial_state.activity_preferences is not None else None),
        "important_planning_factors": {k: [f.model_dump(mode="json") for f in v] for k, v in groups.items()},
        "unresolved_text": unresolved_text, "conflicts": conflicts,
        "instructions": ["Hard requirements are mandatory; do not silently relax them.",
            "Explicit priority relations outrank DISC-derived importance.",
            "DISC weights express soft importance, not feasibility or a budget allocation.",
            "Do not fabricate missing facts or rewrite canonical modality."],
        "eligible_for_planning": status in {"ready", "ready_with_warnings"} and not blocking}
    return PreprocessingResult(session_id=session_id, request_id=request_id, revision=revision,
        profile_revision=profile.profile_revision, preprocessing_status=status,
        ir_snapshot_id=ir.snapshot_context.snapshot_id, ir=ir.to_dict(),
        structured_request=request.model_dump(mode="json"),
        atomic_requirements=atoms, soft_constraint_weights=weights,
        mass_accounting=mass, priority_graph=graph,
        important_planning_factors={k: tuple(v) for k, v in groups.items()},
        detected_conflicts=tuple(conflicts),
        unresolved_requirements=tuple([*unresolved_text, *blocking]), planning_context=context_out)


def preprocess_existing_session(session_id: str, user_id: int, expected_revision: int,
                                user_prompt: str,
                                validated_disc_profile: PTSOnboardingProfile | dict[str, Any],
                                *, annotated_requirements: list[dict[str, Any]] | None = None) -> PreprocessingResult:
    """Opt-in session update. Clears stale plans and keeps one authoritative IR."""
    from app.disc_fusion.session import load_session, save_session, session_transaction

    with session_transaction():
        state = load_session(session_id, user_id)
        if state.revision != expected_revision:
            raise ValueError("stale session revision")
        profile = canonicalize_profile(validated_disc_profile)
        if profile.user_id != str(user_id):
            raise ValueError("session and profile user mismatch")
        old_ir = FusedPreferenceConstraintIR.model_validate(state.fused_ir)
        old_ir.verify_snapshot()
        if old_ir.initial_category_weights != profile.initial_state.category_weights:
            raise ValueError("session profile weights differ from supplied profile")
        if (old_ir.global_criterion_weights is not None and
            old_ir.global_criterion_weights != profile.initial_state.criterion_weights):
            raise ValueError("session criterion weights differ from supplied profile")
        _, _, new_context, _ = _extract(user_prompt)
        result = preprocess_trip_request(user_prompt, profile, {
            "session_id": session_id, "request_id": state.request_id,
            "revision": expected_revision + 1,
            "trip_context": {k: v for k, v in old_ir.trip_context.items()
                if k in {"origin", "destination", "duration_days", "duration_nights", "party_size",
                    "travel_region", "flight_based", "excluded_categories", "start_date", "end_date"}
                    and k not in new_context}},
            annotated_requirements=annotated_requirements)
        view = result.model_dump(mode="json", exclude={"ir", "preprocessing_digest"})
        view["view_digest"] = sha256(json.dumps(view, ensure_ascii=False,
            sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
        updated = state.model_copy(update={"revision": expected_revision + 1,
            "query_text": user_prompt, "query": {},
            "structured_request": result.structured_request,
            "explicit_requirements": [a.canonical_requirement for a in result.atomic_requirements],
            "fused_ir": result.ir,
            "handoff_status": result.preprocessing_status,
            "legacy_execution_status": "preprocessing_only",
            "preprocessing_view": view,
            "current_plan": None, "options": [], "tournament_result": None,
            "approved_component_locks": {}, "status": "preprocessed"})
        save_session(updated, expected_revision)
        return result


def try_preprocess_trip_request(user_prompt: str,
                                validated_disc_profile: PTSOnboardingProfile | dict[str, Any],
                                session_context: dict[str, Any], *,
                                annotated_requirements: list[dict[str, Any]] | None = None
                                ) -> PreprocessingResult | PreprocessingFailure:
    """Result-oriented boundary for callers that need explicit failure statuses."""
    identity = {key: session_context.get(key) for key in ("session_id", "request_id", "revision")}
    try:
        return preprocess_trip_request(user_prompt, validated_disc_profile, session_context,
            annotated_requirements=annotated_requirements)
    except (ValueError, KeyError, TypeError, ValidationError) as exc:
        return PreprocessingFailure(preprocessing_status="invalid_input",
            reasons=(str(exc),), **identity)
    except Exception as exc:
        return PreprocessingFailure(preprocessing_status="processing_failed",
            reasons=(f"{type(exc).__name__}: {exc}",), **identity)

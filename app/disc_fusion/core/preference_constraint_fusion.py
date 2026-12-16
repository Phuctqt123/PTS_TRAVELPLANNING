from __future__ import annotations

from copy import deepcopy
import math
from typing import Any

from pydantic import BaseModel, ValidationError

from app.disc_fusion.models.schemas import CATEGORY_ORDER, CRITERION_ORDER
from app.disc_fusion.models.fusion import (
    FusedPreferenceConstraintIR, FusionConfig, FusionValidationError, SCHEMA_VERSION,
    StructuredTravelRequest, Requirement,
)
from app.disc_fusion.core.fusion_numeric import normalize_requirement, numeric_conflicts
from app.disc_fusion.core.criterion_policy import (
    PROJECTION_POLICY_VERSION, binding_capability, project_global_criteria,
)


def _data(value: Any) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return deepcopy(value)
    raise FusionValidationError("invalid_type", "input", "Expected a model or mapping")


def _vector(raw: Any, keys: list[str], field: str, tolerance: float) -> dict[str, float]:
    if not keys or not isinstance(raw, dict) or set(raw) != set(keys) or any(not isinstance(k, str) or not k.strip() for k in keys):
        raise FusionValidationError("invalid_vector", field, f"Expected exactly {keys}")
    result = {}
    for key in keys:
        value = raw[key]
        if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0:
            raise FusionValidationError("invalid_weight", f"{field}.{key}", "Weight must be finite and nonnegative")
        result[key] = float(value)
    if abs(sum(result.values()) - 1) > tolerance:
        raise FusionValidationError("invalid_normalization", field, "Weights must sum to one")
    return result


def _canonical(target: str, value: Any) -> tuple[str, Any]:
    target = target.strip().lower().replace(" ", "_")
    aliases = {"culture": "cultural_match", "cultural_attractions": "cultural_match",
               "long_transfer": "travel_distance", "mobility_burden": "travel_distance"}
    value = value.strip().lower() if isinstance(value, str) else value
    if target == "visit_type" and value in {"culture", "cultural"}:
        return "cultural_match", None
    return aliases.get(target, target), value


def _profile(raw: Any, tolerance: float) -> dict[str, Any]:
    data = _data(raw)
    state = data.get("initial_state", data)
    if not isinstance(state, dict):
        raise FusionValidationError("invalid_profile", "initial_state", "Expected an object")
    user_id = data.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        raise FusionValidationError("missing_field", "user_id", "A user identifier is required")
    categories = _vector(state.get("category_weights"), CATEGORY_ORDER, "category_weights", tolerance)
    criterion_raw = state.get("criterion_weights")
    criteria: dict[str, dict[str, float]] = {}
    criterion_sources: dict[str, str] = {}
    global_criteria = None
    if criterion_raw is None:
        missing_criteria = True
    elif set(criterion_raw) == set(CRITERION_ORDER):
        vector = _vector(criterion_raw, CRITERION_ORDER, "criterion_weights", tolerance)
        global_criteria = vector
        missing_criteria = False
    elif isinstance(criterion_raw, dict) and set(criterion_raw).issubset(CATEGORY_ORDER):
        criteria = {c: _vector(v, list(v), f"criterion_weights.{c}", tolerance) for c, v in criterion_raw.items()}
        criterion_sources = {c: f"initial_state.criterion_weights.{c}" for c in criteria}
        missing_criteria = False
    else:
        raise FusionValidationError("invalid_vector", "criterion_weights", "Expected global criterion vector or category-specific vectors")
    supplied = state.get("category_criterion_weights", {})
    if not isinstance(supplied, dict) or any(c not in CATEGORY_ORDER for c in supplied):
        raise FusionValidationError("invalid_vector", "category_criterion_weights", "Unsupported category")
    criteria.update({c: _vector(v, list(v), f"category_criterion_weights.{c}", tolerance) for c, v in supplied.items()})
    criterion_sources.update({c: f"initial_state.category_criterion_weights.{c}" for c in supplied})
    missing_criteria = global_criteria is None and not criteria
    semantic = state.get("semantic_preferences", state)
    activity = state.get("activity_preferences") or {}
    if not isinstance(semantic, dict) or not isinstance(activity, dict):
        raise FusionValidationError("invalid_profile", "semantic_preferences", "Expected objects")
    return {"user_id": user_id, "category_weights": categories, "criterion_weights": criteria,
            "criterion_sources": criterion_sources,
            "global_criterion_weights": global_criteria,
            "missing_criteria": missing_criteria, "semantic": semantic, "activity": activity,
            "pts_memory": state.get("pts_memory", {}),
            "disc_source_tags": state.get("disc_source_tags", {}),
            "disc_profile": state.get("disc_profile", data.get("disc_profile")),
            "provenance": data.get("provenance"), "metadata": data.get("metadata"),
            "profile_revision": data.get("profile_revision"),
            "confidence": data.get("confidence"), "unknown_fields": {
                k: v for k, v in data.items() if k not in {"user_id", "initial_state", "answers", "metadata", "disc_profile", "provenance", "confidence"}}}


def _weight_provenance(profile: dict[str, Any], effective_theta: dict[str, dict[str, float]], policy: str,
                       config: FusionConfig, resolution: dict[str, str]) -> dict[str, Any]:
    supplied = profile.get("provenance") or {}
    metadata = profile.get("metadata") or {}
    confidence = profile.get("confidence") or {}
    profile_revision = profile.get("profile_revision")
    if profile_revision is None:
        profile_revision = metadata.get("revision")
    if isinstance(profile_revision, bool) or not isinstance(profile_revision, int) or profile_revision < 0:
        profile_revision = None
    is_default = supplied.get("category_weights") == "documented_default"
    is_disc = str(metadata.get("source", "")).startswith("disc_travel_onboarding") or supplied.get("profile") == "disc_onboarding"
    source = "system_default" if is_default else "disc_onboarding" if is_disc else "unknown"
    origin = "defaulted" if is_default else "inferred" if is_disc else "unknown"

    def initial(reference: str, score_key: str) -> dict[str, Any]:
        allocation_source = supplied.get("category_source" if score_key == "category_weights" else "criterion_source")
        value_origin = ("explicit" if allocation_source == "user_override" else
                        "derived" if allocation_source == "prompt_quiz_fusion" else origin)
        evidence = [reference]
        if allocation_source:
            evidence.append(f"profile.provenance.{score_key.split('_')[0]}_source")
        return {"source_type": source, "source_reference": reference,
                "evidence_references": evidence, "value_origin": value_origin,
                "confidence": confidence.get(score_key), "profile_revision": profile_revision}

    def effective(reference: str, transformation: str) -> dict[str, Any]:
        return {"source_type": "fusion_derived", "source_reference": reference,
                "evidence_references": [reference], "transformation": transformation,
                "value_origin": "derived", "confidence": confidence.get(
                    "category_weights" if reference == "initial_category_weights" else "criterion_weights"),
                "profile_revision": profile_revision}

    native = {c: initial(profile["criterion_sources"][c], "criterion_weights")
              for c in profile["criterion_weights"]}
    effective_criteria = {}
    for category in effective_theta:
        if category in config.category_criterion_overrides:
            effective_criteria[category] = {"source_type": config.adjustment_source or "unknown",
                "source_reference": f"fusion_config.category_criterion_overrides.{category}",
                "evidence_references": [f"fusion_config.category_criterion_overrides.{category}"],
                "transformation": config.adjustment_reason, "value_origin": "explicit"}
        else:
            reference = ("initial_global_criterion_weights" if resolution.get(category) in
                {"inherited_global", "projected_global"}
                else f"initial_criterion_weights.{category}")
            effective_criteria[category] = effective(reference,
                PROJECTION_POLICY_VERSION if resolution.get(category) == "projected_global"
                else "applicability_and_config")
    return {"initial_category": initial("initial_state.category_weights", "category_weights"),
            "initial_global_criterion": initial("initial_state.criterion_weights", "criterion_weights")
                if profile["global_criterion_weights"] is not None else None,
            "initial_category_criteria": native,
            "effective_category": effective("initial_category_weights", policy),
            "effective_category_criteria": effective_criteria}


def _criterion_binding(applicability: dict[str, str], effective_theta: dict[str, dict[str, float]]) -> dict[str, dict[str, str]]:
    binding = {}
    for category in CATEGORY_ORDER:
        keys = list(dict.fromkeys([*CRITERION_ORDER, *effective_theta.get(category, {})]))
        if applicability[category] != "active":
            binding[category] = {key: "not_applicable" for key in keys}
        elif category not in effective_theta:
            binding[category] = {key: ("not_applicable" if binding_capability(category, key) == "not_applicable"
                else "unavailable") for key in keys}
        else:
            binding[category] = {key: binding_capability(category, key) for key in keys}
    return binding


def _preference(category: str, target: str, value: Any, source: str, reference: str,
                *, polarity: str = "positive", scope: str = "long_term", direction: str | None = None) -> dict[str, Any]:
    target, value = _canonical(target, value)
    return {"id": "", "category": category, "target": target, "original_value": value,
            "effective_value": value, "polarity": polarity, "direction": direction,
            "source": [source], "scope": scope, "status": "active", "decision": "preserved",
            "evidence_references": [reference], "explanation": "Preference evidence preserved.",
            "provenance": [{"source_type": source, "source_reference": reference,
                "evidence_references": [reference], "value_origin": (
                    "explicit" if source == "explicit_request" else
                    "inferred" if source in {"onboarding_survey", "pts_translator"} else "unknown")}]}


def _profile_preferences(profile: dict[str, Any]) -> list[dict[str, Any]]:
    sem, activity = profile["semantic"], profile["activity"]
    result = []
    for field, category, polarity in [
        ("preferred_attraction_themes", "attractions", "positive"),
        ("preferred_food_attributes", "restaurants", "positive"),
        ("liked_attributes", "attractions", "positive"),
        ("disliked_attributes", "attractions", "negative"),
    ]:
        for item in sem.get(field, []) or []:
            if not isinstance(item, str):
                continue
            item_category = category
            target = "dining_style" if field == "preferred_food_attributes" else "visit_type"
            if item == "long_transfer":
                target, item_category = "travel_distance", "local_mobility"
            memory = item in profile["pts_memory"].get(field, [])
            known_disc = (str((profile["metadata"] or {}).get("source", "")).startswith("disc_travel_onboarding")
                or isinstance(profile["provenance"], dict) and profile["provenance"].get("profile") == "disc_onboarding")
            disc = (item in profile["disc_source_tags"].get(field, [])
                    if profile["disc_source_tags"] else known_disc)
            source = ("onboarding_prompt" if (profile["metadata"] or {}).get("source") == "disc_travel_onboarding_v2"
                      else "onboarding_survey") if disc else "preference_memory" if memory else "unknown"
            pref = _preference(item_category, target, item, source, f"initial_state.{field}:{item}", polarity=polarity)
            if memory and disc:
                pref["source"].append("preference_memory")
                pref["provenance"].append({"source_type": "preference_memory",
                    "source_reference": f"pts_memory.{field}:{item}",
                    "evidence_references": [f"pts_memory.{field}:{item}"], "value_origin": "unknown"})
            result.append(pref)
    specialized = sem.get("specialized_preferences", {})
    if isinstance(specialized, dict):
        for category, info in specialized.items():
            if category not in CATEGORY_ORDER:
                raise FusionValidationError("unsupported_category", "specialized_preferences", category)
            if isinstance(info, dict):
                for item in info.get("specialty", []):
                    result.append(_preference(category, "visit_type" if category == "attractions" else "specialty", item,
                        "onboarding_survey", f"initial_state.specialized_preferences.{category}:{item}"))
    tolerance = sem.get("tolerance", {})
    if isinstance(tolerance, dict) and tolerance.get("mobility") is not None:
        result.append(_preference("local_mobility", "mobility_tolerance", tolerance["mobility"],
            "onboarding_survey", "initial_state.tolerance.mobility"))
    for index, item in enumerate(sem.get("preferences", []) or []):
        if not isinstance(item, dict) or item.get("category") not in CATEGORY_ORDER or not isinstance(item.get("target"), str):
            raise FusionValidationError("invalid_preference", f"initial_state.preferences.{index}", "Expected a supported category and target")
        result.append(_preference(item["category"], item["target"], item.get("value"),
            item.get("source", "direct_preference"), f"initial_state.preferences.{index}",
            polarity=item.get("polarity", "positive"), scope=item.get("scope", "long_term")))
    if activity.get("preference_scope"):
        result.append(_preference("attractions", "preference_scope", activity["preference_scope"], "onboarding_survey", "initial_state.activity_preferences.preference_scope"))
    if activity.get("activity_density"):
        result.append(_preference("attractions", "activity_density", activity["activity_density"], "onboarding_survey", "initial_state.activity_preferences.activity_density"))
    for field, category, target in [("preferred_attraction_count", "attractions", "attraction_count"),
                                    ("max_transfer_minutes", "local_mobility", "transfer_minutes"),
                                    ("preferred_food_experience_count", "restaurants", "food_experience_count")]:
        if activity.get(field) is not None:
            result.append(_preference(category, target, activity[field], "onboarding_survey", f"initial_state.activity_preferences.{field}"))
    return result


class PreferenceConstraintFusion:
    """Deterministic trip-level fusion. No stored profile is updated."""

    def __init__(self, config: FusionConfig | dict[str, Any] | None = None):
        self.config = config if isinstance(config, FusionConfig) else FusionConfig.model_validate(config or {})

    def fuse(self, initial_preference_state: Any, structured_request: Any) -> FusedPreferenceConstraintIR:
        profile = _profile(initial_preference_state, self.config.normalization_tolerance)
        try:
            request = StructuredTravelRequest.model_validate(_data(structured_request))
        except ValidationError as exc:
            first = exc.errors()[0]
            raise FusionValidationError("invalid_request", ".".join(map(str, first["loc"])), first["msg"]) from exc
        if profile["user_id"] != request.user_id:
            raise FusionValidationError("user_mismatch", "user_id", "Profile and request user identifiers differ")
        context = request.trip_context.model_dump(mode="json")
        if request.model_extra and request.model_extra.get("pts_extension") is not None:
            context["pts_extension"] = deepcopy(request.model_extra["pts_extension"])
        trace: list[dict[str, Any]] = []
        if profile["missing_criteria"]:
            trace.append({"decision": "unresolved", "field": "criterion_weights", "reason": "Unavailable in profile; no criteria fabricated"})
        elif profile["global_criterion_weights"] is not None:
            trace.append({"decision": "preserved", "field": "global_criterion_weights", "reason": "Existing global vector retained for category applicability projection"})
        applicability = {c: "active" for c in CATEGORY_ORDER}
        exclusion_reasons: dict[str, str] = {}
        excluded = set(context["excluded_categories"])
        for category in context["excluded_categories"]:
            exclusion_reasons[category] = "explicit_trip_exclusion"
        if context["flight_based"] is False:
            excluded.add("flights")
            exclusion_reasons.setdefault("flights", "non_flight_trip")
        if context["duration_nights"] == 0:
            excluded.add("accommodation")
            exclusion_reasons.setdefault("accommodation", "same_day_trip")
        for c in CATEGORY_ORDER:
            if c in excluded:
                applicability[c] = "not_applicable"
                trace.append({"decision": "deactivated", "category": c, "reason": "Explicit context exclusion or same-day/no-flight context"})
        if len(excluded) == len(CATEGORY_ORDER):
            raise FusionValidationError("zero_denominator", "trip_context.excluded_categories", "All categories are inactive")
        initial_w = profile["category_weights"]
        raw_w = {c: (initial_w[c] * (self.config.category_multipliers.get(c, 1.0) if self.config.category_strategy == "multiplicative" else 1.0)
                     if applicability[c] == "active" else 0.0) for c in CATEGORY_ORDER}
        denominator = sum(raw_w.values())
        if denominator <= 0:
            raise FusionValidationError("zero_denominator", "effective_category_weights", "Applicable categories have zero weight")
        effective_w = dict(initial_w) if all(v == "active" for v in applicability.values()) and self.config.category_strategy == "identity" else {c: raw_w[c] / denominator for c in CATEGORY_ORDER}
        normalization_policy = ("multiplicative_then_renormalization" if self.config.category_strategy == "multiplicative"
                                else "applicable_renormalization")
        if effective_w != initial_w:
            trace.append({"decision": "adjusted", "field": "category_weights", "source": self.config.adjustment_source or "trip_context", "reason": self.config.adjustment_reason or "Inactive categories excluded", "original": initial_w, "effective": effective_w})
        initial_theta = {c: dict(v) for c, v in profile["criterion_weights"].items()}
        resolution = {c: "native" for c in initial_theta}
        if profile["global_criterion_weights"] is not None and "attractions" not in initial_theta:
            initial_theta["attractions"] = dict(profile["global_criterion_weights"])
            resolution["attractions"] = "inherited_global"
            trace.append({"decision": "preserved", "field": "criterion_weights.attractions", "reason": "Documented identity projection of global attraction criteria"})
        if profile["global_criterion_weights"] is not None:
            for category in CATEGORY_ORDER:
                if category == "attractions" or category in initial_theta:
                    continue
                projected, metadata = project_global_criteria(category,
                    profile["global_criterion_weights"])
                trace.append({"decision": "projected" if projected is not None else "unresolved",
                    "field": f"criterion_weights.{category}", **metadata})
                if projected is not None:
                    initial_theta[category] = projected
                    resolution[category] = "projected_global"
        for c in CATEGORY_ORDER:
            resolution.setdefault(c, "unavailable")
        resolved_theta = {c: dict(v) for c, v in initial_theta.items()}
        for c, override in self.config.category_criterion_overrides.items():
            if c not in CATEGORY_ORDER:
                raise FusionValidationError("unsupported_category", "category_criterion_overrides", c)
            resolved_theta[c] = _vector(override, list(override), f"category_criterion_overrides.{c}", self.config.normalization_tolerance)
            resolution[c] = "explicit_override"
            trace.append({"decision": "adjusted", "field": f"criterion_weights.{c}", "source": self.config.adjustment_source, "reason": self.config.adjustment_reason})
        effective_theta = {}
        for category, factors in self.config.criterion_multipliers.items():
            if category not in resolved_theta or any(key not in resolved_theta[category] for key in factors):
                raise FusionValidationError("unknown_criterion", f"criterion_multipliers.{category}", "Override refers to unavailable criterion")
        for c, vector in resolved_theta.items():
            if applicability[c] != "active":
                continue
            factors = self.config.criterion_multipliers.get(c, {})
            raw = {k: v * factors.get(k, 1.0) for k, v in vector.items()}
            total = sum(raw.values())
            if total <= 0:
                raise FusionValidationError("zero_denominator", f"criterion_weights.{c}", "Criterion override has zero mass")
            effective_theta[c] = {k: raw[k] / total for k in vector} if factors else dict(vector)
            if factors:
                trace.append({"decision": "adjusted", "field": f"criterion_weights.{c}", "source": self.config.adjustment_source, "reason": self.config.adjustment_reason, "original": vector, "effective": effective_theta[c]})
        preferences = _profile_preferences(profile)
        for requirement in request.requirements:
            if requirement.modality not in {"must", "must_not"}:
                category = requirement.category or "attractions"
                preferences.append(_preference(category, requirement.target, requirement.value,
                    requirement.source, f"requirement:{requirement.id}", scope=requirement.scope,
                    polarity="negative" if requirement.modality == "should_not" else "positive", direction=requirement.direction))
        # Exact canonical target, value and polarity provide deterministic deduplication.
        merged: dict[tuple[Any, ...], dict[str, Any]] = {}
        for pref in preferences:
            key = (pref["category"], pref["target"], str(pref["effective_value"]), pref["polarity"])
            if key in merged:
                old = merged[key]
                old["source"] = list(dict.fromkeys(old["source"] + pref["source"]))
                old["evidence_references"] += pref["evidence_references"]
                old["provenance"] += pref["provenance"]
                old["direction"] = pref["direction"] or old["direction"]
                old["scope"] = "current_trip" if pref["scope"] == "current_trip" else old["scope"]
                old["decision"] = "merged"
                old["explanation"] = "Equivalent preference evidence merged."
                trace.append({"decision": "merged", "category": pref["category"], "target": pref["target"], "evidence": old["evidence_references"]})
            else:
                merged[key] = pref
        preferences = list(merged.values())
        conflicts = {"resolved": [], "unresolved": [], "potential_tradeoffs": [], "requires_clarification": False}
        for pref in preferences:
            if applicability[pref["category"]] != "active":
                pref["status"] = "inactive"
                pref["decision"] = "deactivated"
                pref["explanation"] = "Category inapplicable to this trip."
        for i, pref in enumerate(preferences, 1):
            pref["id"] = f"P{i:03d}"
        for req in request.requirements:
            if req.modality not in {"must", "must_not"}:
                continue
            target, value = _canonical(req.target, req.value)
            for pref in preferences:
                same_value = pref["effective_value"] == value
                if pref["status"] == "active" and pref["category"] == (req.category or pref["category"]) and pref["target"] == target and same_value and ((req.modality == "must_not" and pref["polarity"] == "positive") or (req.modality == "must" and pref["polarity"] == "negative")):
                    pref["status"], pref["decision"] = "overridden", "overridden"
                    pref["explanation"] = f"Mandatory requirement {req.id} takes precedence for this trip."
                    conflicts["resolved"].append({"status": "resolved_preference_override", "requirement": req.id, "preference": pref["id"]})
                    trace.append({"decision": "overridden", "requirement": req.id, "target": target, "value": value})
        for pref in preferences:
            if pref["scope"] != "current_trip" or "explicit_request" not in pref["source"] or pref["status"] != "active":
                continue
            for old in preferences:
                if old is pref or old["scope"] != "long_term" or old["status"] != "active":
                    continue
                exclusive_target = pref["target"] in {"dining_style", "preference_scope", "activity_density", "mobility_tolerance", "transfer_minutes", "attraction_count", "food_experience_count"}
                exact_polarity_conflict = old["effective_value"] == pref["effective_value"] and old["polarity"] != pref["polarity"]
                if old["category"] == pref["category"] and old["target"] == pref["target"] and (exact_polarity_conflict or (exclusive_target and old["effective_value"] != pref["effective_value"])):
                    old["status"], old["decision"] = "overridden", "overridden"
                    old["explanation"] = "Explicit trip preference overrides long-term preference for this target."
                    conflicts["resolved"].append({"status": "resolved_preference_override", "long_term_evidence": old["evidence_references"], "trip_evidence": pref["evidence_references"]})
                    trace.append({"decision": "overridden", "target": pref["target"], "by": pref["evidence_references"]})
        for i, left in enumerate(preferences):
            for right in preferences[i + 1:]:
                if (left["status"] == right["status"] == "active" and left["category"] == right["category"]
                    and left["target"] == right["target"] and left["effective_value"] == right["effective_value"]
                    and left["polarity"] != right["polarity"]):
                    conflicts["unresolved"].append({"status": "requires_clarification", "preferences": [left["id"], right["id"]]})
        requirements = list(request.requirements)
        if request.trip_context.budget is not None:
            budget = request.trip_context.budget
            context_scope = "per_group" if budget.scope == "total" else budget.scope
            context_budget = Requirement(id="CTX_BUDGET", target="total_cost", operator="lte",
                value=budget.amount, unit=budget.currency, modality="must", source="explicit_request",
                measurement_scope=context_scope, period=budget.period,
                evidence_references=["trip_context.budget"])
            if any(r.id == context_budget.id for r in requirements):
                raise FusionValidationError("duplicate_requirement", "requirements", "CTX_BUDGET is reserved")
            requirements.append(context_budget)
        normalized = {r.id: normalize_requirement(r, party_size=context["party_size"], exchange_rates=self.config.exchange_rates) for r in requirements}
        if "CTX_BUDGET" in normalized:
            context["budget_normalization"] = normalized["CTX_BUDGET"]
        for r in requirements:
            if normalized[r.id]["normalization_status"] != "identity":
                trace.append({"decision": "adjusted" if normalized[r.id]["normalization_status"] == "converted" else "unresolved",
                              "requirement": r.id, "reason": normalized[r.id]["normalization_status"],
                              "original": r.value, "normalized": normalized[r.id]["normalized_value"],
                              "evidence": normalized[r.id]["normalization_evidence"]})
        unconditional = [r for r in requirements if (r.model_extra or {}).get("guard") is None]
        for i, left in enumerate(unconditional):
            for right in unconditional[i + 1:]:
                if left.modality not in {"must", "must_not"} or right.modality not in {"must", "must_not"}:
                    continue
                if left.category == right.category and _canonical(left.target, left.value) == _canonical(right.target, right.value) and left.modality != right.modality:
                    conflicts["unresolved"].append({"status": "semantic_contradiction", "requirements": [left.id, right.id]})
                elif left.category == right.category and left.target == right.target and left.modality == right.modality == "must" and left.operator == right.operator == "eq" and left.value != right.value:
                    conflicts["unresolved"].append({"status": "semantic_contradiction", "requirements": [left.id, right.id]})
        for req in requirements:
            if req.category in excluded and req.modality == "must" and req.target != "category_use":
                conflicts["unresolved"].append({"status": "requires_clarification", "requirement": req.id, "reason": "Mandatory requirement targets an excluded category"})
        numeric_unresolved, effective_intervals, numeric_pending = numeric_conflicts(unconditional, normalized)
        conflicts["unresolved"].extend(numeric_unresolved)
        conflicts["effective_numeric_intervals"] = effective_intervals
        conflicts["pending_data_validation"] = numeric_pending
        for entry in numeric_pending:
            if entry["status"] == "mandatory_soft_conflict":
                conflicts["potential_tradeoffs"].append(entry)
        if conflicts["unresolved"]:
            conflicts["requires_clarification"] = True
        soft = [r for r in requirements if r.modality in {"should", "should_not", "prefer"} and r.direction]
        for i, left in enumerate(soft):
            for right in soft[i + 1:]:
                if {left.target, right.target} == {"cultural_match", "travel_distance"}:
                    conflicts["potential_tradeoffs"].append({"status": "potential_tradeoff", "requirements": [left.id, right.id]})
        candidates = []
        for req in requirements:
            category_status = applicability.get(req.category, "active")
            candidate = {"constraint_id": req.id, "category": req.category, "target": req.target,
                "operator": req.operator, "value": req.value, "unit": req.unit, "direction": req.direction,
                **normalized[req.id],
                "modality_evidence": req.modality, "source": [req.source], "scope": req.scope,
                "evidence_references": list(dict.fromkeys(req.evidence_references + [f"requirement:{req.id}"])),
                "status": "pending_data_validation" if normalized[req.id]["normalization_status"].startswith("unresolved") or category_status != "active" and req.modality not in {"must", "must_not"} else "preserved",
                "binding_status": "pending"}
            candidate["provenance"] = {"source_type": req.source, "source_reference": f"requirement:{req.id}",
                "evidence_references": candidate["evidence_references"],
                "value_origin": "explicit" if req.source == "explicit_request" else "unknown"}
            extra = req.model_extra or {}
            for key in ("guard", "modality_uncertainty"):
                if extra.get(key) is not None:
                    candidate[key] = extra[key]
            candidates.append(candidate)
        for category in sorted(excluded):
            if not any(r.category == category and r.modality == "must_not" for r in requirements):
                candidates.append({"constraint_id": f"CTX_EXCLUDE_{category}", "category": category, "target": "category_use", "operator": "eq", "value": False, "unit": None, "direction": None,
                    "modality_evidence": "must_not", "source": ["explicit_request"], "scope": "current_trip", "evidence_references": [f"trip_context.excluded_categories:{category}"], "status": "preserved", "binding_status": "pending",
                    "provenance": {"source_type": "explicit_request", "source_reference": f"trip_context.excluded_categories:{category}",
                        "evidence_references": [f"trip_context.excluded_categories:{category}"], "value_origin": "explicit"}})
        for pref in preferences:
            if pref["status"] == "active" and pref["target"] in {"transfer_minutes", "attraction_count", "food_experience_count"}:
                candidates.append({"constraint_id": f"PREF_{pref['id']}", "category": pref["category"], "target": pref["target"], "operator": "lte" if pref["target"] == "transfer_minutes" else "eq", "value": pref["effective_value"], "unit": "minutes" if pref["target"] == "transfer_minutes" else None, "direction": None,
                    "modality_evidence": "inferred", "source": pref["source"], "scope": pref["scope"], "evidence_references": pref["evidence_references"], "status": "preserved", "binding_status": "pending",
                    "provenance": {"source_type": pref["source"][0], "source_reference": pref["id"],
                        "evidence_references": pref["evidence_references"], "value_origin": "inferred"}})
        overlaps = [{"preference_id": pref["id"], "requirement_id": req.id}
            for pref in preferences for req in requirements
            if f"requirement:{req.id}" in pref["evidence_references"]]
        policy = request.priority_policy.model_dump(mode="json") if request.priority_policy else {"status": "unspecified"}
        return FusedPreferenceConstraintIR(schema_version=SCHEMA_VERSION, user_id=request.user_id, request_id=request.request_id,
            trip_context=context, initial_category_weights=initial_w, effective_category_weights=effective_w,
            initial_criterion_weights=initial_theta, effective_criterion_weights=effective_theta,
            global_criterion_weights=profile["global_criterion_weights"], criterion_resolution=resolution,
            category_applicability=applicability, effective_preferences=preferences, constraint_candidates=candidates,
            category_exclusion_reasons=exclusion_reasons,
            normalization_metadata={"policy": normalization_policy,
                "applicable_categories": [c for c in CATEGORY_ORDER if applicability[c] == "active"],
                "denominator": denominator, "tolerance": self.config.normalization_tolerance,
                "category_multipliers": self.config.category_multipliers if self.config.category_strategy == "multiplicative" else {},
                "adjustment_source": self.config.adjustment_source,
                "adjustment_reason": self.config.adjustment_reason},
            criterion_binding=_criterion_binding(applicability, effective_theta),
            candidate_feature_status="not_evaluated",
            weight_provenance=_weight_provenance(profile, effective_theta, normalization_policy, self.config, resolution),
            priority_policy=policy, preference_requirement_overlaps=overlaps,
            snapshot_context={"session_id": request.session_id, "revision": request.revision,
                "identity_status": "complete" if request.session_id is not None and request.revision is not None else "pre_session"},
            conflict_report=conflicts, priority_evidence=[{"requirement_id": r.id, "modality": r.modality, "source": r.source} for r in requirements],
            decision_trace=trace, profile_evidence={"disc_profile": profile["disc_profile"], "provenance": profile["provenance"], "unknown_fields": profile["unknown_fields"], "criterion_availability": "unavailable" if profile["missing_criteria"] else "available"},
            formalization_status="blocked_semantic_conflict" if conflicts["unresolved"] else "pending_astor")

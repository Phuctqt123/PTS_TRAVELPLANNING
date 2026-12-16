"""Canonical long-term DISC profile construction and read-only legacy adaptation."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.disc_fusion.core.initial_state import build_user_profile
from app.disc_fusion.core.onboarding import finalize_onboarding
from app.disc_fusion.models.schemas import (
    CriterionInput, OnboardingFinalizeRequest,
    PTSOnboardingProfile, TripConstraints,
)


# Historical singular labels are unambiguous; other unknown names remain errors.
_CATEGORY_ALIASES = {"hotel": "accommodation", "restaurant": "restaurants",
    "flight": "flights", "attraction": "attractions", "mobility": "local_mobility"}
_CRITERION_ALIASES = {"preference": "attribute_match", "cost": "budget"}


def _aliases(vector: dict[str, Any] | None, aliases: dict[str, str]) -> tuple[dict[str, Any] | None, dict[str, str]]:
    if vector is None:
        return None, {}
    if not isinstance(vector, dict):
        raise ValueError("Profile weight vector must be an object")
    normalized: dict[str, Any] = {}
    used: dict[str, str] = {}
    for key, value in vector.items():
        canonical = aliases.get(key, key)
        if canonical in normalized:
            raise ValueError(f"Conflicting profile weight alias: {key}")
        normalized[canonical] = value
        if canonical != key:
            used[key] = canonical
    return normalized, used


def canonicalize_profile(raw: dict[str, Any] | PTSOnboardingProfile) -> PTSOnboardingProfile:
    """Return a validated copy without rewriting legacy storage or inventing history."""
    if isinstance(raw, PTSOnboardingProfile):
        return PTSOnboardingProfile.model_validate(raw.model_dump(mode="json"))
    data = deepcopy(raw)
    version = data.get("schema_version")
    if version is not None:
        if version != "2.0":
            raise ValueError(f"Unsupported profile schema version: {version}")
        for key in ("registration_submission_id", "registration_preferences", "registration_digest"):
            data.pop(key, None)
        return PTSOnboardingProfile.model_validate(data)

    state = data.get("initial_state")
    if not isinstance(state, dict) or not isinstance(data.get("user_id"), str):
        raise ValueError("Invalid legacy DISC profile")
    category, category_aliases = _aliases(state.get("category_weights"), _CATEGORY_ALIASES)
    criterion, criterion_aliases = _aliases(state.get("criterion_weights"), _CRITERION_ALIASES)
    semantic = deepcopy(state.get("semantic_preferences") or {
        "liked_attributes": state.get("liked_attributes", []),
        "disliked_attributes": state.get("disliked_attributes", []),
        "preferred_attraction_themes": state.get("preferred_attraction_themes", []),
    })
    if "specialized_preferences" in state:
        semantic["specialized_preferences"] = deepcopy(state["specialized_preferences"])
    provenance = deepcopy(data.get("provenance") or {})
    provenance.setdefault("profile", "legacy_disc_profile")
    has_answers = bool(data.get("answers"))
    provenance.setdefault("category_weights", "legacy_questionnaire" if has_answers else "unknown")
    provenance.setdefault("criterion_weights", "unknown")
    metadata = deepcopy(data.get("metadata") or {"source": "legacy_disc_profile"})
    return PTSOnboardingProfile.model_validate({
        "user_id": data["user_id"], "profile_revision": None,
        "initial_state": {"disc_profile": data.get("disc_profile", {}),
            "dominant_disc": data.get("dominant_disc"), "category_weights": category,
            "criterion_weights": criterion, "semantic_preferences": semantic,
            "activity_preferences": state.get("activity_preferences"),
            "trip_constraints": {}},
        "confidence": deepcopy(data.get("confidence") or {}),
        "provenance": provenance, "metadata": metadata,
        "onboarding_metadata": {"scoring_method": "legacy_questionnaire" if has_answers else "unknown_legacy",
            "scoring_version": "unversioned_legacy" if has_answers else "unknown", "execution_mode": "legacy_compatibility",
            "fallback_status": "legacy_missing_criteria" if criterion is None else "legacy_submission",
            "validation_status": "validated"},
        "compatibility_metadata": {"legacy_schema_version": "unversioned",
            "category_aliases": category_aliases, "criterion_aliases": criterion_aliases,
            "missing_specialization": state.get("activity_preferences") is None},
        "answers": data.get("answers", {}),
    })


def legacy_response_view(raw: dict[str, Any]) -> dict[str, Any]:
    """Derive the original seven-answer HTTP profile shape without storing aliases."""
    profile = canonicalize_profile(raw)
    if profile.onboarding_metadata.execution_mode != "legacy_compatibility":
        raise ValueError("Legacy response view requires a legacy questionnaire submission")
    state = profile.initial_state
    semantic = state.semantic_preferences
    activity = state.activity_preferences.model_dump(mode="json") if state.activity_preferences else None
    if activity is not None:
        activity.pop("preferred_food_experience_count", None)
    result = {"user_id": profile.user_id, "answers": deepcopy(profile.answers),
        "disc_profile": deepcopy(state.disc_profile),
        "initial_state": {"category_weights": deepcopy(state.category_weights),
            "criterion_weights": deepcopy(state.criterion_weights),
            "liked_attributes": deepcopy(semantic.get("liked_attributes", [])),
            "disliked_attributes": deepcopy(semantic.get("disliked_attributes", [])),
            "preferred_attraction_themes": deepcopy(semantic.get("preferred_attraction_themes", [])),
            "activity_preferences": activity},
        "metadata": deepcopy(profile.metadata)}
    for key in ("registration_submission_id", "registration_preferences"):
        if key in raw:
            result[key] = deepcopy(raw[key])
    return result


def build_canonical_profile(user_id: int, *, v2_submission: dict[str, Any] | None = None,
                            answers: dict[str, str] | None = None,
                            preferences: dict[str, Any] | None = None) -> PTSOnboardingProfile:
    """One validated production service for v2 and explicit legacy compatibility submissions."""
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError("invalid PTS user_id")
    if v2_submission is not None:
        if answers is not None or preferences is not None:
            raise ValueError("Specify one onboarding submission format")
        if not isinstance(v2_submission, dict):
            raise ValueError("Onboarding submission must be an object")
        request = OnboardingFinalizeRequest.model_validate({**v2_submission, "user_id": str(user_id)})
        if not request.user_confirmed:
            raise ValueError("Onboarding must be user-confirmed before persistence")
        profile = finalize_onboarding(request)
        # Prompt trip constraints are request data, not long-term onboarding priors.
        state = profile.initial_state.model_copy(update={"trip_constraints": TripConstraints()})
        profile = profile.model_copy(update={"initial_state": state})
        return canonicalize_profile(profile)
    if answers is None or preferences is None:
        raise ValueError("Legacy onboarding requires answers and preferences")
    legacy = build_user_profile(str(user_id), answers, CriterionInput.model_validate(preferences))
    canonical = canonicalize_profile(legacy.model_dump(mode="json"))
    data = canonical.model_dump(mode="json")
    data["profile_revision"] = 0
    data["metadata"]["source"] = "disc_travel_onboarding"
    data["provenance"].update({"profile": "disc_onboarding",
        "category_weights": "legacy_questionnaire", "criterion_weights": "legacy_criterion_input"})
    return PTSOnboardingProfile.model_validate(data)

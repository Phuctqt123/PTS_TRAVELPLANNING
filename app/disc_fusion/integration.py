"""Transitional bridge from DISC Fusion to the existing PTS planner.

The full IR is retained for a future formalizer. This bridge only permits
requirements that the current planner actually understands.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import json
from uuid import uuid4
from threading import RLock

import pandas as pd

from app.config import settings
from app.disc_fusion.core.astor_handoff import prepare_astor_input
from app.disc_fusion.core.profile_contract import build_canonical_profile, canonicalize_profile
from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion
from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR, FusionValidationError, StructuredTravelRequest
from app.disc_fusion.models.schemas import CATEGORY_ORDER, PTSOnboardingProfile
from app.schemas.travel import PreferenceProfile, TravelQuery
from app.database.repository import TravelRepository


def save_disc_profile(profile: object, directory: Path | None = None) -> Path:
    """Keep DISC evidence separate from historical CSV and learned preferences."""
    profile = canonicalize_profile(profile)
    if any(value is not None for value in profile.initial_state.trip_constraints.model_dump().values()):
        raise ValueError("Trip-specific constraints cannot be persisted in an onboarding profile")
    directory = directory or (settings.generated_dir / "disc_profiles")
    user_id = str(profile.user_id)
    if not user_id.isdecimal() or int(user_id) <= 0:
        raise ValueError("PTS user_id must be a positive integer")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{user_id}.json"
    temp = directory / f".{user_id}.{uuid4().hex}.tmp"
    try:
        temp.write_text(profile.model_dump_json(indent=2), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return path


def load_disc_profile(user_id: int, directory: Path | None = None) -> dict | None:
    path = (directory or (settings.generated_dir / "disc_profiles")) / f"{user_id}.json"
    if not path.exists():
        return None
    stored = json.loads(path.read_text(encoding="utf-8"))
    profile = canonicalize_profile(stored).model_dump(mode="json")
    if profile["user_id"] != str(user_id):
        raise ValueError("DISC profile and file user identifiers differ")
    for key in ("registration_submission_id", "registration_preferences", "registration_digest"):
        if key in stored:
            profile[key] = deepcopy(stored[key])
    return profile


def onboard_disc_user(user_id: int, answers: dict[str, str], preferences: dict,
                      directory: Path | None = None) -> dict:
    profile = build_canonical_profile(user_id, answers=answers, preferences=preferences)
    save_disc_profile(profile, directory)
    return profile.model_dump(mode="json")


_provision_lock = RLock()


def provision_disc_user(answers: dict[str, str] | None = None, preferences: dict | None = None,
                        *, submission_id: str, user_id: int | None = None,
                        repo: TravelRepository | None = None,
                        v2_submission: dict | None = None) -> dict:
    """Provision via PTS users.csv, then publish DISC JSON under one process lock.

    A submission ID makes retries idempotent. Existing users may only repeat the
    same DISC submission; this unauthenticated app has no ownership proof.
    """
    if not isinstance(submission_id, str) or not submission_id.strip() or len(submission_id) > 100:
        raise ValueError("submission_id is required (maximum 100 characters)")
    if v2_submission is None and (answers is None or preferences is None):
        raise ValueError("Legacy onboarding requires answers and preferences")
    if v2_submission is not None and (answers is not None or preferences is not None):
        raise ValueError("Specify one onboarding submission format")
    submission_digest = (sha256(json.dumps(v2_submission, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
        if v2_submission is not None else None)
    repo = repo or TravelRepository()
    with _provision_lock:
        repo.data_dir.mkdir(parents=True, exist_ok=True)
        users = repo.load("users") if repo.path("users").exists() else pd.DataFrame(
            columns=["user_id", "age", "country", "travel_style", "budget_level", "preferences", "dislikes"])
        if "user_id" not in users:
            raise ValueError("users.csv is missing user_id")
        profile_dir = repo.data_dir / "disc_profiles"
        for existing in profile_dir.glob("*.json") if profile_dir.exists() else []:
            stored = json.loads(existing.read_text(encoding="utf-8"))
            if stored.get("registration_submission_id") == submission_id:
                if not (pd.to_numeric(users.user_id, errors="coerce") == int(stored["user_id"])).any():
                    # Recover a crash after profile publication but before users.csv.
                    existing.unlink()
                    continue
                if user_id is not None and str(user_id) != stored.get("user_id"):
                    raise ValueError("submission_id belongs to a different PTS user")
                if (stored.get("registration_digest") != submission_digest if v2_submission is not None
                        else stored.get("answers") != answers or stored.get("registration_preferences") != preferences):
                    raise ValueError("submission_id was already used with different answers")
                return {"user_id": int(stored["user_id"]), "profile": load_disc_profile(int(stored["user_id"]), profile_dir), "replayed": True}
        if user_id is not None:
            if isinstance(user_id, bool) or int(user_id) <= 0:
                raise ValueError("invalid PTS user_id")
            if not (pd.to_numeric(users.user_id, errors="coerce") == user_id).any():
                raise ValueError("PTS user_id does not exist")
            if load_disc_profile(user_id, profile_dir) is not None:
                raise ValueError("existing DISC profile cannot be replaced through provisioning")
            allocated = int(user_id)
            new_users = users
        else:
            allocated = int(pd.to_numeric(users.user_id, errors="coerce").max()) + 1 if not users.empty else 1
            while (profile_dir / f"{allocated}.json").exists():
                allocated += 1
            new_users = users.copy()
            new_users.loc[len(new_users)] = {
                "user_id": allocated, "age": "", "country": "", "travel_style": "",
                "budget_level": "", "preferences": "", "dislikes": ""}
        profile = build_canonical_profile(allocated, v2_submission=v2_submission,
            answers=answers, preferences=preferences)
        data = profile.model_dump(mode="json")
        if user_id is None:
            semantic = profile.initial_state.semantic_preferences
            new_users.loc[new_users.index[-1], "preferences"] = "|".join(semantic.get("liked_attributes", []))
            new_users.loc[new_users.index[-1], "dislikes"] = "|".join(semantic.get("disliked_attributes", []))
        data["registration_submission_id"] = submission_id
        if v2_submission is None:
            data["registration_preferences"] = preferences
        else:
            data["registration_digest"] = submission_digest
        profile_dir.mkdir(parents=True, exist_ok=True)
        profile_path = profile_dir / f"{allocated}.json"
        profile_temp = profile_dir / f".{allocated}.{uuid4().hex}.tmp"
        users_temp = repo.data_dir / f".users.{uuid4().hex}.tmp"
        try:
            profile_temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            if user_id is None:
                new_users.to_csv(users_temp, index=False)
            profile_temp.replace(profile_path)
            if user_id is None:
                try:
                    users_temp.replace(repo.path("users"))
                except OSError:
                    profile_path.unlink(missing_ok=True)
                    raise
        finally:
            profile_temp.unlink(missing_ok=True)
            users_temp.unlink(missing_ok=True)
        return {"user_id": allocated, "profile": data, "replayed": False}


def profile_for_fusion(user_id: int, legacy: PreferenceProfile,
                       disc_profile: dict | PTSOnboardingProfile | None = None) -> dict:
    """Use the latest learned PTS tags without changing the stored DISC state."""
    if disc_profile is not None:
        source = (disc_profile.model_dump(mode="json") if isinstance(disc_profile, PTSOnboardingProfile)
                  else deepcopy(disc_profile))
        source_state = source.get("initial_state", {})
        original_tags = source_state.pop("disc_source_tags", None)
        source_state.pop("pts_memory", None)
        result = canonicalize_profile(source).model_dump(mode="json")
        if result.get("user_id") != str(user_id):
            raise ValueError("DISC and PTS user identifiers differ")
        state = result["initial_state"]
        semantic = state.get("semantic_preferences", state)
        state["disc_source_tags"] = original_tags if original_tags is not None else {
            key: list(semantic.get(key, [])) for key in ("liked_attributes", "disliked_attributes")}
        state["pts_memory"] = {"liked_attributes": list(legacy.likes),
                               "disliked_attributes": list(legacy.dislikes)}
        # Learned PTS memory is authoritative for tags already known by PTS.
        for key, values in (("liked_attributes", legacy.likes), ("disliked_attributes", legacy.dislikes)):
            existing = list(semantic.get(key, []))
            semantic[key] = list(dict.fromkeys(existing + values))
        result["provenance"] = {**result["provenance"], "profile": "disc_onboarding",
            "pts_memory": "returning_user_memory"}
        return result
    # Neutral category weights are an explicit compatibility default; no DISC claim.
    return {"user_id": str(user_id), "initial_state": {
        "category_weights": {c: 1 / len(CATEGORY_ORDER) for c in CATEGORY_ORDER},
        "criterion_weights": None,
        "semantic_preferences": {"liked_attributes": legacy.likes, "disliked_attributes": legacy.dislikes},
        "pts_memory": {"liked_attributes": list(legacy.likes), "disliked_attributes": list(legacy.dislikes)},
        "activity_preferences": {},
    }, "provenance": {"profile": "legacy_pts_profile", "category_weights": "documented_default"}}


def merge_pts_memory(user_id: int, encoded: PreferenceProfile,
                     repo: TravelRepository | None = None) -> PreferenceProfile:
    """Include learned users.csv tags even when reviews already supplied tags."""
    repo = repo or TravelRepository()
    result = encoded.model_copy(deep=True)
    try:
        users = repo.load("users")
    except FileNotFoundError:
        return result
    rows = users[pd.to_numeric(users.user_id, errors="coerce") == user_id]
    if rows.empty:
        return result
    row = rows.iloc[-1]
    for field, column in (("likes", "preferences"), ("dislikes", "dislikes")):
        tags = [x.strip() for x in str(row[column]).split("|") if x.strip() and x.strip().lower() != "nan"]
        setattr(result, field, list(dict.fromkeys(getattr(result, field) + tags)))
    return result


def adapt_request(query: TravelQuery, user_id: int, *, requirements: list[dict] | None = None,
                  excluded_categories: list[str] | None = None, budget_scope: str | None = None,
                  request_id: str | None = None, session_id: str | None = None,
                  revision: int | None = None) -> StructuredTravelRequest:
    """PTS budget is internal USD; absent scope evidence remains explicit here."""
    context = {"destination": query.destination, "duration_days": query.days,
               "party_size": query.occupancy, "excluded_categories": excluded_categories or []}
    if query.depart_date:
        context["start_date"] = query.depart_date
    evidence = query.budget_evidence or {}
    if evidence.get("ambiguous_multiple_amounts"):
        raise ValueError("multiple monetary amounts require structured clarification")
    if budget_scope is not None and evidence.get("scope") not in (None, budget_scope):
        raise ValueError("explicit budget scope conflicts with translator evidence")
    resolved_scope = budget_scope or evidence.get("scope")
    if resolved_scope is not None:
        context["budget"] = {"amount": evidence.get("amount", str(query.budget)),
                             "currency": evidence.get("currency", "USD"),
                             "scope": resolved_scope, "period": evidence.get("period", "per_trip")}
    mapped = [*(query.fusion_requirements or []), *(requirements or [])]
    for index, tag in enumerate(query.preferences):
        mapped.append({"id": f"PTS_LIKE_{index}", "category": "attractions", "target": "visit_type",
                       "value": tag, "modality": "unspecified",
                       "source": "pts_translator", "evidence_references": ["TravelQuery.preferences"]})
    for index, tag in enumerate(query.dislikes):
        mapped.append({"id": f"PTS_DISLIKE_{index}", "category": "attractions", "target": "visit_type",
                       "value": tag, "modality": "should_not",
                       "source": "pts_translator", "evidence_references": ["TravelQuery.dislikes"]})
    return StructuredTravelRequest.model_validate({"request_id": request_id or uuid4().hex,
        "session_id": session_id, "revision": revision,
        "user_id": str(user_id), "trip_context": context, "requirements": mapped,
        "pts_extension": {"budget_internal_usd": query.budget, "budget_scope_evidence": resolved_scope,
                          "budget_original": query.budget_evidence,
                          "original_query": query.model_dump(mode="json")}})


def legacy_compatibility(ir: object, request: StructuredTravelRequest) -> dict:
    """Classify only verified PTS constraint mappings; reject all other musts."""
    unsupported = []
    supported = []
    for candidate in ir.constraint_candidates:
        if candidate.get("modality_uncertainty") is not None:
            unsupported.append(candidate["constraint_id"])
            continue
        if candidate["modality_evidence"] not in {"must", "must_not"}:
            continue
        key = (candidate.get("target"), candidate.get("operator"))
        if (candidate["constraint_id"] == "CTX_BUDGET" and key == ("total_cost", "lte")
                and candidate.get("unit") in {"USD", "VND"}
                and candidate.get("original_measurement_scope") == "per_group"
                and candidate.get("period") == "per_trip" and candidate.get("guard") is None):
            supported.append(candidate["constraint_id"])
        else:
            unsupported.append(candidate["constraint_id"])
    if "flights" in request.trip_context.excluded_categories or request.trip_context.flight_based is False:
        unsupported.append("no_flight_legacy_planner")
    if request.trip_context.budget is None:
        unsupported.append("budget_scope_unverified")
    mapped_preferences = [p["id"] for p in ir.effective_preferences
                          if p["status"] == "active" and (
                              p["category"] == "attractions" and p["target"] == "visit_type"
                              and isinstance(p["effective_value"], str)
                              or p["category"] == "restaurants" and p["target"] == "dining_style"
                              and str(p["effective_value"]).lower() in {"simple", "inexpensive", "cheap", "budget"})]
    unsupported_preferences = [p["id"] for p in ir.effective_preferences
                               if p["status"] == "active" and p["id"] not in mapped_preferences]
    return {"readiness": "blocked_unsupported_mandatory" if unsupported else "ready",
            "supported_requirements": supported, "unsupported_requirements": unsupported,
            "mapped_preferences": mapped_preferences,
            "unsupported_preferences": unsupported_preferences,
            "note": "PTS objective and cost semantics are retained; no formal constraint compilation."}


def prepare_fusion(query: TravelQuery, user_id: int, legacy: PreferenceProfile,
                   *, requirements: list[dict] | None = None,
                   excluded_categories: list[str] | None = None,
                   budget_scope: str | None = None,
                   disc_profile: dict | None = None, session_id: str | None = None,
                   revision: int | None = None) -> dict:
    try:
        profile = profile_for_fusion(user_id, legacy, disc_profile)
        request = adapt_request(query, user_id, requirements=requirements,
                                excluded_categories=excluded_categories, budget_scope=budget_scope,
                                session_id=session_id, revision=revision)
        ir = PreferenceConstraintFusion({"exchange_rates": {"USD": {
            "rate": str(settings.usd_to_vnd), "source": "pts_settings.usd_to_vnd"}}}).fuse(profile, request)
        handoff = prepare_astor_input(ir)
        compatibility = legacy_compatibility(ir, request)
        status = handoff.readiness_status
        if status in {"ready_for_formalization", "ready_with_pending_data_binding"} and compatibility["readiness"] != "ready":
            status = "unsupported_legacy_execution"
        return {"status": status, "ir": ir.to_dict(), "handoff": handoff.model_dump(mode="json"),
                "compatibility": compatibility, "request": request.model_dump(mode="json")}
    except (FusionValidationError, ValueError) as exc:
        return {"status": "invalid_ir", "error": getattr(exc, "detail", str(exc))}


def effective_pts_profile(ir: dict, legacy: PreferenceProfile) -> tuple[PreferenceProfile, dict[str, float]]:
    """A transient PTS view of the authoritative trip IR."""
    ir = FusedPreferenceConstraintIR.model_validate(ir).to_dict()
    result = legacy.model_copy(deep=True)
    for polarity, field in (("positive", "likes"), ("negative", "dislikes")):
        tags = [str(p["effective_value"]) for p in ir["effective_preferences"]
                if p["status"] == "active" and p["category"] == "attractions"
                and p["target"] == "visit_type" and p["polarity"] == polarity
                and isinstance(p["effective_value"], str)]
        setattr(result, field, list(dict.fromkeys(getattr(result, field) + tags)))
    theta = ir["effective_criterion_weights"].get("attractions", {})
    weights = {"preference": theta.get("attribute_match", 0.0),
               "rating": theta.get("rating", 0.0), "cost": theta.get("budget", 0.0)}
    if any(p["status"] == "active" and p["category"] == "restaurants"
           and p["target"] == "dining_style" and str(p["effective_value"]).lower() in
           {"simple", "inexpensive", "cheap", "budget"} for p in ir["effective_preferences"]):
        weights["restaurant_cost"] = 1.0
    return result, weights

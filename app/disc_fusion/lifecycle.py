"""Session-aware wrappers around the existing PTS algorithms."""
from __future__ import annotations

from app.disc_fusion.integration import effective_pts_profile, load_disc_profile, prepare_fusion
from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR
from app.disc_fusion.session import load_session, save_session, session_transaction
from app.modules.plan_selector import PlanSelector
from app.schemas.travel import Itinerary, PreferenceProfile, TravelQuery


def _selector_criterion_view(ir: dict) -> dict:
    """Preserve the selector's pre-3.1 prompt shape as Fusion IR expands."""
    return {category: vector for category, vector in ir["effective_criterion_weights"].items()
        if ir["criterion_resolution"].get(category) != "projected_global"}


def _prepared(state):
    from app.planning_service import _prepare

    query = TravelQuery.model_validate(state.query)
    profile, weights = effective_pts_profile(
        state.fused_ir, PreferenceProfile.model_validate(state.persistent_profile_snapshot))
    return _prepare(state.query_text, state.user_id, state.top_k,
                    query_override=query, profile_override=profile, weights_override=weights)


def _read(session_id: str, user_id: int, revision: int, *, allow_blocked: bool = False):
    state = load_session(session_id, user_id)
    if state.revision != revision:
        raise ValueError("stale session revision")
    if state.status == "finalized" or (not allow_blocked and state.status in _BLOCKED):
        raise ValueError(f"session is {state.status}")
    return state


_BLOCKED = {"requires_clarification", "invalid_ir", "unsupported_legacy_execution",
            "requires_unlock_clarification", "constraint_violation"}


def _astor_compiled(state):
    """Compiled ASTOR conditions for an ASTOR session, or ``None`` for a legacy one."""
    if state.selector != "astor":
        return None
    from app.disc_fusion.astor_planning import compile_for_session

    return compile_for_session(state.fused_ir)


def _astor_tournament(state, prep) -> dict | None:
    """Generate and select with ASTOR; ``None`` when the handoff cannot be compiled."""
    from app.disc_fusion.astor_planning import generate_astor_options
    from app.disc_fusion.core.astor_execution import ranking_arguments_from_handoff

    try:
        compiled = _astor_compiled(state)
    except ValueError as exc:
        state.feedback_history.append({"event": "astor_unavailable", "reason": str(exc)})
        return None
    arguments = ranking_arguments_from_handoff(compiled.handoff)
    return generate_astor_options(prep, compiled, arguments)


def tournament(session_id: str, user_id: int, revision: int, *, selector: str = "legacy") -> dict:
    """Four-strategy tournament with the pairwise selector, or ASTOR generation and ranking.

    ``selector="astor"`` compiles the verified handoff into the solver, ranks the
    completed plans lexicographically, and falls back to the original tournament when
    the handoff is not ready (the reason is kept in ``feedback_history``).
    """
    from app.planning_service import generate_tournament_options

    if selector not in {"legacy", "astor"}:
        raise ValueError("unsupported selector")
    with session_transaction():
        # A mandatory condition the legacy planner cannot enforce blocks the legacy path,
        # but ASTOR may still compile it into generation; it decides below.
        state = _read(session_id, user_id, revision, allow_blocked=selector == "astor")
        astor_only = state.status == "unsupported_legacy_execution"
        if selector == "astor" and state.status in _BLOCKED - {"unsupported_legacy_execution"}:
            raise ValueError(f"session is {state.status}")
        prep = _prepared(state)
        state.selector = selector
        if selector == "astor":
            result = _astor_tournament(state, prep)
            if result is None and astor_only:
                raise ValueError("session is unsupported_legacy_execution and ASTOR cannot compile it")
            if result is not None:
                state.options = result["options"]
                state.astor_result = {key: value for key, value in result.items() if key != "options"}
                winner = result["winner"]
                state.tournament_result = {"selector": "astor", "status": result["status"], "winner": winner,
                                           "scores": result["scores"], "rejected": result["rejected"]}
                state.current_plan = next((p["itinerary"] for p in result["options"] if p["label"] == winner), None)
                state.status = "tournament" if winner else "constraint_violation"
                state.revision += 1
                save_session(state, revision)
                return {"session": state.model_dump(mode="json"), "tournament": state.tournament_result,
                        "astor": state.astor_result, "options": result["options"],
                        "downstream_consumer": "rank_completed_plans"}
            state.selector = "legacy"
        options = generate_tournament_options(state.query_text, user_id, state.top_k, _prepared=prep)
        compliant = [p for p in options["options"] if all(p["itinerary"]["constraints_passed"].values())]
        if not compliant:
            state.status = "constraint_violation"
            selection = {"status": "no_baseline_compliant_option"}
        else:
            selector = PlanSelector()
            ir = FusedPreferenceConstraintIR.model_validate(state.fused_ir).to_dict()
            selector.context = {"session_id": state.session_id, "request_id": state.request_id,
                "active_preferences": [p for p in ir["effective_preferences"] if p["status"] == "active"],
                "effective_category_weights": ir["effective_category_weights"],
                "effective_criterion_weights": _selector_criterion_view(ir),
                "constraint_candidates": ir["constraint_candidates"]}
            selection = selector.round_robin(prep.query, compliant)
            state.status = "tournament"
        state.options = options["options"]
        state.tournament_result = selection
        state.revision += 1
        save_session(state, revision)
        return {"session": state.model_dump(mode="json"), "tournament": selection,
                "options": options["options"], "downstream_consumer": "PlanSelector.round_robin"}


def partial_approval(session_id: str, user_id: int, revision: int, *,
                     selected_label: str | None = None, approved: list[str],
                     rejected: list[str], strategy: str = "preference",
                     rejected_candidates: dict[str, list[int]] | None = None) -> dict:
    from app.planning_service import CATEGORIES, _category_item_ids, submit_partial_approval

    with session_transaction():
        state = _read(session_id, user_id, revision)
        selected = next((p for p in state.options if p["label"] == selected_label), None) if selected_label else None
        if selected_label and selected is None:
            raise ValueError("selected option is not in this session")
        if selected is None and state.current_plan is None:
            raise ValueError("select a current tournament option before feedback")
        current = Itinerary.model_validate(selected["itinerary"] if selected else state.current_plan)
        locks = dict(state.approved_component_locks)
        prior_conflicts = [category for category, ids in locks.items()
                           if _category_item_ids(current, category) != ids]
        if prior_conflicts:
            state.feedback_history.append({"event": "selected_plan_lock_conflict",
                                           "selected_label": selected_label,
                                           "lock_conflicts": prior_conflicts})
            state.status = "requires_unlock_clarification"
            state.revision += 1
            save_session(state, revision)
            return {"session": state.model_dump(mode="json"), "repair": None,
                    "lock_conflicts": prior_conflicts, "status": state.status}
        for category in approved:
            if category not in CATEGORIES:
                raise ValueError("unsupported approval category")
            locks[category] = _category_item_ids(current, category)
        prep = _prepared(state)
        compiled = _astor_compiled(state)
        if compiled is not None:
            from app.disc_fusion.astor_planning import cover_required_types

            prep, _ = cover_required_types(prep, compiled.directives)
        result = submit_partial_approval(state.query_text, user_id, strategy, approved, rejected,
                                         top_k=state.top_k, _prepared=prep, current_override=current,
                                         specific_rejections=rejected_candidates,
                                         astor=compiled.directives.solver_view() if compiled else None)
        repaired = result["repaired_plan"]
        astor_violations: list[str] = []
        if compiled is not None:
            from app.disc_fusion.astor_planning import hard_check

            checked = Itinerary.model_validate(repaired["itinerary"]) if repaired else current
            astor_violations = hard_check(compiled, checked)
        lock_conflicts = []
        if repaired:
            revised_plan = Itinerary.model_validate(repaired["itinerary"])
            lock_conflicts = [category for category, ids in locks.items()
                              if _category_item_ids(revised_plan, category) != ids]
        state.approved_component_locks = locks
        state.feedback_history.append({"approved": approved, "rejected": rejected,
                                       "rejected_candidates": rejected_candidates or {},
                                       "selected_label": selected_label, "learned": result["learned"],
                                       "lock_conflicts": lock_conflicts,
                                       **({"astor_violations": astor_violations} if compiled else {})})
        if lock_conflicts:
            state.current_plan = current.model_dump(mode="json")
            state.status = "requires_unlock_clarification"
        else:
            state.current_plan = repaired["itinerary"] if repaired else current.model_dump(mode="json")
            budget_ok = all(state.current_plan["constraints_passed"].values())
            if compiled is not None:
                # ASTOR decides the budget with its own (VND, possibly guarded) cost conditions.
                budget_ok = all(passed for name, passed in state.current_plan["constraints_passed"].items()
                                if name != "budget")
            state.status = ("constraint_violation" if astor_violations or not budget_ok
                            else "repaired" if repaired else "approved")
        state.revision += 1
        save_session(state, revision)
        return {"session": state.model_dump(mode="json"), "repair": result,
                "lock_conflicts": lock_conflicts, "astor_violations": astor_violations,
                "status": state.status}


def change_requirements(session_id: str, user_id: int, revision: int, requirements: list[dict]) -> dict:
    """Re-fuse from the persistent profile; retain the attempt even if blocked."""
    with session_transaction():
        state = _read(session_id, user_id, revision, allow_blocked=True)
        legacy = PreferenceProfile.model_validate(state.persistent_profile_snapshot)
        query = TravelQuery.model_validate(state.query)
        fusion = prepare_fusion(query, user_id, legacy, requirements=requirements,
                                excluded_categories=state.excluded_categories,
                                budget_scope=state.budget_scope,
                                disc_profile=load_disc_profile(user_id),
                                session_id=state.session_id, revision=state.revision + 1)
        lock_categories = {"hotel": "accommodation", "restaurants": "restaurants",
                           "attractions": "attractions", "flight": "flights", "return_flight": "flights"}
        conflicts = [r.get("id") for r in requirements if r.get("modality") in {"must", "must_not"}
                     and any(r.get("category") == lock_categories.get(c) for c in state.approved_component_locks)]
        state.explicit_requirements = requirements
        state.feedback_history.append({"event": "request_change", "requirements": requirements,
                                       "lock_conflicts": conflicts})
        if "ir" in fusion:
            state.fused_ir = fusion["ir"]
            state.structured_request = fusion["request"]
            state.handoff_status = fusion["handoff"]["readiness_status"]
            state.legacy_execution_status = fusion["compatibility"]["readiness"]
            state.request_id = fusion["ir"]["request_id"]
        state.status = ("requires_clarification" if conflicts else fusion["status"]
                        if fusion["status"] in {"invalid_ir", "requires_clarification", "unsupported_legacy_execution"}
                        else "request_updated")
        if state.status == "request_updated":
            state.current_plan = None
            state.options = []
            state.tournament_result = None
        state.revision += 1
        save_session(state, revision)
        return {"session": state.model_dump(mode="json"), "fusion": fusion,
                "lock_conflicts": conflicts, "status": state.status}


def finalize(session_id: str, user_id: int, revision: int, *,
             strategy: str = "preference", learned_likes: list[str] | None = None,
             learned_dislikes: list[str] | None = None) -> dict:
    from app.planning_service import _Prepared, accept_final_plan

    with session_transaction():
        state = _read(session_id, user_id, revision)
        if state.status == "requires_unlock_clarification":
            raise ValueError("approved component lock needs clarification")
        if state.current_plan is None:
            raise ValueError("select a plan after the request change")
        compiled = _astor_compiled(state)
        if compiled is not None:
            from app.disc_fusion.astor_planning import hard_check

            violations = hard_check(compiled, Itinerary.model_validate(state.current_plan))
            if violations:
                raise ValueError("ASTOR hard condition is not met: " + ", ".join(violations))
        query = TravelQuery.model_validate(state.query)
        profile, weights = effective_pts_profile(
            state.fused_ir, PreferenceProfile.model_validate(state.persistent_profile_snapshot))
        prep = _Prepared(query, profile, {}, {}, [], weights)
        result = accept_final_plan(state.query_text, user_id, strategy,
                                   learned_likes or [], learned_dislikes or [],
                                   top_k=state.top_k, _prepared=prep,
                                   final_override=Itinerary.model_validate(state.current_plan))
        state.status = "finalized"
        state.revision += 1
        save_session(state, revision)
        return {"session": state.model_dump(mode="json"), "final": result}

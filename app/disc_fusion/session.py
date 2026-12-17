"""Durable trip state for the single-process PTS HTTP server.

JSON replace is atomic per file. A process lock and revision guard serialize
updates within one server process; deployment with multiple workers needs a
shared transactional store.
"""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
from threading import RLock
from uuid import uuid4

from pydantic import BaseModel, Field

from app.config import settings
from app.disc_fusion.models.fusion import FusedPreferenceConstraintIR


class TripSessionState(BaseModel):
    schema_version: str = "1.0"
    session_id: str
    user_id: int
    request_id: str
    query_text: str
    query: dict
    persistent_profile_snapshot: dict
    persistent_profile_reference: str | None = None
    structured_request: dict
    fused_ir: dict
    handoff_status: str
    legacy_execution_status: str
    explicit_requirements: list[dict] = Field(default_factory=list)
    preprocessing_view: dict | None = None
    excluded_categories: list[str] = Field(default_factory=list)
    budget_scope: str | None = None
    top_k: int
    current_plan: dict | None = None
    options: list[dict] = Field(default_factory=list)
    tournament_result: dict | None = None
    selector: str = "legacy"
    astor_result: dict | None = None
    approved_component_locks: dict[str, list[int]] = Field(default_factory=dict)
    feedback_history: list[dict] = Field(default_factory=list)
    revision: int = 0
    status: str = "planned"


_lock = RLock()


@contextmanager
def session_transaction():
    with _lock:
        yield


def _directory() -> Path:
    return settings.generated_dir / "trip_sessions"


def _path(session_id: str) -> Path:
    if not isinstance(session_id, str) or len(session_id) != 32 or any(c not in "0123456789abcdef" for c in session_id):
        raise ValueError("invalid session_id")
    return _directory() / f"{session_id}.json"


def create_session(**values: object) -> TripSessionState:
    with _lock:
        state = TripSessionState(session_id=values.pop("session_id", None) or uuid4().hex, **values)
        _write(state)
        return state


def load_session(session_id: str, user_id: int | None = None) -> TripSessionState:
    with _lock:
        state = TripSessionState.model_validate_json(_path(session_id).read_text(encoding="utf-8"))
        _validate_snapshot(state)
        if user_id is not None and state.user_id != user_id:
            raise ValueError("session user mismatch")
        return state


def save_session(state: TripSessionState, expected_revision: int) -> TripSessionState:
    with _lock:
        current = load_session(state.session_id, state.user_id)
        if current.revision != expected_revision or state.revision != expected_revision + 1:
            raise ValueError("stale session revision")
        _write(state)
        return state


def _validate_snapshot(state: TripSessionState) -> None:
    ir = FusedPreferenceConstraintIR.model_validate(state.fused_ir)
    ir.verify_snapshot()
    if ir.request_id != state.request_id or (ir.snapshot_context.session_id is not None
            and ir.snapshot_context.session_id != state.session_id):
        raise ValueError("session and IR identity mismatch")
    if ir.snapshot_context.revision is not None and ir.snapshot_context.revision > state.revision:
        raise ValueError("IR revision exceeds session revision")
    if state.preprocessing_view is not None:
        view = state.preprocessing_view
        digest = view.get("view_digest")
        content = {k: v for k, v in view.items() if k != "view_digest"}
        expected = sha256(json.dumps(content, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
        if (view.get("session_id") != state.session_id or
            view.get("request_id") != state.request_id or
            view.get("revision") != state.revision or
            view.get("ir_snapshot_id") != ir.snapshot_context.snapshot_id or
            view.get("planning_context", {}).get("ir_snapshot_id") != ir.snapshot_context.snapshot_id or
            digest != expected):
            raise ValueError("preprocessing view and IR identity mismatch")


def _write(state: TripSessionState) -> None:
    _validate_snapshot(state)
    path = _path(state.session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.parent / f".{state.session_id}.{uuid4().hex}.tmp"
    try:
        temp.write_text(state.model_dump_json(indent=2), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)

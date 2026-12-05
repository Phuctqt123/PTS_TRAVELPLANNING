"""Durable trip state for the single-process PTS HTTP server.

JSON replace is atomic per file. A process lock and revision guard serialize
updates within one server process; deployment with multiple workers needs a
shared transactional store.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from uuid import uuid4

from pydantic import BaseModel, Field

from app.config import settings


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
    excluded_categories: list[str] = Field(default_factory=list)
    budget_scope: str | None = None
    top_k: int
    current_plan: dict | None = None
    options: list[dict] = Field(default_factory=list)
    tournament_result: dict | None = None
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
        state = TripSessionState(session_id=uuid4().hex, **values)
        _write(state)
        return state


def load_session(session_id: str, user_id: int | None = None) -> TripSessionState:
    with _lock:
        state = TripSessionState.model_validate_json(_path(session_id).read_text(encoding="utf-8"))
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


def _write(state: TripSessionState) -> None:
    path = _path(state.session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.parent / f".{state.session_id}.{uuid4().hex}.tmp"
    try:
        temp.write_text(state.model_dump_json(indent=2), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)

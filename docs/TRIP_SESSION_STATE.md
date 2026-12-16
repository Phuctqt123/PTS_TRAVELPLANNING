# Trip Session State

An opt-in `preprocessing_view` may now accompany a session revision. It is a derived view without a second IR copy; its digest and IR snapshot identity are checked when the session is loaded. `preprocess_existing_session()` updates the same session, increments the revision, replaces the canonical IR and structured request, and clears plans/options from the prior request. Legacy planning sessions leave this field absent. See [DISC–ASTOR unified preprocessing](DISC_ASTOR_PREPROCESSING.md).

The PTS HTTP server uses `ThreadingHTTPServer` and CSV user memory. DISC-Fusion sessions are JSON files in `data/generated/trip_sessions/`, written by atomic file replacement. A process-wide lock serializes revisions within one server process. Multi-worker or multi-host deployment requires a shared transactional store; this implementation does not claim cross-process concurrency safety. The application has no authentication service. Endpoints require a matching `user_id`, but that is not identity authentication.

```mermaid
flowchart LR
  Onboard[DISC onboarding] --> Users[users.csv + DISC JSON]
  Text[Request text] --> Translator --> Request[TravelQuery + evidence]
  Users --> Fusion
  Request --> Fusion --> IR[Full fused IR 1.2]
  IR --> Handoff --> Gate
  Gate -->|ready| Plan[PTS plan] --> Session[Trip Session JSON]
  Session --> Tournament --> Feedback --> Repair --> Finalize
  Feedback -->|request changed| Fusion
```

`TripSessionState` contains `schema_version`, random `session_id`, numeric `user_id`, `request_id`, original `query_text`, `query`, a persistent profile snapshot and reference, `structured_request`, full `fused_ir`, handoff and legacy readiness, explicit requirements, excluded categories, budget scope, top-k, current plan, tournament options/result, approved component ID locks, feedback history, monotonic `revision`, and `status`. The full IR is the trip-level source of truth; the PTS profile and score weights are derived from it for each downstream call. Temporary overrides are not written into `users.csv` or the DISC profile.

`POST /api/plan` in `disc_fusion` mode starts a session after a valid, compatible plan. The response includes the full session. Subsequent endpoints take `session_id`, `user_id`, and expected `revision`:

| Endpoint | Effect |
|---|---|
| `GET /api/trip-session?session_id=...&user_id=...` | Reload durable state |
| `POST /api/tournament` | Generate the existing four strategies and run the existing pairwise selector using active IR preferences |
| `POST /api/partial-approval` | Use the selected session plan; record category feedback or `rejected_candidates` by solver key; run existing repair; compare approved component IDs |
| `POST /api/trip-session/requirements` | Re-fuse from the persistent profile and revised explicit requirements |
| `POST /api/accept-plan` | Finalize the current session plan and apply only explicitly supplied long-term learning tags |

Each successful state change advances the revision once. A stale revision or user mismatch raises an error; session-aware HTTP routes return a conflict or bad-request response. On a request change, the old plan and options are cleared when the new IR is executable, so the user must select a new plan. Contradictory or unsupported mandatory requirements block tournament and repair. A mandatory requirement targeting an approved category is reported as a lock conflict, even if the legacy solver cannot check the exact item. Repair compares approved component IDs before declaring success; if they change, the original selected plan remains current and the session requests clarification to unlock.

The existing partial-approval learner writes feedback history, following baseline behavior. Specific candidate rejection is recorded separately and does not become a permanent dislike. It does not automatically write proposed likes/dislikes to long-term `users.csv`; finalization does that only for supplied learning tags. Returning trips reload the latest user CSV tags even when reviews already supplied tags. A session retains the original profile snapshot, so later user learning does not silently mutate an ongoing trip.

`POST /api/disc-onboarding` takes seven `answers`, `preferences`, and a required `submission_id`. With no `user_id`, it allocates the next PTS ID under a process lock. Each file is published by atomic replacement; if the CSV replacement fails, the new profile is rolled back. A retry recovers an orphaned profile left by a crash between the two file replacements. This is a recoverable two-file workflow, not a transactional database commit. Repeating a completed submission returns the same profile; changed answers or conflicting IDs fail. With an existing ID, the row must exist and have no DISC profile. No unrelated user row is overwritten. The app's lack of authentication limits ownership checks to these repository semantics.

The offline lifecycle artifact is `outputs/disc_fusion_lifecycle_evaluation.json`. Run `python scripts/evaluate_disc_fusion_lifecycle.py` with `PYTHONPATH=.`. Its synthetic feasibility fixture sets `max_hours_per_day=24` for both legacy and Fusion modes; it is not an operational recommendation or a quality benchmark. The isolated test copies the entire target application into a temporary directory and exercises HTTP onboarding, plan, tournament, repair, and finalization without the sibling DISC checkout.

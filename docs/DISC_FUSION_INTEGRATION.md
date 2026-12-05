# M2.2 DISC–Fusion integration

## Verified architecture

```mermaid
flowchart LR
  A[Text request] --> B[PTS Translator]
  B --> C[TravelQuery]
  D[CSV users, surveys, reviews] --> E[PreferenceEncoder]
  C --> F[SearchEngine]
  E --> G[Reranker]
  F --> G --> H[PlannerSolver]
  H --> I[Itinerary, evaluation, tournament, repair]
```

The baseline is Python with a CLI (`app/main.py`), HTTP server (`backend/server.py`), frontend, CSV repository, fallback data providers, attraction reranker, and OR-Tools planner. `app/planning_service.py` orchestrates translation, preference encoding, retrieval, reranking, planning, tournament selection, partial approval, and repair. Legacy execution remains the default `/api/plan` mode.

```mermaid
flowchart LR
  A[DISC questionnaire and prompt] --> B[Scoring and Initial State]
  B --> C[PreferenceConstraintFusion]
  D[StructuredTravelRequest] --> C
  C --> E[Fused IR 1.1] --> F[prepare_astor_input]
```

The source's `UserProfile` has a string ID, seven answers, DISC scores, five category weights, one global criterion vector, liked and disliked attributes, themes, and activity preferences. `PTSOnboardingProfile` is a separate v2 type with semantic preferences, confidence, and provenance. DISC scoring does not itself assign the five category weights in the v2 onboarding flow; the latter combines prompt and user allocation evidence.

```mermaid
flowchart LR
  A[PTS Translator] --> B[TravelQuery adapter]
  C[DISC JSON or legacy CSV memory] --> D[Profile adapter]
  B --> E[Fusion]
  D --> E
  E --> F[IR 1.1] --> G[ASTOR handoff validator]
  G --> H[Legacy compatibility gate]
  H -->|supported| I[Existing retrieval, reranking, planner]
  H -->|blocked| J[Structured status and preserved IR]
  F -.-> K[Future M3 ASTOR formalizer]
```

The new path is `POST /api/plan` with `mode: "disc_fusion"`. It runs the same PTS translator and encoder as the legacy path, then Fusion and handoff validation before retrieval. The transitional gate blocks unsupported mandatory requirements. It never falls back to legacy execution on validation failure. `GET /api/disc-questionnaire` and `POST /api/disc-onboarding` expose DISC scoring. Onboarding now allocates a PTS numeric ID in `users.csv` when no ID is supplied and saves its profile under `data/generated/disc_profiles/<user_id>.json`. A required `submission_id` makes retries idempotent. Existing user rows and feedback files are preserved.

## Compatibility matrix

| Component | PTS | DISC–Fusion | Integration |
|---|---|---|---|
| Identity | Integer user ID | String ID | Decimal string conversion; mismatches rejected |
| Profile | Likes, dislikes, summary | Initial State with DISC evidence | Separate JSON; latest PTS tags merged in memory |
| Category weights | No five-category vector | Five normalized weights | Neutral 0.2 each for legacy, marked `documented_default` |
| Criterion weights | Survey weights for reranking | Global or category vectors | Attraction projection only; mapped to PTS reranker keys |
| Preferred attributes | PTS tags | Themes, semantic attributes | Active `visit_type` strings passed to PTS profile |
| Specialization | No explicit type | Specialized/general and specialty | Retained in IR; only attraction `visit_type` maps to tags |
| Travel request | `TravelQuery` | `StructuredTravelRequest` | Query preserved in `pts_extension` within IR context |
| Budget | Internal USD, scope often absent | Currency and person/group scope | Explicit text scope or caller evidence required; original amount retained; USD→VND only in IR using configured rate |
| Units | Implicit per field | Explicit numeric units | Explicit requirements validated by source Fusion |
| Constraints | Solver-specific checks | Modality-bearing candidates | Only group trip USD total cap is allowed by the gate |
| Feedback | CSV approval/choice/final plan | No PTS feedback | Existing files and learning path retained |
| Memory | CSV user/review/survey | Initial profile | JSON stored separately; trip overrides never saved |
| Pydantic | `>=2.7` | `>=2.8` | Tested with 2.14.1; no upgrade required locally |
| Python | No declared minimum in target | `>=3.11` | Tested on 3.12.10; integration requires 3.11+ |
| Package | `app.*` | Also `app.*` | Migrated as `app.disc_fusion.*` |

## Migration and dependencies

The following source modules were copied with `app.core` and `app.models` imports rewritten to the isolated namespace: `questionnaire`, `disc_scoring`, `category_weights`, `criterion_weights`, `semantic_preferences`, `initial_state`, `prompt_parser`, `onboarding`, `fusion_numeric`, `preference_constraint_fusion`, `astor_handoff`, `simulator`, `recommendation`, `llm_preprocessing`, `evaluation`, `models/schemas.py`, and `models/fusion.py`. Questionnaire, onboarding quiz, archetypes, and attraction fixture assets were copied to `app/disc_fusion/data`. The source repository has no local LICENSE file; its origin is `DISC-Travel Preference Survey Onboarding` at the sibling path named in the task. Attribution is retained here. No dependency was added because the target already includes Pydantic, NumPy, pandas, and pytest.

Eight source test modules were migrated with import and fixture path changes. The standalone DISC API test and its HTTP-only assertions were excluded. The source had 46 passing tests (one Starlette warning); 42 migrated tests pass. The existing PTS suite had 19 passing tests. The current integrated suite passes 90 tests, including an isolated full HTTP lifecycle test. Target-only `fusion_numeric.py` repairs integer-domain contradictions for strict intervals and fully excluded finite domains; the sibling implementation is unchanged.

## Adapter contract and execution boundaries

`adapt_request` keeps the entire original `TravelQuery` in `pts_extension.original_query`, with its internal USD budget. The translator accepts modality only from a structured LLM response carrying an exact span of the original text. Without that evidence, modality remains `unspecified`; the deterministic fallback does not assign must/should labels. It extracts explicit monetary amount, currency, per-person/per-group scope, and per-day period from supported phrases. A missing or conflicting scope blocks execution. The API also accepts `requirements` with explicit modality and units, plus `excluded_categories`. Unsupported mandatory requirements remain in IR and block legacy execution. The legacy planner requires flight data, so a no-flight trip blocks. The source IR retains original and normalized monetary amounts; the PTS solver continues to use its internal USD amount once, without reapplying currency conversion.

Active attraction `visit_type` strings map to the PTS profile likes/dislikes, consumed by the reranker and planner tag score. Attraction `attribute_match`, `rating`, and `budget` criterion weights map to PTS reranker `preference`, `rating`, and `cost` keys. Active restaurant `dining_style` values `simple`, `inexpensive`, `cheap`, or `budget` enable the existing price-level sort. Other categories' weights and criteria remain IR metadata. Mobility tolerance, specialty with unmatched candidate tags, and many semantic requirements are not enforceable by the legacy planner. The compatibility report lists unsupported active preferences and mandatory candidates.

Handoff statuses are preserved: `invalid_ir`, `requires_clarification`, `ready_with_pending_data_binding`, and `ready_for_formalization`. The bridge adds `unsupported_legacy_execution` when the IR is valid but the baseline cannot safely enforce it. A readiness result is a representation/compatibility result, not proof that the final itinerary meets every real-world constraint. M3 can consume the full IR and `prepare_astor_input()` output without rescoring DISC or accessing the sibling repository. M3 classification and compilation are not implemented.

## Running and verification

From the target repository with Python 3.11+ and `requirements.txt` installed:

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -m pytest -q -p no:cacheprovider
$env:PYTHONPATH='.'
python scripts/evaluate_disc_fusion_integration.py
python web_app.py
python main.py plan --query "3 days from Ha Noi to Da Nang under $1100" --user-id 1 --mode disc_fusion --budget-scope per_group
```

Example explicit mode request:

```json
{"query":"3 days from Ha Noi to Da Nang under $1100","user_id":1,"mode":"disc_fusion","budget_scope":"per_group"}
```

The deterministic offline evaluation is in `outputs/disc_fusion_integration_evaluation.json`. It uses one generated synthetic request and a fixed seed, with live providers and CLI disabled. This is a software integration smoke test, not a personalization experiment. The source repository and historical target benchmark outputs are not modified.

M2.3 adds trip sessions for tournament, partial approval, repair, request changes, and finalization. See [Trip Session State](TRIP_SESSION_STATE.md), [Preference Propagation Contract](PREFERENCE_PROPAGATION_CONTRACT.md), and [M3 Integration Readiness](M3_INTEGRATION_READINESS.md). The translator now retains exact text, recorded LLM requirement evidence with verified text spans, and conservative explicit monetary scope. Its fallback does not infer modality. The baseline planner's limited constraint coverage remains explicit in the compatibility report.

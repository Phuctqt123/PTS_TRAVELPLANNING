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
  C --> E[Fused IR 1.2] --> F[prepare_astor_input]
```

The source's `UserProfile` has a string ID, seven answers, DISC scores, five category weights, one global criterion vector, liked and disliked attributes, themes, and activity preferences. `PTSOnboardingProfile` is a separate v2 type with semantic preferences, confidence, and provenance. DISC scoring does not itself assign the five category weights in the v2 onboarding flow; the latter combines prompt and user allocation evidence.

## Phase 2 production onboarding runtime

### Phase 2.1 response compatibility and confidence semantics

The legacy `POST /api/disc-onboarding` request (`answers` plus `preferences`) defaults to `response_profile_version: "1.0"`. Its HTTP `profile` is a derived legacy view with top-level `disc_profile`, `answers`, `initial_state`, `metadata`, and registration fields. The legacy `initial_state` keeps `category_weights`, `criterion_weights`, `liked_attributes`, `disliked_attributes`, `preferred_attraction_themes`, and `activity_preferences` at their original paths. The old six-field activity object is retained, including omission of the new optional food-experience count. A legacy caller may explicitly send `response_profile_version: "2.0"` for the canonical profile. Unsupported response versions fail before user provisioning. V2 onboarding requests return canonical Profile 2.0 as before. Both modes persist only the canonical schema 2.0 profile; legacy response fields are derived on read and do not duplicate the stored authority. `GET /api/disc-onboarding/profile/<id>` returns the canonical stored profile.

The category coefficients remain prompt 0.25, explicit allocation 0.55, and preservation 0.20. Criterion coefficients remain prompt 0.30, tradeoff 0.60, and activity 0.10. Direct DISC score contribution to these weights is 0.0: DISC scores and preference-weight allocation are separate outputs. V2 `onboarding_metadata.confidence_semantics` is `heuristic_rule_score`; the existing confidence numbers are deterministic rule/evidence indicators without empirical calibration. Historical profiles use `unknown`. New provenance records normalized allocation, preserved categories, and prompt weight vectors to reproduce allocations without storing the raw prompt. Trip-specific constraint candidates remain null in persisted long-term preferences. Confidence does not scale utility.

`POST /api/disc-onboarding` now sends all submissions through `build_canonical_profile()` and validates a `PTSOnboardingProfile` schema `2.0` before publishing JSON under `disc_profiles/<user_id>.json`. The Gemini demo obtains the actual v2 question definitions from `GET /api/disc-onboarding/quiz` and posts `{ "submission_id": "...", "onboarding": { ... } }`. The `onboarding` object contains the v2 prompt, DISC answers q1–q3, 100-point five-category allocation, two preserved categories, q6 criterion tradeoffs, q7 activity fields, and confirmation. The server allocates the numeric PTS user ID; the service sets that ID before v2 validation. The old `{ "answers": ..., "preferences": ..., "submission_id": ... }` request remains available for existing clients and is labeled `legacy_compatibility` in the resulting canonical profile. It runs the legacy questionnaire scorer through the same validation and persistence boundary, rather than becoming an independent profile format.

The v2 category allocation is the existing 25% deterministic prompt evidence, 55% normalized user allocation, and 20% two-category preservation vector, unless an explicit override is supplied. Criterion allocation uses 30% deterministic prompt evidence, 60% q6 tradeoffs, and 10% q7 activity evidence, unless overridden. DISC q1–q3 produces DISC scores but contributes zero to these five-category or five-criterion weights. The prompt parser is deterministic and calls no LLM or external provider; provider timeout/retry and provider fallback are therefore not applicable. Invalid, incomplete, or unconfirmed v2 submissions fail validation and do not fall back by fabricating answers. The separate legacy request format is an explicit compatibility mode, not a fallback from failed v2 scoring.

The canonical profile stores `schema_version`, `profile_revision`, `initial_state`, actual `confidence` where available, `provenance`, `metadata`, `onboarding_metadata`, `compatibility_metadata`, and available questionnaire answers. New profiles start at profile revision 0; replay of a `submission_id` returns the same profile, and provisioning does not replace an existing profile. Historical profiles have unknown revision and confidence when those facts were not stored. Read-time adaptation is deterministic and leaves their JSON untouched. Missing legacy criterion weights remain `null`, missing activity specialization remains `null`, and only the unambiguous singular category and `preference`/`cost` criterion aliases are mapped. Unknown identifiers, corrupt vectors, and future versions fail validation. The v2 prompt's trip constraints can be used in immediate preprocessing, but are cleared before long-term profile persistence. PTS memory is merged only into a transient Fusion input and stays identifiable from onboarding tags.

Fusion receives validated initial priors and remains the only owner of trip-specific applicability and effective category renormalization. Phase 2 initially projected the global criterion vector to attractions only. Phase 3.1 extends canonical projection to other semantically applicable categories and adds shadow feature bindings for hotel rating, restaurant rating, and restaurant diversity; production PTS selection still consumes only its original attraction projection. `profile_revision` and actual allocation source/confidence flow into IR provenance. No selector weight semantics or ASTOR comparator changed. Ordinary session priority extraction, legacy handoff digest absence, and preview/session selector separation remain as documented limitations.

```mermaid
flowchart LR
  A[PTS Translator] --> B[TravelQuery adapter]
  C[DISC JSON or legacy CSV memory] --> D[Profile adapter]
  B --> E[Fusion]
  D --> E
  E --> F[IR 1.2] --> G[ASTOR handoff validator]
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

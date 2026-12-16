# DISC–ASTOR unified preprocessing contract

This opt-in Direction 1 service is implemented in `app/disc_fusion/core/unified_preprocessing.py`. `preprocess_trip_request()` accepts a validated canonical DISC Profile 2.0, a natural-language prompt, and the existing trip session identity/revision. It returns a structured planning context before candidate generation. `preprocess_existing_session()` saves the derived view in the existing Trip Session, advances its revision, replaces the canonical Fusion IR, and invalidates plans from the old request. It does not call the planner, tournament selector, DQN, or providers.

## Ownership and flow

```mermaid
flowchart LR
    P[DISC Profile 2.0] --> F[Fusion]
    U[Trip prompt] --> E[Evidence-led extraction]
    E --> A[Atomic requirement views]
    A --> F
    F --> I[Canonical IR 1.2]
    I --> W[Soft mass allocation]
    A --> G[Explicit priority graph]
    I --> G
    W --> C[Planning context]
    G --> C
    C --> S[Existing Trip Session, opt-in]
    C -. future Direction 2 input .-> L[Planning engine]
```

DISC behavioral scores and dominant type remain profile provenance. The onboarding category allocation and criterion tradeoffs supply initial weights. Fusion alone applies category applicability, effective category normalization, and criterion projection. The preprocessing layer reads the canonical effective vectors and never renormalizes them. The long-term profile is not mutated.

## ASTOR alignment and project convention

The existing ASTOR preview and handoff provide typed requirement fields, guarded constraints, hard feasibility, soft priorities, `price_first`, and lexicographic comparison of completed candidates. The new preprocessing path uses those concepts without modifying the production comparator. It is a reduced ASTOR-inspired representation, **not** a full ASTOR grammar or executable violation compiler. Project tiers are: Deontic for `must`/`must_not`, Teleological for `should`/`should_not`, Bouletic for `prefer`/`optional`. An unknown modality or operational predicate is unresolved, not a fourth optimization tier. Hard modality comes from explicit wording, never from a DISC weight threshold. Original optimization objectives remain distinct from modality; this parser does not yet recognize general objective language.

Each `AtomicRequirement` records verbatim evidence, the canonical `Requirement` view, target/operator/value/unit/scope, condition, optional guard, tier, criterion association, resolution, and a semantic violation description. Trip origin, destination, dates, and duration are represented in canonical `trip_context` and surfaced as mandatory atomic views; Fusion does not compile those context-only fields again as candidate constraints. The parser recognizes a narrow set of English forms: route, dates, traveler count, trip duration/destination, total VND budget bounds, mandatory place inclusion, historical attraction preference, hotel review rating on an explicit scale, seafood meal, optional travel-time reduction, explicit hotel-versus-sightseeing priority, and flight exclusion. A validated annotation may cover additional requirements when its evidence occurs verbatim in the prompt. Hard annotations also require mandatory wording. Unrecognized mandatory wording blocks; unrecognized flexible wording remains a warning. Negated optionality is not promoted to hard.

The extractor is intentionally incomplete. It does not silently infer a currency, rating scale, hotel location radius, transfer threshold, or conditional truth value. `if possible` is retained as an availability guard with pending binding. Unknown guards remain unresolved. A known hard requirement with a pending candidate binding remains mandatory in planning context; preprocessing does not claim itinerary feasibility.

## Soft importance and priority

For a mapped soft requirement in category `g` and criterion `k`, the available joint mass is `effective_category_weights[g] * effective_criterion_weights[g][k]`. Distinct requirements sharing that cell split it equally under `equal_share_distinct_requirements/1.0`. Exact semantic duplicates merge their evidence before allocation. Unmapped soft requirements receive no fabricated numeric weight; `mass_accounting` reports them and the unallocated mass. This importance is neither a probability, a budget allocation, nor a hard feasibility threshold.

An explicit `A > B` relation becomes a graph edge with text evidence. A single chain can be serialized into existing IR `priority_policy.ordered_tiers`; cycles are blocking conflicts. Partial orders that cannot be represented faithfully by the current tier schema remain unresolved rather than inventing equality between unrelated requirements. DISC weight can order emphasis inside a tier but cannot reverse an explicit edge. Explicit "cost/price/budget is more important than ..." wording sets the existing `priority_policy.price_first` flag and preserves its evidence; it does not change comparator semantics. General cost-priority paraphrases remain outside the narrow parser.

Fusion detects contradictory numeric hard intervals and semantic hard conflicts. The service also checks priority cycles. It reports `conflicting_requirements`, `clarification_required`, `ready_with_warnings`, or `ready`. `try_preprocess_trip_request()` provides explicit `invalid_input` and `processing_failed` failure envelopes without fabricating an IR. Only ready contexts, including those with nonblocking warnings, set `planning_context.eligible_for_planning=true`. This is permission to hand structured input to a planner, not proof that any itinerary is feasible.

## Session and downstream context

`PreprocessingResult` contains the single canonical IR, atomic views, allocated soft weights, priority graph, factors, conflicts, and compiled context. It verifies session/request/revision/IR identities and hashes its content. The Trip Session stores its canonical IR once and an additive `preprocessing_view` without a duplicate IR. The view has a content digest and is checked against the session and IR on load. Revision updates keep the session ID and persisted profile snapshot, recompute Fusion and factors, and clear stale plans/options/locks. The integration is opt-in; legacy API and planning calls are unchanged.

The compiled context includes trip context, mandatory/strong/weak factors, explicit edges, soft importance, initial and effective weights, semantic preferences, unresolved input, conflicts, and instructions to preserve hard requirements, explicit priorities, and missing-data honesty. Tests pass this object to a mocked planner boundary; no itinerary is generated in preprocessing.

## Verification and limits

Deterministic tests cover the reference eight-requirement prompt, two category-weight profiles, criterion-weight changes, history versus nature specialization, explicit priority over inferred importance, hard budget contradiction, duplicate and shared-cell mass, unresolved mandatory hotel location, optional guard, priority cycle, annotation evidence, mocked handoff, session revision, and stale-context rejection. These are implementation fixtures, not independently annotated extraction accuracy data. Precision, recall, modality accuracy, and false hard-promotion rate require a separate labeled corpus. The parser supports only the listed English patterns; full multilingual extraction, complete ASTOR grammar, executable violation functions, robust priority partial orders, and production planner handoff remain future Direction 2 or separate integration work.

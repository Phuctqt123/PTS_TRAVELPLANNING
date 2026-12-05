# Preference Propagation Contract

The full Fusion IR remains in each trip session. `effective_pts_profile()` derives a transient PTS `PreferenceProfile` and weight dict from **active** preferences only. Inactive and overridden preferences are not passed to the scorer. Fusion has already deduplicated equivalent semantic preferences. The same derived state is used by initial planning, tournament plan generation, and repair. The selector receives session ID, active preferences, effective vectors, constraint candidates, and actual plan summaries; its offline fallback still uses the baseline composite score calculated from effective-profile metrics.

| Preference or requirement | IR location | Actual PTS consumer and effect | Status |
|---|---|---|---|
| Five Category Weights | `effective_category_weights` | Retained in selector context; no cross-category utility or allocation in baseline | Preserved as metadata |
| Global Criterion Weights | `global_criterion_weights` | Source projects to attractions; no general global PTS objective | Partially consumed |
| Category-specific criteria | `effective_criterion_weights` | Attraction attribute match, rating, budget map to reranker keys | Consumed and verified for attractions |
| Specialized attraction tags | Active `visit_type` | PTS profile likes → reranker tag bonus and planner tag score | Consumed and verified with frozen candidates |
| Normal liked/disliked tags | Active `visit_type`, polarity | PTS likes/dislikes → reranker and planner tag score | Consumed and verified |
| Historical/cultural/natural match | `visit_type` values | Matches candidate tags if the vocabulary overlaps | Consumed when tags match; otherwise pending data binding |
| Rating | Attraction `rating` criterion | Reranker rating term | Consumed and verified |
| Affordability | Attraction `budget` criterion | Reranker cost penalty | Consumed and verified |
| Diversity | Criterion/plan features | Baseline discovery strategy and selector metric exist; IR diversity weight is not mapped | Preserved as metadata |
| Compactness | Criterion/activity preferences | Baseline distance strategy and metric exist; IR compactness weight is not mapped | Preserved as metadata |
| Restaurant inexpensive/simple | Active restaurant `dining_style` | Existing restaurant price-level sort gets `restaurant_cost=1` | Consumed and verified |
| Other restaurant semantics | Restaurant preferences | No general semantic restaurant scorer | Unsupported |
| Accommodation preferences | Accommodation preferences | Baseline `TravelQuery.room_type` is used; IR preferences are not generally mapped | Preserved as metadata |
| Flight preferences | Flight preferences | No IR preference mapping; no-flight context blocks legacy planner | Unsupported |
| Mobility tolerance | Mobility preferences | No direct IR mapping to route or transport scoring | Preserved as metadata |
| Group trip budget | `CTX_BUDGET` | Existing `TravelQuery.budget` in internal USD; final budget flag checked | Consumed and verified within baseline cost accounting |
| Per-person/daily budget | Scoped constraint candidate | Legacy planner cannot enforce original scope | Unsupported; execution blocked |
| Other mandatory requirements | Constraint candidates | No general compiler | Pending M3/M4; execution blocked |

Frozen-candidate tests hold ratings, prices, candidate order, category weights, and request constant. History and nature specialties produce different actual reranker rankings. A specialized history profile and a normal nature profile do likewise. Changing only the attraction Category Weight from `0.2` to `0.6` does **not** change the within-category ranking; the weight remains available to future cross-category optimization. A separate restaurant fixture shows an active `simple` dining preference changes the existing picker from rating-first to price-first. These are software sensitivity checks, not evidence of improved traveler satisfaction.

The baseline translator's structured LLM output can carry `fusion_requirements` with an exact `evidence_span`; the adapter accepts modality only when that span appears in the original text. The fallback leaves modality unspecified. A conservative monetary parser retains original amount, currency, explicit per-person/per-group scope, and per-day period alongside the existing internal USD budget. Multiple monetary mentions or conflicting scope evidence require clarification. No Hard/Strong Soft/Weak Soft classification is performed.

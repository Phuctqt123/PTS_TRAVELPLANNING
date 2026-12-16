# Weight Projection and Candidate Feature Binding (Phases 3.1–3.2)

## Phase 3.2 candidate fact contract

`candidate_facts.py` supplies a separate, validated evaluation view of the existing PTS itinerary. `CandidateFactSnapshot` contains schema `1.0`, caller supplied candidate ID, optional revision, IR snapshot ID, itinerary digest, extraction policy `pts_candidate_facts/1.0`, content hash, warnings, and facts. Each `CandidateFact` carries a fact path, category, entity ID, type, value, unit, currency, scope, availability, quality, provenance, and context. Quality is `observed`, `provider_reported`, `derived`, `estimated`, `default_imputed`, `unknown_origin`, or `missing`. The snapshot hash detects content changes; it does not authenticate a provider. Evaluation verifies the IR, candidate identity, itinerary digest, snapshot hash, and extracted model fact values. A changed itinerary reusing the same ID invalidates the old snapshot.

The raw PTS itinerary API remains supported. Its automatically extracted facts have `unknown_origin` quality unless their derivation is explicit. `parser_boundary_evidence()` can capture a supplied value versus parser substitution before normalization discards the raw row; `flight_conversion_evidence()` records the original VND amount and configured rate when supplied. These are opt-in sidecars for shadow evaluation. Current live DataFrame/cache and PTS models do **not** preserve these sidecars, so historical provenance cannot be recovered and production provider coverage is not established. A provider-reported value means the provider supplied it, not that it was independently verified. Conservative admission scoring also requires the source currency to match internal USD. A raw unqualified `price` field is insufficient currency evidence.

Current monetary fact scopes expose actual solver assumptions: attraction admission is per entry and multiplied by occupancy; flight fare is treated as per traveler per leg and multiplied by occupancy; hotel nightly price is added once per day with room count unstored; restaurant price is estimated per person per meal from the configured price-level coefficients; mobility time and transport estimate are daily route totals. Original flight currency and conversion rate are lost in the normalized model unless explicit sidecar evidence is supplied. Flight time strings have no reliable timezone or duration. These fields do not establish a group price, room-night total, transfer maximum, or observed expenditure. No new budget or compactness binding was activated.

`evaluate_shadow_candidate()` now defaults to `conservative_fact_quality/1.0`: an available feature needs all referenced facts to be observed, provider reported, or verified derived; default-imputed, estimated, missing, and unknown-origin facts leave their weight unresolved. For a provider-reported monetary fact, source currency must match the internal currency. `historical_compatibility/1.0` explicitly reproduces Phase 3.1 model-value behavior for comparison. Both modes report fact snapshot ID and fact quality alongside each feature. The six existing bindings and canonical joint weights are unchanged. Conservative results can be partial even when historical results were complete.

Rating normalization is explicit in shadow mode. `category_specific_rating/1.0` retains the attraction `clip((rating-3)/2,0,1)` heuristic and hotel/restaurant `(rating-1)/4`; `common_fixed_rating_1_to_5/1.0` uses `(rating-1)/4` for all three rating bindings when the input scale permits. The former clips attraction ratings at 3 and 5. In the controlled equal-weight example, candidate A with attraction 5/hotel 1 scores 0.5 and beats candidate B with attraction 3/hotel 4 at 0.375 under category policy; under common policy B scores 0.625 and wins against A at 0.5. This is policy sensitivity, not an empirically calibrated preference claim. Budget references remain the inherited 40 USD attraction heuristic.

`assess_shadow_candidate_set()` is a Phase 4 research contract only. It accepts a set under one IR, quality policy, normalization policy, and comparable fact contexts. A unique maximum among complete utilities is eligible. With partial utilities, only a candidate whose lower bound exceeds *every* other upper bound plus tolerance is eligible. Overlapping intervals are unresolved; common-support results remain diagnostics. It reports invalid contexts, incompatible fact quality, and unsupported policies. Set-wide evaluation avoids a candidate-order-dependent pairwise fallback. No production selector calls it.

Controlled benchmark separation: the original 12 PTS-model fixtures retain historical mean evaluated mass 0.7458, median 0.875, 6/12 complete, mean interval width 0.2542, and 3/12 decisive bound comparisons. The same 12 with no source evidence have conservative mean mass 0, 0/12 complete, interval width 1, and 0/12 decisive comparisons. An additional six evidence-rich deterministic cases have conservative masses `1, 0.5, 0, 1, 0, 1` and 3/6 complete. These are test fixtures, not production estimates. Structural binding coverage remains 6/25 across three categories; fact coverage and evaluated mass depend on candidate evidence. Flight, hotel budget, restaurant budget, and local mobility cost/time remain pending until source scope and common normalization references can be justified.

This is the opt-in shadow contract in `app/disc_fusion/core/feature_binding.py`. It does not select or reorder an itinerary. Fusion owns canonical request weights. `fusion_global_applicability/1.0` projects global criteria for non-attraction categories; `pts_itinerary_cross_category/2.0` defines candidate feature evaluation. No production selector calls the evaluator. The existing session selector prompt receives its pre-3.1 criterion view: newly projected-global vectors are omitted, while native and previous attraction vectors remain present.

## Fact inventory and provenance

| Category | PTS model / identity | Actual fields and units | Source and unresolved scope |
|---|---|---|---|
| Flights | `Flight.flight_id`, outbound and optional return leg | airline, route, departure/arrival strings, `price` in internal USD; no rating | FlightProvider normalizes live VND prices into internal USD using configured rate, or uses fallback. Model does not preserve currency source or timezone. One leg is not round-trip cost. |
| Accommodation | `Hotel.hotel_id`, optional per `ItineraryDay` | room type, tags, occupancy, rating 1–5, `price_per_night` internal USD, coordinates | HotelProvider may impute missing rating and price. Model does not preserve imputation flags or nightly versus whole-stay billing. Repeated hotel IDs are one rating observation. |
| Restaurants | `Restaurant.restaurant_id`, optional breakfast/lunch/dinner | cuisine, rating 1–5, `price_level` 1–5, tags, coordinates | RestaurantProvider may impute rating. `estimated_price` is a configured estimate, not a bill. Rating is averaged over meal visits; diversity deduplicates restaurant IDs. |
| Attractions | `Attraction.attraction_id`, list per day | tags, rating (accepted 0–5 for legacy feature), `price` internal USD per entry, duration, coordinates | AttractionProvider may impute rating or price. Entry fee does not establish whole-group cost. Existing Phase 3 heuristic references are retained. |
| Local Mobility | itinerary/day route, no stable leg identity | distance km, time minutes, mode, transport cost internal USD | Routing may use OSRM or fallback; transport cost can be estimated. Daily time covers shared hotel, meal, and attraction travel, so no category-specific route feature is bound. |

The caller supplies the stable itinerary `candidate_id`. `preference_score`, `RankedItem.score`, and `_composite_score` already contain preference/heuristic weighting and are never used as independent raw facts. `constraints_passed` is a planner output, not an ASTOR proof. The PTS model cannot separate reported and imputed values; Phase 3.2 marks model-only origin unknown and accepts explicit parser-boundary evidence separately. The historical shadow policy retains the earlier candidate-model interpretation. `CandidateFactContext` rejects declared non-USD currency or incompatible scope. Without source metadata, an incorrectly labeled numeric price cannot be detected; source-aware provider integration remains pending.

## Canonical criterion projection

For a global vector `v[k]`, Fusion keeps the existing attraction identity vector. For flights, accommodation, restaurants, and local mobility, the policy excludes only structurally not-applicable pairs: `flights.diversity`, `accommodation.diversity`, `local_mobility.diversity`. For remaining criteria,

`effective_criterion_weights[g,k] = v[k] / sum(v[j] for structurally applicable j)`.

Excluded entries are zero. **Unbound or unavailable features are not excluded**: their positive weight remains unresolved in candidate utility. Native category vectors and explicit Fusion overrides take precedence over projection. A zero denominator yields no vector and a `decision_trace` entry `unresolved_zero_denominator`; there is no uniform fallback. Each trace records policy version, source global vector, denominator, excluded criteria/reasons, and projected vector. `criterion_resolution=projected_global` and `weight_provenance.effective_category_criteria` identify the authority. Existing IR 1.2 records with no new trace remain valid. The evaluator deep-copies `effective_criterion_weights`; it never reprojects or renormalizes per candidate.

## All 25 binding pairs

Previous → current: **B** bound, **P** pending binding, **U** unavailable fact, **N** structurally not applicable. The registry contains semantic, applicability, fact paths, scope, direction, normalization, policy version, and overlap note for each pair.

| Category | Criterion | Previous → current | Fact / policy / remaining limit |
|---|---|---|---|
| flights | attribute_match | P → P | airline; no approved preference match |
| flights | rating | U → U | no rating field |
| flights | budget | P → P | one-way/round-trip and per-person/group cost reference unresolved |
| flights | diversity | N → N | single leg is not a variety collection |
| flights | compactness | P → P | departure/arrival strings lack reliable timezone/duration |
| accommodation | attribute_match | P → P | room type/tags exist; long-term matching rule not yet approved |
| accommodation | rating | P → B | distinct hotel IDs; mean `(rating−1)/4` |
| accommodation | budget | P → P | nightly USD estimate; no complete-stay target/scope |
| accommodation | diversity | N → N | repeated nights at one hotel are not variety |
| accommodation | compactness | P → P | coordinates lack a location preference reference |
| restaurants | attribute_match | P → P | cuisine/food preference vocabulary not yet safely aligned |
| restaurants | rating | P → B | meal visits; mean `(rating−1)/4` |
| restaurants | budget | P → P | price level and estimated meal cost are not observed bill |
| restaurants | diversity | P → B | distinct restaurant IDs; normalized Simpson cuisine diversity |
| restaurants | compactness | P → P | meal route allocation unavailable |
| attractions | attribute_match | B → B | active positive `visit_type` × tags; legacy DISC match formula |
| attractions | rating | B → B | per attraction, mean `clip((rating−3)/2,0,1)` |
| attractions | budget | B → B | per entry USD, mean `clip(1−price/40,0,1)` |
| attractions | diversity | P → P | multi-label tag canonicalization and specialty policy unresolved |
| attractions | compactness | P → P | shared route time cannot be attributed to attractions alone |
| local_mobility | attribute_match | P → P | mode preference mapping unavailable |
| local_mobility | rating | U → U | no rating field |
| local_mobility | budget | P → P | transport estimate scope/reference unavailable |
| local_mobility | diversity | N → N | mode variety is not an established preference |
| local_mobility | compactness | P → P | full daily route time has no per-transfer reference |

## Feature formulas and validation

All available values are finite in `[0,1]`; missing, invalid, and pending evaluations have `normalized_value=null`. A true zero remains `available`. `source_fact_references`, raw value/unit, currency where relevant, fact scope/origin, item count, normalization formula, and policy version accompany the result.

- **Attraction attribute:** mean over scheduled attraction items. Specialized match is `|positive active visit types ∩ tags| / |positive active visit types|`; general is `min(1, overlap/2)`. Requires positive active preferences and one scope; negative visit types keep the binding pending at candidate level. This repeats existing DISC feature semantics without applying weights.
- **Attraction rating:** accept finite 0–5 model value, clip `(rating−3)/2` per item, then average. **Attraction admission:** accept finite nonnegative internal USD per entry, clip `1−price/40` per item, then average. The 3–5 and 40 USD references are inherited DISC heuristics, not calibrated traveler thresholds or allocations from trip budget. No production reranker formula changed.
- **Hotel rating:** one rating per distinct `hotel_id`, accepted 1–5, normalized `(rating−1)/4`, averaged across distinct hotels. Repeated ID with conflicting rating is invalid. Missing hotel is missing; no hotel-star interpretation is made.
- **Restaurant rating:** each scheduled breakfast/lunch/dinner visit contributes its 1–5 rating, normalized `(rating−1)/4`, then mean. A repeated visit counts as another meal experience; missing meals contribute no fabricated rating.
- **Restaurant diversity:** cuisine must be a nonempty single category. Deduplicate repeated `restaurant_id`; conflicting cuisine for one ID is invalid and multi-label cuisine is pending. For `n` distinct restaurants and cuisine counts `c_j`, score is `0` for `n=1`, otherwise `n/(n−1) × (1−Σ(c_j/n)^2)`. This is normalized Simpson diversity. Repeating the same restaurant does not increase variety; all distinct cuisines score 1 for any `n≥2`. It is used only when the user assigns positive restaurant diversity weight. It does not claim that diversity is universally preferred.

The 1–5 hotel/restaurant rating scale comes from provider prompts and clamping. Providers may substitute defaults when raw rating is absent. Model-only rating origin is unknown under the conservative policy; the historical compatibility mode retains the previous model-value evaluation. Invalid/nonfinite/out-of-scale rating remains unresolved.

## Utility, overlap, and comparison

Joint weight is `effective_category_weight[g] × effective_criterion_weight[g,k]`. Known contribution sums `joint_weight × feature` for available pairs. Evaluated mass sums their joint weights; unresolved mass is `1−evaluated_mass`. Lower bound is known contribution; upper bound is known plus unresolved mass, capped at 1. These are mathematical bounds, not confidence intervals. A complete score is returned only when unresolved mass is within the IR tolerance. Common-support comparisons use the intersection of available pairs under one verified IR and one fact/policy context, retain original joint weights, and disclose discarded mass. They do not promote a partial score to a complete itinerary ranking.

`OVERLAP_REGISTRY` links attribute match to visit-type requirements, rating to rating requirements, restaurant diversity to cuisine requirements, and admission affordability to total/daily cost and `price_first`. Both future attraction compactness and mobility compactness would read shared `days[].travel_time_min`; neither is bound until route ownership is decided. Existing PTS reranker and fallback composite scores remain outside shadow features. Phase 4 must decide whether a requirement, priority tier, and utility term represent distinct user intent or duplicate the same preference before any selector activation.

## Controlled coverage benchmark and limits

`tests/disc_fusion/test_phase31_binding.py::coverage_benchmark` uses 12 deterministic PTS-model cases: attraction-only, accommodation plus attractions, restaurants plus attractions, full trip with/without flight, mobility-oriented, missing hotel, invalid hotel rating, unsupported flight rating, specialized/general history, and restaurant diversity. It compares Phase 3 available attraction mass with Phase 3.1 mass on the **same** IR/candidate facts. Results: baseline/current mean `0.4875/0.7458`, median `0.5/0.875`, current min/max `0.2/1.0`, complete rate `6/12`, mean interval width `0.2542`, decisive bound comparison rate `3/12`, unresolved comparison rate `9/12`. These are controlled fixture metrics, not empirical production coverage. Six of 25 pairs are bound across three categories; flight and mobility utility remain unresolved. Full-trip utility is still partial when either has positive weight. Phase 4 may assess controlled selector integration for contexts whose support is complete and policy is accepted; production weighted ranking remains disabled.

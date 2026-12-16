# Unified Preference-Constraint IR contract (schema 1.2)

`FusedPreferenceConstraintIR` in `app/disc_fusion/models/fusion.py` is the single request-level record built by `PreferenceConstraintFusion.fuse()`. Schema 1.2 is additive to 1.1: existing fields remain available. Production DISC onboarding now validates and persists canonical Profile 2.0; its legacy HTTP response is a derived compatibility view.

Phase 3.1 shadow evaluation consumes the validated IR 1.2 snapshot and Fusion's effective weights. Fusion now projects global criteria across semantically applicable categories while preserving the previous attraction vector. No IR schema field or production ranking decision is added. See [Weight Projection and Candidate Feature Binding](WEIGHT_PROJECTION_FEATURE_BINDING.md) for the versioned policy, feature bindings, and unresolved mass rules.

Phase 3.2 links each shadow candidate fact snapshot to this IR's `snapshot_context.snapshot_id` and verifies both records before evaluation. Candidate facts have their own content hash and provenance contract; they are not embedded in IR 1.2. The conservative shadow policy leaves facts with unknown or imputed origin unresolved. Production IR and ASTOR handoff schemas are unchanged.

## Shape and ownership

| Logical group | Implemented fields | Owner |
| --- | --- | --- |
| Request context | Root `user_id`, `request_id`, `trip_context`; `snapshot_context` for session ID, revision, hash, identity status | Request adapter provides identity; Fusion seals snapshot |
| Preference snapshot | Root initial/effective category and criterion vectors, `category_applicability`, `category_exclusion_reasons`, `criterion_binding`, `candidate_feature_status`, `weight_provenance`, `normalization_metadata` | Fusion |
| Constraints | `constraint_candidates` with stable `constraint_id`, modality, source, evidence, and structured provenance; `effective_preferences` with status and provenance | Fusion |
| Priority | `priority_policy` with ordered tiers, weak tier, `price_first`, evidence references, version, and status | Request evidence supplied to Fusion; Fusion validates references |
| Compatibility | `criterion_resolution`, `priority_evidence`, `profile_evidence`, `decision_trace`, `conflict_report`, and `formalization_status` | Fusion and existing consumers |

The logical groups remain flat or shallowly nested to preserve IR 1.1 field names and consumers. `constraint_candidates` contains both hard and soft requirements; `modality_evidence` distinguishes them. Tier membership is represented by IDs in `priority_policy.ordered_tiers` and `weak_tier`, rather than a duplicate assignment map. `preference_requirement_overlaps` records shared references for later deduplication work. These are deliberate deviations from the proposed nested logical diagram, not separate authorities.

Canonical categories are `accommodation`, `restaurants`, `flights`, `attractions`, and `local_mobility`. Canonical global criteria are `attribute_match`, `rating`, `budget`, `diversity`, and `compactness`. Unknown category keys are rejected. Native category-specific vectors may use existing category-specific keys. The global vector is projected by Fusion with the explicit applicability mask; it is not copied into every category without regard to semantics.

## Weight and applicability rules

The initial category vector is copied from the profile, validated as finite, nonnegative, non-boolean, and summing to one within the configured tolerance (default `1e-6`). Fusion marks explicit exclusions, no-flight context, and zero-night accommodation as `not_applicable`, with a separate reason. A zero effective weight caused by exclusion is not a dislike.

For the default `applicable_renormalization` policy, the applicable raw value is the initial value. For an explicitly configured multiplicative policy, the raw value is initial value times its documented multiplier. Fusion divides each applicable raw value by their sum and sets every excluded value to zero. A zero denominator or no applicable categories raises `FusionValidationError`; there is no fallback distribution. `normalization_metadata` records the policy, applicable categories, denominator, tolerance, multipliers, and any adjustment source/reason. IR validation checks the policy equation as well as the unit sum and exclusion zeros. The persistent profile is not modified.

Initial global criterion weights remain in `global_criterion_weights`; existing category-specific vectors remain in `initial_criterion_weights`. The attraction vector retains its identity projection. Other categories use `fusion_global_applicability/1.0`, which excludes only structurally not-applicable pairs (flight, accommodation, and mobility diversity) before renormalizing. Applicable but unbound criteria keep their weight. Native category vectors and explicit overrides take precedence. A zero applicable denominator leaves that category without a vector and records `unresolved_zero_denominator` in `decision_trace`; no fallback vector is invented. Each projection trace stores source weights, mask/reasons, denominator, version, and projected vector. `criterion_resolution=projected_global` and `weight_provenance` record the source. `criterion_binding` records **schema-level capability**: the three attraction features plus accommodation rating, restaurant rating, and restaurant diversity are `bound`; other applicable pairs are pending or unavailable; structural exclusions are `not_applicable`. A missing category vector leaves applicable pairs unavailable. `candidate_feature_status` remains `not_evaluated` at Fusion time, so binding does not claim an actual plan has the required facts.

`weight_provenance` traces the initial category vector, optional initial global/category criterion vectors, and effective vectors. Each entry has a source type/reference, evidence references, derivation, optional actual confidence, value origin, and optional profile revision. `profile_for_fusion()` distinguishes DISC tags from PTS learned tags in transient input metadata; Fusion retains both sources when the same tag occurs in both. Missing confidence and untraceable legacy sources remain null/unknown. Candidate and preference evidence references from the existing IR are preserved alongside structured provenance.

## Constraints, priority, and compatibility

Phase 2 profiles are validated `PTSOnboardingProfile` schema `2.0` values before persistence or Fusion consumption. `profile_revision` is a long-term onboarding revision, separate from `snapshot_context.revision` for a trip session. Fusion copies the five initial category weights and global criterion vector from that profile; request exclusions are applied only to the IR's effective vectors. `weight_provenance` carries the actual allocation source, recorded confidence, and profile revision when available. V2 prompt-derived semantic tags and learned PTS memory are separately attributed. Historical profiles adapt in memory without claiming absent revision, confidence, specialization, or questionnaire history. The ordinary session priority extraction limitation remains unchanged.

DISC weights never generate hard constraints or priority tiers. `must` and `must_not` remain hard; other modalities retain their existing semantics. The `priority_policy` accepts evidenced ordered soft tiers, a weak tier, and evidenced `price_first`. It allows tier references only to established `should`, `should_not`, `prefer`, or `optional` candidates; `inferred` and `unspecified` are not eligible. It rejects duplicate IDs and equivalent predicates assigned to conflicting tiers. ASTOR preview places the existing English annotations in the structured request before Fusion, then derives the legacy ranking arguments from the handoff's policy. If those annotations disagree with an available IR policy, preview raises a priority policy conflict before ranking. A handoff with no policy or `legacy_unavailable` policy uses the legacy annotations. Direct ASTOR ranking inherits an explicit handoff policy and rejects contradictory ranking arguments. When policy status is `unspecified`, legacy callers may still supply ranking arguments; no explicit priority is claimed in that state. These checks preserve the comparison algorithm and prevent external arguments from overriding an established IR policy. The handoff also retains the former top-level fields as compatibility views.

The PTS adapter validates IR 1.2 before projecting current attraction weights to `preference`, `rating`, and `cost`. The session stores the full IR; tournament derives the same existing selector context from a verified copy. The selector prompt and fallback score are unchanged. Preview and session still use distinct execution paths and may not select the same plan. Cross-category feature evaluation is opt-in shadow only. No weighted ASTOR utility, complete full-trip feature coverage, or candidate-generation change is implemented.

## Snapshot, migration, and transport

Fusion constructs the effective snapshot. `snapshot_context` records `session_id` and revision when a session is being created or a request is revised; a standalone preview has `identity_status=pre_session`. A SHA-256 `snapshot_id` covers canonical JSON of the entire serialized IR, with only `snapshot_context.snapshot_id` set to null for hashing. JSON keys are sorted, UTF-8 is used, separators are compact, and non-finite numbers are forbidden. `request_id`, revision, and all contract metadata are hashed. Serializing or handing off a mutated snapshot raises an error. `to_dict()` returns an independent copy. The ASTOR handoff receives its own copy and a separate SHA-256 `handoff_digest` over every serialized handoff field except `handoff_digest` itself; ASTOR ranking verifies that digest before using a new handoff. Session reads and writes revalidate the IR hash and session/request identity, so a changed snapshot is not persisted or loaded as valid. This is effective mutation protection at the module boundaries; nested Python collections inside a model are still technically mutable, but changed content cannot pass a verified consumption boundary.

Reading IR 1.0 or 1.1 upgrades it in memory to 1.2, marks `legacy_schema_version` and `identity_status=legacy_incomplete`, and labels missing provenance and normalization history as unknown or `legacy_unverified`. It does not invent historical session identity or modify stored user records. The adapter is deterministic and idempotent. Unsupported versions are rejected. Existing `AstorInput` payloads without a snapshot ID remain valid because new handoff fields have compatibility defaults; they do not claim the new handoff integrity guarantee.

## Serialized example

The following complete payload is generated by `PreferenceConstraintFusion().fuse()` with a minimal user `demo`, five equal category weights, no criterion vector, request `r1`, and no constraints. It illustrates explicit `unavailable` binding and an unknown source rather than invented confidence.

```json
{
  "schema_version": "1.2",
  "representation_type": "fused_preference_constraint_ir",
  "user_id": "demo",
  "request_id": "r1",
  "trip_context": {
    "destination": null, "duration_days": null, "duration_nights": null,
    "party_size": null, "budget": null, "travel_region": null,
    "flight_based": null, "excluded_categories": [], "start_date": null,
    "end_date": null
  },
  "initial_category_weights": {
    "accommodation": 0.2, "restaurants": 0.2, "flights": 0.2,
    "attractions": 0.2, "local_mobility": 0.2
  },
  "effective_category_weights": {
    "accommodation": 0.2, "restaurants": 0.2, "flights": 0.2,
    "attractions": 0.2, "local_mobility": 0.2
  },
  "initial_criterion_weights": {},
  "effective_criterion_weights": {},
  "global_criterion_weights": null,
  "criterion_resolution": {
    "accommodation": "unavailable", "restaurants": "unavailable",
    "flights": "unavailable", "attractions": "unavailable",
    "local_mobility": "unavailable"
  },
  "category_applicability": {
    "accommodation": "active", "restaurants": "active", "flights": "active",
    "attractions": "active", "local_mobility": "active"
  },
  "effective_preferences": [],
  "constraint_candidates": [],
  "conflict_report": {
    "resolved": [], "unresolved": [], "potential_tradeoffs": [],
    "requires_clarification": false, "effective_numeric_intervals": [],
    "pending_data_validation": []
  },
  "priority_evidence": [],
  "decision_trace": [{
    "decision": "unresolved", "field": "criterion_weights",
    "reason": "Unavailable in profile; no criteria fabricated"
  }],
  "profile_evidence": {
    "disc_profile": null, "provenance": null, "unknown_fields": {},
    "criterion_availability": "unavailable"
  },
  "snapshot_context": {
    "session_id": null, "revision": null,
    "snapshot_id": "9af879a3c0dbe09ad172d340ff14c52a8630a7c9ec77809c02d34d93622fa3fb",
    "identity_status": "pre_session"
  },
  "normalization_metadata": {
    "policy": "applicable_renormalization",
    "applicable_categories": [
      "accommodation", "restaurants", "flights", "attractions", "local_mobility"
    ],
    "denominator": 1.0, "tolerance": 1e-06, "category_multipliers": {},
    "adjustment_source": null, "adjustment_reason": null
  },
  "category_exclusion_reasons": {},
  "criterion_binding": {
    "accommodation": {
      "attribute_match": "unavailable", "rating": "unavailable",
      "budget": "unavailable", "diversity": "not_applicable",
      "compactness": "unavailable"
    },
    "restaurants": {
      "attribute_match": "unavailable", "rating": "unavailable",
      "budget": "unavailable", "diversity": "unavailable",
      "compactness": "unavailable"
    },
    "flights": {
      "attribute_match": "unavailable", "rating": "unavailable",
      "budget": "unavailable", "diversity": "not_applicable",
      "compactness": "unavailable"
    },
    "attractions": {
      "attribute_match": "unavailable", "rating": "unavailable",
      "budget": "unavailable", "diversity": "unavailable",
      "compactness": "unavailable"
    },
    "local_mobility": {
      "attribute_match": "unavailable", "rating": "unavailable",
      "budget": "unavailable", "diversity": "not_applicable",
      "compactness": "unavailable"
    }
  },
  "candidate_feature_status": "not_evaluated",
  "weight_provenance": {
    "initial_category": {
      "source_type": "unknown", "source_reference": "initial_state.category_weights",
      "evidence_references": ["initial_state.category_weights"],
      "transformation": null, "confidence": null, "value_origin": "unknown",
      "profile_revision": null
    },
    "initial_global_criterion": null,
    "initial_category_criteria": {},
    "effective_category": {
      "source_type": "fusion_derived", "source_reference": "initial_category_weights",
      "evidence_references": ["initial_category_weights"],
      "transformation": "applicable_renormalization", "confidence": null,
      "value_origin": "derived", "profile_revision": null
    },
    "effective_category_criteria": {}
  },
  "priority_policy": {
    "policy_version": "1.0", "ordered_tiers": [], "weak_tier": [],
    "price_first": false, "evidence_references": [], "status": "unspecified"
  },
  "preference_requirement_overlaps": [],
  "profile_mutation": false,
  "formalization_status": "pending_astor"
}
```

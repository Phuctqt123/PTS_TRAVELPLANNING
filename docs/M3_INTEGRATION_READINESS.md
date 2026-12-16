# M3 integration readiness

The session carries `FusedPreferenceConstraintIR` schema 1.2 (with an in-memory 1.0/1.1 adapter) and the full structured request. `prepare_astor_input()` remains a validation and handoff function; its `ready_for_formalization` and `ready_with_pending_data_binding` statuses do not claim solver feasibility. Legacy compatibility is a separate gate, and a planned itinerary still has its own constraint-check results. M3 can consume the session IR without rerunning DISC, reconstructing text modality from scores, or looking up the sibling source repository.

```mermaid
flowchart LR
  A[Persistent DISC or PTS profile] --> C[Preference–Constraint Fusion]
  B[Structured request with evidence] --> C
  C --> D[Full IR 1.2 in Trip Session]
  D --> E[prepare_astor_input]
  E -.-> F[Future M3 formalization]
  F -.-> G[Future binding and CP-SAT compilation]
  E --> H[Current transitional legacy gate]
  H --> I[Current PTS planner]
```

| Responsibility | Milestone |
|---|---|
| Formal priority classification, typed AST, priority graph validation | M3 |
| Named POI binding, general constraint compilation, individual budget enforcement, lexicographic optimization | M4 |
| Priority-aware tournament reasoning | M5 |
| DQN repair policy | M6 |
| Independent human or hidden-utility personalization evaluation | M7 |

Current integration limitations are distinct from M3 responsibilities: the PTS application has no authentication service; session locking is process-local; the deterministic translator fallback cannot recover modality; the legacy planner cannot enforce most mandatory requirement targets or individual budgets; and Category Weights lack a cross-category downstream objective. Those cases remain visible in the IR, readiness report, or preference coverage report. The compatibility gate blocks unsupported mandatory requirements rather than claiming compliance. Approved component locks are checked after legacy repair, with conflicts reported when the solver changes a locked component.

## Offline ranking pilot

`rank_completed_plans()` in `app/disc_fusion/core/astor_lexicographic.py` consumes the validated handoff and completed candidate facts. It supports whole-trip group cost in VND, trip distance in kilometres, attraction tags, and meal cuisines. The caller supplies these observations, with missing observations distinguished from observed empty sets. A candidate needs observed, passing hard conditions and complete observations for the soft comparisons. Legacy itinerary checks remain the caller's responsibility.

For verified soft constraints without a supplied order, the ranker puts them into one tier. A complete order lists all soft IDs from highest to lowest. To supply a partial order, pass the explicitly ordered tiers and `weak_tier` (possibly empty). The ranker puts remaining soft constraints in that weak tier. Equivalent predicates count once when they share a tier or when only one mention has an explicit tier. Conflicting explicit tiers for equivalent predicates require resolution.

The score counts violations per tier, then compares total cost and candidate ID for deterministic ties. An explicit `price_first` decision makes price the first comparison after hard filtering. Unverified modality or unsupported scope stops the ranking. Group totals cannot verify individual spending caps. Fusion preserves guards; the handoff requests clarification if guard evaluation is required.

`read_group_trip_budget()` recognises a small set of English clauses with explicit VND amounts in a supplied group-trip context. An `around` amount produces a soft upper target, and a supported explicit cap produces a hard constraint, retaining `<` versus `<=`. The R03 test passes a hard cap of 8,500,000 VND and a soft target of 7,500,000 VND through Fusion and the handoff. Unsupported monetary wording remains visible and blocks confirmation of the partial extraction. Full English interpretation and priority extraction remain separate experimental stages, as do the web route and CP-SAT integration.

The pilot also recognises an inclusive VND cap with an explicit hotel-distance exception. It evaluates `cost <= base_cap or (cost <= exception_cap and hotel_center_distance_km <= distance_limit)` as a hard condition. Only a plan between the two caps needs a hotel-distance observation. Candidates without that observation in this interval are marked unverified. The observation must be supplied for the selected hotel using an agreed city centre and distance metric. A phrase such as “near the city centre” remains unresolved until the distance criterion is supplied. Other guards still require clarification.

```powershell
python -B -m unittest -v tests.disc_fusion.test_astor_lexicographic
```

## Preview on PTS-generated itineraries

`POST /api/astor-preview` is available in PTS sandbox mode. It generates the four current PTS strategies once and compares their deterministic composite-score selection with the ASTOR selection. The response includes the same candidate pool, observed candidate facts, evaluated scores, and rejection reasons. The preview neither creates a trip session nor commits a selection, repair, or profile update.

Use the local sandbox launcher documented in [README_DISC_FUSION.md](../README_DISC_FUSION.md). With the server open, the following request uses manually supplied annotations and a fixed structured trip. The sandbox uses synthetic flight fares and existing service CSVs.

```powershell
$body = @{
  query = "The total budget cannot exceed VND 20 million. I'd like a seafood meal."
  trip = @{
    origin = "Ho Chi Minh City"; destination = "Da Nang"; days = 3; occupancy = 2
    depart_date = (Get-Date).AddDays(10).ToString("yyyy-MM-dd")
  }
  annotations = @{conditions = @(@{
    id = "seafood"; target = "cuisine"; operator = "contains"; value = "seafood"
    modality = "prefer"; evidence_span = "I'd like a seafood meal."
  })}
}
Invoke-RestMethod -Uri http://127.0.0.1:8010/api/astor-preview -Method Post `
  -ContentType 'application/json; charset=utf-8' -Body ($body | ConvertTo-Json -Depth 8)
```

To test model extraction, supply `use_model: true` in place of `annotations`. The request then uses the configured LLM for the supported English conditions and relative priorities. Budget clauses are still handled by the deterministic reader. The preview verifies that cited spans occur in the input. Semantic correctness of the model labels must be evaluated against separately reviewed labels. Retrieval, reranking, and travel estimates follow the server's provider configuration.

For supported attraction and meal phrases, an independent check recognises explicit modality in whole sentences. It rejects contradictions such as labelling “Seafood is optional” as mandatory, detects omitted recognised hard conditions, and requires hard labels to cite verified unconditional wording. This check covers the supported forms. Unknown or conditional context requires further review.

When only the mandatory status of a supported membership condition is unclear, an annotation may use `hard_or_soft` or `avoid_hard_or_soft`. The Fusion IR retains this state and the preview opts in to provisional ranking. It scores the condition provisionally as soft and looks for a best-scoring candidate that also satisfies the mandatory reading. If such a candidate exists, it is selected. If a provisional winner exists but none of the best-scoring candidates satisfies the mandatory reading, the response contains `requires_clarification` and a targeted question. Confirmed hard requirements still filter the candidate pool.

For a soft budget without a confirmed cap, supply `search_budget_vnd` as a candidate-generation envelope. The selector does not interpret that setting as a user hard cap. The percentage of trips for which generation finds a plan satisfying all user conditions depends on the pool and envelope.

Distance preferences in the preview require an explicit `distance_metric: "pts_sightseeing_route_estimate"`, representing the hotel–attractions route used by PTS. For hotel-distance exceptions, `hotel_center_metric: "pts_straight_line"` opts in to the distances from the existing PTS reference coordinates for each city. Other distance meanings, missing coordinates, and unspecified definitions of proximity remain unverified.

## Preprocessing handoff smoke check

Start from the repository root with the Python dependencies installed. This command exercises the same budget reader, annotation validator, Fusion, ASTOR handoff, and tier validation used by the preview. It prints the recognised constraints and checks them against five smoke cases without retrieving candidates or reading flight data.

```powershell
python -B -X utf8 -m scripts.check_astor_preprocessing
```

After configuring the team's text provider, run a single case with the real model before running all five. The flag makes one text request per selected case and reports the configured Gemini model when applicable. The default mode uses supplied annotations and stays offline.

```powershell
python -B -X utf8 -m scripts.check_astor_preprocessing --use-model --case seafood_optional
python -B -X utf8 -m scripts.check_astor_preprocessing --use-model
```

Use these cases to verify the branch and its provider configuration. A quality evaluation requires a separate set of newly reviewed English queries. Report hard omissions, incorrect hard promotions, incorrect soft order, and clarification behaviour separately. Use the sandbox preview and the final branch's flight-date convention for the independent itinerary evaluation.

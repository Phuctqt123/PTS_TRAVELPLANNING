# M3 integration readiness

The session carries `FusedPreferenceConstraintIR` schema 1.1 and the full structured request. `prepare_astor_input()` remains a validation and handoff function; its `ready_for_formalization` and `ready_with_pending_data_binding` statuses do not claim solver feasibility. Legacy compatibility is a separate gate, and a planned itinerary still has its own constraint-check results. M3 can consume the session IR without rerunning DISC, reconstructing text modality from scores, or looking up the sibling source repository.

```mermaid
flowchart LR
  A[Persistent DISC or PTS profile] --> C[Preference–Constraint Fusion]
  B[Structured request with evidence] --> C
  C --> D[Full IR 1.1 in Trip Session]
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

# ASTOR execution: from ranking completed plans to shaping generation

Branch `feat/astor-execution` (based on `feat/update-fusion`). The ASTOR pilot compared
completed PTS plans. This step adds the missing execution side, all opt-in. With no
`astor`/`selector`/`generation` argument, every existing path behaves exactly as before.

## What is new

| Piece | File | What it does |
|---|---|---|
| Compiler | `app/disc_fusion/core/astor_execution.py` | Binds each constraint candidate exactly as `rank_completed_plans` does, then splits it into **compiled into generation** (visit type, cuisine) or **checked after generation** (total cost, distance, guarded budget). It rejects unresolved modalities, unready handoffs, and contradictory hard conditions. |
| Lexicographic CP-SAT | `PlannerSolver._solve_astor_lexicographic` | Hard `must` type: `Σ x ≥ 1` over attractions of that type. Hard `must_not`: those attractions leave the pool. Soft tiers are solved in order: maximize the satisfied tier-1 indicators, fix that optimum as a `≥` constraint, then tier 2, and so on. The original PTS objective comes last. `price_first` adds an attraction-cost stage first. |
| Restaurants | `PlannerSolver._pick_restaurants(astor=…)` | `must_not` cuisines are removed. `should_not` cuisines are avoided while alternatives remain. Each required cuisine, then each preferred one, gets at least one meal. |
| Candidate coverage | `astor_planning.cover_required_types` | Top-k reranking can drop every attraction of a requested type before the solver sees the pool. Such attractions are re-admitted from the full destination search, at most one per day. When `must_not` removes part of the pool, the pool is refilled with the next best allowed attractions. The result reports `added` and `unavailable`. |
| Generation and ranking | `astor_planning.generate_astor_options` | Solves the four strategies with the directives, ranks the plans with `rank_completed_plans`, then adds at most two extra options when no option passes the hard conditions or the winner misses a soft budget target. The extras are a tighter-budget variant and a variant with a new hotel and, when the pool allows, new attractions. Ranking then runs once more. |
| Web session | `lifecycle.tournament(selector="astor")`, `partial_approval`, `finalize` | The tournament stores the ASTOR result, the winner and `current_plan`. Repair re-solves with the same directives and reports `astor_violations`. `finalize` refuses a plan that breaks a hard condition. If an ASTOR session cannot be compiled, it falls back to the legacy tournament and records the reason. A session blocked only because the legacy planner cannot enforce a `must` (`unsupported_legacy_execution`) runs when ASTOR can compile that condition. |
| HTTP | `POST /api/tournament` with `selector: "astor"`; `POST /api/astor-preview` with `generation: "astor"` | Opt-in switches. |

## Example: sandbox data (Da Nang, 3 days)

Request: "The total budget cannot exceed VND 20 million. We must visit a museum."
With `top_k = 15`, the retained attractions include no museum:

* legacy generation, then ASTOR ranking: all four options are rejected with `hard:museum`, so the status is `no_verified_candidate`;
* ASTOR generation: museums are re-admitted to the pool, CP-SAT must select one, and the status is `selected`.

`tests/disc_fusion/test_astor_execution.py` covers the compiler, the tier order, which flips when the tiers are swapped, the restaurants, the HTTP preview, and the session flow through tournament, repair and finalize, including a repair that loses the mandatory type.

## Measured effect (`scripts/eval_astor_execution.py`)

The sandbox data covers Da Nang for 3 days, with a VND 20 million cap and `top_k = 15`, fully offline. It has 20 cases: `must` and `must_not` for each of the 10 attraction types.

| Generation | Cases with a selected plan | Options passing every hard check |
|---|---|---|
| Legacy PTS + ASTOR ranking | 13 / 20 | 30 / 80 |
| ASTOR generation + ranking | **20 / 20** | **57 / 80** |

Both paths take well under a second per case. The legacy run goes first and includes start-up cost, so the timings are not compared.

The legacy path fails in two ways. A `must` fails when its type was cut by top-k (museum, local food, adventure). A `must_not` fails when every option contains that type. In the two cases fixed by the refill (architecture, quiet), the filtered pool was small and the PTS daily time check rejected every option.

## Still out of scope

* Distance and total cost are not constraints inside the attraction model. They are verified after generation, and the soft cost target only triggers the tighter-budget variant.
* Only membership conditions on attraction types and cuisines are compiled. No typed AST or grammar exists, and the English parser stays narrow.
* Extraction accuracy is still unmeasured.
* Repair does not hold approved components fixed. The lifecycle detects and reports lock conflicts, as before.

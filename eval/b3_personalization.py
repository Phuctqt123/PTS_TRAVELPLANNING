"""B3 — Simulated User Personalization: đánh giá cá nhân hoá ĐỘC LẬP bằng hồ sơ ẩn.

Đơn vị đánh giá: User × Interaction.  Planner chỉ dùng hồ sơ ƯỚC LƯỢNG; evaluator chấm bằng hồ sơ ẨN THẬT.

Vì sao cần: WPR chấm kế hoạch bằng chính trọng số lấy từ khảo sát — thứ mà planner đã dùng để tối ưu — nên
việc chấm bị vòng lặp. Ở đây mỗi người dùng mô phỏng có hồ sơ ẩn Z* = (θ*, L*, D*); onboarding chỉ là một phép
QUAN SÁT CÓ NHIỄU của Z*.

Ba phần:
  1. Onboarding      : ước lượng ban đầu từ khảo sát chính xác đến đâu, và kế hoạch đầu tiên tốt đến đâu?
                       So 4 điều kiện: survey / uniform (trọng số đều) / random (đáp án ngẫu nhiên) / oracle (cận trên).
  2. Feedback learning: số vòng sửa để được chấp nhận theo từng điều kiện khởi tạo; học trọng số từ phản hồi có giúp?
  3. Memory transfer  : ước lượng học được ở chuyến 1 có giúp kế hoạch của chuyến 2 (held-out, không tương tác) không?

Chỉ số:
  HPU                   = θ*ᵀ φ(x)                         (Hidden Preference Utility của kế hoạch)
  regret                = max_{x′ ∈ X_ref} HPU(x′) − HPU(x) (X_ref: mọi kế hoạch ứng viên sinh ra cho request đó)
  preference error      = ‖θ̂ − θ*‖₁                        (0 = đoán đúng; tối đa 2)
  held-out utility      = HPU của kế hoạch ở request held-out
  memory transfer gain  = HPU(held-out, có bộ nhớ) − HPU(held-out, không bộ nhớ)

Chạy:  python eval/b3_personalization.py
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from app.modules.plan_checks import weighted_preference_rate  # noqa: E402
from app.modules.preference_updater import WEIGHT_TO_STRATEGY, PreferenceEstimate, update_from_feedback  # noqa: E402
from app.rl.env_data import ContextStore, PlanConfig, RequestContext, configure_offline  # noqa: E402
from app.rl.environment import PlanRepairEnv, Task  # noqa: E402
from app.rl.tasks import make_tasks  # noqa: E402
from app.schemas.travel import Itinerary  # noqa: E402
from app.simulator.user_profile import (  # noqa: E402
    ARCHETYPES, CRITERIA, SurveyObservation, attribute_recall, dominant_shift_rate, observe_survey,
    oracle_weights, preference_error, random_answers, sample_population, weights_to_theta,
)
from app.simulator.utility import estimated_utility, hidden_preference_utility  # noqa: E402
from app.solver.planner_solver import STRATEGIES  # noqa: E402
from eval.stats import mcnemar_exact, mean, paired_bootstrap_diff, std, wilcoxon_signed_rank  # noqa: E402

CONDITIONS = ["survey", "uniform", "random", "oracle"]
INTERACTIVE_CONDITIONS = ["survey", "uniform", "random"]


# ----------------------------------------------------------------------
# Ước lượng ban đầu theo từng điều kiện
# ----------------------------------------------------------------------
def initial_estimate(condition: str, task: Task, rng: np.random.Generator) -> PreferenceEstimate:
    stated_likes, stated_dislikes = list(task.query.preferences), list(task.query.dislikes)
    if condition == "survey":        # hệ thống hiện tại: khảo sát onboarding 5 câu
        return PreferenceEstimate(dict(task.survey.weights), task.likes, task.dislikes)
    if condition == "uniform":       # không có khảo sát: trọng số đều, chỉ biết điều người dùng nói trong yêu cầu
        return PreferenceEstimate({}, stated_likes, stated_dislikes)
    if condition == "random":        # khảo sát bị thay bằng đáp án ngẫu nhiên
        obs = observe_survey(random_answers(rng))
        return PreferenceEstimate(dict(obs.weights), sorted({*stated_likes, *obs.likes}), sorted({*stated_dislikes, *obs.dislikes}))
    if condition == "oracle":        # cận trên: biết thẳng hồ sơ ẩn (KHÔNG phải hệ thống thật)
        return PreferenceEstimate(oracle_weights(task.profile), list(task.profile.likes), list(task.profile.dislikes))
    raise ValueError(condition)


def candidate_plans(ctx: RequestContext, est: PreferenceEstimate) -> dict[str, Itinerary]:
    weights = est.planning_weights()
    return {s: ctx.solve(PlanConfig(strategy=s, weights=weights), est.likes, est.dislikes) for s in STRATEGIES}


def select_by_estimated_utility(plans: dict[str, Itinerary], est: PreferenceEstimate) -> Itinerary:
    """Planner cá nhân hoá: trong các phương án ứng viên, chọn phương án có tiện ích ƯỚC LƯỢNG θ̂ᵀφ̂(x) cao nhất."""
    theta_hat = weights_to_theta(est.weights)
    return max(plans.values(), key=lambda p: estimated_utility(p, theta_hat, est.likes, est.dislikes))


# ----------------------------------------------------------------------
# Phần 1: onboarding như một phép quan sát có nhiễu
# ----------------------------------------------------------------------
def evaluate_onboarding(tasks: list[Task], store: ContextStore, seed: int) -> list[dict]:
    rng = np.random.default_rng(seed)
    rows: list[dict] = []
    for task in tasks:
        ctx = store.get(task.rid, task.query, task.tier)
        per_condition: dict[str, dict] = {}
        reference: list[float] = []
        for condition in CONDITIONS:
            est = initial_estimate(condition, task, rng)
            plans = candidate_plans(ctx, est)
            pipeline_plan, _cfg = ctx.initial_plan(est.likes, est.dislikes, est.planning_weights())
            utility_plan = select_by_estimated_utility(plans, est)
            reference += [hidden_preference_utility(p, task.profile) for p in plans.values()]
            reference.append(hidden_preference_utility(pipeline_plan, task.profile))
            per_condition[condition] = {
                "hpu_pipeline": hidden_preference_utility(pipeline_plan, task.profile),
                "hpu_utility": hidden_preference_utility(utility_plan, task.profile),
                # WPR tự chấm bằng chính trọng số của điều kiện đó (cách đánh giá cũ, có vòng lặp).
                "wpr_self": weighted_preference_rate(pipeline_plan, task.query, est.weights),
                "preference_error": preference_error(est.weights, task.profile),
                "attribute_recall": attribute_recall(est.likes, task.profile),
            }
        best = max(reference)
        for condition, values in per_condition.items():
            rows.append({
                "user_id": task.profile.user_id, "archetype": task.profile.archetype, "tid": task.tid, "tier": task.tier,
                "condition": condition, **{k: round(v, 4) for k, v in values.items()},
                "regret_pipeline": round(best - values["hpu_pipeline"], 4),
                "regret_utility": round(best - values["hpu_utility"], 4),
            })
    return rows


# ----------------------------------------------------------------------
# Phần 2: vòng sửa + học từ phản hồi
# ----------------------------------------------------------------------
def run_interaction(env: PlanRepairEnv, task: Task, est: PreferenceEstimate, learn: bool, episode_seed: int) -> tuple[dict, PreferenceEstimate]:
    """Một phiên tương tác với luật sửa của hệ thống hiện tại (loại hạng mục bị từ chối rồi giải lại).

    ``learn=True``: sau mỗi lượt phản hồi, cập nhật trọng số + thuộc tính thích / ghét rồi mới sửa kế hoạch.
    """
    proxy = Task(tid=task.tid, rid=task.rid, query=task.query, tier=task.tier, profile=task.profile,
                 survey=SurveyObservation(answers={}, weights=dict(est.weights), likes=list(est.likes), dislikes=list(est.dislikes)))
    env.reset(proxy, episode_seed)
    env.config.weights = est.planning_weights()
    est = est.copy()
    error_initial = preference_error(est.weights, task.profile)
    hpu_initial, info, done = env.initial["hpu"], {}, False
    while not done:
        if learn and env.feedback.rejected:
            est, learned = update_from_feedback(est, env.plan, env.feedback.approved, env.shown_reasons)
            env.likes, env.dislikes = sorted({*task.query.preferences, *est.likes}), sorted({*task.query.dislikes, *est.dislikes})
            env.config.weights = est.planning_weights()
            if learned["weights"]:      # tiêu chí vừa được nâng trọng số quyết định chiến lược sửa
                top = max(learned["weights"], key=lambda k: est.weights.get(k, 0.0))
                env.config.strategy = WEIGHT_TO_STRATEGY[top]
        _state, _reward, terminated, truncated, info = env.step_rule_native()
        done = terminated or truncated
    if learn and info["accepted"]:
        # Kế hoạch được chấp nhận: các điểm tham quan cuối cùng là tín hiệu thích mạnh nhất -> ghi vào bộ nhớ.
        est, _ = update_from_feedback(est, env.plan, {"attractions": True}, {})
    return {
        "accepted": int(info["accepted"]), "rounds": int(info["steps"]),
        "hpu_initial": round(hpu_initial, 4), "hpu_final": round(info["hpu"], 4),
        "preference_error_initial": round(error_initial, 4),
        "preference_error_final": round(preference_error(est.weights, task.profile), 4),
        "attribute_recall_final": round(attribute_recall(est.likes, task.profile), 4),
    }, est


def evaluate_interaction(tasks: list[Task], store: ContextStore, seed: int, max_steps: int) -> tuple[list[dict], dict[int, PreferenceEstimate]]:
    rng = np.random.default_rng(seed + 1)
    env = PlanRepairEnv(store, max_steps=max_steps)
    rows: list[dict] = []
    memory: dict[int, PreferenceEstimate] = {}
    for task in tasks:
        for condition in INTERACTIVE_CONDITIONS:
            est = initial_estimate(condition, task, rng)
            for learn in (False, True):
                result, learned_est = run_interaction(env, task, est, learn, episode_seed=seed)
                rows.append({"user_id": task.profile.user_id, "archetype": task.profile.archetype, "tid": task.tid,
                             "tier": task.tier, "condition": condition, "learning": int(learn), **result})
                if learn and condition == "survey":
                    memory[task.profile.user_id] = learned_est      # bộ nhớ dài hạn sau chuyến 1
    return rows, memory


# ----------------------------------------------------------------------
# Phần 3: chuyển giao bộ nhớ sang request held-out
# ----------------------------------------------------------------------
def evaluate_memory_transfer(held_out: list[Task], store: ContextStore, memory: dict[int, PreferenceEstimate]) -> list[dict]:
    rows: list[dict] = []
    for task in held_out:
        ctx = store.get(task.rid, task.query, task.tier)
        remembered = memory.get(task.profile.user_id)
        variants = {
            "no_memory": PreferenceEstimate(dict(task.survey.weights), task.likes, task.dislikes),
            "oracle": PreferenceEstimate(oracle_weights(task.profile), list(task.profile.likes), list(task.profile.dislikes)),
        }
        if remembered is not None:
            variants["with_memory"] = PreferenceEstimate(
                dict(remembered.weights),
                sorted({*task.query.preferences, *remembered.likes}),
                sorted({*task.query.dislikes, *remembered.dislikes}),
            )
        values: dict[str, dict[str, float]] = {}
        reference: list[float] = []
        for name, est in variants.items():
            plans = candidate_plans(ctx, est)
            pipeline_plan, _ = ctx.initial_plan(est.likes, est.dislikes, est.planning_weights())
            utility_plan = select_by_estimated_utility(plans, est)
            reference += [hidden_preference_utility(p, task.profile) for p in plans.values()]
            reference.append(hidden_preference_utility(pipeline_plan, task.profile))
            values[name] = {
                "hpu_pipeline": hidden_preference_utility(pipeline_plan, task.profile),
                "hpu_utility": hidden_preference_utility(utility_plan, task.profile),
                "preference_error": preference_error(est.weights, task.profile),
                "attribute_recall": attribute_recall(est.likes, task.profile),
            }
        best = max(reference)
        for name, v in values.items():
            rows.append({"user_id": task.profile.user_id, "archetype": task.profile.archetype, "tid": task.tid,
                         "tier": task.tier, "variant": name, **{k: round(x, 4) for k, x in v.items()},
                         "regret_utility": round(best - v["hpu_utility"], 4)})
    return rows


# ----------------------------------------------------------------------
# Tổng hợp
# ----------------------------------------------------------------------
def _avg(rows: list[dict], keys: list[str]) -> dict[str, float]:
    return {k: round(mean([r[k] for r in rows]), 4) for k in keys}


def _paired(rows_a: list[dict], rows_b: list[dict], key: str, id_key: str = "tid") -> dict:
    """Kiểm định ghép cặp b so với a theo cùng (người dùng, request)."""
    a = {r[id_key]: r[key] for r in rows_a}
    b = {r[id_key]: r[key] for r in rows_b}
    ids = sorted(set(a) & set(b))
    xa, xb = [a[i] for i in ids], [b[i] for i in ids]
    out = wilcoxon_signed_rank(xa, xb)
    out.update(paired_bootstrap_diff(xa, xb))
    return out


def summarize(onboarding: list[dict], interaction: list[dict], transfer: list[dict], users) -> dict:
    keys = ["hpu_pipeline", "hpu_utility", "regret_pipeline", "regret_utility", "wpr_self", "preference_error", "attribute_recall"]
    by_cond = {c: [r for r in onboarding if r["condition"] == c] for c in CONDITIONS}
    out: dict = {"onboarding": {"by_condition": {c: _avg(rows, keys) for c, rows in by_cond.items()}, "paired": {}, "by_archetype": {}}}
    for other in ("uniform", "random"):
        out["onboarding"]["paired"][f"survey_vs_{other}"] = {
            k: _paired(by_cond[other], by_cond["survey"], k) for k in ("hpu_pipeline", "hpu_utility", "regret_utility", "preference_error")
        }
    for name in ARCHETYPES:
        out["onboarding"]["by_archetype"][name] = {
            c: _avg([r for r in by_cond[c] if r["archetype"] == name], ["hpu_utility", "preference_error", "attribute_recall"])
            for c in ("survey", "uniform", "random")
        }
    # WPR tự chấm có "nhìn thấy" lợi thế của khảo sát giống như HPU không?
    out["onboarding"]["circularity"] = {
        "wpr_self_survey_minus_uniform": round(mean([r["wpr_self"] for r in by_cond["survey"]]) - mean([r["wpr_self"] for r in by_cond["uniform"]]), 4),
        "hpu_pipeline_survey_minus_uniform": round(mean([r["hpu_pipeline"] for r in by_cond["survey"]]) - mean([r["hpu_pipeline"] for r in by_cond["uniform"]]), 4),
        "corr_wpr_self_vs_hpu": round(float(np.corrcoef([r["wpr_self"] for r in onboarding], [r["hpu_pipeline"] for r in onboarding])[0, 1]), 4),
    }

    ikeys = ["accepted", "rounds", "hpu_initial", "hpu_final", "preference_error_initial", "preference_error_final", "attribute_recall_final"]
    out["interaction"] = {"by_condition": {}, "paired": {}}
    cell = {(c, l): [r for r in interaction if r["condition"] == c and r["learning"] == l] for c in INTERACTIVE_CONDITIONS for l in (0, 1)}
    for (c, l), rows in cell.items():
        entry = _avg(rows, ikeys)
        accepted = [r["rounds"] for r in rows if r["accepted"]]
        entry["rounds_to_acceptance"] = round(mean(accepted), 3) if accepted else None
        entry["n"] = len(rows)
        out["interaction"]["by_condition"][f"{c}|{'learning' if l else 'static'}"] = entry
    for other in ("uniform", "random"):
        a, b = cell[(other, 0)], cell[("survey", 0)]
        out["interaction"]["paired"][f"survey_vs_{other}|static"] = {
            "rounds": _paired(a, b, "rounds"), "hpu_final": _paired(a, b, "hpu_final"),
            "accepted": mcnemar_exact([r["accepted"] for r in sorted(a, key=lambda r: r["tid"])],
                                      [r["accepted"] for r in sorted(b, key=lambda r: r["tid"])]),
        }
    for c in INTERACTIVE_CONDITIONS:
        a, b = cell[(c, 0)], cell[(c, 1)]
        out["interaction"]["paired"][f"{c}|learning_vs_static"] = {
            "rounds": _paired(a, b, "rounds"), "hpu_final": _paired(a, b, "hpu_final"),
            "preference_error_final": _paired(a, b, "preference_error_final"),
            "accepted": mcnemar_exact([r["accepted"] for r in sorted(a, key=lambda r: r["tid"])],
                                      [r["accepted"] for r in sorted(b, key=lambda r: r["tid"])]),
        }

    tkeys = ["hpu_pipeline", "hpu_utility", "regret_utility", "preference_error", "attribute_recall"]
    by_var = {v: [r for r in transfer if r["variant"] == v] for v in ("no_memory", "with_memory", "oracle")}
    out["memory_transfer"] = {
        "held_out_utility": {v: _avg(rows, tkeys) for v, rows in by_var.items() if rows},
        "memory_transfer_gain": {
            k: _paired(by_var["no_memory"], by_var["with_memory"], k) for k in ("hpu_pipeline", "hpu_utility", "preference_error", "attribute_recall")
        } if by_var["with_memory"] else {},
    }
    thetas = np.asarray([u.theta for u in users])
    out["population"] = {
        "n_users": len(users), "n_per_archetype": len(users) // len(ARCHETYPES),
        "dominant_shift_rate": round(dominant_shift_rate(users), 4),
        "theta_mean": {c: round(float(thetas[:, i].mean()), 4) for i, c in enumerate(CRITERIA)},
        "theta_std": {c: round(float(thetas[:, i].std()), 4) for i, c in enumerate(CRITERIA)},
    }
    return out


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--users-per-archetype", type=int, default=20)
    ap.add_argument("--concentration", type=float, default=30.0, help="k trong Dirichlet(k · a)")
    ap.add_argument("--survey-noise", type=float, default=0.15)
    ap.add_argument("--max-steps", type=int, default=8)
    ap.add_argument("--seed", type=int, default=20261005)
    ap.add_argument("--out", default="eval/results/b3_personalization.json")
    args = ap.parse_args()

    configure_offline(use_osrm=False, cpsat_time_limit_s=1.0)
    store = ContextStore()
    users = sample_population(args.users_per_archetype, seed=args.seed, concentration=args.concentration)
    print(f"Quần thể: {len(users)} người dùng ({args.users_per_archetype}/archetype), k = {args.concentration}, "
          f"tỉ lệ lệch tiêu chí trội = {dominant_shift_rate(users):.3f}")
    tasks = make_tasks(users, 2, store, args.seed + 5, "b3", survey_noise=args.survey_noise)
    first = [t for t in tasks if t.tid.endswith("-r0")]      # chuyến 1: có tương tác
    held_out = [t for t in tasks if t.tid.endswith("-r1")]   # chuyến 2: held-out, không tương tác

    print(f"1. Onboarding: {len(first)} (user, request) × {len(CONDITIONS)} điều kiện")
    onboarding = evaluate_onboarding(first, store, args.seed)
    print(f"2. Feedback learning: {len(first)} × {len(INTERACTIVE_CONDITIONS)} điều kiện × (static, learning)")
    interaction, memory = evaluate_interaction(first, store, args.seed, args.max_steps)
    print(f"3. Memory transfer: {len(held_out)} request held-out")
    transfer = evaluate_memory_transfer(held_out, store, memory)

    out = {"config": {**vars(args), "routing": "ước lượng (OSRM tắt)",
                      "planner_modes": {"pipeline": "luồng PTS hiện tại (4 chiến lược + điểm tổng hợp cố định)",
                                        "utility": "chọn phương án có tiện ích ƯỚC LƯỢNG θ̂ᵀφ̂(x) cao nhất"}},
           **summarize(onboarding, interaction, transfer, users)}
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    write_csv(path.with_name(path.stem + "_onboarding_raw.csv"), onboarding)
    write_csv(path.with_name(path.stem + "_interaction_raw.csv"), interaction)
    write_csv(path.with_name(path.stem + "_transfer_raw.csv"), transfer)

    print("\n===== 1. ONBOARDING (kế hoạch đầu tiên) =====")
    print(f"{'điều kiện':9s} {'pref_err':>9s} {'attr_rec':>9s} {'HPU pipe':>9s} {'HPU util':>9s} {'regret':>7s} {'WPR tự chấm':>12s}")
    for c in CONDITIONS:
        e = out["onboarding"]["by_condition"][c]
        print(f"{c:9s} {e['preference_error']:9.3f} {e['attribute_recall']:9.3f} {e['hpu_pipeline']:9.4f} "
              f"{e['hpu_utility']:9.4f} {e['regret_utility']:7.4f} {e['wpr_self']:12.4f}")
    for name, tests in out["onboarding"]["paired"].items():
        t = tests["hpu_utility"]
        print(f"  {name}: ΔHPU(util) = {t['mean_diff']:+.4f} [{t['ci_low']:+.4f}, {t['ci_high']:+.4f}], Wilcoxon p = {t['p_value']}")
    print(f"  Vòng lặp của WPR: {out['onboarding']['circularity']}")

    print("\n===== 2. FEEDBACK LEARNING =====")
    print(f"{'điều kiện':18s} {'accept':>7s} {'rounds':>7s} {'r→accept':>9s} {'HPU₀':>7s} {'HPU cuối':>9s} {'err₀':>6s} {'err cuối':>9s}")
    for name, e in out["interaction"]["by_condition"].items():
        print(f"{name:18s} {e['accepted']:7.3f} {e['rounds']:7.2f} {str(e['rounds_to_acceptance']):>9s} {e['hpu_initial']:7.4f} "
              f"{e['hpu_final']:9.4f} {e['preference_error_initial']:6.3f} {e['preference_error_final']:9.3f}")
    for name, tests in out["interaction"]["paired"].items():
        print(f"  {name}: Δrounds = {tests['rounds']['mean_diff']:+.3f} (p = {tests['rounds']['p_value']}), "
              f"ΔHPU = {tests['hpu_final']['mean_diff']:+.4f} (p = {tests['hpu_final']['p_value']}), "
              f"McNemar accept p = {tests['accepted']['p_value']}")

    print("\n===== 3. MEMORY TRANSFER (request held-out) =====")
    for name, e in out["memory_transfer"]["held_out_utility"].items():
        print(f"{name:12s} HPU pipe = {e['hpu_pipeline']:.4f}  HPU util = {e['hpu_utility']:.4f}  regret = {e['regret_utility']:.4f}  "
              f"pref_err = {e['preference_error']:.3f}  attr_rec = {e['attribute_recall']:.3f}")
    for k, t in out["memory_transfer"]["memory_transfer_gain"].items():
        print(f"  gain {k}: {t['mean_diff']:+.4f} [{t['ci_low']:+.4f}, {t['ci_high']:+.4f}], p = {t['p_value']}")
    print(f"\nSaved -> {args.out}")


if __name__ == "__main__":
    main()

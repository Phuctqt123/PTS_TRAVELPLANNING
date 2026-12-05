"""Đánh giá chính sách sửa kế hoạch trên tập TEST (người dùng và yêu cầu chưa từng thấy khi huấn luyện).

So sánh trên cùng một môi trường, cùng người dùng mô phỏng, cùng seed phiên (dữ liệu ghép cặp theo nhiệm vụ):

  B2  rule_native     : hệ thống hiện tại (loại mọi hạng mục bị từ chối, giải lại bằng chiến lược cũ)
  B2′ rule_sequential : cùng luật, mỗi lượt sửa một hạng mục (bị ràng trong 13 hành động)
  B2+ reason_rule     : luật chuyên gia viết tay dùng lý do người dùng nói ra
  B3  random          : chọn ngẫu nhiên trong các hành động hợp lệ
  B4  bandit          : DQN với γ = 0
  B5  dqn             : chính sách đề xuất (ε = 0, KHÔNG cập nhật θ trên tập test)

Chỉ số: tỉ lệ chấp nhận, số bước đến khi chấp nhận, tổng thưởng, HPU cuối / ΔHPU (theo hồ sơ ẩn), ΔWPR,
tỉ lệ đạt ràng buộc cứng, repair success, bảo toàn thành phần đã duyệt, tỉ lệ bước vô ích (no-op).
DQN / bandit được báo cáo trung bình ± độ lệch chuẩn qua các seed huấn luyện.

Chạy:  python eval/rl_harness.py      (sau khi đã huấn luyện: python -m app.rl.train --seed 0 … )
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from app.rl.dqn_agent import DQNAgent  # noqa: E402
from app.rl.env_data import ContextStore, configure_offline  # noqa: E402
from app.rl.environment import PlanRepairEnv, Task  # noqa: E402
from app.rl.policies import (  # noqa: E402
    AgentPolicy, RandomPolicy, ReasonRulePolicy, RuleNativePolicy, RuleSequentialPolicy, run_episode,
)
from app.rl.tasks import build_splits  # noqa: E402
from eval.stats import mcnemar_exact, mean, paired_bootstrap_diff, std, wilcoxon_signed_rank, wilson_ci  # noqa: E402

CHECKPOINT_DIR = ROOT / "data" / "rl" / "checkpoints"
EVAL_SEEDS = (11, 22, 33)        # mỗi nhiệm vụ test được chạy với 3 seed phiên cố định


def evaluate_policy(env: PlanRepairEnv, tasks: list[Task], policy) -> list[dict]:
    return [{**run_episode(env, task, policy, episode_seed=seed), "episode_seed": seed} for task in tasks for seed in EVAL_SEEDS]


def aggregate(rows: list[dict]) -> dict:
    n = len(rows)
    accepted = [r for r in rows if r["accepted"]]
    needed_repair = [r for r in rows if r["rejected_initial"] > 0]
    total_steps = sum(r["steps"] for r in rows)
    k = len(accepted)
    return {
        "n_episodes": n,
        "acceptance_rate": round(k / n, 4), "acceptance_wilson_ci95": wilson_ci(k, n),
        "avg_steps": round(mean([r["steps"] for r in rows]), 3),
        "avg_steps_to_acceptance": round(mean([r["steps"] for r in accepted]), 3) if accepted else None,
        "avg_return": round(mean([r["return"] for r in rows]), 3),
        "hpu_final": round(mean([r["hpu_final"] for r in rows]), 4),
        "hpu_gain": round(mean([r["hpu_final"] - r["hpu_initial"] for r in rows]), 4),
        "wpr_gain": round(mean([r["wpr_final"] - r["wpr_initial"] for r in rows]), 4),
        "distance_change_km": round(mean([r["distance_final"] - r["distance_initial"] for r in rows]), 2),
        "hard_pass_rate": round(mean([r["hard_ok"] for r in rows]), 4),
        "budget_pass_rate": round(mean([r["budget_ok"] for r in rows]), 4),
        "repair_success_rate": round(mean([r["accepted"] for r in needed_repair]), 4) if needed_repair else None,
        "approved_preservation_rate": round(mean([int(r["broken_approved"] == 0) for r in rows]), 4),
        "broken_approved_per_episode": round(mean([r["broken_approved"] for r in rows]), 4),
        "noop_step_rate": round(sum(r["noop_steps"] for r in rows) / max(total_steps, 1), 4),
        "truncated_rate": round(mean([r["truncated"] for r in rows]), 4),
    }


def across_seeds(per_seed: dict[int, dict]) -> dict:
    """Trung bình ± độ lệch chuẩn qua các seed huấn luyện."""
    out: dict = {"n_seeds": len(per_seed), "seeds": sorted(per_seed)}
    for key in next(iter(per_seed.values())):
        values = [s[key] for s in per_seed.values() if isinstance(s[key], (int, float))]
        if len(values) == len(per_seed) and key != "n_episodes":
            out[key] = {"mean": round(mean(values), 4), "std": round(std(values), 4)}
    return out


def _per_task(rows: list[dict]) -> dict[str, dict[str, float]]:
    """Gộp các seed phiên của CÙNG một nhiệm vụ thành một quan sát (trung bình), vì chúng không độc lập với nhau."""
    grouped: dict[str, list[dict]] = {}
    for r in rows:
        grouped.setdefault(r["tid"], []).append(r)
    return {
        tid: {
            "accepted_share": mean([r["accepted"] for r in rs]),
            "accepted": int(mean([r["accepted"] for r in rs]) > 0.5),      # được chấp nhận ở đa số seed phiên
            "steps": mean([r["steps"] for r in rs]),
            "return": mean([r["return"] for r in rs]),
            "hpu_final": mean([r["hpu_final"] for r in rs]),
        }
        for tid, rs in grouped.items()
    }


def paired(base: list[dict], other: list[dict]) -> dict:
    """Kiểm định ghép cặp ``other`` so với ``base``, đơn vị là NHIỆM VỤ (đã gộp các seed phiên).

    McNemar: nhiệm vụ được tính là "được chấp nhận" khi được chấp nhận ở đa số seed phiên.
    Wilcoxon: trên trung bình theo nhiệm vụ của tỉ lệ chấp nhận, số bước, tổng thưởng và HPU cuối.
    """
    a, b = _per_task(base), _per_task(other)
    ids = sorted(set(a) & set(b))
    out = {"n_pairs": len(ids), "unit": "task (gộp các seed phiên)",
           "accepted": mcnemar_exact([a[i]["accepted"] for i in ids], [b[i]["accepted"] for i in ids])}
    for metric in ("accepted_share", "steps", "return", "hpu_final"):
        xa, xb = [a[i][metric] for i in ids], [b[i][metric] for i in ids]
        test = wilcoxon_signed_rank(xa, xb)
        test.update(paired_bootstrap_diff(xa, xb))
        out[metric] = test
    return out


def breakdown(rows: list[dict], field: str) -> dict:
    groups = sorted({r[field] for r in rows})
    return {g: {k: v for k, v in aggregate([r for r in rows if r[field] == g]).items()
                if k in ("n_episodes", "acceptance_rate", "avg_steps", "avg_steps_to_acceptance", "hpu_gain", "avg_return")}
            for g in groups}


def action_usage(rows: list[dict]) -> dict:
    counts = Counter(a for r in rows for a in r["actions"])
    first = Counter(r["actions"][0] for r in rows if r["actions"])
    total = sum(counts.values()) or 1
    return {"overall": {a: round(c / total, 4) for a, c in counts.most_common()},
            "first_action": {a: round(c / len(rows), 4) for a, c in first.most_common()}}


def load_agents(name: str) -> dict[int, DQNAgent]:
    agents = {}
    for path in sorted(CHECKPOINT_DIR.glob(f"{name}_seed*.npz")):
        agents[int(path.stem.rsplit("seed", 1)[1])] = DQNAgent.load(path)
    return agents


def case_studies(dqn_rows: list[dict], rule_rows: list[dict], limit: int = 3) -> list[dict]:
    """Vài quỹ đạo minh hoạ: luật hiện tại thất bại nhưng DQN được chấp nhận."""
    rule = {(r["tid"], r["episode_seed"]): r for r in rule_rows}
    picked = []
    for r in dqn_rows:
        other = rule.get((r["tid"], r["episode_seed"]))
        if other and r["accepted"] and not other["accepted"] and r["rejected_initial"] > 0:
            picked.append({
                "tid": r["tid"], "archetype": r["archetype"], "tier": r["tier"], "rejected_initial": r["rejected_initial"],
                "dqn": {"actions": r["actions"], "steps": r["steps"], "hpu": [r["hpu_initial"], r["hpu_final"]], "return": r["return"]},
                "rule_native": {"actions": other["actions"], "steps": other["steps"], "hpu": [other["hpu_initial"], other["hpu_final"]],
                                "accepted": other["accepted"]},
            })
        if len(picked) >= limit:
            break
    return picked


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dqn-name", default="dqn")
    ap.add_argument("--bandit-name", default="bandit")
    ap.add_argument("--extra", nargs="*", default=[], help="tên các run khác cần đánh giá (vd biến thể ablation)")
    ap.add_argument("--data-seed", type=int, default=20261005)
    ap.add_argument("--train-users", type=int, default=16)
    ap.add_argument("--val-users", type=int, default=4)
    ap.add_argument("--test-users", type=int, default=8)
    ap.add_argument("--requests-per-user", type=int, default=3)
    ap.add_argument("--max-steps", type=int, default=8)
    ap.add_argument("--reason-prob", type=float, default=0.5)
    ap.add_argument("--out", default="eval/results/rl/rl_results.json")
    args = ap.parse_args()

    configure_offline(use_osrm=False, cpsat_time_limit_s=1.0)
    store = ContextStore()
    splits = build_splits(store, args.train_users, args.val_users, args.test_users, args.requests_per_user, seed=args.data_seed)
    env = PlanRepairEnv(store, max_steps=args.max_steps, reason_prob=args.reason_prob)
    scenarios = {"test": splits.test, "test_hard": splits.test_hard}
    print(f"Nhiệm vụ: {splits.sizes()} | mỗi nhiệm vụ × {len(EVAL_SEEDS)} seed phiên")

    learned = {args.dqn_name: load_agents(args.dqn_name), args.bandit_name: load_agents(args.bandit_name)}
    for name in args.extra:
        learned[name] = load_agents(name)
    learned = {name: agents for name, agents in learned.items() if agents}
    if args.dqn_name not in learned:
        print(f"CẢNH BÁO: không tìm thấy checkpoint '{args.dqn_name}_seed*.npz' trong {CHECKPOINT_DIR} — chỉ chạy baseline.")

    out: dict = {"config": {**vars(args), "eval_seeds": list(EVAL_SEEDS), "task_sizes": splits.sizes(),
                            "routing": "ước lượng (OSRM tắt)", "policy_at_test": "ε = 0, không cập nhật θ"},
                 "scenarios": {}}
    for scenario, tasks in scenarios.items():
        result: dict = {"policies": {}, "paired_tests": {}, "by_archetype": {}, "by_tier": {}}
        rows_by_policy: dict[str, list[dict]] = {}
        for policy in (RuleNativePolicy(), RuleSequentialPolicy(), ReasonRulePolicy()):
            rows_by_policy[policy.name] = evaluate_policy(env, tasks, policy)
            result["policies"][policy.name] = aggregate(rows_by_policy[policy.name])
        random_seeds = {s: aggregate(evaluate_policy(env, tasks, RandomPolicy(seed=s))) for s in (0, 1, 2)}
        result["policies"]["random"] = across_seeds(random_seeds)

        best_rows: dict[str, list[dict]] = {}
        for name, agents in learned.items():
            per_seed, per_seed_rows = {}, {}
            for seed, agent in agents.items():
                per_seed_rows[seed] = evaluate_policy(env, tasks, AgentPolicy(agent, name))
                per_seed[seed] = aggregate(per_seed_rows[seed])
            summary = across_seeds(per_seed)
            summary["per_seed"] = per_seed
            result["policies"][name] = summary
            # Seed đại diện cho kiểm định ghép cặp: seed có tổng thưởng TRUNG VỊ (không chọn seed tốt nhất).
            ordered = sorted(per_seed, key=lambda s: per_seed[s]["avg_return"])
            median_seed = ordered[len(ordered) // 2]
            best_rows[name] = per_seed_rows[median_seed]
            summary["median_seed"] = median_seed
            result["paired_tests"][name] = {
                f"vs_{base}": paired(rows_by_policy[base], best_rows[name]) for base in ("rule_native", "reason_rule")
            }
            result["by_archetype"][name] = breakdown(best_rows[name], "archetype")
            result["by_tier"][name] = breakdown(best_rows[name], "tier")
            result.setdefault("action_usage", {})[name] = action_usage(best_rows[name])
        for base in ("rule_native", "reason_rule"):
            result["by_archetype"][base] = breakdown(rows_by_policy[base], "archetype")
            result["by_tier"][base] = breakdown(rows_by_policy[base], "tier")
            result.setdefault("action_usage", {})[base] = action_usage(rows_by_policy[base])
        if args.dqn_name in best_rows:
            result["case_studies"] = case_studies(best_rows[args.dqn_name], rows_by_policy["rule_native"])
            # Biến thể mới (--extra) so ghép cặp với DQN gốc, cùng nhiệm vụ và seed phiên.
            for name in args.extra:
                if name in best_rows:
                    result["paired_tests"][name][f"vs_{args.dqn_name}"] = paired(best_rows[args.dqn_name], best_rows[name])
        out["scenarios"][scenario] = result

        print(f"\n===== {scenario.upper()} ({len(tasks)} nhiệm vụ × {len(EVAL_SEEDS)} seed phiên) =====")
        print(f"{'policy':16s} {'accept':>13s} {'steps→acc':>10s} {'return':>14s} {'ΔHPU':>8s} {'hard':>6s} {'giữ đã duyệt':>13s} {'no-op':>6s}")
        for name, s in result["policies"].items():
            def cell(key, fmt="{:.3f}"):
                v = s.get(key)
                if isinstance(v, dict):
                    return (fmt + "±" + fmt).format(v["mean"], v["std"])
                return fmt.format(v) if isinstance(v, (int, float)) else "-"
            print(f"{name:16s} {cell('acceptance_rate'):>13s} {cell('avg_steps_to_acceptance', '{:.2f}'):>10s} "
                  f"{cell('avg_return', '{:.1f}'):>14s} {cell('hpu_gain', '{:+.3f}'):>8s} {cell('hard_pass_rate', '{:.2f}'):>6s} "
                  f"{cell('approved_preservation_rate', '{:.2f}'):>13s} {cell('noop_step_rate', '{:.2f}'):>6s}")
        for name, tests in result["paired_tests"].items():
            for base, t in tests.items():
                print(f"  {name} {base} [n={t['n_pairs']} nhiệm vụ]: McNemar accept n01={t['accepted']['n01_a_fail_b_pass']} "
                      f"n10={t['accepted']['n10_a_pass_b_fail']} p={t['accepted']['p_value']} "
                      f"| Δaccept={t['accepted_share']['mean_diff']:+.3f} (p={t['accepted_share']['p_value']}) "
                      f"| Δsteps={t['steps']['mean_diff']:+.2f} (p={t['steps']['p_value']}) "
                      f"| ΔHPU={t['hpu_final']['mean_diff']:+.4f} (p={t['hpu_final']['p_value']})")

    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved -> {args.out}")


if __name__ == "__main__":
    main()

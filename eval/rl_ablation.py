"""Ablation cho lớp RL: reward ablation + component ablation, đánh giá trên tập TEST.

Mỗi biến thể là một lần huấn luyện riêng (xem lệnh bên dưới); script này nạp checkpoint và chấm tất cả bằng
CÙNG hàm thưởng đầy đủ, cùng người dùng mô phỏng, cùng seed phiên — để các biến thể so được với nhau.

Reward ablation (hàm thưởng dùng khi HUẤN LUYỆN):
    terminal_only   -> + hard constraint -> + preference -> + step penalty -> full
Component ablation:
    no_locking      : không khoá thành phần đã duyệt (cả khi huấn luyện lẫn khi đánh giá)
    no_reasons      : người dùng không bao giờ nói lý do từ chối (reason_prob = 0)
    bandit          : γ = 0 (không nhìn xa, chỉ tối ưu thưởng tức thời)

Huấn luyện các biến thể (mỗi lệnh một tiến trình):
    python -m app.rl.train --seed 0 --reward terminal_only   --name reward_terminal_only
    python -m app.rl.train --seed 0 --reward plus_hard       --name reward_plus_hard
    python -m app.rl.train --seed 0 --reward plus_preference --name reward_plus_preference
    python -m app.rl.train --seed 0 --reward plus_step       --name reward_plus_step
    python -m app.rl.train --seed 0 --no-locking             --name no_locking
    python -m app.rl.train --seed 0 --reason-prob 0          --name no_reasons
Sau đó:  python eval/rl_ablation.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from app.rl.env_data import ContextStore, configure_offline  # noqa: E402
from app.rl.environment import PlanRepairEnv  # noqa: E402
from app.rl.policies import AgentPolicy, RuleNativePolicy  # noqa: E402
from app.rl.tasks import build_splits  # noqa: E402
from eval.rl_harness import across_seeds, aggregate, evaluate_policy, load_agents  # noqa: E402

# tên run -> (nhãn hiển thị, tham số môi trường khi đánh giá)
VARIANTS: dict[str, tuple[str, dict]] = {
    "reward_terminal_only": ("Reward: terminal-only", {}),
    "reward_plus_hard": ("Reward: + hard constraint", {}),
    "reward_plus_preference": ("Reward: + preference", {}),
    "reward_plus_step": ("Reward: + step penalty", {}),
    "dqn": ("Full reward (DQN đề xuất)", {}),
    "bandit": ("w/o nhìn xa (γ = 0)", {}),
    "no_locking": ("w/o khoá thành phần đã duyệt", {"use_locking": False}),
    "no_reasons": ("w/o lý do từ chối", {"reason_prob": 0.0}),
}
COLUMNS = ["acceptance_rate", "avg_steps_to_acceptance", "avg_return", "hpu_gain", "approved_preservation_rate", "noop_step_rate"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-seed", type=int, default=20261005)
    ap.add_argument("--max-steps", type=int, default=8)
    ap.add_argument("--out", default="eval/results/rl/rl_ablation.json")
    args = ap.parse_args()

    configure_offline(use_osrm=False, cpsat_time_limit_s=1.0)
    store = ContextStore()
    splits = build_splits(store, seed=args.data_seed)
    out: dict = {"config": vars(args), "task_sizes": splits.sizes(), "variants": {}}

    reference_env = PlanRepairEnv(store, max_steps=args.max_steps)
    out["variants"]["rule_native"] = {"label": "w/o chính sách RL (luật hiện tại)",
                                      **aggregate(evaluate_policy(reference_env, splits.test, RuleNativePolicy()))}
    for name, (label, env_kwargs) in VARIANTS.items():
        agents = load_agents(name)
        if not agents:
            print(f"(bỏ qua {name}: chưa có checkpoint)")
            continue
        env = PlanRepairEnv(store, max_steps=args.max_steps, **env_kwargs)   # luôn chấm bằng hàm thưởng đầy đủ
        per_seed = {seed: aggregate(evaluate_policy(env, splits.test, AgentPolicy(agent, name))) for seed, agent in agents.items()}
        summary = across_seeds(per_seed) if len(per_seed) > 1 else {"n_seeds": 1, **next(iter(per_seed.values()))}
        out["variants"][name] = {"label": label, "eval_env": env_kwargs, **summary}

    def cell(entry: dict, key: str) -> str:
        value = entry.get(key)
        if isinstance(value, dict):
            return f"{value['mean']:.3f}±{value['std']:.3f}"
        return f"{value:.3f}" if isinstance(value, (int, float)) else "-"

    print(f"\n{'biến thể':36s} {'seeds':>5s} {'accept':>12s} {'steps→acc':>12s} {'return':>14s} {'ΔHPU':>12s} {'giữ đã duyệt':>13s} {'no-op':>12s}")
    for name, entry in out["variants"].items():
        print(f"{entry['label']:36s} {entry.get('n_seeds', 1):5d} " + " ".join(f"{cell(entry, c):>12s}" for c in COLUMNS))

    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved -> {args.out}")


if __name__ == "__main__":
    main()

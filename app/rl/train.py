"""Vòng huấn luyện DQN cho chính sách sửa kế hoạch.

    RESET EPISODE -> OBSERVATION s_t -> ONLINE Q + ε-GREEDY + ACTION MASK -> ENVIRONMENT.STEP(a_t)
    -> (r_t, s_{t+1}, terminated, truncated, valid_actions(s_{t+1})) -> REPLAY BUFFER
    -> TARGET Q θ⁻ + TD TARGET + LOSS -> OPTIMIZER cập nhật θ (đồng bộ θ⁻ định kỳ)
    -> VALIDATION (chính sách cố định, ε = 0) -> CHECKPOINT tốt nhất -> INFERENCE (không cập nhật θ)

Chia train / validation / test theo nhóm người dùng + yêu cầu TRƯỚC khi sinh transition.

Chạy:  python -m app.rl.train --seed 0 --episodes 4000
       python -m app.rl.train --seed 0 --gamma 0 --name bandit        (baseline contextual bandit)
       python -m app.rl.train --seed 0 --reward terminal_only --name reward_terminal_only   (reward ablation)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.rl.action_space import ACTION_NAMES, N_ACTIONS  # noqa: E402
from app.rl.dqn_agent import DQNAgent, DQNConfig  # noqa: E402
from app.rl.env_data import ContextStore, configure_offline  # noqa: E402
from app.rl.environment import PlanRepairEnv, Task  # noqa: E402
from app.rl.policies import AgentPolicy, run_episode  # noqa: E402
from app.rl.reward import REWARD_VARIANTS  # noqa: E402
from app.rl.state_encoder import STATE_DIM  # noqa: E402
from app.rl.tasks import build_splits  # noqa: E402
from app.simulator.user_simulator import SimulatorConfig  # noqa: E402

CHECKPOINT_DIR = ROOT / "data" / "rl" / "checkpoints"
LOG_DIR = ROOT / "eval" / "results" / "rl"
VALIDATION_SEEDS = (101, 202)       # mỗi nhiệm vụ validation được chạy với các seed phiên cố định


def validate(agent: DQNAgent, env: PlanRepairEnv, tasks: list[Task]) -> dict[str, float]:
    """Đánh giá chính sách CỐ ĐỊNH (ε = 0) trên tập validation. Luôn chấm bằng hàm thưởng đầy đủ của ``env``."""
    policy = AgentPolicy(agent)
    rows = [run_episode(env, task, policy, episode_seed=seed) for task in tasks for seed in VALIDATION_SEEDS]
    accepted = [r for r in rows if r["accepted"]]
    return {
        "return": float(np.mean([r["return"] for r in rows])),
        "acceptance": float(np.mean([r["accepted"] for r in rows])),
        "steps": float(np.mean([r["steps"] for r in rows])),
        "steps_to_acceptance": float(np.mean([r["steps"] for r in accepted])) if accepted else float("nan"),
        "hpu_gain": float(np.mean([r["hpu_final"] - r["hpu_initial"] for r in rows])),
        "noop_rate": float(np.sum([r["noop_steps"] for r in rows]) / max(np.sum([r["steps"] for r in rows]), 1)),
    }


def train(args: argparse.Namespace) -> dict:
    configure_offline(use_osrm=False, cpsat_time_limit_s=1.0)
    store = ContextStore()
    splits = build_splits(store, args.train_users, args.val_users, args.test_users, args.requests_per_user, seed=args.data_seed)
    sim_config = SimulatorConfig()
    train_env = PlanRepairEnv(store, sim_config, REWARD_VARIANTS[args.reward], args.max_steps,
                              reason_prob=args.reason_prob, use_locking=not args.no_locking)
    # Validation luôn dùng hàm thưởng ĐẦY ĐỦ để các biến thể reward so được với nhau.
    val_env = PlanRepairEnv(store, sim_config, REWARD_VARIANTS["full"], args.max_steps,
                            reason_prob=args.reason_prob, use_locking=not args.no_locking)

    config = DQNConfig(
        state_dim=STATE_DIM, n_actions=N_ACTIONS, hidden=tuple(args.hidden), learning_rate=args.lr, gamma=args.gamma,
        batch_size=args.batch_size, buffer_capacity=args.buffer, learning_starts=args.learning_starts,
        target_sync_every=args.target_sync, eps_start=1.0, eps_end=args.eps_end, eps_decay_steps=args.eps_decay_steps,
        loss=args.loss, seed=args.seed,
    )
    agent = DQNAgent(config)
    rng = np.random.default_rng(args.seed + 12345)
    run_name = f"{args.name}_seed{args.seed}"
    checkpoint = CHECKPOINT_DIR / f"{run_name}.npz"
    print(f"[{run_name}] tasks={splits.sizes()} state_dim={STATE_DIM} actions={N_ACTIONS} reward={args.reward} gamma={args.gamma}")

    episodes: list[dict] = []
    validations: list[dict] = []
    action_counts = np.zeros(N_ACTIONS, dtype=np.int64)
    best = -np.inf
    started = time.time()
    for episode in range(1, args.episodes + 1):
        task = splits.train[int(rng.integers(len(splits.train)))]
        state, mask = train_env.reset(task, episode_seed=args.seed * 1_000_003 + episode)
        total, losses, info, done = 0.0, [], {}, False
        while not done:
            action = agent.act(state, mask)                                   # ε-greedy trên hành động hợp lệ
            next_state, reward, terminated, truncated, info = train_env.step(action)
            next_mask = train_env.valid_mask()
            loss = agent.observe(state, action, reward, next_state, terminated, next_mask)
            if loss is not None:
                losses.append(loss)
            action_counts[action] += 1
            state, mask = next_state, next_mask
            total += reward
            done = terminated or truncated
        episodes.append({
            "episode": episode, "return": round(total, 3), "accepted": int(info["accepted"]), "steps": int(info["steps"]),
            "epsilon": round(agent.epsilon, 4), "loss": round(float(np.mean(losses)), 5) if losses else None,
            "budget_violation": int(not info["budget_ok"]), "noop_steps": int(info["noop_total"]),
        })
        if episode % args.eval_every == 0 or episode == args.episodes:
            metrics = validate(agent, val_env, splits.validation)
            metrics.update({"episode": episode, "env_steps": agent.env_steps, "epsilon": round(agent.epsilon, 4)})
            validations.append(metrics)
            if metrics["return"] > best:
                best = metrics["return"]
                agent.save(checkpoint)                                         # giữ checkpoint tốt nhất theo validation
            recent = episodes[-args.eval_every:]
            print(f"[{run_name}] ep {episode:5d} | train R={np.mean([e['return'] for e in recent]):7.2f} "
                  f"acc={np.mean([e['accepted'] for e in recent]):.2f} steps={np.mean([e['steps'] for e in recent]):.2f} "
                  f"| val R={metrics['return']:7.2f} acc={metrics['acceptance']:.2f} steps={metrics['steps']:.2f} "
                  f"| eps={agent.epsilon:.2f} buf={len(agent.buffer)} t={time.time() - started:.0f}s", flush=True)

    out = {
        "run": run_name, "args": vars(args), "state_dim": STATE_DIM, "task_sizes": splits.sizes(),
        "env_steps": agent.env_steps, "updates": agent.updates, "train_seconds": round(time.time() - started, 1),
        "best_validation_return": round(float(best), 3), "checkpoint": str(checkpoint.relative_to(ROOT)),
        "action_distribution_train": {ACTION_NAMES[i]: int(c) for i, c in enumerate(action_counts)},
        "memo": store.stats(), "episodes": episodes, "validation": validations,
    }
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    (LOG_DIR / f"train_{run_name}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[{run_name}] xong: {agent.env_steps} transition, best val return {best:.2f}, checkpoint {checkpoint.name}")
    return out


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="dqn")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--episodes", type=int, default=4000)
    ap.add_argument("--eval-every", type=int, default=200)
    ap.add_argument("--max-steps", type=int, default=8)
    ap.add_argument("--reward", choices=list(REWARD_VARIANTS), default="full")
    ap.add_argument("--reason-prob", type=float, default=0.5, help="xác suất người dùng nói lý do từ chối")
    ap.add_argument("--no-locking", action="store_true", help="ablation: không khoá thành phần đã duyệt")
    # ----- DQN -----
    ap.add_argument("--gamma", type=float, default=0.95)
    ap.add_argument("--lr", type=float, default=5e-4)
    ap.add_argument("--batch-size", type=int, default=64)
    ap.add_argument("--buffer", type=int, default=50_000)
    ap.add_argument("--learning-starts", type=int, default=500)
    ap.add_argument("--target-sync", type=int, default=500)
    ap.add_argument("--eps-end", type=float, default=0.05)
    ap.add_argument("--eps-decay-steps", type=int, default=12_000)
    ap.add_argument("--hidden", type=int, nargs="+", default=[128, 64])
    ap.add_argument("--loss", choices=["mse", "huber"], default="mse")
    # ----- dữ liệu -----
    ap.add_argument("--data-seed", type=int, default=20261005)
    ap.add_argument("--train-users", type=int, default=16, help="số người dùng mỗi archetype (train)")
    ap.add_argument("--val-users", type=int, default=4)
    ap.add_argument("--test-users", type=int, default=8)
    ap.add_argument("--requests-per-user", type=int, default=3)
    return ap


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    train(build_parser().parse_args())

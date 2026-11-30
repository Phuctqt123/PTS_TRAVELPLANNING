"""Vẽ learning curves từ log huấn luyện (trung bình ± độ lệch chuẩn qua các seed).

  Figure A: Episode            -> tổng thưởng mỗi episode khi huấn luyện (trung bình trượt)
  Figure B: Training episodes  -> tỉ lệ chấp nhận trên validation (chính sách cố định, ε = 0)
  Figure C: Training episodes  -> số bước sửa trung bình trên validation

Script chỉ cần ``numpy`` + ``matplotlib`` (không import hệ thống), nên chạy được bằng bất kỳ Python nào có matplotlib:
    python eval/rl_plots.py --names dqn bandit
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

LOG_DIR = Path(__file__).resolve().parent / "results" / "rl"
COLORS = {"dqn": "#2563eb", "bandit": "#ea580c"}


def load_runs(name: str) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(LOG_DIR.glob(f"train_{name}_seed*.json"))]


def moving_average(values: np.ndarray, window: int) -> np.ndarray:
    if len(values) < window:
        return values
    kernel = np.ones(window) / window
    return np.convolve(values, kernel, mode="valid")


def band(ax, x, rows: np.ndarray, color: str, label: str) -> None:
    centre, spread = rows.mean(axis=0), rows.std(axis=0)
    ax.plot(x, centre, color=color, label=f"{label} (n={rows.shape[0]} seed)", linewidth=2)
    ax.fill_between(x, centre - spread, centre + spread, color=color, alpha=0.18, linewidth=0)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--names", nargs="+", default=["dqn", "bandit"])
    ap.add_argument("--window", type=int, default=100)
    ap.add_argument("--out", default=str(LOG_DIR / "learning_curves.png"))
    args = ap.parse_args()

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 3, figsize=(17, 4.6))
    summary: dict = {}
    for name in args.names:
        runs = load_runs(name)
        if not runs:
            print(f"(bỏ qua {name}: không có log)")
            continue
        color = COLORS.get(name, None) or "#475569"
        n_episodes = min(len(r["episodes"]) for r in runs)
        returns = np.asarray([[e["return"] for e in r["episodes"][:n_episodes]] for r in runs], dtype=float)
        smooth = np.asarray([moving_average(row, args.window) for row in returns])
        band(axes[0], np.arange(smooth.shape[1]) + args.window, smooth, color, name)

        n_val = min(len(r["validation"]) for r in runs)
        episodes = [v["episode"] for v in runs[0]["validation"][:n_val]]
        acceptance = np.asarray([[v["acceptance"] for v in r["validation"][:n_val]] for r in runs], dtype=float)
        steps = np.asarray([[v["steps"] for v in r["validation"][:n_val]] for r in runs], dtype=float)
        band(axes[1], episodes, acceptance, color, name)
        band(axes[2], episodes, steps, color, name)
        summary[name] = {
            "seeds": len(runs),
            "train_return_first_window": round(float(smooth[:, 0].mean()), 2),
            "train_return_last_window": round(float(smooth[:, -1].mean()), 2),
            "val_acceptance_first": round(float(acceptance[:, 0].mean()), 3),
            "val_acceptance_last": round(float(acceptance[:, -1].mean()), 3),
            "val_acceptance_best": round(float(acceptance.mean(axis=0).max()), 3),
            "val_steps_first": round(float(steps[:, 0].mean()), 2),
            "val_steps_last": round(float(steps[:, -1].mean()), 2),
        }

    axes[0].set_title(f"A. Tổng thưởng khi huấn luyện (trung bình trượt {args.window} episode)")
    axes[0].set_xlabel("Episode"); axes[0].set_ylabel("Tổng thưởng mỗi episode")
    axes[1].set_title("B. Tỉ lệ chấp nhận trên validation (ε = 0)")
    axes[1].set_xlabel("Số episode đã huấn luyện"); axes[1].set_ylabel("Tỉ lệ chấp nhận"); axes[1].set_ylim(0, 1)
    axes[2].set_title("C. Số bước sửa trung bình trên validation (ε = 0)")
    axes[2].set_xlabel("Số episode đã huấn luyện"); axes[2].set_ylabel("Số bước mỗi episode")
    for ax in axes:
        ax.grid(alpha=0.25); ax.legend(frameon=False)
    fig.tight_layout()
    fig.savefig(args.out, dpi=150)
    Path(args.out).with_suffix(".json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Saved -> {args.out}")


if __name__ == "__main__":
    main()

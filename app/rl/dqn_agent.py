from __future__ import annotations

"""DQN cho chính sách sửa kế hoạch.

    State vector -> MLP nhỏ -> Q_θ(s, a₀) … Q_θ(s, a₁₂) -> (mask) -> argmax -> hành động sửa

Mục tiêu và hàm mất mát (slide 3.5), với d_t = 1 cho trạng thái kết thúc THỰC SỰ:

    y_t  = r_t + γ (1 − d_t) · max_{a′ ∈ A_valid(s_{t+1})} Q_θ⁻(s_{t+1}, a′)
    L(θ) = E_D[(y_t − Q_θ(s_t, a_t))²]

- Online network θ được cập nhật bằng Adam; target network θ⁻ được chép từ θ định kỳ.
- Khi huấn luyện dùng ε-greedy trên các hành động HỢP LỆ; khi khai thác chọn hành động hợp lệ có Q lớn nhất.
- γ = 0 biến agent thành contextual bandit (chỉ tối ưu thưởng tức thời) — dùng làm baseline B4.

Mạng nhỏ (2 lớp ẩn) nên được viết thẳng bằng NumPy: không cần GPU, không thêm phụ thuộc, và các đạo hàm
đúng như công thức trong tài liệu CONG-THUC-HOC-DQN.md.
"""

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from app.rl.replay_buffer import ReplayBuffer


@dataclass
class DQNConfig:
    state_dim: int
    n_actions: int
    hidden: tuple[int, ...] = (128, 64)
    learning_rate: float = 5e-4
    gamma: float = 0.95
    batch_size: int = 64
    buffer_capacity: int = 50_000
    learning_starts: int = 500          # số transition tối thiểu trước khi bắt đầu cập nhật
    train_every: int = 1                # cập nhật sau mỗi bấy nhiêu bước môi trường
    target_sync_every: int = 500        # chu kỳ chép θ -> θ⁻ (tính theo số lần cập nhật)
    eps_start: float = 1.0
    eps_end: float = 0.05
    eps_decay_steps: int = 12_000       # ε giảm tuyến tính theo số bước môi trường
    reward_scale: float = 0.05          # co thưởng (±100 -> ±5) để gradient ổn định
    loss: str = "mse"                   # "mse" (theo slide) hoặc "huber"
    grad_clip: float = 10.0
    seed: int = 0


class QNetwork:
    """MLP: các lớp ẩn ReLU, lớp ra tuyến tính cho n_actions giá trị Q."""

    def __init__(self, sizes: list[int], rng: np.random.Generator) -> None:
        self.weights = [rng.normal(0.0, np.sqrt(2.0 / sizes[i]), size=(sizes[i], sizes[i + 1])).astype(np.float32)
                        for i in range(len(sizes) - 1)]
        self.biases = [np.zeros(sizes[i + 1], dtype=np.float32) for i in range(len(sizes) - 1)]

    def forward(self, x: np.ndarray) -> tuple[np.ndarray, list[np.ndarray]]:
        activations = [x]
        h = x
        last = len(self.weights) - 1
        for i, (w, b) in enumerate(zip(self.weights, self.biases)):
            h = h @ w + b
            if i < last:
                h = np.maximum(h, 0.0)
            activations.append(h)
        return h, activations

    def predict(self, x: np.ndarray) -> np.ndarray:
        return self.forward(x)[0]

    def backward(self, activations: list[np.ndarray], grad_out: np.ndarray) -> tuple[list[np.ndarray], list[np.ndarray]]:
        grads_w: list[np.ndarray] = [np.empty(0)] * len(self.weights)
        grads_b: list[np.ndarray] = [np.empty(0)] * len(self.weights)
        grad = grad_out
        for i in reversed(range(len(self.weights))):
            grads_w[i] = activations[i].T @ grad
            grads_b[i] = grad.sum(axis=0)
            if i > 0:
                grad = (grad @ self.weights[i].T) * (activations[i] > 0)   # đạo hàm ReLU: chỉ nơ-ron đang bật
        return grads_w, grads_b

    def copy_from(self, other: "QNetwork") -> None:
        self.weights = [w.copy() for w in other.weights]
        self.biases = [b.copy() for b in other.biases]


class Adam:
    def __init__(self, params: list[np.ndarray], lr: float, beta1: float = 0.9, beta2: float = 0.999, eps: float = 1e-8) -> None:
        self.lr, self.beta1, self.beta2, self.eps = lr, beta1, beta2, eps
        self.m = [np.zeros_like(p) for p in params]
        self.v = [np.zeros_like(p) for p in params]
        self.t = 0

    def step(self, params: list[np.ndarray], grads: list[np.ndarray]) -> None:
        self.t += 1
        correction = self.lr * np.sqrt(1.0 - self.beta2 ** self.t) / (1.0 - self.beta1 ** self.t)
        for i, (p, g) in enumerate(zip(params, grads)):
            self.m[i] = self.beta1 * self.m[i] + (1.0 - self.beta1) * g
            self.v[i] = self.beta2 * self.v[i] + (1.0 - self.beta2) * (g * g)
            p -= (correction * self.m[i] / (np.sqrt(self.v[i]) + self.eps)).astype(p.dtype)


class DQNAgent:
    def __init__(self, config: DQNConfig) -> None:
        self.config = config
        self._rng = np.random.default_rng(config.seed)
        sizes = [config.state_dim, *config.hidden, config.n_actions]
        self.online = QNetwork(sizes, self._rng)
        self.target = QNetwork(sizes, self._rng)
        self.target.copy_from(self.online)
        self.optimizer = Adam(self.online.weights + self.online.biases, config.learning_rate)
        self.buffer = ReplayBuffer(config.buffer_capacity, config.state_dim, config.n_actions, seed=config.seed + 1)
        self.env_steps = 0
        self.updates = 0

    # ------------------------------------------------------------------
    @property
    def epsilon(self) -> float:
        c = self.config
        frac = min(1.0, self.env_steps / max(c.eps_decay_steps, 1))
        return float(c.eps_start + frac * (c.eps_end - c.eps_start))

    def q_values(self, state: np.ndarray) -> np.ndarray:
        """Q_θ(s, ·) theo đơn vị thưởng gốc (đã bỏ co thưởng)."""
        return self.online.predict(np.asarray(state, dtype=np.float32)[None, :])[0] / self.config.reward_scale

    def act(self, state: np.ndarray, mask: np.ndarray, greedy: bool = False) -> int:
        """ε-greedy trên các hành động hợp lệ (greedy=True: ε = 0, dùng cho validation / inference)."""
        valid = np.flatnonzero(mask)
        if not greedy and self._rng.random() < self.epsilon:
            return int(self._rng.choice(valid))
        q = self.online.predict(np.asarray(state, dtype=np.float32)[None, :])[0]
        return int(valid[int(np.argmax(q[valid]))])

    # ------------------------------------------------------------------
    def observe(self, state, action: int, reward: float, next_state, terminated: bool, next_mask) -> float | None:
        """Lưu transition vào replay buffer và (nếu đủ dữ liệu) cập nhật mạng. Trả loss của lần cập nhật."""
        self.buffer.add(state, action, reward * self.config.reward_scale, next_state, terminated, next_mask)
        self.env_steps += 1
        c = self.config
        if len(self.buffer) < max(c.learning_starts, c.batch_size) or self.env_steps % c.train_every:
            return None
        return self.update()

    def update(self) -> float:
        c = self.config
        batch = self.buffer.sample(c.batch_size)
        # ----- Mục tiêu TD: bản sao θ⁻, chỉ lấy max trên hành động HỢP LỆ của s_{t+1} -----
        next_q = self.target.predict(batch["next_states"])
        next_q = np.where(batch["next_masks"], next_q, -np.inf)
        best_next = next_q.max(axis=1)
        best_next = np.where(np.isfinite(best_next), best_next, 0.0)
        targets = batch["rewards"] + c.gamma * (1.0 - batch["dones"]) * best_next
        # ----- Dự đoán của mạng đang học cho đúng hành động đã chọn -----
        q_all, activations = self.online.forward(batch["states"])
        rows = np.arange(c.batch_size)
        td_error = q_all[rows, batch["actions"]] - targets
        if c.loss == "huber":
            loss = float(np.mean(np.where(np.abs(td_error) <= 1.0, 0.5 * td_error ** 2, np.abs(td_error) - 0.5)))
            dq = np.clip(td_error, -1.0, 1.0)
        else:
            loss = float(np.mean(td_error ** 2))
            dq = 2.0 * td_error
        grad_out = np.zeros_like(q_all)
        grad_out[rows, batch["actions"]] = dq / c.batch_size
        grads_w, grads_b = self.online.backward(activations, grad_out.astype(np.float32))
        grads = grads_w + grads_b
        norm = float(np.sqrt(sum(float(np.sum(g * g)) for g in grads)))
        if c.grad_clip and norm > c.grad_clip:
            grads = [g * (c.grad_clip / norm) for g in grads]
        self.optimizer.step(self.online.weights + self.online.biases, grads)
        self.updates += 1
        if self.updates % c.target_sync_every == 0:
            self.target.copy_from(self.online)      # đồng bộ θ⁻ <- θ định kỳ
        return loss

    # ------------------------------------------------------------------
    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        arrays = {f"w{i}": w for i, w in enumerate(self.online.weights)}
        arrays.update({f"b{i}": b for i, b in enumerate(self.online.biases)})
        np.savez(path, config=json.dumps(asdict(self.config)), **arrays)

    @classmethod
    def load(cls, path: str | Path) -> "DQNAgent":
        data = np.load(Path(path), allow_pickle=False)
        raw = json.loads(str(data["config"]))
        raw["hidden"] = tuple(raw["hidden"])
        agent = cls(DQNConfig(**raw))
        n_layers = len(agent.online.weights)
        agent.online.weights = [data[f"w{i}"].astype(np.float32) for i in range(n_layers)]
        agent.online.biases = [data[f"b{i}"].astype(np.float32) for i in range(n_layers)]
        agent.target.copy_from(agent.online)
        return agent

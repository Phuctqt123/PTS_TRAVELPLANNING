from __future__ import annotations

"""Replay buffer vòng tròn: lưu transition (s_t, a_t, r_t, s_{t+1}, d_t, valid_actions(s_{t+1})) và rút mini-batch."""

import numpy as np


class ReplayBuffer:
    def __init__(self, capacity: int, state_dim: int, n_actions: int, seed: int = 0) -> None:
        self.capacity = int(capacity)
        self.states = np.zeros((capacity, state_dim), dtype=np.float32)
        self.next_states = np.zeros((capacity, state_dim), dtype=np.float32)
        self.actions = np.zeros(capacity, dtype=np.int64)
        self.rewards = np.zeros(capacity, dtype=np.float32)
        self.dones = np.zeros(capacity, dtype=np.float32)          # d_t = 1 chỉ khi kết thúc THỰC SỰ (terminated)
        self.next_masks = np.zeros((capacity, n_actions), dtype=bool)
        self._rng = np.random.default_rng(seed)
        self._cursor = 0
        self.size = 0

    def add(self, state, action: int, reward: float, next_state, done: bool, next_mask) -> None:
        i = self._cursor
        self.states[i] = state
        self.actions[i] = action
        self.rewards[i] = reward
        self.next_states[i] = next_state
        self.dones[i] = float(done)
        self.next_masks[i] = next_mask
        self._cursor = (i + 1) % self.capacity
        self.size = min(self.size + 1, self.capacity)

    def sample(self, batch_size: int) -> dict[str, np.ndarray]:
        idx = self._rng.integers(0, self.size, size=batch_size)
        return {
            "states": self.states[idx], "actions": self.actions[idx], "rewards": self.rewards[idx],
            "next_states": self.next_states[idx], "dones": self.dones[idx], "next_masks": self.next_masks[idx],
        }

    def __len__(self) -> int:
        return self.size

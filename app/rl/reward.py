from __future__ import annotations

"""Hàm thưởng r_t = λ_h R_hard + λ_p R_pref + λ_a R_appr + λ_d R_dist + λ_b R_budget − λ_v P_viol − λ_s P_step.

Bảng điểm theo slide 3.4. Nguyên tắc để tránh "reward hacking":
- Chỉ thưởng / phạt cho thứ MỚI THAY ĐỔI so với bước trước (thành phần mới được duyệt, vi phạm mới phát sinh,
  quãng đường mới giảm…). Trạng thái tốt sẵn có không được trả thưởng lặp lại mỗi bước, nên agent không thể
  "đứng yên ăn điểm".
- +100 chỉ trao khi người dùng CHẤP NHẬN kế hoạch ở hành động SUBMIT; nộp kế hoạch còn bị từ chối / vi phạm thì
  bị phạt.

``RewardConfig`` có các cờ bật / tắt từng nhóm thành phần để làm reward ablation
(terminal-only → + hard → + preference → + step penalty → full).
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class RewardConfig:
    # ----- thưởng -----
    accepted: float = 100.0           # kế hoạch cuối được chấp nhận
    hard_all: float = 20.0            # thoả toàn bộ ràng buộc cứng
    wpr_up: float = 10.0              # WPR tăng đáng kể
    new_approved: float = 5.0         # mỗi thành phần mới được duyệt
    distance_down: float = 5.0        # quãng đường giảm
    cost_down: float = 5.0            # giảm chi phí, không giảm sở thích
    keep_approved: float = 3.0        # giữ nguyên phần đã duyệt
    # ----- phạt -----
    hard_violation: float = -30.0     # mỗi ràng buộc cứng bị vi phạm
    budget_violation: float = -30.0   # vi phạm ngân sách
    rejected: float = -10.0           # mỗi thành phần (mới đề xuất) bị từ chối
    broke_approved: float = -10.0     # mỗi phần đã duyệt bị phá
    distance_up: float = -5.0         # lộ trình dài hơn
    wpr_down: float = -5.0            # WPR giảm
    unnecessary: float = -2.0         # sửa không cần thiết (không đổi được kế hoạch)
    step: float = -1.0                # mỗi bước tương tác
    # ----- ngưỡng "đáng kể" -----
    wpr_delta: float = 0.02
    distance_rel_delta: float = 0.05
    cost_rel_delta: float = 0.03
    # ----- cờ cho reward ablation -----
    use_hard: bool = True
    use_preference: bool = True
    use_step: bool = True
    use_efficiency: bool = True
    name: str = "full"


REWARD_VARIANTS: dict[str, RewardConfig] = {
    "terminal_only": RewardConfig(use_hard=False, use_preference=False, use_step=False, use_efficiency=False, name="terminal_only"),
    "plus_hard": RewardConfig(use_preference=False, use_step=False, use_efficiency=False, name="plus_hard"),
    "plus_preference": RewardConfig(use_step=False, use_efficiency=False, name="plus_preference"),
    "plus_step": RewardConfig(use_efficiency=False, name="plus_step"),
    "full": RewardConfig(),
}


@dataclass
class PlanSnapshot:
    """Những đại lượng của một kế hoạch cần để tính thưởng."""

    wpr: float
    distance_km: float
    cost: float
    hard: dict[str, bool]
    approved: dict[str, bool]
    item_ids: dict[str, tuple[int, ...]] = field(default_factory=dict)

    @property
    def hard_ok(self) -> bool:
        return all(self.hard.values())


def step_reward(
    cfg: RewardConfig, prev: PlanSnapshot, new: PlanSnapshot, plan_changed: bool
) -> tuple[float, dict[str, float]]:
    """Thưởng cho một bước SỬA (hoặc KEEP): so kế hoạch mới với kế hoạch trước."""
    parts: dict[str, float] = {}

    if cfg.use_hard:
        new_violations = [k for k, ok in new.hard.items() if not ok and prev.hard.get(k, True)]
        for key in new_violations:
            name = "budget_violation" if key == "budget" else "hard_violation"
            parts[name] = parts.get(name, 0.0) + (cfg.budget_violation if key == "budget" else cfg.hard_violation)
        if new.hard_ok and not prev.hard_ok:
            parts["hard_all"] = cfg.hard_all

    delta_wpr = new.wpr - prev.wpr
    if cfg.use_preference:
        if delta_wpr >= cfg.wpr_delta:
            parts["wpr_up"] = cfg.wpr_up
        elif delta_wpr <= -cfg.wpr_delta:
            parts["wpr_down"] = cfg.wpr_down
        newly = [c for c, ok in new.approved.items() if ok and not prev.approved.get(c, True)]
        broke = [c for c, ok in new.approved.items() if not ok and prev.approved.get(c, True)]
        # Thành phần vừa được đề xuất lại (đổi nội dung) mà người dùng vẫn từ chối.
        re_rejected = [
            c for c, ok in new.approved.items()
            if not ok and not prev.approved.get(c, True) and new.item_ids.get(c) != prev.item_ids.get(c)
        ]
        if newly:
            parts["new_approved"] = cfg.new_approved * len(newly)
        if broke:
            parts["broke_approved"] = cfg.broke_approved * len(broke)
        if re_rejected:
            parts["rejected"] = cfg.rejected * len(re_rejected)
        if plan_changed and not broke and any(prev.approved.values()):
            parts["keep_approved"] = cfg.keep_approved

    if cfg.use_efficiency:
        if prev.distance_km > 0:
            rel = (new.distance_km - prev.distance_km) / prev.distance_km
            if rel <= -cfg.distance_rel_delta:
                parts["distance_down"] = cfg.distance_down
            elif rel >= cfg.distance_rel_delta:
                parts["distance_up"] = cfg.distance_up
        if prev.cost > 0 and (new.cost - prev.cost) / prev.cost <= -cfg.cost_rel_delta and delta_wpr > -cfg.wpr_delta:
            parts["cost_down"] = cfg.cost_down
        if not plan_changed:
            parts["unnecessary"] = cfg.unnecessary

    if cfg.use_step:
        parts["step"] = cfg.step
    return float(sum(parts.values())), parts


def submit_reward(cfg: RewardConfig, plan: PlanSnapshot, accepted: bool) -> tuple[float, dict[str, float]]:
    """Thưởng khi SUBMIT: +100 nếu được chấp nhận; nộp kế hoạch còn lỗi thì bị phạt theo từng lỗi."""
    parts: dict[str, float] = {}
    if accepted:
        parts["accepted"] = cfg.accepted
        if cfg.use_hard and plan.hard_ok:
            parts["hard_all"] = cfg.hard_all
    else:
        if cfg.use_preference:
            rejected = [c for c, ok in plan.approved.items() if not ok]
            if rejected:
                parts["rejected"] = cfg.rejected * len(rejected)
        if cfg.use_hard:
            for key, ok in plan.hard.items():
                if not ok:
                    name = "budget_violation" if key == "budget" else "hard_violation"
                    parts[name] = parts.get(name, 0.0) + (cfg.budget_violation if key == "budget" else cfg.hard_violation)
    if cfg.use_step:
        parts["step"] = cfg.step
    return float(sum(parts.values())), parts

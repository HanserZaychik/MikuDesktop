"""Schedule occasional gestures independently of system-wide mouse or keyboard use."""
from __future__ import annotations

import math
import random


AUTONOMY_PACE_PROFILES: dict[str, dict[str, float | bool]] = {
    "lively": {"enabled": True, "interval_scale": 0.55, "chance_scale": 1.25},
    "balanced": {"enabled": True, "interval_scale": 1.0, "chance_scale": 1.0},
    "calm": {"enabled": True, "interval_scale": 2.2, "chance_scale": 0.72},
    "still": {"enabled": False, "interval_scale": 1.0, "chance_scale": 0.0},
}


def normalize_autonomy_pace(raw: object) -> str:
    """将动作活跃度档位归一化为合法键名，非法值回落 balanced。"""
    if isinstance(raw, str):
        key = raw.strip().lower()
        if key in AUTONOMY_PACE_PROFILES:
            return key
    return "balanced"


def autonomy_pace_profile(pace: object) -> dict[str, float | bool]:
    """返回指定动作活跃度档位的节律缩放参数副本。"""
    return dict(AUTONOMY_PACE_PROFILES[normalize_autonomy_pace(pace)])


class IdleGestureSchedule:
    FIRST_AFTER = 75
    RETRY_RANGE = (60, 95)
    CHANCE = .50
    COOLDOWN = 150
    READY_WINDOW = 30
    MAX_TICK_GAP = 120

    def __init__(self, now, rng=None):
        self.rng = random.Random() if rng is None else rng
        self._pace = "balanced"
        self._last_tick = now
        self._cooldown_until = now
        self._next_check = now + self._effective_first_after()

    @property
    def pace(self) -> str:
        return self._pace

    def _profile(self) -> dict[str, float | bool]:
        return AUTONOMY_PACE_PROFILES[self._pace]

    def _effective_first_after(self) -> float:
        if self._pace == "balanced":
            return self.FIRST_AFTER
        return self.FIRST_AFTER * float(self._profile()["interval_scale"])

    def _effective_retry_range(self) -> tuple[float, float]:
        if self._pace == "balanced":
            return self.RETRY_RANGE
        scale = float(self._profile()["interval_scale"])
        lo, hi = self.RETRY_RANGE
        return (lo * scale, hi * scale)

    def _effective_cooldown(self) -> float:
        if self._pace == "balanced":
            return self.COOLDOWN
        return self.COOLDOWN * float(self._profile()["interval_scale"])

    def _effective_chance(self) -> float:
        if self._pace == "balanced":
            return self.CHANCE
        prof = self._profile()
        if not prof["enabled"]:
            return 0.0
        scaled = self.CHANCE * float(prof["chance_scale"])
        return max(0.05, min(0.95, scaled))

    def set_pace(self, pace: str, now: float | None = None) -> str:
        """平滑切换动作活跃度档位；同档 O(1) 幂等，切档时不触发连发或爆发。"""
        normalized = normalize_autonomy_pace(pace)
        if normalized == self._pace:
            return self._pace
        prev_prof = AUTONOMY_PACE_PROFILES[self._pace]
        self._pace = normalized
        ref = self._last_tick if now is None else now
        if now is not None:
            if now < self._last_tick:
                self._cooldown_until = now + max(0.0, self._cooldown_until - self._last_tick)
            self._last_tick = now

        new_prof = AUTONOMY_PACE_PROFILES[normalized]
        if not new_prof["enabled"]:
            return self._pace

        first_after = self._effective_first_after()
        _, retry_hi = self._effective_retry_range()
        eff_cooldown = self._effective_cooldown()
        if self._cooldown_until > ref:
            self._cooldown_until = min(self._cooldown_until, ref + eff_cooldown)

        if not prev_prof["enabled"]:
            # 从 still 切回活跃档位：至少重新等待一个完整起始静默期，绝不立刻爆发。
            self._next_check = max(ref + first_after, self._cooldown_until)
            return self._pace

        remaining = self._next_check - ref
        if not math.isfinite(remaining) or remaining <= 0.0:
            next_delay = first_after
        else:
            prev_scale = float(prev_prof["interval_scale"])
            new_scale = float(new_prof["interval_scale"])
            scaled = remaining * (new_scale / prev_scale) if prev_scale > 0.0 else first_after
            min_guard = min(first_after, max(10.0, first_after * 0.25))
            max_horizon = max(first_after, retry_hi, eff_cooldown)
            next_delay = max(min_guard, min(max_horizon, scaled))
        self._next_check = max(ref + next_delay, self._cooldown_until)
        return self._pace

    def interact(self, now):
        """Call on a direct interaction with Miku, independent of system-wide input."""
        self._next_check = max(now + self._effective_first_after(), self._cooldown_until)

    def started(self, now):
        """Begin the cooldown only when the pet actually accepts the action."""
        self._cooldown_until = now + self._effective_cooldown()
        self._next_check = self._cooldown_until

    def due(self, now, *, available, ready=True):
        """Poll from the controller tick. An ordinary gesture can briefly delay a draw."""
        if not self._profile()["enabled"]:
            self._last_tick = now
            return False
        elapsed = now - self._last_tick
        if elapsed < 0:
            # A clock reset must not put a deadline in the distant future.
            self._cooldown_until = now + max(0., self._cooldown_until - self._last_tick)
        self._last_tick = now
        if not available or not 0 <= elapsed <= self.MAX_TICK_GAP:
            self.interact(now)
            return False
        if now < self._next_check:
            return False
        within_window = now < self._next_check + self.READY_WINDOW
        if not ready and within_window:
            return False
        # Consume this opportunity, even if a long performance occupied the
        # whole window or a draw misses. Never roll again on the next frame.
        self._next_check = now + self.rng.uniform(*self._effective_retry_range())
        return within_window and ready and self.rng.random() < self._effective_chance()

"""自主边缘随机互动（坐任务栏、顶边荡秋千、侧边探头）与自动回位调度。"""
from collections import deque
from dataclasses import dataclass
import math

from PySide6.QtCore import QPoint, QPointF

from idle_events import IdleGestureSchedule
import screen_edge


def _smoothstep(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _smoothstep_derivative(t):
    t = max(0.0, min(1.0, t))
    return 6.0 * t * (1.0 - t)


@dataclass
class EdgeGlide:
    """桌宠在桌面站立位与边缘互动位之间的平滑滑行过渡。"""

    mode: str  # "approach" 或 "return"
    edge_kind: str  # "sit" | "swing" | "left" | "right"
    screen_name: str
    origin: QPoint
    target: QPoint
    since: float
    duration: float
    return_pos: QPoint | None = None
    stay_seconds: float | None = None

    def progress(self, now):
        if self.duration <= 1e-6:
            return 1.0
        return max(0.0, min(1.0, (now - self.since) / self.duration))

    def finished(self, now):
        return self.progress(now) >= 1.0

    def at(self, now):
        mix = _smoothstep(self.progress(now))
        x = round(self.origin.x() + (self.target.x() - self.origin.x()) * mix)
        y = round(self.origin.y() + (self.target.y() - self.origin.y()) * mix)
        return QPoint(x, y)

    def velocity(self, now):
        if self.duration <= 1e-6:
            return QPointF()
        slope = _smoothstep_derivative(self.progress(now)) / self.duration
        vx = max(-240.0, min(240.0, (self.target.x() - self.origin.x()) * slope))
        vy = max(-240.0, min(240.0, (self.target.y() - self.origin.y()) * slope))
        return QPointF(vx, vy)


def glide_duration(origin, target, *, minimum=0.55, maximum=1.05, speed=520.0):
    distance = math.hypot(target.x() - origin.x(), target.y() - origin.y())
    if distance < 2.0:
        return 0.25
    return max(minimum, min(maximum, distance / speed))


def safe_return_position(area, home, width, height, *, edge_kind=None):
    """计算自动回位到桌面的安全站立位；从侧边回位时向屏内多缩进一段，避免再次紧贴边沿。"""
    margin = min(48, max(0, (area.width() - width) // 4)) if edge_kind in ("left", "right") else 0
    left_bound = area.left() + margin
    right_bound = max(left_bound, area.right() - width + 1 - margin)
    top_bound = area.top()
    bottom_bound = max(top_bound, area.bottom() - height + 1)

    base = home if home is not None else QPoint(right_bound, bottom_bound)
    x = max(left_bound, min(base.x(), right_bound))
    y = max(top_bound, min(base.y(), bottom_bound))
    return QPoint(int(x), int(y))


class EdgeAutonomySchedule(IdleGestureSchedule):
    """低频、克制的自主边缘随机互动调度器（优先坐任务栏与顶边荡秋千）。"""

    FIRST_AFTER = 95
    RETRY_RANGE = (75, 130)
    CHANCE = 0.45
    COOLDOWN = 180

    BASE_WEIGHTS = {
        "sit": 4,
        "swing": 4,
        "left": 1,
        "right": 1,
    }

    def __init__(self, now, rng=None):
        super().__init__(now, rng=rng)
        self.recent = deque(maxlen=1)

    @staticmethod
    def _family(kind):
        return "peek" if kind in ("left", "right") else kind

    def remember(self, kind):
        if kind in self.BASE_WEIGHTS:
            self.recent.append(self._family(kind))

    def choose_kind(self, candidates):
        if not candidates:
            return None
        fresh = [k for k in candidates if self._family(k) not in self.recent]
        pool = fresh or list(candidates)
        weights = [self.BASE_WEIGHTS.get(k, 1) for k in pool]
        return self.rng.choices(pool, weights=weights, k=1)[0]

    def stay_duration(self, kind, *, auto):
        """决定边缘互动停留多久后自动回位。

        - 侧边探头（left/right）：无论自动还是手动放入，均自动回位，避免躲进侧边后总是不出来；
        - 坐任务栏（sit）与荡秋千（swing）：仅自动前往时定时回位，尊重用户手动摆放。
        """
        if kind in ("left", "right"):
            return self.rng.uniform(20.0, 35.0) if auto else self.rng.uniform(35.0, 55.0)
        if not auto:
            return None
        if kind == "sit":
            return self.rng.uniform(45.0, 80.0)
        if kind == "swing":
            return self.rng.uniform(35.0, 65.0)
        return None


def _pick_swing_target(screen, screens, current_pos, width, height, bar, rng):
    geo = screen.geometry()
    available = getattr(screen, "availableGeometry", screen.geometry)()
    area = screen_edge.swing_area(geo, available, bar)
    if area.width() < width or area.height() < height:
        return None
    inset = min(max(48, width // 4), max(0, (area.width() - width) // 4))
    min_x = area.left() + inset
    max_x = max(min_x, area.right() - width + 1 - inset)
    near_x = max(min_x, min(current_pos.x() + rng.randint(-140, 140), max_x))
    candidates = [near_x]
    span = max_x - min_x
    if span > 0:
        for frac in (0.5, 0.25, 0.75, 0.15, 0.85):
            candidates.append(min_x + round(span * frac))
    for left in candidates:
        center_x = left + width // 2
        if screen_edge.exposed_top(screen, screens, center_x):
            return screen_edge.dock_target("swing", geo, available, QPoint(left, area.top()), width, bar)
    return None


def _pick_sit_target(screen, current_pos, width, bar, rng):
    geo = screen.geometry()
    available = getattr(screen, "availableGeometry", screen.geometry)()
    if bar.isEmpty() or bar.bottom() < geo.bottom() - 2:
        return None
    inset = min(32, max(0, (available.width() - width) // 6))
    min_x = available.left() + inset
    max_x = max(min_x, available.right() - width + 1 - inset)
    x = max(min_x, min(current_pos.x() + rng.randint(-120, 120), max_x))
    return screen_edge.dock_target("sit", geo, available, QPoint(x, current_pos.y()), width, bar)


def _pick_peek_target(screen, screens, current_pos, width, height, bar, side=None):
    geo = screen.geometry()
    available = getattr(screen, "availableGeometry", screen.geometry)()
    center_y = max(available.top() + height // 2, min(current_pos.y() + height // 2, available.bottom() - height // 2))
    sides = (side,) if side in ("left", "right") else (
        ("left", "right") if (current_pos.x() + width / 2 - geo.left()) <= (geo.right() - (current_pos.x() + width / 2))
        else ("right", "left")
    )
    for choice in sides:
        if screen_edge.exposed_side(screen, screens, choice, center_y):
            return choice, screen_edge.dock_target(choice, geo, available, current_pos, width, bar)
    return None, None


def plan_auto_edge(screen, screens, current_pos, width, height, bar, schedule, *, preferred_kind=None):
    """为桌宠挑选一个当前屏幕可用的自主边缘互动目标，返回 (kind, target_point) 或 None。"""
    if screen is None:
        return None
    rng = schedule.rng
    targets = {}
    sit_target = _pick_sit_target(screen, current_pos, width, bar, rng)
    if sit_target is not None:
        targets["sit"] = sit_target
    swing_target = _pick_swing_target(screen, screens, current_pos, width, height, bar, rng)
    if swing_target is not None:
        targets["swing"] = swing_target
    if preferred_kind in ("left", "right"):
        peek_side, peek_target = _pick_peek_target(screen, screens, current_pos, width, height, bar, side=preferred_kind)
    else:
        peek_side, peek_target = _pick_peek_target(screen, screens, current_pos, width, height, bar)
    if peek_side is not None and peek_target is not None:
        targets[peek_side] = peek_target

    if preferred_kind is not None:
        return (preferred_kind, targets[preferred_kind]) if preferred_kind in targets else None
    chosen = schedule.choose_kind(list(targets))
    if chosen is None:
        return None
    return chosen, targets[chosen]

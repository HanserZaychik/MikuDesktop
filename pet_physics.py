"""桌面交互物理手感模块：拖拽速度采样、柔和抛物线惯性与落地微回弹、多显示器跨屏边界与漫步跨度。"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math

from PySide6.QtCore import QPoint, QPointF, QRect
from PySide6.QtWidgets import QApplication

# 默认回退屏幕矩形（与 desktop_shell.FALLBACK_SCREEN_RECT 对齐，无屏拔插时兜底）
FALLBACK_SCREEN_RECT = QRect(0, 0, 1920, 1080)

# 拖拽松手速度采样与死区/限速参数
DEFAULT_VELOCITY_WINDOW_SEC = 0.085
STALE_RELEASE_SEC = 0.090
MIN_SAMPLE_SPAN_SEC = 0.005
MAX_VX = 420.0
MIN_VY = -240.0
MAX_VY = 320.0
THROW_SPEED_THRESHOLD = 95.0
THROW_VX_THRESHOLD = 85.0
THROW_UP_VY_THRESHOLD = -95.0

# 柔和抛物线与落地微回弹物理参数
THROW_GRAVITY = 1150.0
THROW_DRAG_X = 2.8
MAX_ARC_DURATION = 0.55
BOUNCE_DURATION = 0.22
MAX_DROP_PX = 140.0
WALL_RESTITUTION = 0.25
MIN_BOUNCE_AMP = 3.0
MAX_BOUNCE_AMP = 9.0
_BOUNCE_PEAK_NORM = 0.589176  # max_{u in [0,1]} sin(pi*u) * exp(-1.2*u)

# 多显示器水平接壤容差（像素）
SCREEN_ADJACENCY_GAP_PX = 8


def exceeds_throw_threshold(vx: float, vy: float) -> bool:
    """判断拖拽松手初速度是否超过抛物线死区门限。"""
    return (
        math.hypot(vx, vy) >= THROW_SPEED_THRESHOLD
        or abs(vx) >= THROW_VX_THRESHOLD
        or vy <= THROW_UP_VY_THRESHOLD
    )


class DragVelocityTracker:
    """基于滑动时间窗口的拖拽松手速度采样器。

    - 仅统计最近 ``window_sec``（默认 ~85ms）内的轨迹样本；
    - 若最后一次移动距松手超过 ``stale_sec``（默认 90ms，即用户已停稳），返回 ``(0.0, 0.0)``；
    - 低于死区门限（轻拿轻放）返回 ``(0.0, 0.0)``；
    - 超过门限时严格封顶限速至 ``vx in [-420, 420]``、``vy in [-240, 320]``。
    """

    def __init__(
        self,
        window_sec: float = DEFAULT_VELOCITY_WINDOW_SEC,
        *,
        stale_sec: float = STALE_RELEASE_SEC,
    ):
        self.window_sec = max(0.02, float(window_sec))
        self.stale_sec = max(0.02, float(stale_sec))
        self._samples: deque[tuple[float, float, float]] = deque()

    def reset(self):
        """清空历史轨迹样本。"""
        self._samples.clear()

    def push(self, pos: QPoint | QPointF, now: float):
        """记录一个拖拽位置采样点。"""
        ts = float(now)
        px = float(pos.x())
        py = float(pos.y())
        if self._samples:
            last_t = self._samples[-1][0]
            if ts < last_t:
                # 兼容测试环境重置单调时钟
                self._samples.clear()
            elif ts - last_t < 1e-6:
                self._samples[-1] = (ts, px, py)
                return
        self._samples.append((ts, px, py))
        keep_after = ts - max(self.window_sec * 2.5, 0.25)
        while len(self._samples) > 2 and self._samples[0][0] < keep_after:
            self._samples.popleft()

    def raw_velocity(self, now: float) -> tuple[float, float]:
        """计算滑动窗口内的原始速度（未套死区与限速，但已过滤停稳超期与极短无效跨度）。"""
        if len(self._samples) < 2:
            return (0.0, 0.0)
        ts = float(now)
        last_t = self._samples[-1][0]
        if ts < last_t or (ts - last_t) > self.stale_sec:
            return (0.0, 0.0)

        cutoff = ts - self.window_sec
        recent: list[tuple[float, float, float]] = []
        anchor_before: tuple[float, float, float] | None = None
        for sample in self._samples:
            if sample[0] >= cutoff:
                recent.append(sample)
            else:
                anchor_before = sample

        if len(recent) < 2:
            if (
                len(recent) == 1
                and anchor_before is not None
                and (last_t - anchor_before[0]) <= max(self.window_sec * 1.5, 0.12)
            ):
                recent = [anchor_before, recent[0]]
            else:
                return (0.0, 0.0)

        first_t = recent[0][0]
        span = recent[-1][0] - first_t
        if span < MIN_SAMPLE_SPAN_SEC:
            return (0.0, 0.0)

        weight_sum = 0.0
        vx_sum = 0.0
        vy_sum = 0.0
        for (t0, x0, y0), (t1, x1, y1) in zip(recent, recent[1:]):
            dt = t1 - t0
            if dt <= 1e-6:
                continue
            mid_ratio = ((0.5 * (t0 + t1)) - first_t) / span
            # 越接近松手时刻权重越高；全程匀速时精确还原真实速度
            w = dt * (0.4 + 0.6 * mid_ratio)
            vx_sum += ((x1 - x0) / dt) * w
            vy_sum += ((y1 - y0) / dt) * w
            weight_sum += w
        if weight_sum <= 0.0:
            return (0.0, 0.0)
        return (vx_sum / weight_sum, vy_sum / weight_sum)

    def release_velocity(self, now: float) -> tuple[float, float]:
        """计算松手初速度；停稳超期或未达死区门限时返回 ``(0.0, 0.0)``，否则封顶限速。"""
        vx, vy = self.raw_velocity(now)
        if not exceeds_throw_threshold(vx, vy):
            return (0.0, 0.0)
        return (
            max(-MAX_VX, min(MAX_VX, vx)),
            max(MIN_VY, min(MAX_VY, vy)),
        )

    def recent_displacement(self, now: float) -> float:
        """返回最近滑动窗口内的实际净位移像素，避免极小距离微调误触抛物线。"""
        if len(self._samples) < 2:
            return 0.0
        ts = float(now)
        last_t = self._samples[-1][0]
        if ts < last_t or (ts - last_t) > self.stale_sec:
            return 0.0
        cutoff = ts - self.window_sec
        recent = [s for s in self._samples if s[0] >= cutoff]
        if len(recent) < 2:
            anchor = next((s for s in reversed(self._samples) if s[0] < cutoff), None)
            if len(recent) == 1 and anchor is not None and (last_t - anchor[0]) <= max(self.window_sec * 1.5, 0.12):
                recent = [anchor, recent[0]]
            else:
                return 0.0
        return math.hypot(recent[-1][1] - recent[0][1], recent[-1][2] - recent[0][2])


def _screen_available_rects(screens=None) -> list[QRect]:
    """统一解析 QScreen 列表或 QRect 列表为非空可用工作区 QRect 列表。"""
    if screens is None:
        screens = QApplication.screens() if QApplication.instance() is not None else []
    rects: list[QRect] = []
    for item in screens or ():
        if isinstance(item, QRect):
            rect = QRect(item)
        else:
            avail_fn = getattr(item, "availableGeometry", None)
            if not callable(avail_fn):
                continue
            rect = QRect(avail_fn())
        if not rect.isEmpty() and rect.width() > 0 and rect.height() > 0:
            rects.append(rect)
    if not rects:
        return [QRect(FALLBACK_SCREEN_RECT)]
    return rects


def _clamp_to_single_rect(x: float, y: float, width: int, height: int, rect: QRect) -> tuple[float, float]:
    """将左上角 (x, y) 夹紧在单个屏幕工作区内。"""
    min_x = float(rect.left())
    max_x = float(max(rect.left(), rect.right() - width + 1))
    min_y = float(rect.top())
    max_y = float(max(rect.top(), rect.bottom() - height + 1))
    return (
        max(min_x, min(float(x), max_x)),
        max(min_y, min(float(y), max_y)),
    )


def _nearest_rect(rects: list[QRect], cx: float, cy: float, width: int, height: int) -> QRect:
    """优先选取包含中心点 (cx, cy) 的屏幕，否则选单屏夹紧位移最近的屏幕。"""
    ix = round(cx)
    iy = round(cy)
    for r in rects:
        if r.left() <= ix <= r.right() and r.top() <= iy <= r.bottom():
            return r
    px = cx - width * 0.5
    py = cy - height * 0.5
    best = rects[0]
    best_dist2 = float("inf")
    for r in rects:
        tx, ty = _clamp_to_single_rect(px, py, width, height, r)
        dx = tx - px
        dy = ty - py
        dist2 = dx * dx + dy * dy
        if dist2 < best_dist2:
            best_dist2 = dist2
            best = r
    return best


def _vertical_overlap(a: QRect, b: QRect) -> int:
    return min(a.bottom(), b.bottom()) - max(a.top(), b.top()) + 1


def _are_horizontally_adjacent(
    a: QRect,
    b: QRect,
    *,
    min_vertical_overlap: int,
    gap_px: int = SCREEN_ADJACENCY_GAP_PX,
) -> bool:
    """判断两块屏幕是否水平左右接壤且在接缝处具备足够垂直通道。"""
    if _vertical_overlap(a, b) < max(1, min_vertical_overlap):
        return False
    # 判断 b 在 a 右侧接壤或 b 在 a 左侧接壤（允许 ±gap_px 舍入误差，排除上下同列重叠屏）
    right_gap = b.left() - (a.right() + 1)
    if -gap_px <= right_gap <= gap_px and b.right() > a.right():
        return True
    left_gap = a.left() - (b.right() + 1)
    if -gap_px <= left_gap <= gap_px and b.left() < a.left():
        return True
    return False


def _build_horizontal_chain(
    anchor: QRect,
    rects: list[QRect],
    *,
    min_vertical_overlap: int,
    pet_y_band: tuple[int, int] | None = None,
    min_pet_band_overlap: int = 1,
    min_width: int = 1,
    min_height: int = 1,
) -> list[QRect]:
    """从 anchor 屏出发，向左/右迭代合并所有水平接壤且满足垂直通道条件的屏幕工作区。"""
    chain: list[QRect] = [anchor]
    used_indices = {rects.index(anchor)}

    changed = True
    while changed:
        changed = False
        chain.sort(key=lambda r: (r.left(), r.top()))
        leftmost = chain[0]
        rightmost = chain[-1]
        for idx, cand in enumerate(rects):
            if idx in used_indices:
                continue
            if cand.width() < min_width or cand.height() < min_height:
                continue
            if pet_y_band is not None:
                band_top, band_bottom = pet_y_band
                pet_overlap = min(band_bottom, cand.bottom()) - max(band_top, cand.top()) + 1
                if pet_overlap < min_pet_band_overlap:
                    continue
            adj_left = (
                cand.left() < leftmost.left()
                and -SCREEN_ADJACENCY_GAP_PX <= (leftmost.left() - (cand.right() + 1)) <= SCREEN_ADJACENCY_GAP_PX
                and _vertical_overlap(leftmost, cand) >= max(1, min_vertical_overlap)
            )
            adj_right = (
                cand.right() > rightmost.right()
                and -SCREEN_ADJACENCY_GAP_PX <= (cand.left() - (rightmost.right() + 1)) <= SCREEN_ADJACENCY_GAP_PX
                and _vertical_overlap(rightmost, cand) >= max(1, min_vertical_overlap)
            )
            if adj_left or adj_right:
                chain.append(cand)
                used_indices.add(idx)
                changed = True
    chain.sort(key=lambda r: (r.left(), r.top()))
    return chain


def clamp_point_to_screens(
    x: float,
    y: float,
    width: int,
    height: int,
    screens=None,
) -> tuple[float, float, bool]:
    """将桌宠矩形严密夹紧在可见多屏 availableGeometry() 联合边界内。

    返回 ``(clamped_x, clamped_y, hit_boundary)``：
    - 支持水平接壤多屏平滑跨缝（跨缝时 ``y`` 自动夹紧在跨缝覆盖屏的垂直交集内，绝不切头或落入黑区）；
    - 单屏或非接壤多屏（如上下堆叠/大间隙）严格夹紧在最近有效单屏工作区内。
    """
    w = max(1, int(width))
    h = max(1, int(height))
    fx = float(x)
    fy = float(y)
    rects = _screen_available_rects(screens)
    if len(rects) == 1:
        cx, cy = _clamp_to_single_rect(fx, fy, w, h, rects[0])
        return (cx, cy, abs(cx - fx) > 1e-6 or abs(cy - fy) > 1e-6)

    anchor = _nearest_rect(rects, fx + w * 0.5, fy + h * 0.5, w, h)
    chain = _build_horizontal_chain(
        anchor,
        rects,
        min_vertical_overlap=h,
        min_width=1,
        min_height=h,
    )
    span_left = float(chain[0].left())
    span_right = float(max(chain[0].left(), chain[-1].right() - w + 1))
    clamped_x = max(span_left, min(fx, span_right))

    # 收集桌宠当前水平区间 [clamped_x, clamped_x + w - 1] 实际触及的所有屏幕
    pet_left = clamped_x
    pet_right = clamped_x + w - 1.0
    touched = [r for r in chain if not (r.right() < pet_left or r.left() > pet_right)]
    if not touched:
        touched = [_nearest_rect(chain, clamped_x + w * 0.5, fy + h * 0.5, w, h)]

    top_bound = max(r.top() for r in touched)
    bottom_bound = min(r.bottom() for r in touched)
    if bottom_bound - top_bound + 1 < h:
        # 极端三窄屏高度错位导致交集不足以容纳桌宠时，回退至单屏安全夹紧
        single_anchor = _nearest_rect(chain, clamped_x + w * 0.5, fy + h * 0.5, w, h)
        cx, cy = _clamp_to_single_rect(fx, fy, w, h, single_anchor)
        return (cx, cy, abs(cx - fx) > 1e-6 or abs(cy - fy) > 1e-6)

    min_y = float(top_bound)
    max_y = float(max(top_bound, bottom_bound - h + 1))
    clamped_y = max(min_y, min(fy, max_y))
    hit = abs(clamped_x - fx) > 1e-6 or abs(clamped_y - fy) > 1e-6
    return (clamped_x, clamped_y, hit)


def virtual_roam_span(pet_rect: QRect, screens=None) -> QRect:
    """计算当前桌宠可连续水平漫步的虚拟跨屏区间。

    - 以当前所在屏幕 ``availableGeometry()`` 为核心，向左/右合并相邻（间距 <= 8px）
      且在当前桌宠 ``y`` 垂直带内有效覆盖的显示器工作区；
    - 单显示器或非接壤多屏时严格退化为当前屏幕可用工作区。
    """
    rects = _screen_available_rects(screens)
    w = max(1, pet_rect.width())
    h = max(1, pet_rect.height())
    center = pet_rect.center()
    cur_avail = _nearest_rect(rects, float(center.x()), float(center.y()), w, h)
    if len(rects) == 1:
        return QRect(cur_avail)

    band_top = pet_rect.top()
    band_bottom = pet_rect.bottom()
    chain = _build_horizontal_chain(
        cur_avail,
        rects,
        min_vertical_overlap=h,
        pet_y_band=(band_top, band_bottom),
        min_pet_band_overlap=max(1, int(math.ceil(h * 0.5))),
        min_width=w,
        min_height=h,
    )
    if len(chain) == 1:
        return QRect(cur_avail)
    min_left = min(r.left() for r in chain)
    max_right = max(r.right() for r in chain)
    return QRect(QPoint(min_left, cur_avail.top()), QPoint(max_right, cur_avail.bottom()))


def step_roam_cross_screen_y(
    x: float,
    y: float,
    width: int,
    height: int,
    screens=None,
    *,
    dt: float = 0.016,
    target_x: float | None = None,
) -> tuple[float, float]:
    """多屏漫步跨屏时的平滑高度修正与边界兜底。

    - 即将跨入高矮不同的邻屏时，提前温和向目标屏安全高度靠拢；
    - 每帧最终仍经 ``clamp_point_to_screens`` 严密钳位，100% 避免切头或悬空进入黑区。
    """
    w = max(1, int(width))
    h = max(1, int(height))
    rects = _screen_available_rects(screens)
    adjusted_y = float(y)

    if len(rects) > 1 and target_x is not None and dt > 0.0:
        cur_rect = _nearest_rect(rects, x + w * 0.5, adjusted_y + h * 0.5, w, h)
        dst_rect = _nearest_rect(rects, float(target_x) + w * 0.5, adjusted_y + h * 0.5, w, h)
        if dst_rect != cur_rect and _are_horizontally_adjacent(cur_rect, dst_rect, min_vertical_overlap=h):
            # 距接缝一个身宽内提前柔和对齐目标屏垂直合法区间，避免跨缝瞬间突跳
            seam_x = dst_rect.left() if dst_rect.left() > cur_rect.left() else cur_rect.left()
            dist_to_seam = abs((x + w * 0.5) - seam_x)
            if dist_to_seam <= w * 1.15:
                dst_min_y = float(dst_rect.top())
                dst_max_y = float(max(dst_rect.top(), dst_rect.bottom() - h + 1))
                desired_y = max(dst_min_y, min(adjusted_y, dst_max_y))
                if abs(desired_y - adjusted_y) > 0.25:
                    max_step = max(2.0, 56.0 * min(0.1, float(dt)))
                    delta = desired_y - adjusted_y
                    adjusted_y += max(-max_step, min(max_step, delta))

    safe_x, safe_y, _ = clamp_point_to_screens(x, adjusted_y, w, h, rects)
    return (safe_x, safe_y)


@dataclass
class ThrowArcState:
    """拖拽松手后的两阶段柔和物理状态：阶段 1 抛物惯性 + 阶段 2 落地缓冲微回弹。"""

    x: float
    y: float
    vx: float
    vy: float
    floor_y: float
    width: int
    height: int
    screens: tuple[QRect, ...]
    final_pos: QPoint
    phase: str = "arc"
    elapsed: float = 0.0
    total_elapsed: float = 0.0
    bounce_amp: float = 0.0
    bounce_vx: float = 0.0
    bounce_floor_y: float = 0.0
    carry_vx: float = 0.0
    carry_vy: float = 0.0
    _explicit_screens: bool = False

    @property
    def finished(self) -> bool:
        return self.phase == "done"

    def pos(self) -> QPoint:
        return QPoint(round(self.x), round(self.y))

    def carry_velocity(self) -> QPointF:
        return QPointF(self.carry_vx, self.carry_vy)

    def _enter_bounce(self, active_rects: list[QRect]):
        clamped_x, clamped_y, _ = clamp_point_to_screens(
            self.x, self.y, self.width, self.height, active_rects,
        )
        self.x = clamped_x
        self.y = clamped_y
        self.bounce_floor_y = clamped_y
        impact_speed = max(abs(self.vy), abs(self.vx) * 0.45)
        t_amp = max(0.0, min(1.0, (impact_speed - 80.0) / 340.0))
        self.bounce_amp = MIN_BOUNCE_AMP + (MAX_BOUNCE_AMP - MIN_BOUNCE_AMP) * t_amp
        self.bounce_vx = self.vx * 0.35
        self.vx = 0.0
        self.vy = 0.0
        self.phase = "bounce"
        self.elapsed = 0.0
        self.carry_vx = max(-140.0, min(140.0, self.bounce_vx * 0.6))
        self.carry_vy = min(140.0, max(45.0, impact_speed * 0.35))

    def step(self, dt: float, screens=None) -> QPoint:
        """推进物理状态一帧并返回当前应移动到的安全 QPoint。"""
        if self.phase == "done":
            return self.pos()

        step_dt = max(0.0, min(0.05, float(dt)))
        active_rects = (
            _screen_available_rects(screens)
            if screens is not None
            else list(self.screens)
        )

        if self.phase == "arc":
            if step_dt > 0.0:
                damp = math.exp(-THROW_DRAG_X * step_dt)
                vx_mid = self.vx * math.sqrt(damp)
                self.vx *= damp

                vy_new = self.vy + THROW_GRAVITY * step_dt
                vy_mid = 0.5 * (self.vy + vy_new)
                self.vy = vy_new

                nx = self.x + vx_mid * step_dt
                ny = self.y + vy_mid * step_dt

                cx, cy, _ = clamp_point_to_screens(nx, ny, self.width, self.height, active_rects)

                # 水平撞虚拟桌面外边界：柔和衰减反弹或归零，100% 不出屏
                if abs(cx - nx) > 1e-4:
                    self.x = cx
                    if abs(self.vx) > 25.0:
                        self.vx = -WALL_RESTITUTION * self.vx
                    else:
                        self.vx = 0.0
                else:
                    self.x = cx

                hit_bottom = False
                if cy > ny + 1e-4:
                    # 触碰顶边：竖直向上速度归零后自然下落
                    self.y = cy
                    if self.vy < 0.0:
                        self.vy = 0.0
                elif cy < ny - 1e-4:
                    # 触碰有效屏底边（含高矮副屏底边）
                    self.y = cy
                    hit_bottom = True
                else:
                    self.y = cy

                self.elapsed += step_dt
                self.total_elapsed += step_dt
                self.carry_vx = max(-220.0, min(220.0, self.vx * 0.65))
                self.carry_vy = max(-180.0, min(180.0, self.vy * 0.55))

                reached_floor = self.vy >= 0.0 and (hit_bottom or self.y >= self.floor_y)
                if reached_floor or self.elapsed >= MAX_ARC_DURATION:
                    if reached_floor and not hit_bottom:
                        self.y = min(self.y, self.floor_y)
                    self._enter_bounce(active_rects)
            return self.pos()

        # phase == "bounce"：0.22s 阻尼微回弹（3~9 px 上弹后柔和归零）
        if step_dt > 0.0:
            self.elapsed += step_dt
            self.total_elapsed += step_dt
            u = min(1.0, self.elapsed / BOUNCE_DURATION)
            lift = self.bounce_amp * (math.sin(math.pi * u) * math.exp(-1.2 * u) / _BOUNCE_PEAK_NORM)
            vx_now = self.bounce_vx * ((1.0 - u) ** 2)

            nx = self.x + vx_now * step_dt
            ny = self.bounce_floor_y - lift
            cx, cy, _ = clamp_point_to_screens(nx, ny, self.width, self.height, active_rects)
            if abs(cx - nx) > 1e-4:
                self.bounce_vx = 0.0
            self.x = cx
            self.y = cy

            # 若微回弹水平滑行恰好进入更矮的副屏，同步安全夹紧基准高度
            _, floor_safe_y, _ = clamp_point_to_screens(
                self.x, self.bounce_floor_y, self.width, self.height, active_rects,
            )
            self.bounce_floor_y = floor_safe_y

            bounce_vy = -self.bounce_amp * 14.0 * math.cos(math.pi * u) * (1.0 - u)
            self.carry_vx = max(-140.0, min(140.0, vx_now * 0.6))
            self.carry_vy = max(-120.0, min(120.0, bounce_vy))

            if self.elapsed >= BOUNCE_DURATION:
                fx, fy, _ = clamp_point_to_screens(
                    self.x, self.bounce_floor_y, self.width, self.height, active_rects,
                )
                self.x = fx
                self.y = fy
                self.vx = 0.0
                self.vy = 0.0
                self.carry_vx = 0.0
                self.carry_vy = 0.0
                self.phase = "done"

        return self.pos()


def _predict_final_pos(state: ThrowArcState, rects: list[QRect]) -> QPoint:
    """通过轻量确定性前向模拟预测安全落点（确保完全落在最终有效单屏工作区内）。"""
    sim = ThrowArcState(
        x=state.x,
        y=state.y,
        vx=state.vx,
        vy=state.vy,
        floor_y=state.floor_y,
        width=state.width,
        height=state.height,
        screens=state.screens,
        final_pos=QPoint(round(state.x), round(state.y)),
        _explicit_screens=True,
    )
    dt = 1.0 / 60.0
    for _ in range(120):
        if sim.finished:
            break
        sim.step(dt, screens=rects)
    fx, fy, _ = clamp_point_to_screens(sim.x, sim.y, sim.width, sim.height, rects)
    # 与落稳后 pet.keep_on_screen(reset_motion=True) 对齐：确保落稳点完整位于中心所在单屏内
    end_screen = _nearest_rect(rects, fx + sim.width * 0.5, fy + sim.height * 0.5, sim.width, sim.height)
    sx, sy = _clamp_to_single_rect(fx, fy, sim.width, sim.height, end_screen)
    return QPoint(round(sx), round(sy))


def create_throw_arc(
    origin: QPoint | QPointF,
    vx: float,
    vy: float,
    width: int,
    height: int,
    screens=None,
) -> ThrowArcState:
    """根据释放点与初速度构建克制自然的抛物线与落地微回弹状态。"""
    w = max(1, int(width))
    h = max(1, int(height))
    explicit = screens is not None
    rects = _screen_available_rects(screens)

    cvx = max(-MAX_VX, min(MAX_VX, float(vx)))
    cvy = max(MIN_VY, min(MAX_VY, float(vy)))

    x0, y0, _ = clamp_point_to_screens(float(origin.x()), float(origin.y()), w, h, rects)
    start_rect = _nearest_rect(rects, x0 + w * 0.5, y0 + h * 0.5, w, h)
    screen_floor_y = float(max(start_rect.top(), start_rect.bottom() - h + 1))
    dist_to_bottom = max(0.0, screen_floor_y - y0)

    if cvy >= 0.0:
        speed_factor = min(1.0, math.hypot(cvx, cvy) / 360.0)
        down_factor = min(1.0, cvy / 260.0)
        desired_drop = 18.0 + 42.0 * speed_factor + 80.0 * down_factor
        drop = min(dist_to_bottom, min(MAX_DROP_PX, desired_drop))
        if dist_to_bottom <= MAX_DROP_PX and (dist_to_bottom - drop) <= 24.0:
            drop = dist_to_bottom
        floor_y = y0 + drop
        # 已经在底边水平甩动时赋予极轻小弧度，避免 0 帧直接落地卡顿
        if floor_y - y0 < 6.0 and abs(cvx) >= THROW_VX_THRESHOLD:
            cvy = -min(130.0, 55.0 + abs(cvx) * 0.18)
    else:
        gentle_drop = min(dist_to_bottom, min(90.0, 10.0 + 0.12 * abs(cvy) + 0.05 * abs(cvx)))
        floor_y = y0 + gentle_drop

    arc = ThrowArcState(
        x=x0,
        y=y0,
        vx=cvx,
        vy=cvy,
        floor_y=floor_y,
        width=w,
        height=h,
        screens=tuple(QRect(r) for r in rects),
        final_pos=QPoint(round(x0), round(y0)),
        _explicit_screens=explicit,
    )
    arc.final_pos = _predict_final_pos(arc, rects)
    return arc


def step_pet_throw_arc(pet, now: float, dt: float) -> bool:
    """推进 ``pet.throw_arc`` 一帧；返回 True 表示本帧已由抛物物理消费。

    完成时自动清除 ``pet.throw_arc = None``、同步站立位与世界坐标、归零惯性速度
    并调用 ``pet.keep_on_screen(reset_motion=True)``。
    """
    arc = pet.throw_arc
    if arc is None:
        return False

    c = pet.controller
    interrupted = bool(
        pet.dragging
        or pet.press is not None
        or pet.edge is not None
        or pet.edge_glide is not None
        or pet.ambient_suppressed
        or (
            c is not None
            and (
                c.closing
                or c.paused
                or c.manual_hidden
                or c.speech_suppressed
                or c.active_mode != "normal"
            )
        )
    )
    if interrupted:
        pet.throw_arc = None
        pet.carry_velocity = QPointF()
        pet.velocity = 0.0
        if not pet.dragging and not (c is not None and c.closing):
            pet.keep_on_screen(reset_motion=True)
        return False

    live_screens = None
    if not arc._explicit_screens and QApplication.instance() is not None:
        cand_screens = QApplication.screens()
        if cand_screens:
            live_screens = cand_screens

    pos = arc.step(dt, screens=live_screens)
    if pet.pos() != pos:
        pet.move(pos)
    pet.world_x = float(pet.x())
    pet.target_x = None
    pet.velocity = 0.0
    pet.carry_velocity = arc.carry_velocity()

    if arc.finished:
        pet.throw_arc = None
        pet.carry_velocity = QPointF()
        pet.velocity = 0.0
        pet.world_x = float(pet.x())
        pet.last_standing_pos = QPoint(pet.pos())
        pet.keep_on_screen(reset_motion=True)
        pet.last_standing_pos = QPoint(pet.pos())
        pet.world_x = float(pet.x())

    return True

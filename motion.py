"""Frame-rate-independent motion for a small layered desktop puppet.

All angles are degrees.  Pixel offsets suit a 300-pixel-tall reference puppet.
The renderer may multiply offsets by character-height / 300; if doing so, divide
screen velocity by that same scale before passing ``locomotion_speed`` so foot
planting stays accurate.  With unscaled offsets, pass actual screen velocity.
Hair entries
are *local* joint rotations from root to tip, not absolute segment rotations.
Feet are offsets relative to the animated body: during a grounded walking
phase their vertical offset cancels ``bob`` so the contact stays on the ground.

This module has no graphics, image processing, platform, or network dependencies.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
import random

import idle_choreography as idle_art


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _number(value, default=0.0):
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _smooth(value):
    value = _clamp(value, 0.0, 1.0)
    return value * value * (3.0 - 2.0 * value)


def _smoother(value):
    value = _clamp(value, 0.0, 1.0)
    return value**3 * (value * (value*6.0-15.0)+10.0)


def _glide(value):
    """A short smooth acceleration, even travel, and the same soft stop."""
    t = _clamp(value, 0., 1.)
    distance = min(t, 1.-t)
    ramp = .19
    if distance < ramp:
        u = distance/ramp
        progress = ramp*u**3*(1-.5*u)/(1-ramp)
    else:
        progress = (distance-.5*ramp)/(1-ramp)
    return progress if t < .5 else 1-progress


def _smoothest(value):
    value = _clamp(value, 0.0, 1.0)
    return value**4 * (35.0 - value * (84.0 - value * (70.0 - 20.0 * value)))


def _curve(time, keys):
    """Cubic ease between a short sequence of authored (seconds, value) keys."""
    if time <= keys[0][0]:
        return keys[0][1]
    for (start, left), (end, right) in zip(keys, keys[1:]):
        if time <= end:
            return left + (right-left) * _smooth((time-start)/(end-start))
    return keys[-1][1]


@dataclass(frozen=True)
class Pose:
    time: float = 0.0
    breath: float = 0.0
    bob: float = 0.0
    body_angle: float = 0.0
    head_angle: float = 0.0
    head_x: float = 0.0
    head_y: float = 0.0
    gaze_x: float = 0.0
    gaze_y: float = 0.0
    blink: float = 0.0
    walk_phase: float = 0.0
    walk_mix: float = 0.0
    left_foot_x: float = 0.0
    left_foot_y: float = 0.0
    left_foot_angle: float = 0.0
    right_foot_x: float = 0.0
    right_foot_y: float = 0.0
    right_foot_angle: float = 0.0
    hair_left: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    hair_right: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    sleeve_left: float = 0.0
    sleeve_right: float = 0.0
    turn: float = 0.0
    gesture_l: float = 0.0
    gesture_r: float = 0.0
    mouth_open: float = 0.0
    mouth_width: float = 1.0
    mouth_from_audio: bool = False
    action_mix: float = 0.0
    wrist_l: float = 0.0
    wrist_r: float = 0.0
    cloth_l: float = 0.0
    cloth_r: float = 0.0
    carry_mix: float = 0.0
    touch_smile: float = 0.0
    surprise: float = 0.0
    irritation: float = 0.0
    huff: float = 0.0  # Signed lifetime fraction of one exhalation; zero while inactive.
    cuddle: float = 0.0  # Soft blend for the warm smile, nuzzle and sleeves.
    cuddle_eyes: bool = False  # Held and content: both eyes are clean inward chevrons.
    sung_vowel_width: float = 0.0  # Positive while singing, zero for daily expressions.
    look_yaw: float = 0.0  # Small horizontal head turn following deliberate eye contact.
    look_eyes: float = 0.0  # Extra iris travel before the neck catches up.
    fufu_show: float = 0.0  # Travel out from behind the folded sleeves (not opacity).
    fufu_preparing: bool = False
    fufu_lift: float = 0.0
    fufu_settle: float | None = None  # Turn the wrists from supporting the feet to cradling the toy.
    fufu_nuzzle: float = 0.0
    fufu_grip: float = 0.0
    fufu_support: float | None = None  # Left palm takes the weight after the right arm reaches.
    fufu_press: float = 0.0  # Compression of the filling where cheek and hood meet.
    fufu_ear_l: float = 0.0  # Clockwise ear-root deflection relative to the cap, in degrees.
    fufu_ear_r: float = 0.0
    tasting: float = 0.0  # Eat a sweet with one articulated lip shape.
    gift_bite: float = 0.0  # An eaten mouthful stays missing as the gift comes back down.
    idle_scene: int = 0
    idle_elapsed: float = 0.
    idle_visibility: float = 0.
    idle_release: float = 0.
    skirt_raise: float = 0.
    skirt_sweep: float = 0.
    emotion_blush: float = 0.0
    emotion_smile: float = 0.0
    emotion_brow: float = 0.0
    emotion_eye_soft: float = 0.0
    emotion_pout: float = 0.0
    emotion_surprise: float = 0.0


AI_EMOTION_CHANNELS = (
    "blush",
    "smile",
    "brow",
    "eye_soft",
    "pout",
    "surprise",
)

_AI_EMOTION_POSTURE_KEYS = (
    "head_angle",
    "head_y",
    "gaze_x",
    "gaze_y",
    "eye_droop",
)

# 8 态规范 AI 情绪微表情配置表（6 个正交面部微表情通道 + 极克制头部/眼神微姿态）
AI_EMOTION_PROFILES: dict[str, dict[str, float]] = {
    "neutral": {
        "blush": 0.0,
        "smile": 0.0,
        "brow": 0.0,
        "eye_soft": 0.0,
        "pout": 0.0,
        "surprise": 0.0,
        "head_angle": 0.0,
        "head_y": 0.0,
        "gaze_x": 0.0,
        "gaze_y": 0.0,
        "eye_droop": 0.0,
    },
    "happy": {
        "blush": 0.28,
        "smile": 0.88,
        "brow": 0.30,
        "eye_soft": 0.58,
        "pout": 0.0,
        "surprise": 0.0,
        "head_angle": -1.4,
        "head_y": -0.65,
        "gaze_x": 0.0,
        "gaze_y": -0.05,
        "eye_droop": 0.0,
    },
    "gentle": {
        "blush": 0.18,
        "smile": 0.56,
        "brow": -0.18,
        "eye_soft": 0.45,
        "pout": 0.0,
        "surprise": 0.0,
        "head_angle": 2.1,
        "head_y": 0.30,
        "gaze_x": 0.0,
        "gaze_y": 0.04,
        "eye_droop": 0.0,
    },
    "shy": {
        "blush": 0.86,
        "smile": 0.42,
        "brow": -0.28,
        "eye_soft": 0.35,
        "pout": 0.0,
        "surprise": 0.0,
        "head_angle": -2.4,
        "head_y": 1.10,
        "gaze_x": -0.18,
        "gaze_y": 0.14,
        "eye_droop": 0.0,
    },
    "curious": {
        "blush": 0.0,
        "smile": 0.18,
        "brow": 0.55,
        "eye_soft": 0.0,
        "pout": 0.0,
        "surprise": 0.18,
        "head_angle": 4.2,
        "head_y": -0.35,
        "gaze_x": 0.08,
        "gaze_y": -0.06,
        "eye_droop": 0.0,
    },
    "surprised": {
        "blush": 0.15,
        "smile": 0.0,
        "brow": 0.82,
        "eye_soft": 0.0,
        "pout": 0.0,
        "surprise": 0.85,
        "head_angle": -1.2,
        "head_y": -1.15,
        "gaze_x": 0.0,
        "gaze_y": -0.08,
        "eye_droop": 0.0,
    },
    "sulky": {
        "blush": 0.34,
        "smile": 0.0,
        "brow": -0.65,
        "eye_soft": 0.0,
        "pout": 0.82,
        "surprise": 0.0,
        "head_angle": -2.8,
        "head_y": 0.45,
        "gaze_x": 0.16,
        "gaze_y": 0.04,
        "eye_droop": 0.0,
    },
    "sleepy": {
        "blush": 0.12,
        "smile": 0.20,
        "brow": -0.22,
        "eye_soft": 0.72,
        "pout": 0.0,
        "surprise": 0.0,
        "head_angle": 1.8,
        "head_y": 1.25,
        "gaze_x": 0.0,
        "gaze_y": 0.16,
        "eye_droop": 0.20,
    },
}


def normalize_ai_emotion(emotion: str | None) -> str:
    """将任意情绪名称规范化为 8 态枚举之一；空值或未知值安全回退为 'neutral'。"""
    if not isinstance(emotion, str):
        return "neutral"
    key = emotion.strip().lower()
    return key if key in AI_EMOTION_PROFILES else "neutral"


@lru_cache(maxsize=512)
def _spring_coeffs(w: float, zeta: float, dt: float) -> tuple[float, float, float, float]:
    """计算阻尼谐振子在步长 dt 下的精确解析 2x2 状态转移矩阵 (p00, p01, p10, p11)。

    求解 ODE: e'' + 2*zeta*w*e' + w^2*e = 0, 其中 e(t) = x(t) - target。
    对任意大 dt 均无条件绝对稳定、零非物理过冲且与帧率无关。
    """
    if dt <= 0.0 or w <= 0.0:
        return (1.0, 0.0, 0.0, 1.0)
    zeta = max(0.0, float(zeta))
    if abs(zeta - 1.0) < 1e-4:
        # 临界阻尼：e(t) = exp(-w*t) * ((1 + w*t)*e0 + t*v0)
        wt = w * dt
        if wt > 700.0:
            return (0.0, 0.0, 0.0, 0.0)
        decay = math.exp(-wt)
        return (
            decay * (1.0 + wt),
            decay * dt,
            -decay * w * wt,
            decay * (1.0 - wt),
        )
    if zeta < 1.0:
        # 欠阻尼：alpha = zeta*w, wd = w*sqrt(1 - zeta^2)
        alpha = zeta * w
        if alpha * dt > 700.0:
            return (0.0, 0.0, 0.0, 0.0)
        decay = math.exp(-alpha * dt)
        wd = w * math.sqrt(1.0 - zeta * zeta)
        theta = wd * dt
        c = math.cos(theta)
        s = math.sin(theta)
        s_inv_wd = s / wd
        z_term = alpha * s_inv_wd
        return (
            decay * (c + z_term),
            decay * s_inv_wd,
            -decay * (w * w * s_inv_wd),
            decay * (c - z_term),
        )
    # 过阻尼：利用两负实根 r2 < r1 < 0 且 r1*r2 = w^2，避免双曲函数大 dt 上溢与大 zeta 相消误差
    root_disc = math.sqrt(zeta * zeta - 1.0)
    gamma = w * root_disc
    r2 = -w * (zeta + root_disc)
    r1 = (w * w) / r2
    e1 = 0.0 if -r1 * dt > 700.0 else math.exp(r1 * dt)
    e2 = 0.0 if -r2 * dt > 700.0 else math.exp(r2 * dt)
    inv_2g = 0.5 / gamma
    p00 = (r1 * e2 - r2 * e1) * inv_2g
    p01 = (e1 - e2) * inv_2g
    p10 = -(w * w) * p01
    p11 = (r1 * e1 - r2 * e2) * inv_2g
    return (p00, p01, p10, p11)


class _Spring:
    """精确解析阻尼谐振子，缓存 2x2 转移矩阵实现 O(1) 步进。"""
    __slots__ = ("x", "v", "frequency", "damping", "_cached_w", "_cached_d", "_cached_dt", "_m")

    def __init__(self, value=0.0, frequency=12.0, damping=0.9):
        self.x = float(value)
        self.v = 0.0
        self.frequency = float(frequency)  # Angular frequency, radians / second.
        self.damping = float(damping)
        self._cached_w = math.nan
        self._cached_d = math.nan
        self._cached_dt = math.nan
        self._m = (1.0, 0.0, 0.0, 1.0)

    def step(self, target, dt):
        # _cached_dt 仅存正数（初始为 NaN），因此任何 dt <= 0 必进入慢分支并安全返回
        if dt != self._cached_dt or self.frequency != self._cached_w or self.damping != self._cached_d:
            if dt <= 0.0:
                return
            w = self.frequency
            d = self.damping
            self._m = _spring_coeffs(w, d, dt)
            self._cached_w = w
            self._cached_d = d
            self._cached_dt = dt
        p00, p01, p10, p11 = self._m
        dx = self.x - target
        v = self.v
        self.x = target + p00 * dx + p01 * v
        self.v = p10 * dx + p11 * v

    def limit(self, limit):
        lim = float(limit)
        if lim <= 0.0:
            self.x = 0.0
            self.v = 0.0
            return
        ax = abs(self.x)
        soft_start = 0.85 * lim
        if ax <= soft_start:
            return
        sign = 1.0 if self.x >= 0.0 else -1.0
        if ax > lim:
            # 严格守住硬上限绝不越界穿模，同时以温和反向柔缓冲替代粗暴刹死
            self.x = sign * lim
            if self.v * sign > 0.0:
                rebound = min(abs(self.v), lim * 3.0) * 0.28
                self.v = -sign * rebound
            else:
                self.v *= 0.85
            return
        # 超过 85% 限幅区起施加 C1 渐进软阻尼与轻柔回弹偏置
        band = max(1e-6, lim - soft_start)
        u = (ax - soft_start) / band
        s = u * u
        if self.v * sign > 0.0:
            self.v *= (1.0 - 0.18 * s)
            self.v -= sign * (lim * 0.12 * s)


class MotionEngine:
    """Pass signed velocity in the renderer's offset units, gaze, and expression.

    The simulation runs at 120 Hz.  Rendering at 30, 60, or 144 Hz produces the
    same motion for the same inputs.  At most 0.25 seconds of a long frame are
    simulated: returning from sleep never jumps through minutes of animation.
    ``walk_phase`` is in [0, 1), with one gait cycle per ``STRIDE`` traveled pixels.
    ``blink`` is 0 for open and 1 for fully closed, including sleepy transitions.
    Unknown expressions fall back to idle; invalid sensor values become neutral.
    ``action`` accepts an edge-triggered name from ``ACTION_DURATIONS`` or
    ``blink``.  A held name plays once; passing ``none`` re-arms that name without
    interrupting it.  Pulses survive frames shorter than one simulation step.
    ``action_strength`` is captured with each pulse, clamped to 0.5–2.0; it
    changes authored action offsets only.  Later neutral frames cannot weaken
    an explicitly requested strong action.  The default preserves normal idle
    accompaniment; stronger gestures remain bounded for the illustration.
    After motion stops, an airborne foot lands before the other is replanted;
    this small finishing step is independent of the fading walk amplitude.
    ``dragging`` takes priority over actions and locomotion.  ``carry_speed`` is
    signed horizontal pointer velocity in reference pixels/second;
    ``carry_speed_y`` is vertical velocity (positive down).  Both supply bounded
    carry inertia.  ``carry_mix``, ``touch_smile`` and ``cuddle`` are 0–1
    renderer channels.  Releasing includes a short, soft landing before walking.
    """

    STEP = 1.0 / 120.0
    MAX_CATCHUP = 0.25
    _BOB_ACCEL_TAU = 0.02
    STRIDE = 19.2
    EXPRESSIONS = ("idle", "happy", "thinking", "sleepy")
    AI_EMOTION_PROFILES = AI_EMOTION_PROFILES
    AI_EMOTION_FADE_IN = 0.35
    AI_EMOTION_FADE_OUT = 0.85
    AI_EMOTION_MIN_DURATION = 1.0
    AI_EMOTION_MAX_DURATION = 8.0
    AI_EMOTION_SPEAK_HOLD = 1.2
    _AI_EMOTION_YIELD_TAU = 0.055
    BLINK_CLOSE = 0.07
    BLINK_HOLD = 0.04
    BLINK_OPEN = 0.13
    EXPLICIT_BLINK_DURATION = .99
    MAX_ACTION_STRENGTH = 2.0
    ACTION_BLEND_SECONDS = .16
    ACTION_DURATIONS = {
        "greet": 2.1, "nod": 1.35, "stretch": 2.8,
        "curious": 3.4, "sway": 3.8, "bow": 2.6, "hop": 1.8,
        "yawn": 3.8, "shy": 3.0, "tiptoe": 2.8,
        "headpat": 2.6, "hug_fufu": 9.0,
        **idle_art.DURATIONS,
    }

    def __init__(self, rng=None):
        self.rng = rng if rng is not None else random.Random()
        self.time = 0.0
        self._accumulator = 0.0
        self._phase = 0.0
        self._gx = _Spring(frequency=13, damping=0.95)
        self._gy = _Spring(frequency=13, damping=0.95)
        self._speed = _Spring(frequency=8, damping=1.0)
        self._direction = _Spring(1.0, frequency=12, damping=1.0)
        self._turn = _Spring(frequency=6.8, damping=1.0)
        self._look_yaw = _Spring(frequency=7.8, damping=1.0)
        self._look_target = 0.0
        self._walk = _Spring(frequency=11, damping=1.0)
        self._drag = _Spring(frequency=10, damping=1.0)
        self._carry = _Spring(frequency=9, damping=0.92)
        self._carry_y = _Spring(frequency=9, damping=0.92)
        self._carry_sag = _Spring(frequency=8, damping=.9)
        self._carry_rock = _Spring(frequency=6.5, damping=.85)
        self._dragging = False
        self._carry_start = 0.0
        self._release_start = None
        self._cuddle = _Spring(frequency=20, damping=1.0)
        self._held_smile_eyes: bool | None = None
        self._irritation = _Spring(frequency=10, damping=1.0)
        self._pout_time = 0.0
        self._pout_side = 1.0
        self._huff_start = None
        self._pout_brace = 0.0
        self._pout_avert = 0.0
        self._pout_peek = 0.0
        self._landing = _Spring(frequency=16, damping=1.0)
        self._carry_feet = [[_Spring(frequency=10, damping=1.0) for _ in range(3)] for _ in range(2)]
        self._body = _Spring(frequency=7.5, damping=0.94)
        self._head = _Spring(frequency=8.6, damping=0.88)
        self._head_x = _Spring(frequency=9.0, damping=0.92)
        self._head_y = _Spring(frequency=9.5, damping=0.92)
        self._expression = {
            name: _Spring(float(name == "idle"), frequency=9, damping=1.0)
            for name in self.EXPRESSIONS
        }
        self._hair_l = [_Spring(frequency=w, damping=d) for w, d in
                        ((7.8, 0.82), (6.8, 0.72), (5.8, 0.62), (5.0, 0.54))]
        self._hair_r = [_Spring(frequency=w, damping=d) for w, d in
                        ((7.4, 0.83), (6.5, 0.73), (5.5, 0.63), (4.8, 0.55))]
        self._vertical_inertia = _Spring(frequency=10, damping=1.0)
        self._previous_bob = 0.0
        self._previous_bob_velocity = 0.0
        self._has_bob_velocity = False
        self._sleeve_l = _Spring(frequency=7.8, damping=.78)
        self._sleeve_r = _Spring(frequency=7.5, damping=.80)
        self._next_blink = self.rng.uniform(2.5, 6.0)
        self._blink_start = None
        self._double_blink = False
        self._blink = 0.0
        self._explicit_blink_start = None
        self._explicit_blink_from = 0.0
        self._explicit_blink_prepare = 0.0
        self._explicit_blink_duration = .57
        self._feet = [[0.0, 0.0, 0.0] for _ in range(2)]
        self._foot_velocities = [[0.0, 0.0, 0.0] for _ in range(2)]
        self._gait_correction = [[0.0, 0.0, 0.0] for _ in range(2)]
        self._gait_correction_mix = 0.0
        self._was_moving = False
        self._settle_queue = []
        self._settle_segment = None
        self._last_action_input = "none"
        self._pending_action = None
        self._pending_action_strength = 1.0
        self._active_action_strength = 1.0
        self._action_name = "none"
        self._action_start = 0.0
        self._fufu_release = None
        self._idle_prop_release = None
        self._fufu_ear_l = _Spring(frequency=9.2, damping=.65)
        self._fufu_ear_r = _Spring(frequency=7.6, damping=.57)
        self._gesture_l = _Spring(frequency=14, damping=1.0)
        self._gesture_r = _Spring(frequency=14, damping=1.0)
        self._mouth = _Spring(frequency=12, damping=1.0)
        self._mouth_width = _Spring(1.0, frequency=26.0, damping=1.0)
        self._nod = _Spring(frequency=14, damping=1.0)
        self._stretch = _Spring(frequency=10, damping=1.0)
        self._wrist_l = _Spring(frequency=28, damping=.9)
        self._wrist_r = _Spring(frequency=28, damping=.9)
        self._cloth_l = _Spring(frequency=7.2, damping=.78)
        self._cloth_r = _Spring(frequency=6.8, damping=.80)
        self._action_mix = _Spring(frequency=12, damping=1.0)
        self._touch_smile = _Spring(frequency=12, damping=1.0)
        # Independent action offsets all decay back to zero when an action ends
        # or is replaced.  Shared lift/bob springs keep a hop's feet attached.
        self._action_offsets = {
            name: _Spring(frequency=16 if name in ("bob", "lift") else 12, damping=1.0)
            for name in ("body_angle", "head_angle", "head_x", "head_y", "gaze_x",
                         "gaze_y", "turn", "bob", "lift", "foot_l", "foot_r", "eyes")
        }
        self._action_springs = {
            "left": self._gesture_l, "right": self._gesture_r, "mouth": self._mouth,
            "nod": self._nod, "stretch": self._stretch, "wrist_l": self._wrist_l,
            "wrist_r": self._wrist_r, "mix": self._action_mix, "smile": self._touch_smile,
            **{"offset_"+name: spring for name, spring in self._action_offsets.items()},
        }
        self._last_action_targets = {name: 0.0 for name in self._action_springs}
        self._action_blend_from = None
        self._action_blend_start = 0.0
        self._micro_x = _Spring(frequency=26, damping=1.0)
        self._micro_y = _Spring(frequency=26, damping=1.0)
        self._micro_target = (0.0, 0.0)
        self._next_saccade = self.rng.uniform(1.5, 3.5)
        self._ai_emotion_name = "neutral"
        self._ai_emotion_start = 0.0
        self._ai_emotion_hold = 0.0
        self._ai_emotion_active_flag = False
        self._ai_emotion_cancelling = False
        self._ai_emotion_yield = 1.0
        self._ai_emotion_from = {name: 0.0 for name in AI_EMOTION_CHANNELS}
        self._ai_emotion_target = {name: 0.0 for name in AI_EMOTION_CHANNELS}
        self._ai_emotion_raw = {name: 0.0 for name in AI_EMOTION_CHANNELS}
        self._ai_emotion_out = {name: 0.0 for name in AI_EMOTION_CHANNELS}
        self._ai_emotion_from_posture = {name: 0.0 for name in _AI_EMOTION_POSTURE_KEYS}
        self._ai_emotion_target_posture = {name: 0.0 for name in _AI_EMOTION_POSTURE_KEYS}
        self._ai_emotion_raw_posture = {name: 0.0 for name in _AI_EMOTION_POSTURE_KEYS}
        self._ai_emotion_out_posture = {name: 0.0 for name in _AI_EMOTION_POSTURE_KEYS}
        self.pose = Pose()

    @property
    def ai_emotion_active(self) -> bool:
        """返回 AI 情绪微表情状态机是否处于活跃或淡出期（供帧率调度器按需唤醒）。"""
        return bool(self._ai_emotion_active_flag)

    @property
    def ai_emotion_transitioning(self) -> bool:
        """返回当前是否正处于情绪淡入/淡出或让步过渡期（需要高帧率顺滑过渡）。"""
        if not self._ai_emotion_active_flag:
            return False
        if self._ai_emotion_cancelling:
            return True
        elapsed = self.time - self._ai_emotion_start
        if elapsed < self.AI_EMOTION_FADE_IN + 0.05:
            return True
        if elapsed >= self.AI_EMOTION_FADE_IN + self._ai_emotion_hold - 0.05:
            return True
        return 0.005 < self._ai_emotion_yield < 0.995

    def _compute_emotion_yield_target(self, *, irritation: float = 0.0, dragging: bool = False,
                                      tasting: float = 0.0, surprise: float = 0.0) -> float:
        cuddle = _clamp(self._cuddle.x, 0.0, 1.0)
        irrit = max(_clamp(self._irritation.x, 0.0, 1.0), _clamp(irritation, 0.0, 1.0))
        carry = max(_clamp(self._drag.x, 0.0, 1.0), 1.0 if dragging else 0.0)
        touch = _clamp(self._touch_smile.x, 0.0, 1.0)
        taste = _clamp(tasting, 0.0, 1.0)
        surp = _clamp(surprise, 0.0, 1.0)
        return max(0.0, 1.0 - max(cuddle, irrit, carry, taste, surp, touch) * 1.25)

    def _clear_ai_emotion_state(self) -> None:
        self._ai_emotion_name = "neutral"
        self._ai_emotion_hold = 0.0
        self._ai_emotion_active_flag = False
        self._ai_emotion_cancelling = False
        self._ai_emotion_yield = 1.0
        for name in AI_EMOTION_CHANNELS:
            self._ai_emotion_from[name] = 0.0
            self._ai_emotion_target[name] = 0.0
            self._ai_emotion_raw[name] = 0.0
            self._ai_emotion_out[name] = 0.0
        for name in _AI_EMOTION_POSTURE_KEYS:
            self._ai_emotion_from_posture[name] = 0.0
            self._ai_emotion_target_posture[name] = 0.0
            self._ai_emotion_raw_posture[name] = 0.0
            self._ai_emotion_out_posture[name] = 0.0

    def set_ai_emotion(self, emotion: str | None, *, duration: float = 4.5, intensity: float = 1.0) -> str:
        """触发或平滑切换 AI 8 态微表情包络（0.35s 缓入 -> duration 保持 -> 0.85s 缓出）。"""
        key = normalize_ai_emotion(emotion)
        dur = _clamp(_number(duration, 4.5), self.AI_EMOTION_MIN_DURATION, self.AI_EMOTION_MAX_DURATION)
        amp = _clamp(_number(intensity, 1.0), 0.0, 1.5)
        if key == "neutral" or amp <= 0.0:
            if not self._ai_emotion_active_flag:
                self._clear_ai_emotion_state()
                return "neutral"
            # 已有活跃情绪时保留当前输出并平滑切入 0.85s 缓出，杜绝单帧硬切
            for name in AI_EMOTION_CHANNELS:
                self._ai_emotion_from[name] = self._ai_emotion_raw[name]
                self._ai_emotion_target[name] = 0.0
            for name in _AI_EMOTION_POSTURE_KEYS:
                self._ai_emotion_from_posture[name] = self._ai_emotion_raw_posture[name]
                self._ai_emotion_target_posture[name] = 0.0
            self._ai_emotion_name = "neutral"
            self._ai_emotion_start = self.time
            self._ai_emotion_hold = 0.0
            self._ai_emotion_cancelling = True
            self._ai_emotion_active_flag = True
            return "neutral"

        profile = AI_EMOTION_PROFILES[key]
        was_active = self._ai_emotion_active_flag
        for name in AI_EMOTION_CHANNELS:
            self._ai_emotion_from[name] = self._ai_emotion_raw[name] if was_active else 0.0
            target_val = profile[name] * amp
            if name == "brow":
                target_val = _clamp(target_val, -1.0, 1.0)
            else:
                target_val = _clamp(target_val, 0.0, 1.0)
            self._ai_emotion_target[name] = target_val
        for name in _AI_EMOTION_POSTURE_KEYS:
            self._ai_emotion_from_posture[name] = self._ai_emotion_raw_posture[name] if was_active else 0.0
            self._ai_emotion_target_posture[name] = profile[name] * amp
        if not was_active:
            self._ai_emotion_yield = self._compute_emotion_yield_target(dragging=self._dragging)
        self._ai_emotion_name = key
        self._ai_emotion_start = self.time
        self._ai_emotion_hold = dur
        self._ai_emotion_cancelling = False
        self._ai_emotion_active_flag = True
        return key

    def keep_ai_emotion_alive(self, min_tail: float = AI_EMOTION_SPEAK_HOLD) -> None:
        """说话期间自动为尚未大幅缓出的情绪续期，保证至少保留 min_tail 秒尾韵。"""
        if not self._ai_emotion_active_flag or self._ai_emotion_cancelling or self._ai_emotion_name == "neutral":
            return
        elapsed = self.time - self._ai_emotion_start
        fade_out_at = self.AI_EMOTION_FADE_IN + self._ai_emotion_hold
        if elapsed <= fade_out_at + 0.05:
            needed_hold = (elapsed + max(0.2, float(min_tail))) - self.AI_EMOTION_FADE_IN
            if needed_hold > self._ai_emotion_hold:
                self._ai_emotion_hold = needed_hold

    def _step_ai_emotion(self, dt: float, *, irritation: float, dragging: bool,
                         speaking: bool, mouth_open: float, tasting: float, surprise: float) -> None:
        if not self._ai_emotion_active_flag:
            return
        if speaking or mouth_open > 0.05:
            self.keep_ai_emotion_alive()
        elapsed = max(0.0, self.time - self._ai_emotion_start)
        if self._ai_emotion_cancelling:
            if elapsed >= self.AI_EMOTION_FADE_OUT:
                self._clear_ai_emotion_state()
                return
            w = 1.0 - _smooth(elapsed / self.AI_EMOTION_FADE_OUT)
            for name in AI_EMOTION_CHANNELS:
                self._ai_emotion_raw[name] = self._ai_emotion_from[name] * w
            for name in _AI_EMOTION_POSTURE_KEYS:
                self._ai_emotion_raw_posture[name] = self._ai_emotion_from_posture[name] * w
        else:
            fade_in = self.AI_EMOTION_FADE_IN
            fade_out_at = fade_in + self._ai_emotion_hold
            total = fade_out_at + self.AI_EMOTION_FADE_OUT
            if elapsed >= total:
                self._clear_ai_emotion_state()
                return
            if elapsed < fade_in:
                w = _smooth(elapsed / fade_in)
                for name in AI_EMOTION_CHANNELS:
                    start_v = self._ai_emotion_from[name]
                    self._ai_emotion_raw[name] = start_v + (self._ai_emotion_target[name] - start_v) * w
                for name in _AI_EMOTION_POSTURE_KEYS:
                    start_v = self._ai_emotion_from_posture[name]
                    self._ai_emotion_raw_posture[name] = start_v + (self._ai_emotion_target_posture[name] - start_v) * w
            elif elapsed < fade_out_at:
                for name in AI_EMOTION_CHANNELS:
                    self._ai_emotion_raw[name] = self._ai_emotion_target[name]
                for name in _AI_EMOTION_POSTURE_KEYS:
                    self._ai_emotion_raw_posture[name] = self._ai_emotion_target_posture[name]
            else:
                decay = 1.0 - _smooth((elapsed - fade_out_at) / self.AI_EMOTION_FADE_OUT)
                for name in AI_EMOTION_CHANNELS:
                    self._ai_emotion_raw[name] = self._ai_emotion_target[name] * decay
                for name in _AI_EMOTION_POSTURE_KEYS:
                    self._ai_emotion_raw_posture[name] = self._ai_emotion_target_posture[name] * decay

        target_yield = self._compute_emotion_yield_target(
            irritation=irritation, dragging=dragging, tasting=tasting, surprise=surprise,
        )
        alpha = 1.0 - math.exp(-dt / self._AI_EMOTION_YIELD_TAU)
        self._ai_emotion_yield += (target_yield - self._ai_emotion_yield) * alpha
        if target_yield <= 0.0 and self._ai_emotion_yield < 0.001:
            self._ai_emotion_yield = 0.0
        elif target_yield >= 1.0 and self._ai_emotion_yield > 0.999:
            self._ai_emotion_yield = 1.0

        yf = self._ai_emotion_yield
        for name in AI_EMOTION_CHANNELS:
            val = self._ai_emotion_raw[name] * yf
            if name == "brow":
                self._ai_emotion_out[name] = _clamp(val, -1.0, 1.0)
            else:
                self._ai_emotion_out[name] = _clamp(val, 0.0, 1.0)
        for name in _AI_EMOTION_POSTURE_KEYS:
            self._ai_emotion_out_posture[name] = self._ai_emotion_raw_posture[name] * yf

    @property
    def fufu_active(self):
        return (self._pending_action == "hug_fufu" or self._action_name == "hug_fufu"
                or self._fufu_release is not None)

    def _fufu_channels(self):
        if self._fufu_release is not None:
            start, (show, lift, nuzzle, grip, press, left_hand, settled) = self._fufu_release
            age = self.time - start
            # Decompress the cap first. Spread the larger joint movements
            # over the available time; squeezing all of them into the middle
            # of a short release would whip the wrist several cm in one frame.
            support = math.sqrt(show)
            wait = .02*support
            return (show * (1 - _glide(age/(.28+.36*support))),
                    lift * (1 - _glide(age/(.42+.22*support))),
                    nuzzle * (1 - _glide(age/.64)),
                    grip * (1 - _glide((age-wait)/(.24+.22*grip+.18*support-wait))),
                    press * (1 - _smoother(age/.19)),
                    left_hand * (1 - _glide(age/(.24+.22*left_hand+.18*support))),
                    settled * (1 - _glide(age/.45)))
        if self._action_name != "hug_fufu":
            return 0., 0., 0., 0., 0., 0., 0.
        t = self.time - self._action_start
        # 右手微领、左手紧随合拢成怀前袖兜，待双袖合拢遮稳后再捧出玩偶，放回袖兜后再舒展落袖
        grip = _smoother((t - .12) / .82) * _smoother((8.93 - t) / .84)
        left_hand = _smoother((t - .26) / .84) * _smoother((8.90 - t) / .88)
        show = _smoother((t - .60) / .96) * _smoother((8.18 - t) / .80)
        lift = _smoother((t - .90) / 1.35) * _smoother((7.96 - t) / 1.38)
        # Start rolling the wrists while the toy finishes rising. Approach
        # the cheek before the wrists settle so the two painted poses share
        # one moving handoff, with the final slowdown reserved for contact.
        settled = _smoother((t - 1.68) / 1.70) * _smoother((7.26 - t) / .72)
        nuzzle = _glide((t - 2.87) / 1.33) * _smoother((6.57 - t) / 1.11)
        # The stuffing yields after contact and takes a short beat to refill.
        press = _curve(t, ((3.96, 0.), (4.69, 1.), (5.03, .46),
                           (5.32, .62), (5.66, .55), (6.39, 0.)))
        return show, lift, nuzzle, grip, press, left_hand, settled

    def _step_fufu_ears(self, dt):
        if self._action_name != "hug_fufu" and self._fufu_release is None:
            self._fufu_ear_l.x = self._fufu_ear_l.v = 0.
            self._fufu_ear_r.x = self._fufu_ear_r.v = 0.
            return
        _, lift, nuzzle, _, press, _, _ = self._fufu_channels()
        # Each tip trails the cap in world space. The near ear also yields to
        # her cheek; the taller, free ear rings out with slower damping.
        self._fufu_ear_l.step(5.5*lift - 8*nuzzle - 6.2*press, dt)
        self._fufu_ear_r.step(-6.8*lift - 8*nuzzle + 1.6*press, dt)

    def cancel_fufu(self, *, immediate=False):
        """Release from the actual hold, or clear the toy immediately on pickup or mode change."""
        playing = "hug_fufu" in (self._pending_action, self._action_name)
        if not playing and not (immediate and self._fufu_release is not None):
            return False
        channels = self._fufu_channels()
        if self._pending_action == "hug_fufu":
            self._pending_action = None
        if self._action_name == "hug_fufu":
            self._begin_action_blend()
            self._action_name = "none"
        if immediate:
            self._fufu_release = None
        elif self._fufu_release is None and any(channels):
            self._fufu_release = (self.time, channels)
        self.pose = self._pose()
        return True

    @property
    def idle_choreography_active(self):
        return self._action_name in idle_art.SCENES or self._pending_action in idle_art.SCENES

    def _release_idle_prop(self):
        if self._action_name in idle_art.SCENES and self._idle_prop_release is None:
            self._idle_prop_release = (self._action_name, self._action_start, self.time)

    def cancel_idle_choreography(self, *, immediate=False):
        """Withdraw a queued or playing daytime performance from its present pose."""
        if not self.idle_choreography_active and not (immediate and self._idle_prop_release is not None):
            return False
        if self._pending_action in idle_art.SCENES:
            self._pending_action = None
        if self._action_name in idle_art.SCENES:
            self._release_idle_prop()
            self._begin_action_blend()
            self._action_name = "none"
        if immediate:
            self._idle_prop_release = None
            self.pose = self._pose()
        return True

    def _idle_scene_frame(self):
        fade = 1.
        retreat = 0.
        if self._idle_prop_release is not None:
            name, start, release = self._idle_prop_release
            retreat = min(1., (self.time-release)/.38)
            fade = 1.-_smooth(retreat)
            if fade <= 0.:
                self._idle_prop_release = None
        if self._idle_prop_release is None:
            name, start, fade = self._action_name, self._action_start, 1.
        if name not in idle_art.SCENES:
            return 0, 0., 0., 0.
        t = release-start if self._idle_prop_release is not None else self.time-start
        shown = _smooth(t/.48)*_smooth((idle_art.DURATIONS[name]-t)/.52)
        return idle_art.SCENES[name], t, fade*shown, retreat if self._idle_prop_release else 0.

    def update(self, dt, locomotion_speed=0.0, gaze=(0.0, 0.0), expression="idle", dragging=False,
               action="none", action_strength=1.0, carry_speed=0.0, carry_speed_y=0.0,
               irritation=0.0, breeze=False, speaking=False, mouth_open=0.0,
               tasting=0.0, surprise=0.0, mouth_width=1.0):
        action = action if action in (*self.ACTION_DURATIONS, "blink") else "none"
        if action != "none" and action != self._last_action_input:
            self._pending_action = action
            self._pending_action_strength = _clamp(_number(action_strength, 1.0), .5, self.MAX_ACTION_STRENGTH)
        self._last_action_input = action
        dt = min(_number(dt, -1.0), self.MAX_CATCHUP)
        if dt < 0:
            return self.pose
        if dragging and self.fufu_active:
            self.cancel_fufu(immediate=True)
        if dragging and self.idle_choreography_active:
            self.cancel_idle_choreography()
        speed = _clamp(_number(locomotion_speed), -300.0, 300.0)
        carry = _clamp(_number(carry_speed), -260.0, 260.0) if dragging else 0.0
        carry_y = _clamp(_number(carry_speed_y), -260.0, 260.0) if dragging else 0.0
        try:
            gx, gy = gaze
        except (ValueError, TypeError):
            gx, gy = 0.0, 0.0
        gx, gy = _clamp(_number(gx), -1.0, 1.0), _clamp(_number(gy), -1.0, 1.0)
        expression = expression if expression in self.EXPRESSIONS else "idle"
        irritation = _clamp(_number(irritation), 0.0, 1.0)
        is_speaking = bool(speaking)
        mouth_val = _clamp(_number(mouth_open), 0.0, 1.0)
        mouth_width_val = _clamp(_number(mouth_width, 1.0), 0.76, 1.18)
        tasting_val = _clamp(_number(tasting), 0.0, 1.0)
        surprise_val = _clamp(_number(surprise), 0.0, 1.0)
        self._accumulator += dt
        # The epsilon prevents floating-point loss of one fixed step at 144 Hz.
        while self._accumulator + 1e-10 >= self.STEP:
            self._accumulator = max(0.0, self._accumulator - self.STEP)
            self._step(
                speed, gx, gy, expression, bool(dragging), carry, carry_y, irritation, breeze,
                speaking=is_speaking, mouth_open=mouth_val, mouth_width=mouth_width_val,
                tasting=tasting_val, surprise=surprise_val,
            )
        # The eye shape belongs to the current mouse gesture, including a
        # display frame shorter than one physics step. An annoyed pickup keeps
        # its eyes for this hold even if the preceding pat's mood eases briefly.
        mood = max(irritation, self._irritation.x)
        if not dragging:
            self._held_smile_eyes = None
        elif self._held_smile_eyes is None:
            self._held_smile_eyes = mood < .16
        elif mood >= .30:
            self._held_smile_eyes = False
        self.pose = self._pose()
        return self.pose

    def _step(self, speed, gx, gy, expression, dragging, carry, carry_y, irritation, breeze,
              *, speaking=False, mouth_open=0.0, mouth_width=1.0, tasting=0.0, surprise=0.0):
        dt = self.STEP
        self.time += dt
        mw_target = _clamp(_number(mouth_width, 1.0), 0.76, 1.18)
        self._mouth_width.step(mw_target, dt)
        if abs(self._mouth_width.x - mw_target) < 1e-4 and abs(self._mouth_width.v) < 1e-3:
            self._mouth_width.x = mw_target
            self._mouth_width.v = 0.0
        if self._fufu_release is not None and self.time - self._fufu_release[0] >= .64:
            self._fufu_release = None
        self._update_carry(dragging)
        self._update_pout(irritation, gx)
        self._update_action()
        self._step_fufu_ears(dt)
        if self._action_name == "hug_fufu":
            gx = gy = 0.0
        pout = self._irritation.x
        # The incoming mood also covers a pickup on the same frame as an angry
        # pat. Waiting for the slower pout spring here would flash a smile.
        affection = 1-_smooth(max(irritation, pout)/.52) if dragging else 0.0
        self._cuddle.step(affection, dt)
        if affection == 0 and self._cuddle.x < .0001 and abs(self._cuddle.v) < .001:
            self._cuddle.x = self._cuddle.v = 0.0
        cuddle = self._cuddle.x
        turned = self._pout_side * pout
        brace, avert, peek = self._pout_brace, self._pout_avert, self._pout_peek
        self._gx.step(gx*(1-pout*avert) + turned*(.79*avert - 1.22*peek), dt)
        self._gy.step(gy*(1-pout) + pout*(-.47 + .65*avert - .39*peek), dt)
        for name, spring in self._expression.items():
            spring.step(float(name == ("idle" if dragging else expression)), dt)
        happy = self._expression["happy"].x
        thinking = self._expression["thinking"].x
        sleepy = self._expression["sleepy"].x
        self._drag.step(float(dragging), dt)
        self._carry.step(carry if dragging else 0.0, dt)
        self._carry_y.step(carry_y if dragging else 0.0, dt)
        sag = _clamp(-self._carry_y.v*.004-self._carry_y.x*.006, -2.0, 2.5) if dragging else 0.0
        self._carry_sag.step(sag, dt)
        age = self.time-self._carry_start
        self._carry_rock.step(.95*math.sin(age*2.7) if dragging else 0.0, dt)
        # A held character never walks in mid-air.  Give the release its short
        # landing interval before accepting locomotion again.
        recovering = self._release_start is not None and self.time-self._release_start < .45
        walking_speed = 0.0 if dragging or recovering else speed
        moving = abs(walking_speed) > .5
        self._speed.step(walking_speed, dt)
        if abs(walking_speed) > .1:
            self._direction.step(math.copysign(1.0, walking_speed), dt)
        else:
            self._direction.step(1.0 if self._direction.x >= 0 else -1.0, dt)
        self._walk.step(min(1.0, abs(walking_speed) / 20.0), dt)
        # The eyes acquire a new target first. The neck catches up only when
        # the gaze is held; micro-saccades never steer the shape of the head.
        self._look_target = 0.0 if moving or dragging else self._gx.x*(1-pout)*(1-self._drag.x)
        self._look_yaw.step(self._look_target, dt)
        gaze_turn = self._gx.x * .13 * (1.0 - _clamp(self._walk.x, 0, 1) * .75) * (1.0 - self._drag.x)
        walk_turn = _clamp(walking_speed / 32.0, -.78, .78) if moving else 0.0
        self._turn.step(_clamp(walk_turn + gaze_turn + turned*(.61*avert-.09*peek), -.82, .82), dt)
        # Actual displacement drives the gait, not an unrelated clock wave.
        if moving:
            self._phase = (self._phase + abs(walking_speed) * dt / self.STRIDE) % 1.0
        if dragging or recovering:
            self._update_carried_feet()
        else:
            self._update_feet(moving)
        breath = self._breath()
        gait_wave = math.sin(self._phase * math.tau)
        carry_tilt = _clamp(-self._carry.x * .028, -4.0, 4.0) * self._drag.x
        self._body.step(
            _clamp(self._speed.x * .032, -2.8, 2.8)
            + self._gx.x * .35 - gait_wave * self._walk.x * .72
            - self._drag.x * .75 + carry_tilt + self._carry_rock.x
            + turned*(2.2*avert - .6*peek)
            + self._action_offsets["body_angle"].x, dt,
        )
        # 眼神先行、头部温和跟随，行走时头部做反向稳定平衡防乱晃
        if self._ai_emotion_active_flag:
            self._step_ai_emotion(
                dt,
                irritation=irritation,
                dragging=dragging,
                speaking=speaking,
                mouth_open=mouth_open,
                tasting=tasting,
                surprise=surprise,
            )
        emo_head_angle = self._ai_emotion_out_posture["head_angle"] if self._ai_emotion_active_flag else 0.0
        emo_head_y = self._ai_emotion_out_posture["head_y"] if self._ai_emotion_active_flag else 0.0
        head_target = (
            self._gx.x * 2.1 + thinking * 3.2 - happy * 1.6 + sleepy * 2.4
            - self._body.x * .42 + breath * .22 - self._drag.x * .6 - carry_tilt * .35
            - self._carry_rock.x*.25 - cuddle*(4.2+.45*breath)
            + turned*(5.75 - 1.05*self._drag.x)*avert
            + self._action_offsets["head_angle"].x
        )
        if emo_head_angle:
            head_target += emo_head_angle
        self._head.step(head_target, dt)
        self._head_x.step(self._gx.x * 1.5 - gait_wave * self._walk.x * .28 - self._carry_rock.x*.35
                          - cuddle*.95 + turned*2.35*avert + self._action_offsets["head_x"].x, dt)
        head_y_target = (
            self._gy.x * 1.35 + sleepy * 1.5 + breath * .28
            - happy * .45 - self._drag.x * 1.1 - cuddle*.8 + self._landing.x*.65
            + self._nod.x - self._stretch.x * .75
            + pout*(3.25*brace-1.6*avert) + self._action_offsets["head_y"].x
        )
        if emo_head_y:
            head_y_target += emo_head_y
        self._head_y.step(head_y_target, dt)

        bob = self._body_bob()
        vertical_velocity = (bob - self._previous_bob) / dt if dt > 0.0 else 0.0
        if not self._has_bob_velocity:
            # 首帧对齐初速度，消除呼吸曲线在 t=0 非零斜率引发的 O(1/dt) 人工冷启动脉冲
            self._previous_bob = bob
            self._previous_bob_velocity = vertical_velocity
            self._has_bob_velocity = True
            vertical_acceleration = 0.0
        else:
            # 带宽受限精确一阶滤波微分器：对任意 dt 均保持量纲 px/s^2、总冲量守恒且不随 1/dt 发散
            rate = -math.expm1(-dt / self._BOB_ACCEL_TAU) / dt if dt > 0.0 else 0.0
            vertical_acceleration = (vertical_velocity - self._previous_bob_velocity) * rate
            self._previous_bob = bob
            self._previous_bob_velocity += vertical_acceleration * dt
        self._vertical_inertia.step(_clamp(vertical_acceleration+self._carry_y.v*.12, -180, 180), dt)
        # 发根接收身体加减速、拎动惯性与步伐轻弹，逐节延迟向发梢传导
        turn_velocity = self._turn.v+self._action_offsets["turn"].v+.55*self._look_yaw.v
        inertia = _clamp(-self._speed.v*.016 - self._carry.v*.012 - self._body.v*.062
                         - self._head.v*.055 - turn_velocity*.75, -10.0, 10.0)
        gust = 2.1 + .85*math.sin(self.time*1.54) + .45*math.sin(self.time*.63 + 1.3) if breeze else 0.
        wind_lag = -self._speed.x*.018 - self._carry.x*.032*self._drag.x + gust
        for chain, side in ((self._hair_l, -1.0), (self._hair_r, 1.0)):
            parents = [(spring.x, spring.v) for spring in chain]
            for index, spring in enumerate(chain):
                if index == 0:
                    target = (inertia + wind_lag + side*self._drag.x*1.4
                              + side*self._vertical_inertia.x*.011 + side*breath*.06)
                else:
                    parent_x, parent_v = parents[index-1]
                    target = parent_x*.74 - parent_v*.023
                clamped_target = _clamp(target, -12.0, 12.0)
                spring.step(clamped_target, dt)
                # 仅在肉眼不可察觉的静息微尘区（<0.08° 且 <0.35°/s）施加极微空气黏性收尾，
                # 避免低阻尼末节 1e-4 级数值拖尾，同时 100% 保留拖拽/转身/急停的完整轻盈余震
                err = abs(spring.x - clamped_target)
                spd = abs(spring.v)
                if err < 0.08 and spd < 0.35:
                    quiet_w = (1.0 - err / 0.08) * (1.0 - spd / 0.35)
                    spring.v *= (1.0 - 0.012 * quiet_w)
                spring.limit(18.0)
        # 修复双袖反相鼓胀：行走时左右振袖同向随惯性滞后飘摆，拎起时受重力自然微垂
        sleeve_sway = math.sin((self._phase - .16) * math.tau) * self._walk.x * 3.4
        sleeve_wind = (-_clamp(self._speed.x * .05, -2.0, 2.0) * self._walk.x
                       - _clamp(self._carry.x * .045, -4.5, 4.5) * self._drag.x + gust*.32)
        self._sleeve_l.step(sleeve_sway + sleeve_wind - self._body.x * .25
                            + self._drag.x * 4.0 - happy * .9, dt)
        self._sleeve_r.step(sleeve_sway + sleeve_wind - self._body.x * .25
                            - self._drag.x * 4.0 + happy * .9, dt)
        for cloth, arm, sleeve, wrist, side in (
            (self._cloth_l, self._gesture_l, self._sleeve_l, self._wrist_l, -1),
            (self._cloth_r, self._gesture_r, self._sleeve_r, self._wrist_r, 1),
        ):
            trailing = -(arm.v+ sleeve.v*.3)*.025-wrist.v*.006
            trailing += side*self._vertical_inertia.x*.002
            cloth.step(_clamp(trailing, -4.5, 4.5), dt)
            cloth.limit(4.5)
        self._update_saccade(gx, gy, sleepy, dragging)
        self._update_blink()

    def _update_pout(self, target, gaze_x):
        # A new tap as her previous expression is nearly gone gets a fresh reaction.
        if self._pout_time == 0 or (self._pout_time > 1 and self._irritation.x < .16 and target > .65):
            self._pout_side = -1.0 if gaze_x > 0 else 1.0
            self._pout_time = 0.0
            self._huff_start = None
        self._irritation.step(target, self.STEP)
        if target == 0 and self._irritation.x < .001:
            self._pout_time = self._pout_brace = self._pout_avert = self._pout_peek = 0.0
            return
        self._pout_time += self.STEP
        if (self._huff_start is None and target >= .65 and self._irritation.x >= .50
                and (not self._dragging or self.time-self._carry_start >= 3.0)):
            self._huff_start = self.time
        # Face the hand for the first beat. The arms and chin tense, then the
        # head turns away; only the eyes come back for a sidelong glare.
        t = self._pout_time
        self._pout_brace = _curve(t, ((0, 0), (.30, 1), (.46, 1), (.83, 0)))
        self._pout_avert = _smooth((t-.40)/.52)
        self._pout_peek = _smooth((t-1.30)/.43) * (1-.75*_smooth((t-2.65)/.74))
        if target > 0:
            if self._pending_action == "headpat":
                self._pending_action = None
            if self._action_name == "headpat":
                self._begin_action_blend()
                self._action_name = "none"

    def _update_carry(self, dragging):
        if dragging and not self._dragging:
            self._carry_start = self.time
            self._release_start = None
            # Preserve spring positions and velocities when a touch interrupts
            # an authored action; never replay the interrupted action on release.
            self._begin_action_blend()
            self._action_name = "none"
            self._settle_queue.clear()
            self._settle_segment = None
            for springs, foot, velocity in zip(self._carry_feet, self._feet, self._foot_velocities):
                for spring, value, rate in zip(springs, foot, velocity):
                    spring.x, spring.v = value, _clamp(rate, -60, 60)
        elif not dragging and self._dragging:
            self._release_start = self.time
        self._dragging = dragging
        if dragging:
            self._pending_action = None
        landing = 0.0
        if self._release_start is not None:
            elapsed = self.time-self._release_start
            landing = _curve(elapsed, ((0, 0), (.30, 2.6), (.46, .4), (.64, -.9), (.96, 0)))
        self._landing.step(landing, self.STEP)

    def _update_carried_feet(self):
        # Blend directly from the last walking foot state into a hanging pose.
        # Do not use the grounded corrective-step routine while held.
        previous = [foot[:] for foot in self._feet]
        for springs in self._carry_feet:
            for spring in springs:
                spring.step(0.0, self.STEP)
        self._feet = [[springs[0].x, min(0.0, springs[1].x), springs[2].x]
                      for springs in self._carry_feet]
        self._foot_velocities = [[(value-old)/self.STEP for value, old in zip(foot, prior)]
                                 for foot, prior in zip(self._feet, previous)]
        self._was_moving = False

    def _breath(self):
        phase = self.time * 1.55 + .025 * math.sin(self.time * .18)
        return .97 * math.sin(phase) + .025 * math.sin(phase * 2.0)

    def _body_bob(self):
        sleepy = _clamp(self._expression["sleepy"].x, 0, 1)
        happy = _clamp(self._expression["happy"].x, 0, 1)
        walk = _clamp(self._walk.x, 0, 1)
        bob = self._breath()*(.62+sleepy*.35)-walk*(1-math.cos(self._phase*math.tau*2.0))*.62
        return (bob+happy*math.sin(self.time*2.0)*.32-self._drag.x*5.0+self._landing.x
                + self._pout_brace*self._irritation.x
                -self._stretch.x*.9+self._action_offsets["bob"].x)

    def _begin_action_blend(self):
        if any(abs(value) > .0001 for value in self._last_action_targets.values()):
            self._action_blend_from = self._last_action_targets.copy()
            self._action_blend_start = self.time
        else:
            self._action_blend_from = None

    def _update_action(self):
        if self._pending_action == "hug_fufu" and self._action_name == "hug_fufu":
            # A manual replay begins after setting down the toy currently in
            # her hands, so the first frame never teleports it out of the hug.
            self.cancel_fufu()
            self._pending_action = "hug_fufu"
        waiting_for_release = self._pending_action == "hug_fufu" and self._fufu_release is not None
        if self._pending_action and not waiting_for_release:
            if self._pending_action != "blink" or self._pending_action_strength > 1.0:
                self._release_idle_prop()
            if self._action_name == "hug_fufu" and self._pending_action != "hug_fufu":
                self.cancel_fufu()
            elif self._pending_action == "hug_fufu":
                self._fufu_release = None
            if self._pending_action == "blink":
                if self._pending_action_strength > 1.0:
                    # A deliberate blink must remain readable even in the middle
                    # of a natural blink or a closed-eye yawn.  Start from the
                    # actual combined eyelid pose, not a discontinuous reset.
                    self._explicit_blink_from = self._eye_closure()
                    self._begin_action_blend()
                    self._explicit_blink_prepare = .42 if self._explicit_blink_from > .15 else 0.0
                    self._explicit_blink_duration = self._explicit_blink_prepare+.57
                    self._explicit_blink_start = self.time
                    self._action_name = "none"  # Existing action springs ease out.
                    self._blink_start = None
                    self._double_blink = False
                    self._blink = 0.0
                    self._next_blink = self.time+self._explicit_blink_duration+self.rng.uniform(2.5, 6.0)
                elif self._blink_start is None and self._explicit_blink_start is None:
                    self._next_blink = self.time
            else:
                self._begin_action_blend()
                self._action_name = self._pending_action
                self._action_start = self.time
                self._active_action_strength = self._pending_action_strength
                if self._action_name == "hug_fufu":
                    # Head and hands must meet the toy at the same place in the preview.
                    self._active_action_strength = 1.
                    if self._blink_start is None and self._explicit_blink_start is None:
                        self._next_blink = self.time + 1.85
            self._pending_action = None
        left = right = mouth = nod = stretch = envelope = wrist_l = wrist_r = smile = 0.0
        offsets = {name: 0.0 for name in self._action_offsets}
        if self._action_name != "none":
            elapsed = self.time - self._action_start
            duration = self.ACTION_DURATIONS[self._action_name]
            if elapsed >= duration:
                self._action_name = "none"
            else:
                envelope = _smooth(elapsed / .25) * _smooth((duration - elapsed) / .45)
                yield_factor = (1-.85*_clamp(self._walk.x, 0, 1)) * (1-.8*_clamp(self._drag.x, 0, 1))
                if self._action_name == "greet":
                    lift = _curve(elapsed, ((0, 0), (.15, .10), (.50, 1), (1.60, 1), (2.1, 0)))
                    prep = _curve(elapsed, ((0, 0), (.16, 1), (.40, 0), (2.1, 0)))
                    right, left, mouth = 7.8*lift, 1.1*lift*yield_factor, .15*lift
                    wave_echo = 0.0
                    if .50 < elapsed < 1.60:
                        u = (elapsed-.50)/1.10
                        window = _smoother(u/.12)*_smoother((1-u)/.12)
                        wave_echo = math.sin(math.tau*2*u)*window
                        wrist_r = 5.0*wave_echo
                    # 挥手时配合俏皮歪头、反向重心侧倾与笑眼微弯，告别僵硬独臂
                    offsets.update(
                        body_angle=(-.58*lift + .20*wave_echo)*yield_factor,
                        head_angle=(2.0*lift + .42*wave_echo)*yield_factor,
                        head_x=.35*lift*yield_factor,
                        head_y=(.30*prep - .25*lift)*yield_factor,
                        turn=.10*lift*yield_factor,
                        bob=(.32*prep - .38*lift)*yield_factor,
                        eyes=.09*lift*yield_factor,
                    )
                elif self._action_name == "nod":
                    # 微仰预备接清脆双连点（嗯、嗯♪），配合柔和俯身与垂睑，避免生硬缩脖
                    dip = _curve(elapsed, ((0, 0), (.12, -.08), (.52, 1.0),
                                           (.80, .36), (1.04, .68), (1.35, 0)))
                    nod = 2.35 * max(0.0, dip) * _smooth((duration - elapsed) / .26)
                    accent = max(0.0, dip)
                    left, right = .75*accent*yield_factor, -.75*accent*yield_factor
                    offsets.update(
                        body_angle=.52*accent*yield_factor,
                        head_angle=.45*dip*yield_factor,
                        bob=.42*dip*yield_factor,
                        eyes=.24*accent*yield_factor,
                    )
                elif self._action_name == "stretch":
                    # 舒展攀升 → 眯眼仰头保持 → 呼气落肩微沉
                    reach = _curve(elapsed, ((0, 0), (.16, -.08), (.58, .94),
                                             (1.45, 1.0), (1.82, .92), (2.35, -.10), (2.8, 0)))
                    up = max(0.0, reach)
                    relax = max(0.0, -reach)
                    stretch = up
                    left = (-5.8*up + 1.4*relax)
                    right = (5.8*up - 1.4*relax)
                    mouth = .13*up
                    offsets.update(
                        head_angle=-1.5*up*yield_factor,
                        body_angle=-.35*up*yield_factor,
                        bob=.55*relax*yield_factor,
                        eyes=(.74*up + .15*relax)*yield_factor,
                    )
                elif self._action_name == "hug_fufu":
                    _, lift, nuzzle, grip, press, left_hand, settled = self._fufu_channels()
                    # 捧起与放下时的轻俯弧线，消除僵硬直立
                    reach = _curve(elapsed, ((0, 0), (.78, .85), (1.35, .62), (2.15, .18),
                                             (6.55, .15), (7.65, .72), (8.25, .48), (8.93, 0)))
                    # 入怀端详期（1.5s~3.0s）与抬脸期（6.1s~7.3s）的温柔偏头与抱怀轻晃，彻底告别木偶罚站
                    admire = _curve(elapsed, ((1.25, 0), (1.95, -1.0), (3.15, 0),
                                              (6.10, 0), (6.68, -.72), (7.35, 0)))
                    cradle = (math.sin((elapsed - 1.35) * 2.55)
                              * _smooth((elapsed - 1.20) / .55) * _smooth((7.40 - elapsed) / .75))
                    # 贴脸期间轻柔蹭动两下，让怀抱充满生命呼吸感
                    rub = math.sin((elapsed - 3.75) * 3.4) * nuzzle * _smooth((elapsed - 3.65) / .45)
                    # The neck begins following the cradling wrists. The lids
                    # close as the plush travels the last distance to her cheek.
                    lean = nuzzle + .27*settled*(1.-nuzzle)
                    snuggle_shut = _smoother((nuzzle - .12) / .52) * _smoother((6.18 - elapsed) / .26)
                    eyes = snuggle_shut
                    warm_glow = _smooth((elapsed - .28) / .65) * _smooth((8.55 - elapsed) / .75)
                    offsets.update(
                        head_angle=1.15*reach + 2.35*admire + 5.65*lean + .85*press + .65*rub + .45*cradle,
                        head_x=.45*reach + .55*admire + 2.45*lean + .38*rub + .35*cradle,
                        head_y=2.35*reach + 1.15*abs(admire) + 3.25*lean + .68*press,
                        body_angle=.68*reach + .82*lean + .62*cradle + .25*rub,
                        bob=1.18*reach - .38*lift + .25*abs(cradle),
                        gaze_x=.18*admire + .26*nuzzle + .08*cradle,
                        gaze_y=.38*reach + .24*lift*(1 - .5*snuggle_shut),
                        turn=.08*admire + .12*nuzzle + .05*cradle,
                        eyes=eyes,
                    )
                    left, right = 3.2*left_hand, -3.6*grip
                    smile = _clamp(.42*warm_glow + .22*lift + .28*nuzzle, 0, .92)
                elif self._action_name == "headpat":
                    # Lean under the hand, then roll the other cheek toward it
                    # as the head lifts. The sleeves unfold after the turn.
                    press = _curve(elapsed, ((0, 0), (.28, .35), (.68, 1),
                                             (1.55, 1), (2.20, .16), (2.6, 0)))
                    relax = _curve(elapsed, ((0, 0), (.30, .1), (.80, 1),
                                             (1.65, 1), (2.6, 0)))
                    nuzzle = _curve(elapsed, ((0, 0), (1.30, 0), (1.95, 1),
                                              (2.15, .92), (2.60, 0)))
                    offsets.update(head_y=4.7*press, head_angle=-4.0*relax+5.2*nuzzle,
                                   head_x=-.8*relax+2.2*nuzzle,
                                   body_angle=-.28*relax, bob=.65*press,
                                   gaze_y=.10*press, eyes=.52*relax)
                    offsets = {key: value*yield_factor for key, value in offsets.items()}
                    left, right = 4.8*relax*yield_factor, -4.8*relax*yield_factor
                    mouth, smile = .035*relax*yield_factor, .64*relax*yield_factor
                else:
                    offsets, left, right, mouth, wrist_l, wrist_r = self._authored_action(
                        self._action_name, elapsed, envelope)
                    # A kimono flourish yields to walking and being carried.
                    offsets = {key: value*yield_factor for key, value in offsets.items()}
                    left, right, mouth = left*yield_factor, right*yield_factor, mouth*yield_factor
                    wrist_l, wrist_r = wrist_l*yield_factor, wrist_r*yield_factor
        strength = self._active_action_strength
        left, right = _clamp(left*strength, -16, 16), _clamp(right*strength, -16, 16)
        mouth = _clamp(mouth*strength, 0, .82)
        smile = _clamp(smile*strength, 0, .95)
        wrist_l, wrist_r = _clamp(wrist_l*strength, -9, 9), _clamp(wrist_r*strength, -9, 9)
        # 手动点头适度增强幅度但保持颈部自然比例，不产生缩脖畸变
        nod_gain = strength if strength <= 1 else 1+1.65*(strength-1)
        nod = _clamp(nod*nod_gain, 0, 6.2)
        stretch *= strength
        original_lift = offsets["lift"]
        lifted = _clamp(original_lift*strength, -9, 0)
        offsets = {key: value*strength for key, value in offsets.items()}
        # Preserve one common vertical trajectory for the body and both feet.
        offsets["bob"] += lifted-original_lift*strength
        offsets["lift"] = lifted
        limits = {"body_angle": (-3.2, 3.2), "head_angle": (-7, 7), "head_x": (-3, 3),
                  "head_y": (-8, 8), "gaze_x": (-.7, .7), "gaze_y": (-.7, .7),
                  "turn": (-.45, .45), "bob": (-9, 3), "lift": (-9, 0),
                  "foot_l": (-5.5, 5.5), "foot_r": (-5.5, 5.5), "eyes": (0, .95)}
        if self._action_name == "headpat":
            limits.update(head_angle=(-9, 9), head_y=(-8, 10))
        elif self._action_name == "hug_fufu":
            limits["eyes"] = (0, 1)
        offsets = {key: _clamp(value, *limits[key]) for key, value in offsets.items()}
        if self._action_name == "headpat":
            offsets["eyes"] = min(.84, offsets["eyes"])
        targets = {"left": left, "right": right, "mouth": mouth, "nod": nod,
                   "stretch": stretch, "wrist_l": wrist_l, "wrist_r": wrist_r, "mix": envelope,
                   "smile": smile,
                   **{"offset_"+name: value for name, value in offsets.items()}}
        if self._action_blend_from is not None:
            progress = (self.time-self._action_blend_start)/self.ACTION_BLEND_SECONDS
            weight = _smoother(progress)
            targets = {name: self._action_blend_from[name]+(value-self._action_blend_from[name])*weight
                       for name, value in targets.items()}
            if progress >= 1:
                self._action_blend_from = None
        self._last_action_targets = targets
        for name, spring in self._action_springs.items():
            spring.step(targets[name], self.STEP)

    def _authored_action(self, name, t, envelope):
        """预备动作、眼神先行、全身重心协同与柔和收势。"""
        values = {key: 0.0 for key in self._action_offsets}
        left = right = mouth = wrist_l = wrist_r = 0.0
        if name in idle_art.SCENES:
            return values, *idle_art.author(name, t, envelope, values)
        if name == "curious":
            # 眼神先行 → 头部微歪跟进 → 上半身柔和探望、双袖平衡微摆
            eye_scan = _curve(t, ((0, 0), (.28, -.08), (.78, -.40), (1.30, -.40),
                                  (1.88, .42), (2.42, .42), (3.4, 0)))
            head_scan = _curve(t, ((0, 0), (.35, -.06), (.92, -.38), (1.38, -.38),
                                   (2.02, .40), (2.48, .40), (3.4, 0)))
            body_scan = _curve(t, ((0, 0), (.42, -.04), (1.02, -.34), (1.44, -.34),
                                   (2.12, .36), (2.54, .36), (3.4, 0)))
            values.update(gaze_x=eye_scan, gaze_y=-.08*envelope, turn=head_scan*.42,
                          head_angle=head_scan*5.4, head_x=head_scan*1.4,
                          head_y=-.35*envelope, body_angle=body_scan*1.10,
                          bob=-.28*envelope)
            left, right = -.8*envelope-1.1*body_scan, .8*envelope-1.1*body_scan
        elif name == "sway":
            # 双袖同向滞后流淌 + 双倍频膝盖轻弹 + 柔和头摆跟随
            omega = (t-.22)*math.tau/1.65
            beat = math.sin(omega) * envelope
            follow = math.sin(omega-.38) * envelope
            bounce = (1-math.cos(omega*2.0)) * .5 * envelope
            values.update(body_angle=1.45*beat, head_angle=-.45*beat+.95*follow,
                          head_x=.42*beat, turn=.13*beat,
                          bob=-.42*envelope+.60*bounce, eyes=.10*envelope,
                          foot_l=1.4*beat, foot_r=1.4*beat)
            left, right, mouth = -1.0*envelope+2.6*follow, 1.0*envelope+2.6*follow, .11*envelope
            wrist_l, wrist_r = -2.2*follow, -2.2*follow
        elif name == "bow":
            # 汉服礼仪：双袖优雅收拢至腰封前，腰背携头部温和俯身垂眸
            bend = _curve(t, ((0, 0), (.28, -.10), (.85, 1), (1.38, 1), (2.25, 0), (2.6, 0)))
            bow_pos = max(0.0, bend)
            bow_prep = max(0.0, -bend)
            values.update(head_y=3.1*bend, head_angle=.75*bend, body_angle=.85*bend,
                          bob=.95*bend, eyes=.56*bow_pos, turn=-.06*bend)
            left = 2.8*bow_pos - .5*bow_prep
            right = -2.8*bow_pos + .5*bow_prep
        elif name == "hop":
            # 收手屈膝蓄力 → 双臂欢快外扬腾空 → 弹性屈膝落地缓冲
            crouch = _curve(t, ((0, 0), (.28, 1), (.44, 0), (1.8, 0)))
            airborne = math.sin(math.pi*(t-.40)/.70)**2 if .40 < t < 1.10 else 0.0
            landing = _curve(t, ((0, 0), (1.08, 0), (1.22, 1), (1.6, 0), (1.8, 0)))
            lift = -4.9*airborne
            values.update(bob=1.25*crouch+lift+.80*landing, lift=lift,
                          head_y=.42*crouch-.52*airborne+.28*landing,
                          head_angle=.75*airborne, foot_l=-2.1*airborne,
                          foot_r=2.1*airborne, eyes=.22*landing+.08*crouch)
            left = -4.8*airborne + 1.8*crouch + .8*landing
            right = 4.8*airborne - 1.8*crouch - .8*landing
            mouth = .24*airborne
        elif name == "yawn":
            # 右手向胸前领口轻拢掩口、微仰闭眼深吸气，尾声带软糯困倦微点
            yawn = _curve(t, ((0, 0), (.55, .15), (1.15, 1), (2.10, 1), (3.05, 0), (3.8, 0)))
            drowsy = _curve(t, ((0, 0), (2.0, 0), (2.65, 1), (3.45, 0), (3.8, 0)))
            values.update(head_angle=-2.1*yawn+.75*drowsy, head_y=-.78*yawn+.60*drowsy,
                          body_angle=-.42*yawn, bob=-.48*yawn+.32*drowsy,
                          eyes=.90*yawn+.36*drowsy, turn=-.08*yawn)
            left, right, mouth = 1.0*yawn, -4.4*yawn, .58*yawn
            wrist_r = -3.4*yawn
        elif name == "shy":
            # 双手向身前害羞拢袖捏衣角，歪头避开视线并轻轻扭捏微晃
            tilt = _curve(t, ((0, 0), (.35, -.08), (.85, 1), (1.85, 1), (3.0, 0)))
            pos_tilt = max(0.0, tilt)
            fidget = math.sin((t-.50)*4.2) * pos_tilt
            values.update(head_angle=-4.2*tilt+.42*fidget, head_y=1.35*tilt,
                          body_angle=-.52*tilt+.32*fidget, bob=.32*pos_tilt,
                          gaze_x=-.26*tilt, gaze_y=.22*tilt, turn=-.22*tilt,
                          eyes=.24*pos_tilt)
            left = 3.2*pos_tilt + .4*fidget
            right = -3.0*pos_tilt + .4*fidget
            mouth = .05*pos_tilt
        elif name == "tiptoe":
            # 轻盈踮脚拔高重心，双臂微张平衡并好奇左右眺望
            rise = _curve(t, ((0, 0), (.32, -.14), (.78, 1), (1.62, 1), (2.45, 0), (2.8, 0)))
            pos_rise = max(0.0, rise)
            peek = math.sin((t-.75)*2.8) * pos_rise
            values.update(bob=-2.2*rise, lift=-.82*pos_rise, head_y=-.62*rise,
                          head_angle=1.15*peek, body_angle=.42*peek,
                          gaze_x=.15*peek, gaze_y=-.42*rise,
                          turn=.12*rise+.07*peek, foot_l=3.4*rise, foot_r=-3.4*rise)
            left, right, mouth = -1.6*rise, 1.6*rise, .10*pos_rise
        return values, left, right, mouth, wrist_l, wrist_r

    def _update_saccade(self, gx, gy, sleepy, dragging):
        if self.time >= self._next_saccade:
            self._micro_target = (self.rng.uniform(-.065, .065), self.rng.uniform(-.032, .032))
            self._next_saccade = self.time + self.rng.uniform(1.5, 3.5)
        # Only a tiny eye movement, fading away under deliberate external gaze.
        strength = (1.0 - min(1.0, math.hypot(gx, gy) * 3.0)) * (1.0 - sleepy)
        strength *= (1.0 - _clamp(self._walk.x, 0, 1) * .9) * float(not dragging)
        self._micro_x.step(self._micro_target[0] * strength, self.STEP)
        self._micro_y.step(self._micro_target[1] * strength, self.STEP)

    def _update_feet(self, moving):
        previous = [foot[:] for foot in self._feet]
        if moving:
            raw = [self._gait_foot(self._phase), self._gait_foot(self._phase + .5)]
            if not self._was_moving:
                self._settle_queue.clear()
                self._settle_segment = None
                self._gait_correction = [[old - new for old, new in zip(foot, target)]
                                         for foot, target in zip(self._feet, raw)]
                self._gait_correction_mix = 1.0
            self._feet = [[value + correction * self._gait_correction_mix
                           for value, correction in zip(target, offset)]
                          for target, offset in zip(raw, self._gait_correction)]
            for foot in self._feet:
                foot[1] = min(0.0, foot[1])
            self._gait_correction_mix *= math.exp(-self.STEP / .12)
        else:
            if self._was_moving:
                # Land the airborne foot first; keep the supporting foot planted.
                first = min(range(2), key=lambda index: self._feet[index][1])
                self._settle_queue = [i for i in (first, 1 - first)
                                      if max(abs(v) for v in self._feet[i]) > .035]
                self._settle_segment = None
            self._advance_settle()
        self._foot_velocities = [[(value - old) / self.STEP for value, old in zip(foot, prior)]
                                 for foot, prior in zip(self._feet, previous)]
        self._was_moving = moving

    def _gait_foot(self, phase):
        phase %= 1.0
        if phase < .5:
            x = self.STRIDE * (.25 - phase)
            y, angle = 0.0, 0.0
        else:
            swing = (phase - .5) * 2.0
            # 七阶平滑起落轨迹：离地与触地瞬间速度匹配且加速度、加加速度均为零
            x = self.STRIDE*(-.25-.5*swing+_smoothest(swing))
            arch = math.sin(math.pi*swing)
            y = -4.3*arch**3
            angle = 8.8*math.sin(math.tau*swing)*arch**2
        direction = _clamp(self._direction.x, -1, 1)
        amplitude = _clamp(self._walk.x, 0, 1)
        return [x * direction * amplitude, y * amplitude, angle * direction * amplitude]

    def _advance_settle(self):
        if self._settle_segment is None:
            if not self._settle_queue:
                return
            index = self._settle_queue.pop(0)
            start = self._feet[index][:]
            velocity = self._foot_velocities[index][:]
            duration = .24 + .012 * min(8.0, abs(start[0]))
            # A supporting foot makes a short corrective step, never a slide.
            grounded = start[1] > -.12
            self._settle_segment = {
                "index": index, "start": start, "elapsed": 0.0, "duration": duration,
                "velocity": [_clamp(velocity[0], -60, 60),
                             0.0 if grounded else _clamp(velocity[1], -20, 20),
                             _clamp(velocity[2], -100, 100)],
                "arc": (1.2 + min(1.0, abs(start[0]) * .12)) if grounded else 0.0,
            }
        segment = self._settle_segment
        segment["elapsed"] += self.STEP
        u = min(1.0, segment["elapsed"] / segment["duration"])
        h00, h10 = 2*u**3 - 3*u*u + 1, u**3 - 2*u*u + u
        values = [h00 * value + h10 * segment["duration"] * velocity
                  for value, velocity in zip(segment["start"], segment["velocity"])]
        values[0] = _clamp(values[0], -12, 12)
        values[1] = _clamp(values[1] - segment["arc"] * math.sin(math.pi*u)**2, -7.5, 0.0)
        values[2] = _clamp(values[2], -20, 20)
        self._feet[segment["index"]] = values
        if u >= 1.0:
            self._feet[segment["index"]] = [0.0, 0.0, 0.0]
            self._settle_segment = None

    def _update_blink(self):
        if (self._explicit_blink_start is not None
                and self.time-self._explicit_blink_start >= self._explicit_blink_duration):
            self._explicit_blink_start = None
        if self._blink_start is None and self.time + 1e-10 >= self._next_blink:
            self._blink_start = self.time
        if self._blink_start is None:
            self._blink = 0.0
            return
        elapsed = self.time - self._blink_start
        close, hold, opening = self.BLINK_CLOSE, self.BLINK_HOLD, self.BLINK_OPEN
        if elapsed < close:
            self._blink = _smooth(elapsed / close)
        elif elapsed < close + hold:
            self._blink = 1.0
        elif elapsed < close + hold + opening:
            self._blink = 1.0 - _smooth((elapsed - close - hold) / opening)
        else:
            self._blink = 0.0
            self._blink_start = None
            if not self._double_blink and self.rng.random() < .16:
                self._double_blink = True
                self._next_blink = self.time + self.rng.uniform(.12, .22)
            else:
                self._double_blink = False
                self._next_blink = self.time + self.rng.uniform(2.5, 6.0)

    def _eye_closure(self):
        sleepy = _clamp(self._expression["sleepy"].x, 0, 1)
        thinking = _clamp(self._expression["thinking"].x, 0, 1)
        rest = .95*sleepy+.055*thinking
        if self._ai_emotion_active_flag:
            emo_droop = _clamp(self._ai_emotion_out_posture["eye_droop"], 0.0, 0.45)
            if emo_droop > 0.0:
                rest = 1.0 - (1.0 - rest) * (1.0 - emo_droop)
        rest = 1-(1-rest)*(1-_clamp(self._action_offsets["eyes"].x, 0, 1))
        rest *= 1-self._irritation.x  # Release the smiling headpat lids but keep natural blinks.
        ambient = _clamp(1-(1-self._blink)*(1-rest), 0, 1)
        if self._explicit_blink_start is None:
            return ambient
        elapsed = self.time-self._explicit_blink_start
        prepare = self._explicit_blink_prepare
        if prepare and elapsed < .30:
            return self._explicit_blink_from*(1-_smooth(elapsed/.30))
        if elapsed < prepare:
            return 0.0
        elapsed -= prepare
        initial = 0.0 if prepare else self._explicit_blink_from
        if elapsed < .11:
            return initial+(1-initial)*_smooth(elapsed/.11)
        if elapsed < .17:
            return 1.0
        if elapsed < .37:
            return 1-_smooth((elapsed-.17)/.20)
        return ambient*_smooth((elapsed-.37)/.20)

    def _pose(self):
        sleepy = _clamp(self._expression["sleepy"].x, 0.0, 1.0)
        happy = _clamp(self._expression["happy"].x, 0.0, 1.0)
        walk = _clamp(self._walk.x, 0.0, 1.0)
        breath = self._breath()
        bob = self._body_bob()
        blink = self._eye_closure()
        explicit_mix = (1-_smooth((self.time-self._explicit_blink_start-self._explicit_blink_duration+.20)/.20)
                        if self._explicit_blink_start is not None else 0.0)
        lift = self._action_offsets["lift"].x
        drag = _clamp(self._drag.x, 0.0, 1.0)
        feet_drag = drag
        if not self._dragging and self._release_start is not None:
            feet_drag *= 1-_smooth((self.time-self._release_start)/.45)
        cuddle = _clamp(self._cuddle.x, 0.0, 1.0)
        carried_blink = .07+.93*self._blink
        drag_dangle = (_clamp(-self._carry.x * .065, -11.0, 11.0)-self._carry_rock.x*2.0)*feet_drag
        # While held, the window's world position is free, so feet can hang
        # below the old standing line: ~8.5 px below the lifted hem.  Ground
        # contact is restored continuously by the same carry envelope on release.
        left, right = ([foot[0] + drag_dangle*.38,
                        foot[1] + lift - bob * walk + (3.5+self._carry_sag.x)*feet_drag, foot[2]] for foot in self._feet)
        left[2] += self._action_offsets["foot_l"].x + (9.0 * feet_drag + drag_dangle)
        right[2] += self._action_offsets["foot_r"].x + (-9.0 * feet_drag + drag_dangle)
        pout = _clamp(self._irritation.x, 0, 1)
        tuck = pout*feet_drag
        # Wind up one knee, flick that foot out once, then tuck it back. On
        # release, finish landing from the actual pose without starting a kick.
        held_until = self.time if self._release_start is None else self._release_start
        kick = tuck*_curve(held_until-self._carry_start, ((3.84, 0), (4.12, -.44), (4.45, 1),
                                                         (4.56, .87), (4.96, -.08), (5.17, 0)))
        for foot, side in ((left, 1), (right, -1)):
            foot[0] += tuck*side*(1.65 + .35*self._carry_rock.x)
            foot[1] -= tuck*(3.1 + side*(.85 + .50*self._carry_rock.x))
            foot[2] -= tuck*side*14.5
            if side == self._pout_side:
                foot[0] -= side*6.55*kick
                foot[1] += 5.3*kick
                foot[2] += side*15*kick
        carry_tuck = 6.5*drag
        nestled_cuff = cuddle*(1.45+.25*breath)
        sleeve_tuck = 11.6 + .85*drag + 2.9*self._pout_brace + .30*breath
        leading_cuff = self._pout_side*(2.2*self._pout_avert-.6*self._pout_peek)
        huff_age = (self.time-self._huff_start)/.74 if self._huff_start is not None else 0.0
        show, lift_toy, nuzzle, grip, press, left_hand, settled = self._fufu_channels()
        ear_l = self._fufu_ear_l.x - (5.5*lift_toy - 8*nuzzle)
        ear_r = self._fufu_ear_r.x - (-6.8*lift_toy - 8*nuzzle)
        scene, scene_time, shown, retreat = self._idle_scene_frame()
        shown *= (1-drag)*(1-pout)
        skirt_raise = skirt_sweep = 0.
        curl = 0.
        if scene == idle_art.Scene.SKIRT:
            skirt_raise, skirt_sweep = idle_art.skirt_gesture(scene_time)
            skirt_raise *= shown
            skirt_sweep *= shown
            curl = -2.1*idle_art.skirt_gesture(scene_time-.24)[1]*shown
            left[0] += 8.4*skirt_sweep
            right[0] += 5.3*skirt_sweep
            left[1] -= 7.2*max(0.,skirt_sweep)
            right[1] -= 7.2*max(0.,-skirt_sweep)
        watch = self._action_offsets["gaze_x"].x*shown
        emo_gx = self._ai_emotion_out_posture["gaze_x"] if self._ai_emotion_active_flag else 0.0
        emo_gy = self._ai_emotion_out_posture["gaze_y"] if self._ai_emotion_active_flag else 0.0
        gaze_x_val = self._gx.x + self._micro_x.x + self._action_offsets["gaze_x"].x
        gaze_y_val = self._gy.x + self._micro_y.x + self._action_offsets["gaze_y"].x
        if emo_gx:
            gaze_x_val += emo_gx
        if emo_gy:
            gaze_y_val += emo_gy
        emo_ch = self._ai_emotion_out
        return Pose(
            time=self.time, breath=breath, bob=bob, body_angle=self._body.x,
            head_angle=self._head.x, head_x=self._head_x.x, head_y=self._head_y.x,
            look_yaw=_clamp(self._look_yaw.x + .80*watch, -1, 1),
            look_eyes=_clamp(self._look_target-.3*self._look_yaw.x + .70*watch, -1, 1),
            gaze_x=_clamp(gaze_x_val, -1, 1),
            gaze_y=_clamp(gaze_y_val, -1, 1),
            blink=blink*(1-drag)+carried_blink*drag,
            walk_phase=self._phase, walk_mix=walk,
            left_foot_x=left[0], left_foot_y=left[1], left_foot_angle=left[2],
            right_foot_x=right[0], right_foot_y=right[1], right_foot_angle=right[2],
            hair_left=tuple(s.x+(j+1)*.60*curl for j,s in enumerate(self._hair_l)),
            hair_right=tuple(s.x+(j+1)*.67*curl for j,s in enumerate(self._hair_r)),
            sleeve_left=self._sleeve_l.x, sleeve_right=self._sleeve_r.x,
            turn=_clamp(self._turn.x + self._action_offsets["turn"].x, -1, 1),
            gesture_l=(self._gesture_l.x+carry_tuck+nestled_cuff)*(1-pout) + pout*(sleeve_tuck+leading_cuff),
            gesture_r=(self._gesture_r.x-carry_tuck+nestled_cuff)*(1-pout) - pout*(sleeve_tuck-leading_cuff),
            mouth_open=_clamp(self._mouth.x*(1-drag), 0, 1),
            mouth_width=_clamp(self._mouth_width.x, 0.76, 1.18),
            action_mix=_clamp(max(self._action_mix.x, explicit_mix, drag, pout, abs(self._landing.x)), 0, 1),
            wrist_l=_clamp(self._wrist_l.x-pout*(2.5+3.9*self._pout_brace), -9, 9),
            wrist_r=_clamp(self._wrist_r.x+pout*(2.5+3.9*self._pout_brace), -9, 9),
            cloth_l=_clamp(self._cloth_l.x, -4.5, 4.5), cloth_r=_clamp(self._cloth_r.x, -4.5, 4.5),
            carry_mix=drag,
            touch_smile=(1-pout)*_clamp(self._touch_smile.x*(1-drag)+cuddle, 0, 1),
            cuddle=cuddle,
            cuddle_eyes=self._held_smile_eyes is True,
            fufu_show=show, fufu_lift=lift_toy, fufu_nuzzle=nuzzle, fufu_grip=grip, fufu_support=left_hand,
            fufu_preparing=self._action_name=="hug_fufu" and not grip,
            fufu_settle=settled,
            fufu_press=press, fufu_ear_l=ear_l*show, fufu_ear_r=ear_r*show,
            idle_scene=scene, idle_elapsed=scene_time, idle_visibility=shown, idle_release=retreat,
            skirt_raise=skirt_raise, skirt_sweep=skirt_sweep,
            irritation=pout,
            huff=self._pout_side*huff_age if 0 < huff_age < 1 else 0.0,
            emotion_blush=emo_ch["blush"],
            emotion_smile=emo_ch["smile"],
            emotion_brow=emo_ch["brow"],
            emotion_eye_soft=emo_ch["eye_soft"],
            emotion_pout=emo_ch["pout"],
            emotion_surprise=emo_ch["surprise"],
        )

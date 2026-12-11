"""Select the performance while keeping a single copy of Miku's daily puppet."""
from __future__ import annotations

import dataclasses
import math
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QImage, QPainter

from render_effects import apply_directional_rim_light
from sing_audio import BEAT_SECONDS, LOOP_SECONDS
from sleep_performance import SLEEP_SECONDS, SleepPerformance
from song_performance import SongPerformance, performance_pose

__all__ = [
    "ActivityRenderer",
    "BEAT_SECONDS",
    "DynamicSongPerformance",
    "LOOP_SECONDS",
    "SING_TIER_MOTION_GAINS",
    "SLEEP_SECONDS",
    "modulate_sing_pose",
    "resolve_sing_motion_gain",
]

SING_TIER_MOTION_GAINS: dict[str, float] = {
    "ballad": 0.72,
    "groovy": 1.00,
    "chorus": 1.25,
}


def resolve_sing_motion_gain(
    intensity_tier: str | None = None,
    intensity: float | None = None,
) -> float:
    """将唱歌三档曲风与平滑能量标量映射为动作幅度增益（ballad: 0.72× / groovy: 1.00× / chorus: 1.25×）。"""
    tier_key = str(intensity_tier).strip().lower() if isinstance(intensity_tier, str) else ""
    has_tier = tier_key in SING_TIER_MOTION_GAINS

    has_intensity = False
    u = 0.5
    if intensity is not None:
        try:
            raw = float(intensity)
            if math.isfinite(raw):
                u = max(0.0, min(1.0, raw))
                has_intensity = True
        except (TypeError, ValueError):
            has_intensity = False

    if not has_tier and not has_intensity:
        return 1.0
    if has_tier and not has_intensity:
        return SING_TIER_MOTION_GAINS[tier_key]

    if u <= 0.5:
        cont_gain = 0.72 + (1.00 - 0.72) * (u / 0.5)
    else:
        cont_gain = 1.00 + (1.25 - 1.00) * ((u - 0.5) / 0.5)

    if not has_tier:
        return cont_gain
    tier_gain = SING_TIER_MOTION_GAINS[tier_key]
    return 0.70 * tier_gain + 0.30 * cont_gain


def modulate_sing_pose(pose, gain_scale: float):
    """按曲风幅度增益平滑调制汉服唱歌姿态（完整保留唇形、眨眼与基础头倾基准）。"""
    try:
        g = float(gain_scale)
    except (TypeError, ValueError):
        return pose
    if not math.isfinite(g) or abs(g - 1.0) <= 1e-4:
        return pose
    g = max(0.55, min(1.50, g))
    return dataclasses.replace(
        pose,
        body_angle=pose.body_angle * g,
        bob=pose.bob * g,
        head_angle=-1.5 + (pose.head_angle + 1.5) * g,
        head_x=-1.15 + (pose.head_x + 1.15) * g,
        hair_left=tuple(v * g for v in pose.hair_left),
        hair_right=tuple(v * g for v in pose.hair_right),
        gesture_l=pose.gesture_l * g,
        gesture_r=pose.gesture_r * g,
        wrist_l=pose.wrist_l * g,
        wrist_r=pose.wrist_r * g,
        sleeve_left=pose.sleeve_left * g,
        sleeve_right=pose.sleeve_right * g,
        cloth_l=pose.cloth_l * g,
        cloth_r=pose.cloth_r * g,
    )


class _SingMotionSmoother:
    """汉服唱歌双时间常数防抖滤波器：口型保留快响应，躯干/头部/手臂/发丝与鼓点做自然惯性平滑。

    - ``body_level``：慢乐句包络（上升 0.32s / 下降 0.62s），彻底滤除 5–15Hz 高频音节与军鼓抽动；
    - ``beat_pulse``：平滑起势鼓点（上升 0.055s / 释放 0.22s，柔和系数 0.62），消除 0ms 阶跃瞬移；
    - ``gain``：三档曲风增益平滑（0.45s），消除切档跳变；
    - 静态单帧或时间未推进（``dt <= 1e-4``）时直通目标值，保持离线单元测试完全确定性。
    """

    BODY_TAU_UP = 0.32
    BODY_TAU_DOWN = 0.62
    BEAT_TAU_UP = 0.055
    BEAT_TAU_DOWN = 0.22
    BEAT_LIVE_SCALE = 0.62
    GAIN_TAU = 0.45
    SCORE_NEUTRAL_BODY_LEVEL = (1.0 - 0.24) / 1.14  # ~0.6667，对应内置乐谱 motion_gain=1.0

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._last_elapsed: float | None = None
        self._body_level: float | None = None
        self._beat: float = 0.0
        self._gain: float = 1.0

    def step(
        self,
        elapsed: float,
        sound_level: float | None,
        beat_pulse: float,
        target_gain: float,
    ) -> tuple[float | None, float, float]:
        try:
            t = float(elapsed)
            if not math.isfinite(t):
                t = 0.0
        except (TypeError, ValueError):
            t = 0.0
        try:
            raw_bp = float(beat_pulse or 0.0)
            bp = max(0.0, min(1.0, raw_bp)) if math.isfinite(raw_bp) else 0.0
        except (TypeError, ValueError):
            bp = 0.0
        lvl = None
        if sound_level is not None:
            try:
                raw_lvl = float(sound_level)
                lvl = max(0.0, min(1.0, raw_lvl)) if math.isfinite(raw_lvl) else 0.0
            except (TypeError, ValueError):
                lvl = 0.0
        g = max(0.55, min(1.50, float(target_gain)))

        prev_t = self._last_elapsed
        dt = (t - prev_t) if prev_t is not None else 0.0
        # 首次调用、静态同帧测试（dt <= 1e-4）或长时间中断/时间倒跳（dt > 0.5 / dt < 0）：直通初始化
        if prev_t is None or dt <= 1e-4 or dt > 0.5:
            self._last_elapsed = t
            self._body_level = lvl
            self._beat = bp
            self._gain = g
            return lvl, bp, g

        self._last_elapsed = t

        # 1) 躯干/头部/手臂/发丝使用慢包络，并与口型快包络彻底解耦
        if lvl is None:
            if self._body_level is not None:
                alpha_n = 1.0 - math.exp(-dt / self.BODY_TAU_DOWN)
                self._body_level += (self.SCORE_NEUTRAL_BODY_LEVEL - self._body_level) * alpha_n
                if abs(self._body_level - self.SCORE_NEUTRAL_BODY_LEVEL) < 0.015:
                    self._body_level = None
        else:
            if self._body_level is None:
                self._body_level = self.SCORE_NEUTRAL_BODY_LEVEL
            tau_b = self.BODY_TAU_UP if lvl >= self._body_level else self.BODY_TAU_DOWN
            alpha_b = 1.0 - math.exp(-dt / tau_b)
            self._body_level += (lvl - self._body_level) * alpha_b

        # 2) 鼓点脉冲施加平滑起势与自然回弹，避免 0ms 瞬跳抽搐
        bp_target = bp * self.BEAT_LIVE_SCALE
        tau_p = self.BEAT_TAU_UP if bp_target >= self._beat else self.BEAT_TAU_DOWN
        alpha_p = 1.0 - math.exp(-dt / tau_p)
        self._beat += (bp_target - self._beat) * alpha_p
        if self._beat < 0.002 and bp_target == 0.0:
            self._beat = 0.0

        # 3) 三档曲风幅度增益平滑过渡
        alpha_g = 1.0 - math.exp(-dt / self.GAIN_TAU)
        self._gain += (g - self._gain) * alpha_g

        return self._body_level, self._beat, self._gain


class DynamicSongPerformance(SongPerformance):
    """支持三档曲风动态幅度增益与双时间常数防抖滤波的汉服唱歌舞台，完全兼容 SongPerformance。"""

    def __init__(self, assets_dir, puppet=None):
        super().__init__(assets_dir, puppet=puppet)
        self._smoother = _SingMotionSmoother()

    def clear_buffers(self):
        super().clear_buffers()
        self._smoother.reset()

    def sample_smoothed_pose(
        self,
        elapsed,
        sound_level=None,
        beat_pulse=0.0,
        *,
        intensity_tier=None,
        intensity=None,
        motion_gain=None,
        mouth_width=None,
    ):
        """计算经防抖平滑与三档曲风调制后的唱歌姿态（便于渲染与动力学测试复用）。"""
        if motion_gain is not None:
            try:
                target_gain = float(motion_gain)
                if not math.isfinite(target_gain):
                    target_gain = 1.0
            except (TypeError, ValueError):
                target_gain = 1.0
            target_gain = max(0.55, min(1.50, target_gain))
        elif intensity_tier is not None or intensity is not None:
            target_gain = resolve_sing_motion_gain(intensity_tier, intensity)
        else:
            target_gain = 1.0

        body_lvl, smooth_bp, smooth_gain = self._smoother.step(
            elapsed, sound_level, beat_pulse, target_gain,
        )
        base_pose = performance_pose(
            elapsed,
            sound_level,
            beat_pulse=smooth_bp,
            body_level=body_lvl,
            mouth_width=mouth_width,
        )
        return modulate_sing_pose(base_pose, smooth_gain), body_lvl, smooth_bp, smooth_gain

    def render(
        self,
        size,
        elapsed,
        dpr=1.,
        sound_level=None,
        beat_pulse=0.0,
        lighting_profile=None,
        *,
        intensity_tier=None,
        intensity=None,
        motion_gain=None,
        mouth_width=None,
    ):
        pose, body_lvl, smooth_bp, smooth_gain = self.sample_smoothed_pose(
            elapsed,
            sound_level=sound_level,
            beat_pulse=beat_pulse,
            intensity_tier=intensity_tier,
            intensity=intensity,
            motion_gain=motion_gain,
            mouth_width=mouth_width,
        )
        if abs(smooth_gain - 1.0) <= 1e-4:
            return super().render(
                size,
                elapsed,
                dpr,
                sound_level=sound_level,
                beat_pulse=smooth_bp,
                lighting_profile=lighting_profile,
                body_level=body_lvl,
                mouth_width=mouth_width,
            )

        size = max(64, int(size))
        dpr = max(1., min(4., float(dpr)))
        density = max(2., dpr)
        pw, ph = round(size * density), round((size + 14) * density)
        image = QImage(pw, ph, QImage.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(density)
        image.fill(Qt.transparent)
        use_rim = (
            lighting_profile is not None
            and getattr(lighting_profile, "enabled", False)
            and float(getattr(lighting_profile, "rim_opacity", 0.0) or 0.0) > 0.005
        )
        prev_light = getattr(self.puppet, "_active_lighting_profile", None)
        self.puppet._active_lighting_profile = lighting_profile
        try:
            p = QPainter(image)
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.translate(0, 5)
            p.scale(size / 512, size / 512)
            if not use_rim:
                self.puppet.paint(p, pose, supersampled_mesh=True)
                p.drawPicture(QPointF(0, 0), self.stand)
            else:
                has_split = hasattr(self.puppet, "_contact_shadow") and hasattr(self.puppet, "_paint_character")
                if has_split:
                    self.puppet._contact_shadow(p, pose)
                char_img = self._borrow_char_image(pw, ph, density)
                with QPainter(char_img) as cp:
                    cp.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                    cp.translate(0, 5)
                    cp.scale(size / 512, size / 512)
                    if has_split:
                        self.puppet._paint_character(cp, pose, supersampled_mesh=True)
                    else:
                        self.puppet.paint(cp, pose, supersampled_mesh=True)
                    cp.drawPicture(QPointF(0, 0), self.stand)
                guard_fn = getattr(self.puppet, "_face_guard_rect", None)
                face_guard = guard_fn(size, pose, 0.0) if callable(guard_fn) else None
                lit_char = apply_directional_rim_light(
                    char_img,
                    lighting_profile,
                    face_guard_rect=face_guard,
                    work_buffers=self._rim_buffers,
                )
                p.resetTransform()
                p.drawImage(QPointF(0.0, 0.0), lit_char)
            p.end()
        finally:
            self.puppet._active_lighting_profile = prev_light
        if density != dpr:
            image = image.scaled(
                round(size * dpr),
                round((size + 14) * dpr),
                Qt.IgnoreAspectRatio,
                Qt.SmoothTransformation,
            )
        image.setDevicePixelRatio(dpr)
        return image


class ActivityRenderer:
    def __init__(self, assets_dir, puppet=None):
        self.assets_dir = Path(assets_dir)
        self.puppet = puppet
        self._performances = {}

    def prepare(self, mode):
        if mode not in self._performances:
            if mode == "sing":
                performance = DynamicSongPerformance(self.assets_dir, puppet=self.puppet)
            elif mode == "sleep":
                performance = SleepPerformance(self.assets_dir, puppet=self.puppet)
            elif mode == "focus":
                from focus_performance import FocusPerformance
                performance = FocusPerformance(self.assets_dir, puppet=self.puppet)
            else:
                raise ValueError(f"Unknown activity: {mode}")
            self._performances[mode] = performance
        return self._performances[mode]

    def render(
        self,
        mode,
        size,
        elapsed,
        dpr=1.,
        sound_level=None,
        *,
        lamp_on=False,
        on_break=False,
        speaking=False,
        beat_pulse=0.0,
        mouth_open=None,
        mouth_width=None,
        emotion_channels=None,
        intensity_tier=None,
        intensity=None,
        motion_gain=None,
        lighting_profile=None,
        desk_tier: int = 0,
    ):
        if mode == "sing":
            sing_kwargs = {"sound_level": sound_level}
            if beat_pulse:
                sing_kwargs["beat_pulse"] = beat_pulse
            if lighting_profile is not None:
                sing_kwargs["lighting_profile"] = lighting_profile
            if intensity_tier is not None:
                sing_kwargs["intensity_tier"] = intensity_tier
            if intensity is not None:
                sing_kwargs["intensity"] = intensity
            if motion_gain is not None:
                sing_kwargs["motion_gain"] = motion_gain
            if mouth_width is not None:
                sing_kwargs["mouth_width"] = mouth_width
            return self.prepare(mode).render(size, elapsed, dpr, **sing_kwargs)
        if mode == "focus":
            kwargs = dict(lamp_on=lamp_on, on_break=on_break, speaking=bool(speaking))
            if mouth_open is not None:
                kwargs["mouth_open"] = mouth_open
            if mouth_width is not None:
                kwargs["mouth_width"] = mouth_width
            if emotion_channels is not None:
                kwargs["emotion_channels"] = emotion_channels
            if lighting_profile is not None:
                kwargs["lighting_profile"] = lighting_profile
            try:
                norm_tier = max(0, min(4, int(desk_tier or 0)))
            except (TypeError, ValueError):
                norm_tier = 0
            if norm_tier > 0:
                kwargs["desk_tier"] = norm_tier
            return self.prepare(mode).render(size, elapsed, dpr, **kwargs)
        return self.prepare(mode).render(size, elapsed, dpr)

"""居家睡衣（MV 联动）全身 Q 版皮肤核心外观协调器（动作帧包与过渡算法已拆入 miku_render/pajama_clips.py）。"""
from __future__ import annotations

import math
from pathlib import Path
import random

from PySide6.QtCore import QBuffer, QByteArray, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QImage, QImageReader, QPainter, QPixmap

from miku_render.pajama_clips import (
    PAJAMA_ACTIONS,
    PAJAMA_ACTION_LABELS,
    PAJAMA_MUSIC_ACTIONS,
    PajamaClipsMixin,
    SKINS,
    _BASE_NAMES,
    _CLIP_AUTO_MAX_PX,
    _CLIP_BUCKET_STEP,
    _CLIP_CALIBRATION,
    _CLIP_COMPACT_FRAME_LRU_MAX,
    _CLIP_COMPACT_PREFETCH_AHEAD,
    _CLIP_CROSSFADE_SPAN,
    _CLIP_EXIT_PHASE_SPEED,
    _CLIP_FRAME_LRU_MAX,
    _CLIP_MAX_PX,
    _CLIP_MIN_PX,
    _CLIP_PREFETCH_AHEAD,
    _CLIP_PREWARM_WINDOW,
    _CLIP_ZIP_LRU_MAX,
    _EMA_TAU_GAZE,
    _EMA_TAU_SOUND,
    _EMA_TAU_TOUCH,
    _ENTER_SPAN,
    _EXIT_SPAN,
    _HANDDRAWN_SCHEDULES,
    _LARGE_LAYOUT_DIFF_ACTIONS,
    _MAX_ACTION_FRAMES,
    _PAJAMA_ASSET_SUBPATH,
    _PAJAMA_SPEC,
    _PIVOT_Y,
    _SING_BALLAD_SUSTAIN_SEC,
    _SING_CHORUS_SUSTAIN_SEC,
    _SING_SWITCH_CROSSFADE_SPAN,
    _SING_TIER_SPEED,
    _SOFT_STRIPS,
    _bucket_target_px,
    _clamp,
    _clip_target_px,
    _ease_out_back,
    _ema_alpha,
    _load_frame,
    _smoothstep,
    choose_pajama_action,
    is_pajama_skin_available,
)
from motion import Pose
from pajama_rig import PajamaPuppetRig
from render_effects import apply_directional_rim_light, capture_contact_shadows, draw_contact_shadow

__all__ = [
    "PAJAMA_ACTIONS",
    "PAJAMA_ACTION_LABELS",
    "PAJAMA_MUSIC_ACTIONS",
    "PajamaSkinRenderer",
    "SKINS",
    "choose_pajama_action",
    "is_pajama_skin_available",
]


class PajamaSkinRenderer(PajamaClipsMixin):
    """居家睡衣全身 Q 版柔性渲染器，提供 60fps 脊柱微变形、动作进出过渡与分阶段动作剧本。"""

    def __init__(self, assets_root: Path):
        self.assets_root = Path(assets_root)
        self.skin_dir = self.assets_root / _PAJAMA_ASSET_SUBPATH
        self.base_frames = {}
        for name in _BASE_NAMES:
            img = _load_frame(self.skin_dir / "base" / name)
            if img is None:
                raise ValueError(f"缺少居家睡衣基础素材: {name}")
            self.base_frames[name] = img
        self._init_clip_loader_state()

        self._music_action = None
        self._music_rng = random.Random()
        self._sing_clip_action = None
        self._sing_clip_phase = 0.0
        self._sing_clip_last_t = -1.0
        self._sing_active_tier = "groovy"
        self._sing_tier_speed = 1.0
        self._sing_visual_action = None
        self._sing_tier_dwell_kind = "groovy"
        self._sing_tier_dwell_sec = 0.0
        self._sing_blend_from = None
        self._sing_blend_from_phase = 0.0
        self._sing_blend_elapsed = 0.0
        self.rig = PajamaPuppetRig(self.skin_dir / "rig") if PajamaPuppetRig.is_available(self.assets_root) else None
        self._smooth_sound = 0.35
        self._smooth_sound_last_t = -1.0
        self._smooth_gaze_x = 0.0
        self._smooth_gaze_y = 0.0
        self._smooth_touch = 0.0
        self._idle_last_phase = None
        self._rim_buffers = {}
        self.last_image = QImage()

    def __del__(self):
        try:
            self.close_clips()
        except (OSError, RuntimeError, AttributeError, TypeError):
            pass

    def _has_rig_action(self, action_key: str) -> bool:
        if self.rig is None:
            return False
        checker = {
            "mv_boxing": self.rig.has_boxing_rig,
            "mv_gaming": self.rig.has_gaming_rig,
            "mv_dj": self.rig.has_dj_rig,
            "mv_singing": self.rig.has_singing_rig,
            "mv_eating": self.rig.has_eating_rig,
            "mv_tambourine": self.rig.has_tambourine_rig,
            "mv_maracas": self.rig.has_maracas_rig,
            "mv_baseball": self.rig.has_baseball_rig,
            "mv_pet_cat": self.rig.has_pet_cat_rig,
        }.get(action_key)
        return bool(checker()) if checker is not None else False

    def has_action(self, action_key: str) -> bool:
        """判断某 MV 动作是否可用（24fps 流式动画包、真分层骨骼或序列帧任意一种就绪即可）。"""
        if action_key not in PAJAMA_ACTIONS:
            return False
        return (
            self.has_video_clip(action_key)
            or self._has_rig_action(action_key)
            or bool(self.action_frames(action_key))
        )

    def available_actions(self):
        """安全返回当前已配备有效流式动画包 (clip*.zip) 的睡衣动作键元组（缺失扩展包时返回空元组）。"""
        return tuple(key for key in PAJAMA_ACTIONS if self.has_video_clip(key))

    def reload_assets(self):
        """热重载所有基础帧、动作帧与流式动画包（用于资产精修或新立绘替换后即时刷新）。"""
        for name in _BASE_NAMES:
            img = _load_frame(self.skin_dir / "base" / name)
            if img is not None:
                self.base_frames[name] = img
        self._action_cache.clear()
        self.close_clips()

    def avatar_pixmap(self):
        """从睁眼母图裁切圆润清晰的胸像作为聊天面板头像。"""
        base = self.base_frames["idle_open"]
        crop = base.copy(QRect(44, 18, 424, 340))
        return QPixmap.fromImage(crop)

    def _choose_base_frame(self, pose, speaking, state):
        if float(pose.touch_smile or 0.0) > 0.22:
            return self.base_frames["idle_happy"]
        if speaking:
            mouth_open = float(pose.mouth_open or 0.0)
            if bool(pose.mouth_from_audio):
                return self.base_frames["idle_talk"] if mouth_open > 0.14 else self.base_frames["idle_open"]
            if mouth_open <= 0.16:
                t = float(pose.time or 0.0)
                syllable = max(0.0, 0.5 + 0.5 * math.sin(t * 13.5))
                cadence = 0.68 + 0.32 * math.sin(t * 4.7 + 0.4)
                mouth_open = max(mouth_open, 0.78 * (syllable ** 0.65) * cadence)
            if mouth_open > 0.16:
                return self.base_frames["idle_talk"]
        if state == "happy":
            return self.base_frames["idle_happy"]
        if float(pose.blink or 0.0) > 0.45:
            return self.base_frames["idle_blink"]
        return self.base_frames["idle_open"]

    @staticmethod
    def _decode_clip_image(data: bytes, bucket_px: int | None) -> QImage:
        # 使用 QImageReader 替代 QImage.fromData：PySide6 下 QImageReader.read() 释放 Python GIL；
        # 配合 setScaledSize() 在 libwebp 解码期原生降采样，且仅产出 QImage，严禁后台线程触碰绘图设备。
        ba = QByteArray(data)
        buf = QBuffer()
        buf.setData(ba)
        if not buf.open(QBuffer.ReadOnly):
            return QImage()
        try:
            reader = QImageReader(buf, b"webp")
            if bucket_px is not None:
                src_size = reader.size()
                if src_size.isValid() and (src_size.width() > bucket_px or src_size.height() > bucket_px):
                    scaled_size = src_size.scaled(bucket_px, bucket_px, Qt.KeepAspectRatio)
                    if scaled_size.isValid():
                        reader.setScaledSize(scaled_size)
            img = reader.read()
        finally:
            buf.close()
        if img.isNull():
            return QImage()
        if bucket_px is not None and (img.width() > bucket_px or img.height() > bucket_px):
            img = img.scaled(bucket_px, bucket_px, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        if img.format() != QImage.Format_ARGB32_Premultiplied:
            img = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        return img

    def _paint_soft_sprite(
        self,
        painter: QPainter,
        source: QImage,
        *,
        tx: float = 0.0,
        ty: float = 0.0,
        sx: float = 1.0,
        sy: float = 1.0,
        angle: float = 0.0,
        bend: float = 0.0,
        head_shift: float = 0.0,
        chest_swell: float = 0.0,
        pivot=(256.0, _PIVOT_Y),
        opacity: float = 1.0,
    ):
        """在当前 512x512 逻辑坐标系内绘制带柔性脊柱微变形的透明精灵（脚底锚点锁死贴地）。"""
        if opacity <= 0.002:
            return
        px, py = pivot
        use_soft = (
            abs(bend) > 0.05
            or abs(head_shift) > 0.05
            or abs(chest_swell) > 0.0008
        )
        painter.save()
        painter.setOpacity(painter.opacity() * _clamp(opacity, 0.0, 1.0))
        painter.translate(px + tx, py + ty)
        if abs(angle) > 1e-4:
            painter.rotate(angle)
        if abs(sx - 1.0) > 1e-4 or abs(sy - 1.0) > 1e-4:
            painter.scale(sx, sy)
        painter.translate(-px, -py)

        if not use_soft:
            painter.drawImage(QRectF(0.0, 0.0, 512.0, 512.0), source)
            painter.restore()
            return

        src_w = float(max(1, source.width()))
        src_h = float(max(1, source.height()))
        strip_h = 512.0 / _SOFT_STRIPS
        src_strip_h = src_h / _SOFT_STRIPS
        for i in range(_SOFT_STRIPS):
            y0 = i * strip_h
            sy0 = i * src_strip_h
            ymid = y0 + 0.5 * strip_h
            u = _clamp((py - ymid) / 445.0, 0.0, 1.0)
            u_bend = u * u
            dx_strip = bend * u_bend + head_shift * _smoothstep(0.45, 0.92, u)
            sw_strip = 1.0 + chest_swell * math.sin(math.pi * _clamp(u * 1.12, 0.0, 1.0))
            dst_w = 512.0 * sw_strip
            dst_x = 256.0 - dst_w * 0.5 + dx_strip
            pad = 0.65 if i < _SOFT_STRIPS - 1 else 0.0
            spad = pad * (src_h / 512.0)
            src_rect = QRectF(0.0, sy0, src_w, src_strip_h + spad)
            dst_rect = QRectF(dst_x, y0, dst_w, strip_h + pad)
            painter.drawImage(dst_rect, source, src_rect)
        painter.restore()

    def _begin_canvas(self, size: float, dpr: float) -> QImage:
        width = max(1, round(size * dpr))
        height = max(1, round((size + 14) * dpr))
        image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(dpr)
        image.fill(Qt.transparent)
        return image

    @staticmethod
    def _face_guard_rect(size: float, offset_x: float = 0.0, pose=None) -> QRectF:
        """计算睡衣脸部中心保护椭圆（逻辑画布坐标），跟随 head_x / head_y / bob 动态平移，严防昼夜边光误染脸颊。"""
        scale = float(size) / 512.0
        ox = _clamp(float(offset_x), -1.0, 1.0)
        head_x = float(pose.head_x or 0.0) if pose is not None else 0.0
        head_y = float(pose.head_y or 0.0) if pose is not None else 0.0
        bob = float(pose.bob or 0.0) if pose is not None else 0.0
        turn = _clamp(float(pose.turn or 0.0), -1.0, 1.0) if pose is not None else 0.0
        factor = 512.0 / 300.0
        cx = ox + (256.0 + head_x * factor + turn * 3.0) * scale
        cy = 5.0 + (188.0 + (bob + head_y) * factor) * scale
        w = 166.0 * scale
        h = 148.0 * scale
        return QRectF(cx - w * 0.5, cy - h * 0.5, w, h)

    @staticmethod
    def _build_sing_fallback_pose(t: float, sound_level: float, beat_pulse: float) -> Pose:
        """为缺失 clip.zip 的睡衣唱歌骨骼回退路径构造带自然呼吸/眨眼/口型的轻量 Pose。"""
        breath = math.sin(t * 1.55)
        blink_cycle = (t + 0.65) % 3.40
        if blink_cycle < 0.07:
            blink = _smoothstep(0.0, 0.07, blink_cycle)
        elif blink_cycle < 0.11:
            blink = 1.0
        elif blink_cycle < 0.24:
            blink = 1.0 - _smoothstep(0.11, 0.24, blink_cycle)
        else:
            blink = 0.0
        syllable = (0.5 + 0.5 * math.sin(t * 11.5)) ** 0.72
        cadence = 0.68 + 0.32 * math.sin(t * 3.6 + 0.35)
        lvl = _clamp(float(sound_level), 0.0, 1.0)
        mouth_open = _clamp(lvl * (0.45 + 0.55 * syllable * cadence), 0.0, 1.0)
        bp = _clamp(float(beat_pulse), 0.0, 1.0)
        return Pose(
            time=t,
            breath=breath,
            bob=-0.35 * breath + 0.40 * bp,
            head_angle=1.35 * math.sin(t * 2.1),
            head_y=-0.25 * breath + 0.45 * bp,
            blink=blink,
            mouth_open=mouth_open,
            touch_smile=0.22,
        )

    def _render_rig_with_lighting(
        self, size, dpr, render_fn, lighting_profile, *, offset_x: float = 0.0, pose=None,
    ) -> QImage:
        """为睡衣分层骨骼帧施加动态色温接触影与纯角色方向性轮廓微光（零阴影污染）。"""
        if lighting_profile is None or not lighting_profile.enabled:
            img = render_fn()
            self.last_image = img
            return img
        with capture_contact_shadows() as shadows:
            char_img = render_fn()
        if char_img.isNull():
            self.last_image = char_img
            return char_img
        lit_char = apply_directional_rim_light(
            char_img,
            lighting_profile,
            face_guard_rect=self._face_guard_rect(size, offset_x, pose=pose),
            work_buffers=self._rim_buffers,
        )
        if not shadows:
            self.last_image = lit_char
            return lit_char
        out = QImage(char_img.size(), QImage.Format_ARGB32_Premultiplied)
        out.setDevicePixelRatio(char_img.devicePixelRatio() or float(dpr))
        out.fill(Qt.transparent)
        with QPainter(out) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            for rec in shadows:
                p.save()
                p.setWorldTransform(rec["transform"])
                draw_contact_shadow(
                    p,
                    rec["cx"],
                    rec["cy"],
                    rec["rx"],
                    rec["ry"],
                    opacity=rec["opacity"],
                    elevation=rec["elevation"],
                    warm_tint=rec["warm_tint"],
                    lighting_profile=lighting_profile,
                    max_bottom_y=505.0,
                )
                p.restore()
            p.resetTransform()
            p.drawImage(QPointF(0.0, 0.0), lit_char)
        self.last_image = out
        return out

    def _draw_canvas(self, size, dpr, source, **kwargs):
        shadow = bool(kwargs.pop("shadow", True))
        shadow_cx = float(kwargs.pop("shadow_cx", 256.0))
        shadow_cy = float(kwargs.pop("shadow_cy", 486.0))
        shadow_rx = float(kwargs.pop("shadow_rx", 104.0))
        shadow_ry = float(kwargs.pop("shadow_ry", 16.5))
        shadow_opacity = float(kwargs.pop("shadow_opacity", 0.90))
        shadow_elevation = float(kwargs.pop("shadow_elevation", 0.0))
        lighting_profile = kwargs.pop("lighting_profile", None)
        face_pose = kwargs.pop("pose", None)
        face_offset_x = float(kwargs.pop("offset_x", 0.0))
        use_rim = (
            lighting_profile is not None
            and lighting_profile.enabled
            and float(lighting_profile.rim_opacity or 0.0) > 0.005
        )
        image = self._begin_canvas(size, dpr)
        scale = size / 512.0
        with QPainter(image) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.translate(0.0, 5.0)
            p.scale(scale, scale)
            if shadow:
                draw_contact_shadow(
                    p,
                    shadow_cx,
                    shadow_cy,
                    shadow_rx,
                    shadow_ry,
                    opacity=shadow_opacity,
                    elevation=shadow_elevation,
                    lighting_profile=lighting_profile,
                    max_bottom_y=505.0,
                )
            if not use_rim:
                self._paint_soft_sprite(p, source, **kwargs)
            else:
                char_img = self._begin_canvas(size, dpr)
                with QPainter(char_img) as cp:
                    cp.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                    cp.translate(0.0, 5.0)
                    cp.scale(scale, scale)
                    self._paint_soft_sprite(cp, source, **kwargs)
                lit_char = apply_directional_rim_light(
                    char_img,
                    lighting_profile,
                    face_guard_rect=self._face_guard_rect(size, face_offset_x, pose=face_pose),
                    work_buffers=self._rim_buffers,
                )
                p.resetTransform()
                p.drawImage(QPointF(0.0, 0.0), lit_char)
        self.last_image = image
        return image

    def _idle_params(self, pose, *, phase: float, velocity: float, tx: float, dt: float | None = None):
        """计算日常待机、鼠标微跟随、柔和摇摆散步与摸头弹簧的柔性变形参数。"""
        walk_mix = float(pose.walk_mix)
        bob = float(pose.bob)
        body_angle = float(pose.body_angle)
        gaze_x = float(pose.gaze_x)
        gaze_y = float(pose.gaze_y)
        touch_smile = float(pose.touch_smile)

        if dt is None:
            if self._idle_last_phase is not None and 0.0 < (phase - self._idle_last_phase) <= 0.5:
                eff_dt = _clamp(phase - self._idle_last_phase, 1.0 / 240.0, 0.25)
            else:
                eff_dt = 1.0 / 60.0
        else:
            eff_dt = _clamp(float(dt), 0.0, 0.25)
        self._idle_last_phase = phase

        alpha_gaze = _ema_alpha(eff_dt, _EMA_TAU_GAZE)
        alpha_touch = _ema_alpha(eff_dt, _EMA_TAU_TOUCH)
        self._smooth_gaze_x += (_clamp(gaze_x, -1.0, 1.0) - self._smooth_gaze_x) * alpha_gaze
        self._smooth_gaze_y += (_clamp(gaze_y, -1.0, 1.0) - self._smooth_gaze_y) * alpha_gaze
        self._smooth_touch += (_clamp(touch_smile, 0.0, 1.0) - self._smooth_touch) * alpha_touch

        breath = math.sin(phase * 1.95) * 0.8 + math.sin(phase * 3.9 - 0.6) * 0.2
        sx = 1.0 - 0.005 * breath
        sy = 1.0 + 0.010 * breath
        ty = bob * 0.9
        angle = body_angle * 0.45
        chest_swell = 0.011 * breath

        bend = self._smooth_gaze_x * 4.5 + math.sin(phase * 0.92) * 1.4
        head_shift = self._smooth_gaze_x * 3.2
        sy -= self._smooth_gaze_y * 0.006

        if self._smooth_touch > 0.02:
            t_w = self._smooth_touch
            pat_wave = math.sin(phase * 5.2)
            sy -= 0.022 * t_w * (0.65 + 0.35 * pat_wave)
            sx += 0.014 * t_w * (0.65 + 0.35 * pat_wave)
            bend += 3.8 * t_w * math.sin(phase * 3.4)
            angle += 1.4 * t_w * math.sin(phase * 3.4)

        if walk_mix > 0.02 or abs(velocity) > 2.0:
            w = _clamp(max(walk_mix, abs(velocity) / 28.0), 0.0, 1.0)
            step = phase * 6.2
            stride = math.sin(step)
            lift = abs(stride)
            contact = 1.0 - lift
            ty -= (lift ** 0.85) * 4.2 * w
            sy += (0.012 * lift - 0.018 * contact) * w
            sx += (-0.008 * lift + 0.012 * contact) * w
            angle += stride * 2.6 * w
            bend += stride * 5.5 * w
            if abs(velocity) > 2.5:
                lean = math.copysign(min(1.0, abs(velocity) / 24.0), velocity)
                angle += 1.6 * w * lean
                bend += 4.2 * w * lean

        return {
            "tx": tx,
            "ty": ty,
            "sx": sx,
            "sy": sy,
            "angle": angle,
            "bend": bend,
            "head_shift": head_shift,
            "chest_swell": chest_swell,
            "pivot": (256.0, _PIVOT_Y),
        }

    def render_daily(
        self,
        size,
        pose,
        dpr=1.0,
        *,
        speaking=False,
        state="idle",
        phase=0.0,
        active_action=None,
        action_elapsed=0.0,
        action_remaining=None,
        exit_action=None,
        exit_progress=0.0,
        exit_elapsed=0.0,
        dragging=False,
        carry_x=0.0,
        velocity=0.0,
        offset_x=0.0,
        dt=None,
        lighting_profile=None,
        max_phys_width: int | None = None,
    ):
        """渲染居家睡衣皮肤的日常帧（优先走真分层 2D 骨骼物理）、60fps 连续骨骼拳击样板及 MV 动作帧。"""
        eff_dpr = _clamp(float(dpr), 1.0, 4.0)
        if max_phys_width is not None:
            cap = max(64, int(max_phys_width))
            if float(size) * eff_dpr > cap:
                eff_dpr = max(1.0, min(eff_dpr, cap / max(1.0, float(size))))
        dpr = eff_dpr
        tx = offset_x * (512.0 / max(1.0, size))

        if dragging:
            if self.rig is not None:
                return self._render_rig_with_lighting(
                    size,
                    dpr,
                    lambda: self.rig.render_daily(
                        size, pose, dpr=dpr, speaking=speaking, state=state,
                        offset_x=offset_x, max_phys_width=max_phys_width,
                    ),
                    lighting_profile,
                    offset_x=offset_x,
                    pose=pose,
                )
            base_frame = self._choose_base_frame(pose, speaking, state)
            sway = _clamp(-carry_x * 0.065 + 2.2 * math.sin(phase * 5.0), -12.0, 12.0)
            return self._draw_canvas(
                size,
                dpr,
                base_frame,
                tx=tx,
                ty=-4.0,
                sx=0.985,
                sy=1.025,
                angle=sway,
                bend=-sway * 0.45,
                pivot=(256.0, 125.0),
                shadow=False,
                lighting_profile=lighting_profile,
            )

        auto_cap = _CLIP_AUTO_MAX_PX if max_phys_width is None else min(_CLIP_AUTO_MAX_PX, max(_CLIP_MIN_PX, int(max_phys_width)))
        target_px = _clip_target_px(size, dpr, max_px=auto_cap)
        if active_action in PAJAMA_ACTIONS and self.has_video_clip(active_action):
            allow_loop = (action_remaining is None) or (action_remaining > 0.35)
            if (
                action_elapsed < _CLIP_PREWARM_WINDOW
                and self.rig is not None
                and not self._is_clip_frame_cached(
                    active_action, max(0.0, action_elapsed), loop=allow_loop, target_px=target_px,
                )
            ):
                if self.prefetch_clip(
                    active_action,
                    max(0.0, action_elapsed),
                    loop=allow_loop,
                    target_px=target_px,
                    prefetch_ahead=_CLIP_COMPACT_PREFETCH_AHEAD,
                    lru_max=_CLIP_COMPACT_FRAME_LRU_MAX,
                ):
                    return self._render_rig_with_lighting(
                        size,
                        dpr,
                        lambda: self.rig.render_daily(
                            size, pose, dpr=dpr, speaking=speaking, state=state,
                            offset_x=offset_x, max_phys_width=max_phys_width,
                        ),
                        lighting_profile,
                        offset_x=offset_x,
                        pose=pose,
                    )
            clip_frame = self.video_clip_frame(
                active_action,
                max(0.0, action_elapsed),
                loop=allow_loop,
                target_px=target_px,
                prefetch_ahead=_CLIP_COMPACT_PREFETCH_AHEAD,
                lru_max=_CLIP_COMPACT_FRAME_LRU_MAX,
            )
            if not clip_frame.isNull():
                clip_p = self._clip_render_params(active_action, tx=tx)
                if action_elapsed < _CLIP_CROSSFADE_SPAN:
                    clip_mix = _smoothstep(0.0, _CLIP_CROSSFADE_SPAN, max(0.0, action_elapsed))
                    return self._render_clip_crossfade(
                        size, dpr, pose, clip_frame, clip_p, clip_mix,
                        speaking=speaking, state=state, phase=phase, velocity=velocity, tx=tx,
                        offset_x=offset_x, dt=dt, lighting_profile=lighting_profile,
                        max_phys_width=max_phys_width, action_key=active_action,
                    )
                if action_remaining is not None and action_remaining < _CLIP_CROSSFADE_SPAN:
                    p = _clamp(1.0 - action_remaining / _CLIP_CROSSFADE_SPAN, 0.0, 1.0)
                    return self._render_clip_exit_to_daily(
                        size, dpr, pose, clip_frame, clip_p, p,
                        speaking=speaking, state=state, phase=phase, velocity=velocity, tx=tx,
                        offset_x=offset_x, dt=dt, lighting_profile=lighting_profile,
                        max_phys_width=max_phys_width, action_key=active_action,
                    )
                return self._draw_clip_cached(size, dpr, clip_frame, clip_p, lighting_profile=lighting_profile)

        if active_action is None and exit_action in PAJAMA_ACTIONS and 0.0 <= exit_progress < 1.0 and self.has_video_clip(exit_action):
            exit_phase = max(0.0, float(exit_elapsed)) + _clamp(float(exit_progress), 0.0, 1.0) * 0.30 * _CLIP_EXIT_PHASE_SPEED
            clip_frame = self.video_clip_frame(
                exit_action,
                exit_phase,
                loop=False,
                target_px=target_px,
                prefetch_ahead=_CLIP_COMPACT_PREFETCH_AHEAD,
                lru_max=_CLIP_COMPACT_FRAME_LRU_MAX,
            )
            if not clip_frame.isNull():
                clip_p = self._clip_render_params(exit_action, tx=tx)
                return self._render_clip_exit_to_daily(
                    size, dpr, pose, clip_frame, clip_p, exit_progress,
                    speaking=speaking, state=state, phase=phase, velocity=velocity, tx=tx,
                    offset_x=offset_x, dt=dt, lighting_profile=lighting_profile,
                    max_phys_width=max_phys_width, action_key=exit_action,
                )

        rig_fallback = self._render_daily_rig_action_fallback(
            size,
            dpr,
            pose,
            active_action=active_action,
            action_elapsed=action_elapsed,
            action_remaining=action_remaining,
            exit_action=exit_action,
            exit_progress=exit_progress,
            exit_elapsed=exit_elapsed,
            offset_x=offset_x,
            lighting_profile=lighting_profile,
        )
        if rig_fallback is not None:
            return rig_fallback

        base_frame = self._choose_base_frame(pose, speaking, state)
        idle_p = self._idle_params(pose, phase=phase, velocity=velocity, tx=tx, dt=dt)

        if active_action in PAJAMA_ACTIONS:
            frames = self.action_frames(active_action)
            if frames:
                act_frame, act_p = self._compose_action(active_action, frames, max(0.0, action_elapsed))
                act_p["tx"] = tx
                is_hd = self._has_handdrawn_sequence(active_action)
                if action_elapsed < _ENTER_SPAN:
                    p = _clamp(action_elapsed / _ENTER_SPAN, 0.0, 1.0)
                    split = 0.40
                    sq_y = 0.045 if is_hd else 0.115
                    sq_x = 0.032 if is_hd else 0.085
                    if p < split:
                        q = _smoothstep(0.0, 1.0, p / split)
                        p_idle = dict(idle_p)
                        p_idle["sy"] *= (1.0 - sq_y * q)
                        p_idle["sx"] *= (1.0 + sq_x * q)
                        return self._draw_canvas(size, dpr, base_frame, **p_idle, lighting_profile=lighting_profile)
                    q = (p - split) / (1.0 - split)
                    spring = _ease_out_back(q, 1.15 if is_hd else 1.35)
                    p_act = dict(act_p)
                    p_act["sy"] *= ((1.0 - sq_y) + sq_y * spring)
                    p_act["sx"] *= ((1.0 + sq_x) - sq_x * spring)
                    return self._draw_canvas(size, dpr, act_frame, **p_act, lighting_profile=lighting_profile)
                if action_remaining is not None and 0.0 <= action_remaining < _EXIT_SPAN:
                    p = _clamp(1.0 - action_remaining / _EXIT_SPAN, 0.0, 1.0)
                    return self._render_exit_blend(
                        size, dpr, act_frame, act_p, base_frame, idle_p, p,
                        gentle=is_hd, lighting_profile=lighting_profile,
                    )
                return self._draw_canvas(size, dpr, act_frame, **act_p, lighting_profile=lighting_profile)

        if exit_action in PAJAMA_ACTIONS and 0.0 <= exit_progress < 1.0:
            frames = self.action_frames(exit_action)
            if frames:
                act_frame, act_p = self._compose_action(exit_action, frames, max(0.0, exit_elapsed))
                act_p["tx"] = tx
                return self._render_exit_blend(
                    size, dpr, act_frame, act_p, base_frame, idle_p, exit_progress,
                    gentle=self._has_handdrawn_sequence(exit_action), lighting_profile=lighting_profile,
                )

        if self.rig is not None:
            return self._render_rig_with_lighting(
                size,
                dpr,
                lambda: self.rig.render_daily(
                    size, pose, dpr=dpr, speaking=speaking, state=state,
                    offset_x=offset_x, max_phys_width=max_phys_width,
                ),
                lighting_profile,
                offset_x=offset_x,
                pose=pose,
            )
        return self._draw_canvas(size, dpr, base_frame, **idle_p, lighting_profile=lighting_profile)

    def available_music_actions(self):
        """返回 QQ 音乐播放时可用的居家睡衣动作（仅限拿麦唱歌与打 DJ 搓盘）。"""
        return tuple(k for k in PAJAMA_MUSIC_ACTIONS if self.has_action(k))

    def current_music_action(self):
        """返回当前锁定的 QQ 音乐演出动作；若尚未选定则首次随机抽取一个。"""
        avail = self.available_music_actions()
        if not avail:
            return None
        if self._music_action not in avail:
            return self.pick_music_action()
        return self._music_action

    def pick_music_action(self, *, rng=None, action_key=None):
        """在拿麦唱歌（mv_singing）与打 DJ 搓盘（mv_dj）间随机抽取演出动作（仅切歌时触发）。"""
        avail = self.available_music_actions()
        if not avail:
            self._music_action = None
            return None
        if action_key is not None and action_key in avail:
            chosen = action_key
        else:
            picker = rng or self._music_rng
            chosen = picker.choice(avail)
        if chosen != self._music_action:
            self._music_action = chosen
            self._sing_clip_action = None
            self._sing_clip_phase = 0.0
            self._sing_clip_last_t = -1.0
            self._sing_visual_action = None
            self._sing_tier_dwell_kind = "groovy"
            self._sing_tier_dwell_sec = 0.0
            self._sing_blend_from = None
            self._sing_blend_from_phase = 0.0
            self._sing_blend_elapsed = 0.0
        return chosen

    def reset_music_action(self):
        """停止播放后清除当前歌曲动作绑定，下次开播重新随机。"""
        self._music_action = None
        self._sing_clip_action = None
        self._sing_clip_phase = 0.0
        self._sing_clip_last_t = -1.0
        self._sing_active_tier = "groovy"
        self._sing_tier_speed = 1.0
        self._sing_visual_action = None
        self._sing_tier_dwell_kind = "groovy"
        self._sing_tier_dwell_sec = 0.0
        self._sing_blend_from = None
        self._sing_blend_from_phase = 0.0
        self._sing_blend_elapsed = 0.0

    def render_edge(
        self,
        size: float,
        pose,
        dpr: float = 1.0,
        kind: str = "sit",
        age: float = 0.0,
        speaking: bool = False,
        *,
        play: float = 0.0,
        unfolding=None,
        lighting_profile=None,
        max_phys_width: int | None = None,
    ) -> QImage:
        """转发居家睡衣边缘姿态渲染（窗顶/任务栏膝铰链坐姿与侧边探头），无骨骼时优雅回退基础帧。"""
        if self.rig is not None:
            img = self.rig.render_edge(
                size,
                pose,
                dpr=dpr,
                kind=kind,
                age=age,
                speaking=speaking,
                play=play,
                unfolding=unfolding,
                lighting_profile=lighting_profile,
                max_phys_width=max_phys_width,
            )
            self.last_image = img
            return img
        import screen_edge

        eff_dpr = _clamp(float(dpr), 1.0, 4.0)
        if max_phys_width is not None:
            cap = max(64, int(max_phys_width))
            if float(size) * eff_dpr > cap:
                eff_dpr = max(1.0, min(eff_dpr, cap / max(1.0, float(size))))
        base = self._choose_base_frame(pose, speaking, "idle")
        image = self._begin_canvas(size, eff_dpr)
        scale = float(size) / 512.0
        with QPainter(image) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.translate(0.0, 5.0)
            p.scale(scale, scale)
            if kind != "sit" or unfolding is not None:
                if unfolding is not None:
                    _, world = unfolding.frame(age)
                else:
                    world = screen_edge.peek_transform(kind, age, play, inset=screen_edge.PAJAMA_PEEK_INSET)
                p.setWorldTransform(world, True)
            p.drawImage(QRectF(0.0, 0.0, 512.0, 512.0), base)
        self.last_image = image
        return image

    def render_singing(
        self,
        size,
        elapsed,
        dpr=1.0,
        *,
        sound_level=None,
        beat_pulse=0.0,
        action_key=None,
        dt=None,
        lighting_profile=None,
        max_phys_width: int | None = None,
        intensity_tier: str = "groovy",
        intensity: float = 0.5,
    ):
        """QQ 音乐播放联动：支持 3 档情绪调速（ballad 0.80× / groovy 1.0× / chorus 1.18×）及高能/抒情平滑交叉淡化切段。"""
        eff_dpr = _clamp(float(dpr), 1.0, 4.0)
        if max_phys_width is not None:
            cap = max(64, int(max_phys_width))
            if float(size) * eff_dpr > cap:
                eff_dpr = max(1.0, min(eff_dpr, cap / max(1.0, float(size))))
        dpr = eff_dpr
        t = max(0.0, float(elapsed))
        target_level = 0.45 if sound_level is None else _clamp(float(sound_level), 0.0, 1.0)
        try:
            bp = float(beat_pulse or 0.0)
            if not math.isfinite(bp):
                bp = 0.0
        except (TypeError, ValueError):
            bp = 0.0
        bp = _clamp(bp, 0.0, 1.0)

        tier_norm = str(intensity_tier or "groovy").strip().lower()
        if tier_norm not in _SING_TIER_SPEED:
            tier_norm = "groovy"
        tier_speed = _SING_TIER_SPEED[tier_norm]
        try:
            tier_intensity = float(0.5 if intensity is None else intensity)
            if not math.isfinite(tier_intensity):
                tier_intensity = 0.5
        except (TypeError, ValueError):
            tier_intensity = 0.5
        tier_intensity = _clamp(tier_intensity, 0.0, 1.0)
        self._sing_active_tier = tier_norm
        self._sing_tier_speed = tier_speed

        if dt is None:
            if self._smooth_sound_last_t >= 0.0 and 0.0 < (t - self._smooth_sound_last_t) <= 0.5:
                eff_dt = _clamp(t - self._smooth_sound_last_t, 1.0 / 240.0, 0.25)
            else:
                eff_dt = 1.0 / 60.0
        else:
            eff_dt = _clamp(float(dt), 0.0, 0.25)
        self._smooth_sound_last_t = t
        self._smooth_sound += (target_level - self._smooth_sound) * _ema_alpha(eff_dt, _EMA_TAU_SOUND)
        amp = (0.45 + 0.75 * self._smooth_sound + 0.18 * bp) * (0.88 + 0.24 * tier_intensity)

        beat = t * math.pi * 2.1 * tier_speed
        sway = math.sin(beat)
        pulse = abs(math.sin(beat))

        avail = self.available_music_actions()
        if action_key in avail:
            target = action_key
            self._sing_visual_action = target
            self._sing_blend_from = None
        else:
            locked_target = self.current_music_action()
            if self._sing_visual_action not in avail:
                self._sing_visual_action = locked_target
            if tier_norm == self._sing_tier_dwell_kind:
                self._sing_tier_dwell_sec += eff_dt
            else:
                self._sing_tier_dwell_kind = tier_norm
                self._sing_tier_dwell_sec = eff_dt
            if (
                tier_norm == "chorus"
                and tier_intensity >= 0.65
                and self._sing_tier_dwell_sec >= _SING_CHORUS_SUSTAIN_SEC
                and self.has_video_clip("mv_dj")
            ):
                desired_visual = "mv_dj"
            elif (
                tier_norm == "ballad"
                and self._sing_tier_dwell_sec >= _SING_BALLAD_SUSTAIN_SEC
                and self.has_video_clip("mv_singing")
            ):
                desired_visual = "mv_singing"
            else:
                desired_visual = self._sing_visual_action or locked_target

            if (
                desired_visual is not None
                and self._sing_visual_action is not None
                and desired_visual != self._sing_visual_action
                and self.has_video_clip(self._sing_visual_action)
                and self.has_video_clip(desired_visual)
            ):
                self._sing_blend_from = self._sing_visual_action
                self._sing_blend_from_phase = self._sing_clip_phase
                self._sing_blend_elapsed = 0.0
            self._sing_visual_action = desired_visual
            target = desired_visual

        if target is not None:
            if self.has_video_clip(target):
                speed = (0.90 + 0.24 * self._smooth_sound + 0.18 * bp) * tier_speed
                if self._sing_clip_action is None:
                    self._sing_clip_action = target
                    self._sing_clip_phase = 0.0
                elif target != self._sing_clip_action:
                    self._sing_clip_action = target
                    if self._sing_blend_from is None:
                        self._sing_clip_phase = 0.0
                    elif self._sing_clip_last_t >= 0.0 and t >= self._sing_clip_last_t:
                        phase_dt = _clamp(t - self._sing_clip_last_t, 0.0, 0.10)
                        self._sing_clip_phase += phase_dt * speed
                elif self._sing_clip_last_t < 0.0 or t < self._sing_clip_last_t or (t - self._sing_clip_last_t) > 0.5:
                    self._sing_clip_phase = max(self._sing_clip_phase, t * tier_speed) if t >= self._sing_clip_last_t else t * tier_speed
                else:
                    phase_dt = _clamp(t - self._sing_clip_last_t, 0.0, 0.10)
                    self._sing_clip_phase += phase_dt * speed
                self._sing_clip_last_t = t
                auto_cap = _CLIP_AUTO_MAX_PX if max_phys_width is None else min(_CLIP_AUTO_MAX_PX, max(_CLIP_MIN_PX, int(max_phys_width)))
                target_px = _clip_target_px(size, dpr, max_px=auto_cap)
                frame = self.video_clip_frame(
                    target,
                    self._sing_clip_phase,
                    speed=1.0,
                    loop=True,
                    target_px=target_px,
                    prefetch_ahead=_CLIP_COMPACT_PREFETCH_AHEAD,
                    lru_max=_CLIP_COMPACT_FRAME_LRU_MAX,
                )
                if not frame.isNull():
                    clip_p = self._clip_render_params(target, tx=0.0)
                    if bp > 0.01:
                        clip_p["ty"] = clip_p.get("ty", 0.0) - 2.6 * bp
                        clip_p["sy"] = clip_p.get("sy", 1.0) * (1.0 + 0.016 * bp)
                        clip_p["sx"] = clip_p.get("sx", 1.0) * (1.0 - 0.010 * bp)
                        clip_p["shadow_elevation"] = max(clip_p.get("shadow_elevation", 0.0), 0.18 * bp)
                    if self._sing_blend_from is not None and self._sing_blend_from != target:
                        self._sing_blend_elapsed += eff_dt
                        self._sing_blend_from_phase += eff_dt * speed
                        if self._sing_blend_elapsed < _SING_SWITCH_CROSSFADE_SPAN:
                            from_frame = self.video_clip_frame(
                                self._sing_blend_from,
                                self._sing_blend_from_phase,
                                speed=1.0,
                                loop=True,
                                target_px=target_px,
                                prefetch_ahead=_CLIP_COMPACT_PREFETCH_AHEAD,
                                lru_max=_CLIP_COMPACT_FRAME_LRU_MAX,
                            )
                            if not from_frame.isNull():
                                from_p = self._clip_render_params(self._sing_blend_from, tx=0.0)
                                from_p["shadow"] = False
                                to_p = dict(clip_p)
                                to_p["shadow"] = False
                                layer_from = self._draw_canvas(size, dpr, from_frame, **from_p, lighting_profile=None)
                                layer_to = self._draw_canvas(size, dpr, frame, **to_p, lighting_profile=None)
                                w_to = _smoothstep(0.0, _SING_SWITCH_CROSSFADE_SPAN, self._sing_blend_elapsed)
                                return self._compose_two_char_layers_single_shadow(
                                    size,
                                    dpr,
                                    layer_from,
                                    layer_to,
                                    w_to,
                                    shadow_cx=float(clip_p.get("shadow_cx", 256.0)),
                                    shadow_cy=float(clip_p.get("shadow_cy", 486.0)),
                                    shadow_rx=float(clip_p.get("shadow_rx", 104.0)),
                                    shadow_ry=float(clip_p.get("shadow_ry", 16.5)),
                                    shadow_opacity=float(clip_p.get("shadow_opacity", 0.90)),
                                    shadow_elevation=float(clip_p.get("shadow_elevation", 0.0)),
                                    lighting_profile=lighting_profile,
                                    asymmetric_silhouette=(
                                        self._sing_blend_from in _LARGE_LAYOUT_DIFF_ACTIONS
                                        or target in _LARGE_LAYOUT_DIFF_ACTIONS
                                    ),
                                )
                        self._sing_blend_from = None
                    return self._draw_clip_cached(size, dpr, frame, clip_p, lighting_profile=lighting_profile)
            if self._has_handdrawn_sequence(target):
                frames = self.action_frames(target)
                speed = (0.85 + 0.40 * self._smooth_sound + 0.22 * bp) * tier_speed
                frame, params = self._compose_handdrawn_loop(target, frames, t, speed=speed)
                if bp > 0.01:
                    params["ty"] = params.get("ty", 0.0) - 2.0 * bp
                    params["sy"] = params.get("sy", 1.0) * (1.0 + 0.012 * bp)
                    params["sx"] = params.get("sx", 1.0) * (1.0 - 0.008 * bp)
                return self._draw_canvas(size, dpr, frame, **params, lighting_profile=lighting_profile)
            if self.rig is not None:
                rig_map = {
                    "mv_singing": (self.rig.has_singing_rig, self.rig.render_singing),
                    "mv_dj": (self.rig.has_dj_rig, self.rig.render_dj),
                }
                rig_entry = rig_map.get(target)
                if rig_entry is not None:
                    has_fn, ren_fn = rig_entry
                    if has_fn():
                        eff_sound = _clamp(self._smooth_sound + 0.22 * bp, 0.0, 1.0)
                        fallback_pose = self._build_sing_fallback_pose(t, eff_sound, bp)
                        return self._render_rig_with_lighting(
                            size,
                            dpr,
                            lambda: ren_fn(
                                size, fallback_pose, t, dpr=dpr,
                                remaining=8.0,
                                sound_level=eff_sound,
                            ),
                            lighting_profile,
                            pose=fallback_pose,
                        )
            frames = self.action_frames(target)
            if frames:
                frame, params = self._compose_action(target, frames, t)
                params["ty"] = params.get("ty", 0.0) * amp - 2.2 * bp
                params["angle"] = params.get("angle", 0.0) * amp
                params["bend"] = params.get("bend", 0.0) * amp
                if bp > 0.01:
                    params["sy"] = params.get("sy", 1.0) * (1.0 + 0.014 * bp)
                    params["sx"] = params.get("sx", 1.0) * (1.0 - 0.009 * bp)
                return self._draw_canvas(size, dpr, frame, **params, lighting_profile=lighting_profile)

        sing_frames = self.action_frames("mv_singing")
        dj_frames = self.action_frames("mv_dj")
        if sing_frames and dj_frames:
            use_dj = (int(t // 10.0) % 2) == 1
            action_key = "mv_dj" if use_dj else "mv_singing"
            frame, params = self._compose_action(action_key, dj_frames if use_dj else sing_frames, t)
            params["ty"] = params.get("ty", 0.0) * amp
            params["angle"] = params.get("angle", 0.0) * amp
            params["bend"] = params.get("bend", 0.0) * amp
            return self._draw_canvas(size, dpr, frame, **params, lighting_profile=lighting_profile)
        if sing_frames:
            frame, params = self._compose_action("mv_singing", sing_frames, t)
            params["angle"] = params.get("angle", 0.0) * amp
            params["bend"] = params.get("bend", 0.0) * amp
            return self._draw_canvas(size, dpr, frame, **params, lighting_profile=lighting_profile)
        if dj_frames:
            frame, params = self._compose_action("mv_dj", dj_frames, t)
            params["angle"] = params.get("angle", 0.0) * amp
            params["bend"] = params.get("bend", 0.0) * amp
            return self._draw_canvas(size, dpr, frame, **params, lighting_profile=lighting_profile)

        phrase = t % 3.6
        if phrase < 1.15:
            frame = self.base_frames["idle_talk"]
        elif phrase < 1.50:
            frame = self.base_frames["idle_open"]
        elif phrase < 2.55:
            frame = self.base_frames["idle_talk"]
        else:
            frame = self.base_frames["idle_happy"]

        return self._draw_canvas(
            size,
            dpr,
            frame,
            ty=-3.2 * amp * (pulse ** 0.9),
            sx=1.0 + 0.012 * amp * (1.0 - pulse),
            sy=1.0 - 0.016 * amp * (1.0 - pulse),
            angle=2.1 * amp * sway,
            bend=7.5 * amp * sway,
            head_shift=2.8 * amp * math.sin(beat - 0.45),
            chest_swell=0.012 * amp * math.sin(beat * 2.0),
            pivot=(256.0, _PIVOT_Y),
            lighting_profile=lighting_profile,
        )

    def hit_test(self, image: QImage, x: float, y: float) -> bool:
        target = image if image is not None and not image.isNull() else self.last_image
        if target.isNull():
            return False
        dpr = target.devicePixelRatio() or 1.0
        px, py = int(round(x * dpr)), int(round(y * dpr))
        if 0 <= px < target.width() and 0 <= py < target.height():
            return target.pixelColor(px, py).alpha() > 16
        return False

    def head_hit(self, size, pose, x, y, *, offset_x=0.0) -> bool:
        if self.rig is not None:
            return self.rig.head_hit(size, pose, x, y, offset_x=offset_x)
        if not self.hit_test(self.last_image, x, y):
            return False
        nx = (x - offset_x) / max(1.0, size)
        ny = (y - 5.0) / max(1.0, size)
        return 0.18 <= nx <= 0.82 and 0.04 <= ny <= 0.50

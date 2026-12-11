"""居家睡衣皮肤感知入睡/起床骨骼过渡（PajamaSleepTransition）与 D4=B Q 版窝枕小憩舞台（PajamaNapPerformance）。"""
from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QImageReader,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

from motion import Pose
from miku_render.pajama_rig import PajamaPuppetRig
from render_effects import apply_directional_rim_light, capture_contact_shadows, draw_contact_shadow


PAJAMA_BEDTIME_SECONDS = 1.8
PAJAMA_WAKE_SECONDS = 1.4
PAJAMA_SLEEP_CURTAIN_SECONDS = 0.45
PAJAMA_NAP_PERIOD = 16.0

_FORMAT = QImage.Format.Format_ARGB32_Premultiplied
_NAP_REL_PATH = Path("skins") / "pajama" / "sleep_nap.webp"
# 768×576 窝枕小憩图在 512×512 逻辑画布的贴地排布矩形（内容约 y∈[161, 482]，顶部留白供 Zzz 漂浮）
_NAP_DRAW_RECT = QRectF(13.0, 139.7, 486.0, 364.5)
_NAP_ANCHOR_X = 256.0
_NAP_ANCHOR_Y = 478.0
_NAP_FACE_GUARD_RECT = QRectF(0.28, 0.44, 0.30, 0.23)


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else hi if value > hi else value


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    t = _clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _draw_soft_z(
    p: QPainter,
    cx: float,
    cy: float,
    scale: float,
    opacity: float,
    *,
    tilt_deg: float = -6.0,
) -> None:
    """绘制柔和手绘风浅紫蓝漂浮 Z 字母（外层柔光晕 + 纤细圆角笔触，亮/暗壁纸皆清透）。"""
    op = _clamp(float(opacity), 0.0, 1.0)
    if op <= 0.01 or scale <= 0.05:
        return
    p.save()
    p.translate(cx, cy)
    p.rotate(tilt_deg)
    p.scale(scale, scale)

    # 柔和浅紫蓝月华微光底晕
    halo = QRadialGradient(QPointF(0.0, 0.0), 15.0)
    halo.setColorAt(0.0, QColor(196, 212, 252, round(105 * op)))
    halo.setColorAt(0.55, QColor(186, 202, 248, round(42 * op)))
    halo.setColorAt(1.0, QColor(186, 202, 248, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(halo)
    p.drawEllipse(QRectF(-15.0, -15.0, 30.0, 30.0))

    path = QPainterPath(QPointF(-7.2, -8.0))
    path.lineTo(7.4, -8.0)
    path.lineTo(-7.2, 8.2)
    path.lineTo(7.6, 8.2)

    p.setBrush(Qt.BrushStyle.NoBrush)
    # 柔和深靛蓝细外描边提升浅色壁纸可读性
    p.setPen(QPen(QColor(118, 134, 184, round(165 * op)), 4.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPath(path)
    # 主体柔和浅紫蓝月光笔触
    p.setPen(QPen(QColor(214, 224, 255, round(242 * op)), 2.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPath(path)
    p.restore()


def draw_moon_curtain_blend(
    source_a: QImage,
    source_b: QImage,
    phase: float,
    *,
    dpr: float = 1.0,
) -> QImage:
    """0.45s 月影柔光幕布切场：单张轮廓经柔光渐隐切换至目标姿态，杜绝双脸重影与角点渗漏。"""
    u = _clamp(float(phase), 0.0, 1.0)
    if u <= 0.002:
        return source_a
    if u >= 0.998:
        return source_b

    use_b = u >= 0.5
    active = source_b if use_b else source_a
    if active.isNull():
        active = source_a if not source_a.isNull() else source_b
    if active.isNull():
        return QImage()

    eff_dpr = float(active.devicePixelRatio() or dpr or 1.0)
    fade = abs(2.0 * u - 1.0)
    opacity = fade * fade * (3.0 - 2.0 * fade)
    curtain_env = math.sin(math.pi * u) ** 1.35

    out = QImage(active.size(), _FORMAT)
    out.setDevicePixelRatio(eff_dpr)
    out.fill(Qt.GlobalColor.transparent)

    logical_w = active.width() / max(1e-6, eff_dpr)
    logical_h = active.height() / max(1e-6, eff_dpr)

    with QPainter(out) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        # 1) 居中羽化月影薄雾光幕（半径严控在画布中心内侧，四角严格 0 alpha）
        if curtain_env > 0.01:
            cx, cy = logical_w * 0.5, logical_h * 0.56
            rx, ry = logical_w * 0.28, logical_h * 0.24
            p.save()
            p.translate(cx, cy)
            p.scale(rx, ry)
            veil = QRadialGradient(QPointF(0.0, 0.0), 1.0)
            veil.setColorAt(0.0, QColor(206, 224, 255, round(92 * curtain_env)))
            veil.setColorAt(0.52, QColor(200, 212, 250, round(46 * curtain_env)))
            veil.setColorAt(1.0, QColor(196, 208, 248, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(veil)
            p.drawEllipse(QRectF(-1.0, -1.0, 2.0, 2.0))
            p.restore()

        # 2) 单一轮廓经柔光隐现
        if opacity > 0.002:
            p.setOpacity(opacity)
            p.drawImage(QPointF(0.0, 0.0), active)

        # 3) 轮廓内部月华柔光微提亮（严格 SourceAtop 不向透明背景外渗）
        if curtain_env > 0.01 and opacity > 0.002:
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
            p.setOpacity(0.30 * curtain_env)
            p.fillRect(QRectF(0.0, 0.0, logical_w, logical_h), QColor(214, 228, 255, 255))

    return out


def _bedtime_pose(t: float) -> tuple[Pose, float]:
    """1.8s 睡衣犯困过渡姿态：平滑闭眼、微微低头轻点、小哈欠/困倦轻晃。"""
    u = _clamp(t / PAJAMA_BEDTIME_SECONDS, 0.0, 1.0)
    # 眼睑渐沉：先半眯犯困 -> 轻颤闭合 -> 0.68 后安详全闭
    if u < 0.28:
        blink = 0.58 * _smoothstep(0.0, 0.28, u)
    elif u < 0.42:
        blink = 0.58 - 0.14 * math.sin(math.pi * (u - 0.28) / 0.14)
    else:
        blink = 0.58 + 0.42 * _smoothstep(0.42, 0.72, u)
    blink = _clamp(blink, 0.0, 1.0)

    slump = _smoothstep(0.10, 0.92, u)
    sway = math.sin(u * math.pi * 2.2) * (1.0 - 0.65 * u)
    nod_dip = math.sin(math.pi * _smoothstep(0.55, 0.95, u))

    # u ∈ [0.20, 0.60] 打一个软软的小哈欠
    if 0.20 < u < 0.60:
        yawn_u = (u - 0.20) / 0.40
        yawn = math.sin(math.pi * yawn_u) ** 1.25
    else:
        yawn = 0.0

    hair_l_val = -0.55 * slump - 0.45 * sway
    hair_r_val = 0.55 * slump - 0.45 * sway
    hair_l: tuple[float, float, float, float] = (hair_l_val, hair_l_val, hair_l_val, hair_l_val)
    hair_r: tuple[float, float, float, float] = (hair_r_val, hair_r_val, hair_r_val, hair_r_val)

    pose = Pose(
        time=t,
        breath=math.sin(t * 2.2) * (1.0 - 0.3 * u),
        bob=1.35 * slump + 0.35 * nod_dip,
        body_angle=-1.75 * slump + 0.75 * sway,
        head_x=-0.65 * slump + 0.40 * sway,
        head_y=3.45 * slump + 1.15 * nod_dip - 0.65 * yawn,
        head_angle=-4.4 * slump + 1.85 * sway,
        gaze_y=0.75 * slump,
        blink=blink,
        mouth_open=0.46 * yawn,
        mouth_width=0.80 if yawn > 0.02 else 1.0,
        mouth_from_audio=(yawn > 0.02),
        touch_smile=0.22 * _smoothstep(0.62, 0.96, u),
        emotion_blush=0.32 * _smoothstep(0.08, 0.70, u),
        emotion_eye_soft=0.42 * (1.0 - blink),
        hair_left=hair_l,
        hair_right=hair_r,
    )
    return pose, u


def _wake_pose(t_raw: float) -> tuple[Pose, float]:
    """1.4s 睡衣醒来过渡姿态：由柔和微光淡出至睁眼轻伸懒腰微笑。"""
    u = _clamp(t_raw / PAJAMA_WAKE_SECONDS, 0.0, 1.0)
    extra_t = max(0.0, t_raw - PAJAMA_WAKE_SECONDS)
    # 0.0..0.18 闭眼 -> 0.18..0.62 柔睁眼 -> 之后明亮轻眨
    blink = 1.0 - _smoothstep(0.16, 0.62, u)
    stretch = math.sin(math.pi * _smoothstep(0.08, 0.88, u))
    smile = 0.56 * _smoothstep(0.42, 0.92, u)
    idle_breath = math.sin((t_raw + extra_t) * 1.8)

    hair_l_val = -1.15 * stretch
    hair_r_val = 1.15 * stretch
    hair_l: tuple[float, float, float, float] = (hair_l_val, hair_l_val, hair_l_val, hair_l_val)
    hair_r: tuple[float, float, float, float] = (hair_r_val, hair_r_val, hair_r_val, hair_r_val)

    pose = Pose(
        time=t_raw,
        breath=0.85 * stretch + 0.35 * idle_breath,
        bob=-2.85 * stretch - 0.35 * idle_breath,
        body_angle=1.8 * stretch * math.sin(u * math.pi),
        head_x=0.35 * stretch,
        head_y=1.9 * (1.0 - u) - 2.35 * stretch,
        head_angle=-2.8 * (1.0 - u) + 3.4 * stretch,
        gaze_y=-0.22 * stretch,
        blink=blink,
        mouth_open=0.24 * stretch,
        mouth_width=0.92 if stretch > 0.05 else 1.0,
        mouth_from_audio=(stretch > 0.05),
        touch_smile=smile,
        emotion_blush=0.24 * _smoothstep(0.35, 0.90, u),
        emotion_smile=0.45 * _smoothstep(0.45, 0.95, u),
        gesture_l=-10.5 * stretch,
        gesture_r=10.5 * stretch,
        sleeve_left=-7.5 * stretch,
        sleeve_right=7.5 * stretch,
        hair_left=hair_l,
        hair_right=hair_r,
    )
    return pose, u


class PajamaSleepTransition:
    """睡衣皮肤感知的 1.8s 犯困入睡与 1.4s 醒来轻伸懒腰骨骼过渡渲染器。"""

    BEDTIME_SECONDS = PAJAMA_BEDTIME_SECONDS
    WAKE_SECONDS = PAJAMA_WAKE_SECONDS
    CURTAIN_SECONDS = PAJAMA_SLEEP_CURTAIN_SECONDS

    def __init__(self, pajama_rig):
        if isinstance(pajama_rig, PajamaPuppetRig):
            self.pajama_rig = pajama_rig
        elif getattr(pajama_rig, "rig", None) is not None:
            self.pajama_rig = pajama_rig.rig
        else:
            raise ValueError("PajamaSleepTransition requires a valid PajamaPuppetRig")
        self._rim_buffers: dict = {}

    def clear_buffers(self) -> None:
        self._rim_buffers.clear()

    @staticmethod
    def _face_guard_rect(size: float, pose: Pose) -> QRectF:
        scale = float(size) / 512.0
        factor = 512.0 / 300.0
        cx = (256.0 + float(pose.head_x) * factor) * scale
        cy = 5.0 + (188.0 + (float(pose.bob) + float(pose.head_y)) * factor) * scale
        w = 166.0 * scale
        h = 148.0 * scale
        return QRectF(cx - w * 0.5, cy - h * 0.5, w, h)

    def render(
        self,
        kind: str,
        size: int,
        elapsed: float,
        dpr: float = 1.0,
        *,
        lighting_profile=None,
    ) -> QImage:
        t = max(0.0, float(elapsed))
        if kind == "bedtime":
            pose, u = _bedtime_pose(min(PAJAMA_BEDTIME_SECONDS, t))
        elif kind == "wake":
            pose, u = _wake_pose(t)
        else:
            raise ValueError(f"Unknown pajama sleep transition: {kind}")

        size = max(64, int(size))
        dpr = max(1.0, min(4.0, float(dpr)))
        use_light = lighting_profile is not None and bool(getattr(lighting_profile, "enabled", False))

        if not use_light:
            img = self.pajama_rig.render_daily(size, pose, dpr=dpr, speaking=False, state="idle")
        else:
            with capture_contact_shadows() as shadows:
                char_img = self.pajama_rig.render_daily(size, pose, dpr=dpr, speaking=False, state="idle")
            lit_char = apply_directional_rim_light(
                char_img,
                lighting_profile,
                face_guard_rect=self._face_guard_rect(size, pose),
                work_buffers=self._rim_buffers,
            )
            img = QImage(char_img.size(), _FORMAT)
            img.setDevicePixelRatio(char_img.devicePixelRatio() or dpr)
            img.fill(Qt.GlobalColor.transparent)
            with QPainter(img) as p:
                p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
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

        # 叠加犯困浅紫蓝漂浮 Zzz（bedtime）或晨光柔淡微辉（wake）
        scale = size / 512.0
        with QPainter(img) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            p.translate(0.0, 5.0)
            p.scale(scale, scale)
            if kind == "bedtime":
                # 1–2 枚轻柔浅紫蓝 Zzz 自右上耳际缓缓飘升
                for start_u, end_u, bx, by, sc0, sc1 in (
                    (0.32, 0.96, 356.0, 126.0, 0.68, 1.02),
                    (0.54, 1.00, 380.0, 96.0, 0.82, 1.18),
                ):
                    if u > start_u:
                        lu = _clamp((u - start_u) / max(1e-4, end_u - start_u), 0.0, 1.0)
                        alpha = _smoothstep(0.0, 0.25, lu) * (1.0 - _smoothstep(0.72, 1.0, lu))
                        zx = bx + 18.0 * lu + 4.5 * math.sin(lu * math.pi * 1.5)
                        zy = by - 36.0 * lu
                        zsc = sc0 + (sc1 - sc0) * lu
                        _draw_soft_z(p, zx, zy, zsc, alpha * 0.92, tilt_deg=-8.0 + 6.0 * lu)
            else:
                # 醒来前 32% 由柔光轻拂淡出（仅作用于人物轮廓内，0 透明背景渗漏）
                if u < 0.34:
                    glow_a = (1.0 - _smoothstep(0.0, 0.34, u)) * 0.24
                    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
                    p.setOpacity(glow_a)
                    p.fillRect(QRectF(0.0, 0.0, 512.0, 512.0), QColor(238, 244, 255, 255))

        return img


class PajamaNapPerformance:
    """D4=B Q 版睡衣窝枕小憩舞台：高精透明底图 + 16s 柔和呼吸 + 月夜柔影 + 方向边光 + 2 枚漂浮 Zzz。"""

    SLEEP_SECONDS = PAJAMA_NAP_PERIOD

    @classmethod
    def asset_path(cls, assets_dir) -> Path:
        return Path(assets_dir) / _NAP_REL_PATH

    @classmethod
    def is_available(cls, assets_dir) -> bool:
        path = cls.asset_path(assets_dir)
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                return False
            head = path.read_bytes()[:16]
            if head.startswith(b"RIFF") and b"WEBP" in head:
                return True
            reader = QImageReader(str(path))
            return reader.canRead()
        except OSError:
            return False

    def __init__(self, assets_dir):
        self.assets_dir = Path(assets_dir)
        path = self.asset_path(self.assets_dir)
        image = QImage(str(path))
        if image.isNull():
            raise ValueError(f"Missing or corrupt pajama nap artwork: {path}")
        self.plate = image.convertToFormat(_FORMAT)
        self._last_render_key = None
        self._last_render_cues = None
        self._last_image = QImage()
        self._rim_buffers: dict = {}
        self._work_buffers: dict[tuple, QImage] = {}

    def _borrow_work_image(self, name: str, qsize, density: float) -> QImage:
        key = (name, int(qsize.width()), int(qsize.height()))
        img = self._work_buffers.get(key)
        if img is None:
            if len(self._work_buffers) >= 4:
                self._work_buffers.clear()
            img = QImage(qsize, _FORMAT)
            self._work_buffers[key] = img
        img.setDevicePixelRatio(density)
        img.fill(Qt.GlobalColor.transparent)
        return img

    def clear_buffers(self) -> None:
        """显式释放小憩静息缓存、轮廓光与离屏工作缓冲。"""
        self._last_render_key = None
        self._last_render_cues = None
        self._last_image = QImage()
        self._rim_buffers.clear()
        self._work_buffers.clear()

    @staticmethod
    def _motion(elapsed: float) -> tuple[float, float, float, float]:
        """16 秒周期极轻柔自然呼吸与 2 枚错相漂浮 Zzz 相位。"""
        t = max(0.0, float(elapsed))
        cycle = math.tau * (t % PAJAMA_NAP_PERIOD) / PAJAMA_NAP_PERIOD
        phase = 4.0 * cycle + 0.23 * math.sin(cycle - 0.3)
        breath = math.sin(phase + 0.20 * math.sin(phase - 0.65)) * (0.92 + 0.08 * math.cos(cycle + 0.4))
        dream_sway = math.sin(cycle)
        z_period = 4.0  # 4 周期严格整除 16s，循环无缝
        z1 = (t % z_period) / z_period
        z2 = ((t + z_period * 0.5) % z_period) / z_period
        return breath, dream_sway, z1, z2

    _DRIFT_WEIGHTS = (6.5, 2.5, 42.0, 42.0)

    def render(
        self,
        size,
        elapsed,
        dpr=1.0,
        *,
        quant_px: float = 0.0,
        lighting_profile=None,
    ) -> QImage:
        size = max(64, int(size))
        dpr = max(1.0, min(4.0, float(dpr)))
        cues = self._motion(float(elapsed))
        qpx = float(quant_px) if quant_px else 0.0
        light_key = lighting_profile.cache_key() if lighting_profile is not None else None
        cache_key = ("pajama_nap", size, round(dpr, 3), light_key)
        if (
            qpx > 0.0
            and self._last_render_key == cache_key
            and self._last_render_cues is not None
            and not self._last_image.isNull()
        ):
            scale = (size / 512.0) * dpr
            # 周期相位取环面最短距离，防止回绕误判
            diffs = (
                abs(cues[0] - self._last_render_cues[0]),
                abs(cues[1] - self._last_render_cues[1]),
                min(abs(cues[2] - self._last_render_cues[2]), 1.0 - abs(cues[2] - self._last_render_cues[2])),
                min(abs(cues[3] - self._last_render_cues[3]), 1.0 - abs(cues[3] - self._last_render_cues[3])),
            )
            drift = max(d * w * scale for d, w in zip(diffs, self._DRIFT_WEIGHTS, strict=False))
            if drift < qpx:
                return self._last_image

        breath, dream_sway, z1, z2 = cues
        density = max(2.0, dpr)
        out = QImage(round(size * density), round((size + 14) * density), _FORMAT)
        out.setDevicePixelRatio(density)
        out.fill(Qt.GlobalColor.transparent)
        use_rim = (
            lighting_profile is not None
            and getattr(lighting_profile, "enabled", False)
            and float(getattr(lighting_profile, "rim_opacity", 0.0) or 0.0) > 0.005
        )

        sx = 1.0 - 0.0045 * breath
        sy = 1.0 + 0.0115 * breath
        dy = -1.25 * breath
        angle = 0.32 * dream_sway

        def _paint_nap_character(tp: QPainter) -> None:
            tp.save()
            tp.translate(_NAP_ANCHOR_X, _NAP_ANCHOR_Y + dy)
            if abs(angle) > 1e-4:
                tp.rotate(angle)
            tp.scale(sx, sy)
            tp.translate(-_NAP_ANCHOR_X, -_NAP_ANCHOR_Y)
            tp.drawImage(_NAP_DRAW_RECT, self.plate)
            tp.restore()

        scale = size / 512.0
        with QPainter(out) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            p.translate(0.0, 5.0)
            p.scale(scale, scale)

            # 1) 月夜柔影接地投影（枕下黑猫与铃兰浅绿薄被双柔影，严守底部安全线）
            draw_contact_shadow(
                p,
                204.0,
                458.0,
                122.0,
                18.5,
                opacity=0.82,
                warm_tint=False,
                lighting_profile=lighting_profile,
                max_bottom_y=505.0,
            )
            draw_contact_shadow(
                p,
                316.0,
                476.0,
                142.0,
                20.0,
                opacity=0.90,
                warm_tint=False,
                lighting_profile=lighting_profile,
                max_bottom_y=505.0,
            )

            # 2) Q 版窝枕小憩主体 + 可选方向性夜月边缘微光（避开脸心保护区）
            if not use_rim:
                _paint_nap_character(p)
            else:
                fg = self._borrow_work_image("fg", out.size(), density)
                with QPainter(fg) as fp:
                    fp.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
                    fp.translate(0.0, 5.0)
                    fp.scale(scale, scale)
                    _paint_nap_character(fp)
                fg_lit = apply_directional_rim_light(
                    fg,
                    lighting_profile,
                    face_guard_rect=_NAP_FACE_GUARD_RECT,
                    work_buffers=self._rim_buffers,
                    opacity_scale=0.82,
                )
                p.save()
                p.resetTransform()
                p.drawImage(QPointF(0.0, 0.0), fg_lit)
                p.restore()

            # 3) 2 枚缓慢漂浮淡隐的温柔浅紫蓝 Zzz
            for z_u, base_x, base_y, sc0, sc1 in (
                (z1, 318.0, 174.0, 0.72, 1.10),
                (z2, 344.0, 162.0, 0.84, 1.24),
            ):
                fade_in = _smoothstep(0.0, 0.22, z_u)
                fade_out = 1.0 - _smoothstep(0.68, 1.0, z_u)
                alpha = fade_in * fade_out * 0.88
                zx = base_x + 34.0 * z_u + 7.5 * math.sin(z_u * math.tau)
                zy = base_y - 76.0 * z_u
                zsc = sc0 + (sc1 - sc0) * z_u
                _draw_soft_z(p, zx, zy, zsc, alpha, tilt_deg=-7.0 + 10.0 * math.sin(z_u * math.pi))

        if density != dpr:
            out = out.scaled(
                round(size * dpr),
                round((size + 14) * dpr),
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        out.setDevicePixelRatio(dpr)
        if qpx > 0.0:
            self._last_render_key = cache_key
            self._last_render_cues = cues
            self._last_image = out
        else:
            self._last_render_key = None
            self._last_render_cues = None
            self._last_image = QImage()
        return out

# -*- coding: utf-8 -*-
"""克制东方美学风格的 Vocaloid 电子歌姬灵魂视觉彩蛋（纯 Qt 轻量矢量绘制）。

审美与性能红线：
- 严格保持东方清雅克制风格，绝不使用刺眼霓虹或大块糊屏光斑；
- 8 月 31 日 Miku 生日专属葱绿（``#39C5BB``）微光应援荧光棒：手侧/角落随呼吸轻摇，
  零遮挡脸部与主体线稿，单帧绘制耗时 < 0.15ms；
- 唱歌高能副歌极淡葱绿音律微粒（8 粒细光点/迷你八分音符剪影）与外围 2 道极细半透明声波弧线：
  严格封顶峰值透明度 ``alpha <= 0.32``，随 ``beat_pulse`` 轻呼吸，退回 ``groovy/ballad`` 平滑淡出至 0，
  关闭 ``sing_stage_fx`` 时严格零绘制、零离屏拷贝。
"""
from __future__ import annotations

from datetime import datetime
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QRadialGradient,
)

from agenda import MIKU_BIRTHDAY


MIKU_TEAL_HEX = "#39C5BB"
MIKU_TEAL_RGB = (57, 197, 187)
MAX_CHORUS_FX_ALPHA = 0.32
MAX_CHORUS_ALPHA_U8 = 81  # floor(0.32 * 255) = 81，像素级硬封顶 <= 0.32
CHORUS_INTENSITY_THRESHOLD = 0.68

# 汉服系（春装/冬装）唱歌常驻低饱和轻音符微氛围：淡青 + 浅金，硬封顶 alpha <= 0.22
HANFU_AMBIENT_SKIN_KEYS = frozenset({"kimono", "winter_hanfu"})
HANFU_AMBIENT_TEAL_HEX = "#6EC8C3"
HANFU_AMBIENT_TEAL_RGB = (110, 200, 195)
HANFU_AMBIENT_GOLD_HEX = "#E2C58A"
HANFU_AMBIENT_GOLD_RGB = (226, 197, 138)
MAX_HANFU_AMBIENT_ALPHA = 0.22
MAX_HANFU_AMBIENT_ALPHA_U8 = 56  # floor(0.22 * 255) = 56，像素级硬封顶 <= 0.22

# 4 粒缓慢上升漂浮的汉服常驻轻音符/小菱星（严格落于左右外侧上方开阔通道 x∈[0.11..0.21] 与 [0.79..0.89]，避开面部与下摆双马尾，0% 遮脸且彼此零重叠）
# 格式: (side: -1左/+1右, lane_x_norm, base_y_norm, drift_norm, speed, cycle_off, kind: "note"|"diamond", tone: "teal"|"gold", radius_norm)
_HANFU_AMBIENT_PARTICLES: tuple[tuple[int, float, float, float, float, float, str, str, float], ...] = (
    (-1, 0.142, 0.39, 0.085, 0.105, 0.22, "note", "teal", 0.0220),
    (-1, 0.184, 0.21, 0.075, 0.090, 0.48, "diamond", "gold", 0.0155),
    (1, 0.848, 0.36, 0.085, 0.100, 0.72, "note", "gold", 0.0215),
    (1, 0.814, 0.19, 0.075, 0.085, 0.38, "diamond", "teal", 0.0155),
)

# 8 粒错落分布于左右外侧通道的极淡音律微粒（严格避开面部中心区与外围声波弧线通道，杜绝重叠叠色）
# 格式: (side: -1左/+1右, lane_x_norm, base_y_norm, speed, phase_off, kind: "dot"|"note", radius_norm)
_CHORUS_PARTICLES: tuple[tuple[int, float, float, float, float, str, float], ...] = (
    (-1, 0.125, 0.68, 0.24, 0.15, "dot", 0.0085),
    (-1, 0.170, 0.42, 0.20, 1.35, "note", 0.0145),
    (-1, 0.145, 0.20, 0.26, 2.50, "dot", 0.0075),
    (-1, 0.195, 0.78, 0.19, 3.85, "dot", 0.0080),
    (1, 0.875, 0.66, 0.23, 0.75, "dot", 0.0085),
    (1, 0.830, 0.38, 0.21, 1.95, "note", 0.0145),
    (1, 0.855, 0.18, 0.25, 3.15, "dot", 0.0075),
    (1, 0.805, 0.76, 0.18, 4.40, "note", 0.0130),
)


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else hi if value > hi else value


def _safe_float(value: object, default: float = 0.0) -> float:
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def is_miku_birthday(now_wall=None) -> bool:
    """复用 agenda.MIKU_BIRTHDAY 判断本地日期是否为 8 月 31 日 Miku 生日。"""
    wall = datetime.now() if now_wall is None else now_wall
    try:
        return (int(wall.month), int(wall.day)) == MIKU_BIRTHDAY
    except (AttributeError, TypeError, ValueError):
        return False


def special_day_fx_key(now_wall=None, *, assets_dir=None) -> str:
    """依据本地日期与纪念日资产就绪状态返回特效键；非纪念日或素材未就绪时静默返回空串。"""
    from miku_core.special_days import special_day_for_date

    wall = datetime.now() if now_wall is None else now_wall
    spec = special_day_for_date(wall, assets_dir=assets_dir)
    return spec.fx_key if spec is not None else ""


_SUPPORTED_SPECIAL_DAY_FX = frozenset({"birthday", "miku_39_day"})


class ChorusStageFxState:
    """唱歌高能副歌极淡葱绿特效的平滑淡入/淡出状态机（关闭或退回慢/中速时平滑归零）。"""

    FADE_IN_TAU = 0.60
    FADE_OUT_TAU = 0.72

    def __init__(self) -> None:
        self._mix = 0.0
        self._last_t: float | None = None

    @property
    def mix(self) -> float:
        return self._mix

    def reset(self) -> None:
        self._mix = 0.0
        self._last_t = None

    def step(
        self,
        *,
        enabled: bool,
        tier: str,
        intensity: float,
        now: float | None = None,
        dt: float | None = None,
    ) -> float:
        """推进平滑淡入/淡出系数并返回 ``mix ∈ [0.0, 1.0]``。"""
        if not enabled:
            self._mix = 0.0
            if now is not None:
                self._last_t = _safe_float(now, 0.0)
            return 0.0

        active = (str(tier or "") == "chorus") or (_safe_float(intensity, 0.0) > CHORUS_INTENSITY_THRESHOLD)
        target = 1.0 if active else 0.0

        if dt is not None:
            step_dt = _clamp(_safe_float(dt, 0.0), 0.0, 2.0)
            if now is not None:
                self._last_t = _safe_float(now, 0.0)
        elif now is not None:
            ts = _safe_float(now, 0.0)
            if self._last_t is None:
                step_dt = 0.0
            else:
                raw = ts - self._last_t
                step_dt = _clamp(raw, 0.0, 1.0) if raw >= 0.0 else 0.0
            self._last_t = ts
        else:
            step_dt = 1.0 / 30.0

        if step_dt > 0.0:
            tau = self.FADE_IN_TAU if target > self._mix else self.FADE_OUT_TAU
            alpha = 1.0 - math.exp(-step_dt / tau)
            self._mix += (target - self._mix) * alpha
            self._mix = _clamp(self._mix, 0.0, 1.0)
            if target <= 0.0 and self._mix < 0.005:
                self._mix = 0.0
        return self._mix


def paint_birthday_glowstick(
    painter: QPainter,
    width: float,
    height: float,
    phase: float,
    *,
    dpr: float = 1.0,
    skin_key: str = "kimono",
) -> bool:
    """在角落/手侧绘制一束温润克制的 8.31 葱绿应援荧光棒（单帧 < 0.15ms、零遮挡脸部与主体线稿）。"""
    w = _safe_float(width, 0.0)
    h = _safe_float(height, 0.0)
    if painter is None or w <= 8.0 or h <= 8.0:
        return False
    t = _safe_float(phase, 0.0)
    _ = _safe_float(dpr, 1.0)
    scale = min(w, h)

    # 严格避开中央面部与左侧落地麦架：右下角手侧安全落点
    if str(skin_key or "").strip().lower() == "pajama":
        anchor_x = w * 0.845
        anchor_y = h * 0.775
    else:
        anchor_x = w * 0.855
        anchor_y = h * 0.785

    sway_deg = -14.0 + 6.8 * math.sin(t * 2.05)
    breath = 0.84 + 0.16 * (0.5 + 0.5 * math.sin(t * 2.95))

    tube_w = max(3.2, scale * 0.022)
    tube_h = max(14.0, scale * 0.115)
    handle_w = max(2.6, tube_w * 0.80)
    handle_h = max(7.0, scale * 0.052)
    glow_r = max(10.0, scale * 0.082)

    r, g, b = MIKU_TEAL_RGB
    painter.save()
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.translate(anchor_x, anchor_y)
        painter.rotate(sway_deg)

        # 1) 极克制的温润葱绿微光晕（柔光半径收敛、峰值透明 <= 0.24，绝非刺眼霓虹）
        glow_center = QPointF(0.0, -tube_h * 0.52)
        grad = QRadialGradient(glow_center, glow_r)
        grad.setColorAt(0.0, QColor(r, g, b, int(round(58 * breath))))
        grad.setColorAt(0.45, QColor(r, g, b, int(round(24 * breath))))
        grad.setColorAt(1.0, QColor(r, g, b, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(grad))
        painter.drawEllipse(glow_center, glow_r, glow_r)

        # 2) 宣纸素白握柄 + 极细葱绿环扣
        handle_rect = QRectF(-handle_w * 0.5, 0.0, handle_w, handle_h)
        painter.setPen(QPen(QColor(102, 126, 124, 178), max(0.75, scale * 0.0032)))
        painter.setBrush(QColor(242, 240, 234, 224))
        painter.drawRoundedRect(handle_rect, handle_w * 0.42, handle_w * 0.42)

        collar_h = max(1.6, handle_h * 0.22)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(r, g, b, 190))
        painter.drawRoundedRect(QRectF(-handle_w * 0.55, -collar_h * 0.35, handle_w * 1.1, collar_h), 1.0, 1.0)

        # 3) 葱绿应援棒发光管体（柔和竖向渐变 + 内部素白高光线）
        tube_rect = QRectF(-tube_w * 0.5, -tube_h, tube_w, tube_h)
        tube_grad = QLinearGradient(tube_rect.left(), 0.0, tube_rect.right(), 0.0)
        tube_grad.setColorAt(0.0, QColor(45, 174, 165, 210))
        tube_grad.setColorAt(0.42, QColor(148, 240, 232, 232))
        tube_grad.setColorAt(1.0, QColor(r, g, b, 212))
        painter.setPen(QPen(QColor(46, 158, 150, 165), max(0.7, scale * 0.0028)))
        painter.setBrush(QBrush(tube_grad))
        painter.drawRoundedRect(tube_rect, tube_w * 0.48, tube_w * 0.48)

        # 管体中心微光丝
        painter.setPen(QPen(QColor(232, 254, 251, int(round(175 * breath))), max(0.7, tube_w * 0.20), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(0.0, -tube_h * 0.84), QPointF(0.0, -tube_h * 0.18))

        # 4) 棒尖一粒极轻灵的星点微光
        spark_r = max(1.1, scale * 0.0062)
        spark_y = -tube_h - max(3.0, scale * 0.018) - 1.2 * math.sin(t * 3.1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(172, 246, 239, int(round(122 * breath))))
        painter.drawEllipse(QPointF(tube_w * 0.65, spark_y), spark_r, spark_r)
        return True
    finally:
        painter.restore()


def _draw_mini_eighth_note(painter: QPainter, x: float, y: float, radius: float, color: QColor) -> None:
    """将符头与符干合并为单一矢量剪影一次性绘制，彻底消除连接处重叠叠色以严守 alpha <= 0.32。"""
    r = max(1.6, radius)
    head_rx = r * 0.48
    head_ry = r * 0.36
    stem_h = r * 1.48

    head_path = QPainterPath()
    head_path.addEllipse(QPointF(x, y), head_rx, head_ry)

    stem_x = x + head_rx * 0.88
    top_y = y - stem_h
    stem_line = QPainterPath(QPointF(stem_x, y - head_ry * 0.20))
    stem_line.lineTo(QPointF(stem_x, top_y))
    stem_line.quadTo(QPointF(stem_x + r * 0.72, top_y + r * 0.22), QPointF(stem_x + r * 0.54, top_y + r * 0.72))

    stroker = QPainterPathStroker()
    stroker.setWidth(max(0.85, r * 0.22))
    stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
    stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    unified = head_path.united(stroker.createStroke(stem_line))

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPath(unified)


def _draw_mini_diamond_star(painter: QPainter, x: float, y: float, radius: float, color: QColor) -> None:
    """绘制单路径微凹四角小菱星（一次性无重叠填充，严格遵守单像素透明封顶）。"""
    r = max(1.5, radius)
    inner = r * 0.28
    path = QPainterPath(QPointF(x, y - r))
    path.quadTo(QPointF(x + inner, y - inner), QPointF(x + r, y))
    path.quadTo(QPointF(x + inner, y + inner), QPointF(x, y + r))
    path.quadTo(QPointF(x - inner, y + inner), QPointF(x - r, y))
    path.quadTo(QPointF(x - inner, y - inner), QPointF(x, y - r))
    path.closeSubpath()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPath(path)


def paint_hanfu_ambient_notes(
    painter: QPainter,
    width: float,
    height: float,
    phase: float,
    *,
    sound_level: float | None = None,
    enabled: bool = True,
    skin_key: str = "kimono",
    chorus_mix: float = 0.0,
) -> bool:
    """为汉服系（春装/冬装）唱歌绘制 3–4 粒低饱和淡青/浅金轻音符微氛围（硬封顶 alpha <= 0.22，0% 遮脸）。"""
    if not enabled or painter is None:
        return False
    if str(skin_key or "").strip().lower() not in HANFU_AMBIENT_SKIN_KEYS:
        return False
    w = _safe_float(width, 0.0)
    h = _safe_float(height, 0.0)
    if w <= 8.0 or h <= 8.0:
        return False

    t = _safe_float(phase, 0.0)
    lvl = 0.32 if sound_level is None else _clamp(_safe_float(sound_level, 0.0), 0.0, 1.0)
    audio_breath = 0.72 + 0.28 * lvl
    chorus_damp = 1.0 - 0.22 * _clamp(_safe_float(chorus_mix, 0.0), 0.0, 1.0)
    scale = min(w, h)

    painter.save()
    drawn_any = False
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for side, lane_x, base_y, drift_y, speed, cyc_off, kind, tone, rad_norm in _HANFU_AMBIENT_PARTICLES:
            cycle = (t * speed + cyc_off) % 1.0
            raw_env = math.sin(cycle * math.pi)
            if raw_env <= 0.05:
                continue
            env = raw_env ** 0.65
            rad = max(1.8, scale * rad_norm)
            sway = side * scale * 0.006 * math.sin(t * 1.15 + cyc_off * 6.2831853)
            px = w * lane_x + sway
            if side < 0:
                px = _clamp(px, w * 0.125, w * 0.190)
            else:
                px = _clamp(px, w * 0.810, w * 0.862)
            py = _clamp(h * (base_y - drift_y * (cycle - 0.5)), h * 0.12, h * 0.52)

            shimmer = 0.86 + 0.14 * (0.5 + 0.5 * math.sin(t * 1.75 + cyc_off * 6.2831853))
            alpha_f = min(
                MAX_HANFU_AMBIENT_ALPHA,
                MAX_HANFU_AMBIENT_ALPHA * env * shimmer * audio_breath * chorus_damp,
            )
            alpha_u8 = min(MAX_HANFU_AMBIENT_ALPHA_U8, max(0, int(math.floor(alpha_f * 255.0))))
            if alpha_u8 <= 1:
                continue

            rgb = HANFU_AMBIENT_TEAL_RGB if tone == "teal" else HANFU_AMBIENT_GOLD_RGB
            color = QColor(rgb[0], rgb[1], rgb[2], alpha_u8)
            if kind == "note":
                _draw_mini_eighth_note(painter, px, py, rad, color)
            else:
                _draw_mini_diamond_star(painter, px, py, rad, color)
            drawn_any = True
        return drawn_any
    finally:
        painter.restore()


def paint_chorus_stage_fx(
    painter: QPainter,
    width: float,
    height: float,
    phase: float,
    *,
    fx_mix: float = 1.0,
    beat_pulse: float = 0.0,
    enabled: bool = True,
    tier: str = "chorus",
    intensity: float = 0.8,
    skin_key: str = "kimono",
) -> bool:
    """绘制高能副歌极淡葱绿音律微粒（8 粒）与外围 2 道极细半透明声波弧线（严格限制峰值 alpha <= 0.32）。"""
    if not enabled or painter is None:
        return False
    w = _safe_float(width, 0.0)
    h = _safe_float(height, 0.0)
    if w <= 8.0 or h <= 8.0:
        return False

    mix = _clamp(_safe_float(fx_mix, 0.0), 0.0, 1.0)
    if mix <= 0.004:
        return False

    t = _safe_float(phase, 0.0)
    bp = _clamp(_safe_float(beat_pulse, 0.0), 0.0, 1.0)
    _ = (tier, intensity, skin_key)
    scale = min(w, h)

    # 所有绘制原语的峰值透明度严格锁死 <= MAX_CHORUS_FX_ALPHA (0.32 -> 81/255)
    pulse_breath = 0.76 + 0.24 * bp
    arc_alpha_f = min(MAX_CHORUS_FX_ALPHA * 0.68, MAX_CHORUS_FX_ALPHA * mix * 0.66 * pulse_breath)
    arc_alpha_u8 = min(MAX_CHORUS_ALPHA_U8, max(0, int(math.floor(arc_alpha_f * 255.0))))
    particle_cap_u8 = min(MAX_CHORUS_ALPHA_U8, max(0, int(math.floor(MAX_CHORUS_FX_ALPHA * mix * 255.0))))
    if particle_cap_u8 <= 0 and arc_alpha_u8 <= 0:
        return False

    r, g, b = MIKU_TEAL_RGB
    painter.save()
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 1) 外围 2 道极细半透明声波弧线（左右对称，落于最外侧边距带，严格远离面部与粒子通道）
        if arc_alpha_u8 > 0:
            arc_w = max(0.85, scale * 0.0042)
            expand = (0.010 * bp + 0.005 * math.sin(t * 2.4)) * scale
            cx = w * 0.5
            cy = h * 0.50
            rx = min(w * 0.460, w * 0.440 + expand)
            ry = min(h * 0.400, h * 0.370 + expand)
            arc_rect = QRectF(cx - rx, cy - ry, rx * 2.0, ry * 2.0)

            arc_pen = QPen(QColor(r, g, b, arc_alpha_u8), arc_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(arc_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            # 右侧外弧（-22° 到 +22°）与左侧外弧（158° 到 202°），与粒子通道零重叠
            painter.drawArc(arc_rect, -22 * 16, 44 * 16)
            painter.drawArc(arc_rect, 158 * 16, 44 * 16)

        # 2) 8 粒极淡葱绿音律微粒（5 粒微光点 + 3 粒迷你八分音符，沿各自独立通道轻柔漂浮呼吸）
        if particle_cap_u8 > 0:
            for side, lane_x, base_y, speed, p_off, kind, rad_norm in _CHORUS_PARTICLES:
                cycle = (t * speed + p_off * 0.17) % 1.0
                # 顶部/底部平滑包络，避免生硬切入切出
                env = math.sin(cycle * math.pi)
                if env <= 0.05:
                    continue
                px = w * lane_x + side * scale * 0.012 * math.sin(t * 1.7 + p_off)
                py = h * (base_y - 0.14 * (cycle - 0.5))
                # 钳位在画布内缩安全边距中，杜绝四角与边缘渗漏
                px = _clamp(px, 6.0, w - 6.0)
                py = _clamp(py, 8.0, h - 8.0)

                shimmer = 0.65 + 0.35 * (0.5 + 0.5 * math.sin(t * 2.8 + p_off))
                p_alpha_f = min(MAX_CHORUS_FX_ALPHA, MAX_CHORUS_FX_ALPHA * mix * env * shimmer * (0.82 + 0.18 * bp))
                p_alpha_u8 = min(MAX_CHORUS_ALPHA_U8, max(0, int(math.floor(p_alpha_f * 255.0))))
                if p_alpha_u8 <= 1:
                    continue

                color = QColor(r, g, b, p_alpha_u8)
                rad = max(1.3, scale * rad_norm)
                if kind == "note":
                    _draw_mini_eighth_note(painter, px, py, rad, color)
                else:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(color)
                    painter.drawEllipse(QPointF(px, py), rad, rad)
        return True
    finally:
        painter.restore()


def paint_special_day_overlay(
    painter: QPainter,
    fx_key: str,
    width: float,
    height: float,
    phase: float,
    *,
    dpr: float = 1.0,
    skin_key: str = "kimono",
) -> bool:
    """按纪念日特效键分发克制矢量视觉叠层；未知或空键静默不绘。"""
    clean = str(fx_key or "").strip().lower()
    if clean in ("birthday", "miku_39_day"):
        return paint_birthday_glowstick(painter, width, height, phase, dpr=dpr, skin_key=skin_key)
    return False


def apply_vocaloid_overlays(
    image: QImage,
    *,
    phase: float,
    birthday: bool = False,
    special_day_fx: str = "",
    chorus_mix: float = 0.0,
    beat_pulse: float = 0.0,
    stage_fx_enabled: bool = True,
    tier: str = "ballad",
    intensity: float = 0.0,
    skin_key: str = "kimono",
    ambient_notes: bool = False,
    sound_level: float | None = None,
) -> QImage:
    """按需将汉服常驻轻音符、副歌微粒/声波弧线与纪念日应援叠加至渲染帧；均未激活时零拷贝原样返回输入对象。"""
    if image is None or image.isNull():
        return image
    clean_skin = str(skin_key or "").strip().lower()
    want_ambient = bool(stage_fx_enabled) and bool(ambient_notes) and (clean_skin in HANFU_AMBIENT_SKIN_KEYS)
    want_chorus = bool(stage_fx_enabled) and _safe_float(chorus_mix, 0.0) > 0.004
    resolved_fx = str(special_day_fx or "").strip().lower() or ("birthday" if birthday else "")
    want_special = resolved_fx in _SUPPORTED_SPECIAL_DAY_FX
    if not want_ambient and not want_chorus and not want_special:
        return image

    dpr = _safe_float(image.devicePixelRatio(), 1.0)
    if dpr <= 0.0:
        dpr = 1.0
    logical_w = image.width() / dpr
    logical_h = image.height() / dpr

    out = image.copy()
    out.setDevicePixelRatio(dpr)
    painter = QPainter(out)
    try:
        if want_ambient:
            paint_hanfu_ambient_notes(
                painter,
                logical_w,
                logical_h,
                phase,
                sound_level=sound_level,
                enabled=stage_fx_enabled,
                skin_key=clean_skin,
                chorus_mix=chorus_mix,
            )
        if want_chorus:
            paint_chorus_stage_fx(
                painter,
                logical_w,
                logical_h,
                phase,
                fx_mix=chorus_mix,
                beat_pulse=beat_pulse,
                enabled=stage_fx_enabled,
                tier=tier,
                intensity=intensity,
                skin_key=clean_skin,
            )
        if want_special:
            paint_special_day_overlay(
                painter,
                resolved_fx,
                logical_w,
                logical_h,
                phase,
                dpr=dpr,
                skin_key=clean_skin,
            )
    finally:
        painter.end()
    return out

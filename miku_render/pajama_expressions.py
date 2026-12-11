# -*- coding: utf-8 -*-
"""居家睡衣 2D 骨骼面部微表情、眼睑睫毛形变与连续口型叠绘辅助模块。"""
from __future__ import annotations

from collections.abc import Callable, Sequence
import math
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

from miku_render.pajama_springs import _clamp, _smoothstep

if TYPE_CHECKING:
    from motion import Pose


def aperture_path(
    rect: QRectF,
    closed_line: Sequence[float],
    blink: float,
    open_line: Sequence[float],
) -> QPainterPath:
    """不透明眼睑连续遮罩：随 blink (0..1) 逐像素平滑遮蔽瞳孔。"""
    path = QPainterPath()
    count = 16
    top: list[QPointF] = []
    bottom: list[QPointF] = []
    n_c = len(closed_line) - 1
    n_o = len(open_line) - 1
    for i in range(count + 1):
        u = i / count
        c_y = closed_line[min(n_c, round(u * n_c))]
        o_y = open_line[min(n_o, round(u * n_o))]
        top.append(QPointF(rect.x() + u * rect.width(), rect.y() + (o_y + (c_y - o_y) * blink) * rect.height()))
        bottom.append(QPointF(rect.x() + u * rect.width(), rect.y() + (1.0 + (c_y - 1.0) * blink) * rect.height()))
    path.moveTo(top[0])
    for pt in top[1:]:
        path.lineTo(pt)
    for pt in reversed(bottom):
        path.lineTo(pt)
    path.closeSubpath()
    return path


def emotion_yield(pose: Pose, *, irritation: float = 0.0, chew_puff: float = 0.0) -> float:
    """强硬交互或鼓腮咀嚼期间让步 AI 微表情，防止叠加冲突。"""
    cuddle = _clamp(float(pose.cuddle or 0.0), 0.0, 1.0)
    carry = _clamp(float(pose.carry_mix or 0.0), 0.0, 1.0)
    tasting = _clamp(float(pose.tasting or 0.0), 0.0, 1.0)
    surprise = _clamp(float(pose.surprise or 0.0), 0.0, 1.0)
    return max(0.0, 1.0 - max(cuddle, irritation, carry, tasting, surprise, chew_puff) * 1.25)


def draw_emotion_brows(
    p: QPainter,
    box: QRectF,
    amount: float,
    brow_skin: QPainterPath,
) -> None:
    """在 brow_skin 剪裁内绘制睡衣情绪微眉（正值扬眉灵动、负值柔蹙/小委屈），刘海恒在前层。"""
    val = _clamp(float(amount), -1.0, 1.0)
    if abs(val) <= 0.01:
        return
    p.save()
    p.translate(box.topLeft())
    p.scale(box.width() / 186.0, box.height() / 244.0)
    if not brow_skin.isEmpty():
        p.setClipPath(brow_skin, Qt.ClipOperation.IntersectClip)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if val > 0.0:
        p.setOpacity(min(0.84, 0.25 + 0.60 * val))
        p.setPen(QPen(QColor("#8e686b"), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for sign in (-1.0, 1.0):
            cx = 93.0
            x_out = cx + sign * 42.0
            x_mid = cx + sign * 31.0
            x_in = cx + sign * 20.0
            y_out = 150.5 - 2.0 * val
            y_mid = 145.5 - 4.2 * val
            y_in = 148.5 - 2.6 * val
            brow = QPainterPath(QPointF(x_out, y_out))
            brow.quadTo(QPointF(x_mid, y_mid), QPointF(x_in, y_in))
            p.drawPath(brow)
    else:
        neg = -val
        p.setOpacity(min(0.78, 0.24 + 0.56 * neg))
        p.setPen(QPen(QColor("#8e686b"), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for sign in (-1.0, 1.0):
            cx = 93.0
            x_out = cx + sign * 42.0
            x_mid = cx + sign * 31.0
            x_in = cx + sign * 20.0
            y_out = 148.5 - 1.2 * neg
            y_mid = 147.8 + 1.8 * neg
            y_in = 149.2 + 4.8 * neg
            brow = QPainterPath(QPointF(x_out, y_out))
            brow.quadTo(QPointF(x_mid, y_mid), QPointF(x_in, y_in))
            p.drawPath(brow)
    p.restore()


def draw_emotion_eyes(
    p: QPainter,
    box: QRectF,
    eye_cheek_rgb: Sequence[tuple[int, int, int]],
    eye_soft: float,
    surprise: float,
    bl: float,
    br: float,
    hl: float,
    hr: float,
) -> None:
    """在未闭眼/非满弯月笑眼态叠画柔和下睑微弯与惊觉清亮高光。"""
    p.save()
    p.translate(box.topLeft())
    p.scale(box.width() / 186.0, box.height() / 244.0)
    eye_specs = (
        (56.0, 191.5, 18.5, 176.0, eye_cheek_rgb[0], bl, hl),
        (130.0, 191.5, 18.5, 176.0, eye_cheek_rgb[1], br, hr),
    )
    for cx, cy_bot, rx, cy_mid, (sr, sg, sb), b_val, h_val in eye_specs:
        vis = max(0.0, 1.0 - max(0.0, b_val - 0.15) / 0.57) * max(0.0, 1.0 - h_val / 0.45)
        if vis <= 0.01:
            continue
        soft = _clamp(eye_soft, 0.0, 1.0) * vis
        surp = _clamp(surprise, 0.0, 1.0) * vis
        if soft > 0.01:
            lift = 4.6 * soft
            cushion = QPainterPath(QPointF(cx - rx, cy_bot + 1.0))
            cushion.quadTo(QPointF(cx, cy_bot - lift), QPointF(cx + rx, cy_bot + 1.0))
            cushion.lineTo(QPointF(cx + rx, cy_bot + 5.0))
            cushion.lineTo(QPointF(cx - rx, cy_bot + 5.0))
            cushion.closeSubpath()
            grad = QLinearGradient(QPointF(cx, cy_bot - lift), QPointF(cx, cy_bot + 4.8))
            grad.setColorAt(0.0, QColor(sr, sg, sb, round(215 * soft)))
            grad.setColorAt(0.58, QColor(sr, sg, sb, round(145 * soft)))
            grad.setColorAt(1.0, QColor(sr, sg, sb, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawPath(cushion)

            rim = QPainterPath(QPointF(cx - rx * 0.82, cy_bot + 0.4))
            rim.quadTo(QPointF(cx, cy_bot - lift + 0.3), QPointF(cx + rx * 0.82, cy_bot + 0.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(
                QPen(
                    QColor(178, 122, 124, round(155 * soft)),
                    1.15,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            p.drawPath(rim)
        if surp > 0.01:
            p.setPen(Qt.PenStyle.NoPen)
            halo = QRadialGradient(QPointF(cx, cy_mid - 2.0), 10.5)
            halo.setColorAt(0.0, QColor(255, 255, 250, round(90 * surp)))
            halo.setColorAt(0.65, QColor(244, 255, 250, round(36 * surp)))
            halo.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setBrush(halo)
            p.drawEllipse(QPointF(cx, cy_mid - 2.0), 10.0, 8.2)

            p.setBrush(QColor(255, 255, 253, round(215 * surp)))
            r1 = 2.2 + 0.8 * surp
            p.drawEllipse(QPointF(cx - 5.5, cy_mid - 4.5), r1, r1 * 0.88)
            r2 = 1.1 + 0.5 * surp
            p.drawEllipse(QPointF(cx + 5.0, cy_mid + 3.8), r2, r2)
    p.restore()


def draw_pinched_brows(p: QPainter, box: QRectF, amount: float) -> None:
    """连续微皱小眉（生气/拳击蓄力认真表情，随 amount 0..1 平滑浮现）。"""
    p.save()
    p.translate(box.topLeft())
    p.scale(box.width() / 186.0, box.height() / 244.0)
    p.setOpacity(_clamp(amount, 0.0, 1.0) * 0.72)
    p.setPen(QPen(QColor("#8e6c6f"), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    for sign in (-1.0, 1.0):
        cx = 93.0
        x_out = cx + sign * 48.0
        x_in = cx + sign * 24.0
        y_out = 148.0 - 2.0 * amount
        y_in = 148.0 + 4.5 * amount
        brow = QPainterPath(QPointF(x_out, y_out))
        brow.quadTo(QPointF((x_out + x_in) * 0.5, y_out - 2.0), QPointF(x_in, y_in))
        p.drawPath(brow)
    p.restore()


def draw_morphed_lash(
    p: QPainter,
    rect: QRectF,
    line_vals: Sequence[float],
    is_right: bool,
    *,
    opacity: float = 1.0,
    smile_lift: float = 0.0,
) -> None:
    """绘制统一水彩渐细实心睫毛弧带：随曲线连续形变。"""
    if opacity <= 0.01:
        return
    n = len(line_vals) - 1
    samples = 16
    u_start, u_end = 0.11, 0.89
    top_pts: list[QPointF] = []
    bot_pts: list[QPointF] = []
    max_half = rect.height() * (0.056 + 0.008 * smile_lift)
    for i in range(samples + 1):
        s = i / samples
        u = u_start + (u_end - u_start) * s
        cy = line_vals[min(n, max(0, round(u * n)))] * rect.height()
        outer_s = (1.0 - s) if not is_right else s
        wing_lift = -rect.height() * 0.036 * (max(0.0, (outer_s - 0.72) / 0.28) ** 1.6)
        taper = (math.sin(math.pi * s) ** 0.68) * (0.86 + 0.24 * outer_s)
        half = max(rect.height() * 0.012, max_half * taper)
        px = rect.x() + u * rect.width()
        py = rect.y() + cy + wing_lift
        top_pts.append(QPointF(px, py - half * 0.85))
        bot_pts.append(QPointF(px, py + half * 1.15))

    path = QPainterPath(top_pts[0])
    for pt in top_pts[1:]:
        path.lineTo(pt)
    for pt in reversed(bot_pts):
        path.lineTo(pt)
    path.closeSubpath()

    grad = QLinearGradient(QPointF(rect.left(), rect.center().y()), QPointF(rect.right(), rect.center().y()))
    grad.setColorAt(0.0, QColor("#67464a"))
    grad.setColorAt(0.5, QColor("#4d3337"))
    grad.setColorAt(1.0, QColor("#67464a"))

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setOpacity(p.opacity() * _clamp(opacity, 0.0, 1.0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawPath(path)
    p.restore()


def paint_single_eye(
    p: QPainter,
    box: QRectF,
    eye: dict[str, Any],
    blink: float,
    gaze_x: float,
    gaze_y: float,
    look_eyes: float,
    happy_mix: float,
    *,
    warp_fn: Callable[..., None],
) -> None:
    """绘制单只眼睛：含弯月笑眼连续过渡、不透明眼睑闭合、瞳孔凝视网格变形与前层刘海。"""
    u0, v0, uw, vh = eye["bounds"]
    rect = QRectF(box.x() + u0 * box.width(), box.y() + v0 * box.height(), uw * box.width(), vh * box.height())
    blink = _clamp(blink, 0.0, 1.0)
    happy_mix = _clamp(happy_mix, 0.0, 1.0)
    is_right = bool(eye["is_right"])
    open_line = eye["open_line"]
    closed_line = eye["closed_line"]
    happy_line = eye["happy_line"]

    if happy_mix >= 0.985:
        p.drawImage(rect, eye["happy"])
        return
    if happy_mix > 0.005:
        m = _smoothstep(0.0, 0.985, happy_mix)
        cur_line = [o + (h - o) * m for o, h in zip(open_line, happy_line, strict=False)]
        p.save()
        p.setClipRect(rect)
        p.drawImage(rect, eye["skin"])
        if m < 0.88:
            close_k = _smoothstep(0.0, 0.88, m)
            p.save()
            p.setClipPath(aperture_path(rect, happy_line, close_k, open_line), Qt.ClipOperation.IntersectClip)
            p.drawImage(rect, eye["opened"])
            p.restore()
        if m <= 0.80:
            draw_morphed_lash(p, rect, cur_line, is_right, smile_lift=m)
        else:
            blend_art = _smoothstep(0.80, 0.985, m)
            draw_morphed_lash(p, rect, cur_line, is_right, opacity=1.0 - blend_art, smile_lift=1.0)
            p.save()
            p.setOpacity(blend_art)
            p.drawImage(rect, eye["happy"])
            p.restore()
        p.drawImage(rect, eye["bangs"])
        p.restore()
        return

    shifting = abs(gaze_x) + abs(gaze_y) > 0.03 or abs(look_eyes) > 0.02
    if blink <= 0.005 and not shifting:
        return

    p.save()
    p.setClipRect(rect)
    if blink >= 0.995:
        p.drawImage(rect, eye["closed"])
        p.restore()
        return

    if blink > 0.005:
        p.drawImage(rect, eye["skin"])

    p.save()
    if blink > 0.005:
        p.setClipPath(aperture_path(rect, closed_line, blink, open_line), Qt.ClipOperation.IntersectClip)
    if shifting:
        iris_x = _clamp(gaze_x * 0.012 + look_eyes * 0.020, -0.04, 0.04) * box.width()
        iris_y = _clamp(gaze_y * 0.008, -0.025, 0.025) * box.height()

        def gaze_map(u: float, v: float) -> tuple[float, float]:
            w = (1.0 - blink) * (math.sin(math.pi * u) ** 2) * (math.sin(math.pi * v) ** 2)
            return rect.x() + u * rect.width() + iris_x * w, rect.y() + v * rect.height() + iris_y * w

        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        warp_fn(p, eye["opened"], gaze_map, columns=4, rows=4)
    else:
        p.drawImage(rect, eye["opened"])
    p.restore()

    if blink > 0.005:
        cur_line = [o + (c - o) * blink for o, c in zip(open_line, closed_line, strict=False)]
        if blink <= 0.86:
            draw_morphed_lash(p, rect, cur_line, is_right)
        else:
            blend_art = _smoothstep(0.86, 0.995, blink)
            draw_morphed_lash(p, rect, cur_line, is_right, opacity=1.0 - blend_art)
            p.save()
            p.setOpacity(blend_art)
            p.drawImage(rect, eye["closed"])
            p.restore()
        p.drawImage(rect, eye["bangs"])
    p.restore()


def paint_pout_mouth(p: QPainter, rect: QRectF, amount: float, mouth_skin: QImage) -> None:
    """连续瘪嘴/鼓腮小嘴。"""
    p.save()
    p.translate(rect.topLeft())
    p.scale(rect.width(), rect.height())
    p.setOpacity(_clamp(amount * 2.2, 0.0, 1.0))
    p.drawImage(QRectF(0.0, 0.0, 1.0, 1.0), mouth_skin)
    cx, y = 0.50, 0.50 + 0.03 * amount
    w = 0.16 - 0.05 * amount
    lip = QPainterPath(QPointF(cx - w, y + 0.02 * amount))
    lip.cubicTo(cx - 0.4 * w, y - 0.05 * amount, cx + 0.4 * w, y - 0.05 * amount, cx + w, y + 0.02 * amount)
    p.setPen(QPen(QColor("#9a6064"), 0.044, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(lip)
    if amount > 0.25:
        p.setOpacity(_smoothstep(0.25, 0.85, amount) * 0.75)
        for s in (-1.0, 1.0):
            fold = QPainterPath(QPointF(cx + s * (w + 0.04), y - 0.05))
            fold.quadTo(QPointF(cx + s * (w + 0.01), y), QPointF(cx + s * (w + 0.04), y + 0.06))
            p.drawPath(fold)
    p.restore()


def paint_chew_mouth(p: QPainter, rect: QRectF, amount: float, chew_wave: float) -> None:
    """干饭仓鼠鼓腮咀嚼小嘴。"""
    p.save()
    p.setOpacity(_clamp(amount, 0.0, 1.0))
    p.translate(rect.topLeft())
    p.scale(rect.width(), rect.height())
    cx = 0.50
    y = 0.54 + 0.045 * chew_wave
    w = 0.145 + 0.030 * chew_wave
    lip = QPainterPath(QPointF(cx - w, y))
    lip.quadTo(QPointF(cx, y + 0.035 - 0.025 * chew_wave), QPointF(cx + w, y))
    p.setPen(QPen(QColor("#9a6064"), 0.044, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(lip)
    if amount > 0.20:
        p.setOpacity(_smoothstep(0.20, 0.80, amount) * 0.82)
        for s in (-1.0, 1.0):
            fold = QPainterPath(QPointF(cx + s * (w + 0.045), y - 0.065))
            fold.quadTo(QPointF(cx + s * (w + 0.012), y), QPointF(cx + s * (w + 0.045), y + 0.065))
            p.drawPath(fold)
    p.restore()


def paint_mouth(
    rig: Any,
    p: QPainter,
    box: QRectF,
    pose: Pose,
    speaking: bool,
    *,
    irritation: float,
    smile_override: float = 0.0,
    happy_open_override: float = 0.0,
    mouth_open_override: float | None = None,
    chew_puff: float = 0.0,
    chew_wave: float = 0.0,
) -> None:
    """合成居家睡衣连续口型（说话音频口型、开心大笑、情绪微笑/撇嘴/惊讶、仓鼠咀嚼与生气鼓腮）。"""
    mouth_level = (
        _clamp(float(pose.mouth_open), 0.0, 1.0)
        if mouth_open_override is None
        else _clamp(mouth_open_override, 0.0, 1.0)
    )
    if speaking and not bool(pose.mouth_from_audio):
        t = float(pose.time)
        syllable = 0.5 + 0.5 * math.sin(t * 13.5)
        cadence = 0.68 + 0.32 * math.sin(t * 4.7 + 0.4)
        mouth_level = max(mouth_level, 0.78 * (syllable ** 0.65) * cadence)
    block_smile = max(irritation, chew_puff)
    cuddle = _clamp(float(pose.cuddle), 0.0, 1.0) * (1.0 - block_smile)
    touch_smile = _clamp(float(pose.touch_smile), 0.0, 1.0) * (1.0 - block_smile)
    surprise = _clamp(float(pose.surprise), 0.0, 1.0) * (1.0 - block_smile)
    smile = max(cuddle, touch_smile, smile_override)
    happy_open = _clamp(happy_open_override, 0.0, 1.0)

    # 嘴部微表情在开口说话时按 mouth_calm 平滑退让，换气停顿自然恢复，与 30fps 真口型正交零重影
    emo_yield = emotion_yield(pose, irritation=irritation, chew_puff=chew_puff)
    mouth_calm = _clamp(1.0 - mouth_level * 1.45, 0.0, 1.0)
    emo_smile = _clamp(float(pose.emotion_smile or 0.0), 0.0, 1.0) * emo_yield * mouth_calm
    emo_pout = _clamp(float(pose.emotion_pout or 0.0), 0.0, 1.0) * emo_yield * mouth_calm
    emo_surprise = _clamp(float(pose.emotion_surprise or 0.0), 0.0, 1.0) * emo_yield * mouth_calm
    emo_mouth_max = max(emo_smile, emo_pout, emo_surprise)

    if max(mouth_level, smile, surprise, irritation, happy_open, chew_puff, emo_mouth_max) <= 0.015:
        return

    u, v, w, h = rig.mouth_bounds
    rect = QRectF(box.x() + u * box.width(), box.y() + v * box.height(), w * box.width(), h * box.height())
    p.save()
    mask = QPainterPath()
    mask.addEllipse(rect)
    p.setClipPath(mask)

    underlay = 1.0 - min(1.0, 2.5 * max(irritation, chew_puff))
    emo_gate = underlay * max(0.0, 1.0 - max(smile, surprise) * 1.5)
    has_emo_mouth = happy_open <= 0.02 and emo_mouth_max > 0.015 and emo_gate > 0.01
    if happy_open > 0.02 and underlay > 0.0:
        p.setOpacity(underlay * happy_open)
        p.drawImage(rect, rig.mouth_skin)
        sc = 0.65 + 0.35 * happy_open
        dst = QRectF(
            rect.center().x() - rect.width() * 0.5 * sc,
            rect.center().y() - rect.height() * 0.5 * sc,
            rect.width() * sc,
            rect.height() * sc,
        )
        p.drawImage(dst, rig.mouth_happy)
    else:
        if has_emo_mouth:
            if emo_pout > 0.05:
                paint_pout_mouth(p, rect, emo_pout * emo_gate, rig.mouth_skin)
            elif emo_surprise > emo_smile + 0.05:
                p.setOpacity(emo_surprise * emo_gate)
                p.drawImage(rect, rig.surprise_mouth)
            elif emo_smile > 0.015:
                p.setOpacity(min(1.0, emo_smile * 1.1) * emo_gate)
                p.drawImage(rect, rig.touch_smile_mouth)
                if emo_smile > 0.55:
                    warm_u = min(1.0, (emo_smile - 0.55) / 0.35)
                    p.setOpacity(warm_u * warm_u * (3.0 - 2.0 * warm_u) * 0.58 * emo_gate)
                    p.drawImage(rect, rig.mouth_happy)
        if mouth_level > 0.015 and underlay > 0.0:
            open_op = underlay
            if has_emo_mouth and mouth_level < 0.115:
                open_op *= min(1.0, (mouth_level - 0.015) / 0.10)
            p.setOpacity(open_op)
            p.drawImage(rect, rig.mouth_skin)
            raw_mw = pose.mouth_width
            mw = 1.0 if raw_mw is None else _clamp(float(raw_mw), 0.76, 1.18)
            w_sc = (0.82 + 0.18 * mouth_level) * mw
            h_comp = _clamp(1.0 + (1.0 - mw) * 0.38, 0.86, 1.12)
            ow = rect.width() * w_sc
            oh = min(rect.height() * 1.08, rect.height() * (0.25 + 0.75 * mouth_level) * h_comp)
            opened = QRectF(rect.center().x() - ow * 0.5, rect.center().y() - oh * 0.5, ow, oh)
            p.drawImage(opened, rig.mouth_open)
        elif smile > 0.015 and underlay > 0.0:
            p.setOpacity(underlay * smile)
            p.drawImage(rect, rig.touch_smile_mouth)
        elif surprise > 0.015 and underlay > 0.0:
            p.setOpacity(underlay * surprise)
            p.drawImage(rect, rig.surprise_mouth)

    if chew_puff > 0.015:
        p.setOpacity(_clamp(chew_puff, 0.0, 1.0))
        p.drawImage(rect, rig.mouth_skin)
        paint_chew_mouth(p, rect, chew_puff, chew_wave)
    elif irritation > 0.015:
        paint_pout_mouth(p, rect, irritation, rig.mouth_skin)
    p.restore()


def puffed_head(
    rig: Any,
    p: QPainter,
    box: QRectF,
    amount: float,
    *,
    warp_fn: Callable[..., None],
) -> None:
    """原版同款 5x6 局部连续鼓腮网格变形 + 暖粉腮红（始终基于 head_open 原底图）。"""
    head = rig.parts["head_open"]
    p.drawImage(box, rig.pout_base)
    sx, sy = box.width() / head.width(), box.height() / head.height()
    for tile, artwork, side in rig.pout_cheeks:
        def mapping(u: float, v: float, _tile: Any = tile, _side: float = side) -> tuple[float, float]:
            peak = 0.42
            rise = v / peak if v < peak else (1.0 - v) / (1.0 - peak)
            bulge = (math.sin(math.pi * u) ** 2) * (0.5 - 0.5 * math.cos(math.pi * rise)) * amount
            stretch = -0.17 if _side < 0 else 0.14
            x = _tile.x() + _tile.width() * (u + stretch * bulge)
            y = _tile.y() + _tile.height() * (v + 0.025 * bulge)
            return box.x() + x * sx, box.y() + y * sy

        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        warp_fn(p, artwork, mapping, columns=5, rows=6)
        p.restore()
        gx, gy = mapping(0.55 if side < 0 else 0.45, 0.28)
        gw, gh = tile.width() * sx * 0.65, tile.height() * sy * 0.48
        p.save()
        p.setOpacity(amount * 0.85)
        p.drawImage(QRectF(gx - gw * 0.5, gy - gh * 0.5, gw, gh), rig.cheek_glow)
        p.restore()


def paint_face(
    rig: Any,
    p: QPainter,
    box: QRectF,
    pose: Pose,
    speaking: bool,
    *,
    blink_l: float | None = None,
    blink_r: float | None = None,
    happy_mix: float | None = None,
    happy_mix_l: float | None = None,
    happy_mix_r: float | None = None,
    irritation_override: float | None = None,
    smile_override: float = 0.0,
    happy_open_override: float = 0.0,
    mouth_open_override: float | None = None,
    gaze_x_override: float | None = None,
    gaze_y_override: float | None = None,
    look_eyes_override: float | None = None,
    chew_puff: float = 0.0,
    chew_wave: float = 0.0,
) -> None:
    """在唯一 head_open 底图上连续合成鼓腮、腮红、左右独立眼睑、瞳孔、眉毛与连续嘴巴。"""
    base_blink = _clamp(float(pose.blink), 0.0, 1.0)
    bl = base_blink if blink_l is None else _clamp(blink_l, 0.0, 1.0)
    br = base_blink if blink_r is None else _clamp(blink_r, 0.0, 1.0)
    irritation = (
        _clamp(float(pose.irritation), 0.0, 1.0)
        if irritation_override is None
        else _clamp(irritation_override, 0.0, 1.0)
    )
    chew_p = _clamp(float(chew_puff), 0.0, 1.0)
    cuddle_eyes = bool(pose.cuddle_eyes)
    touch_smile = _clamp(float(pose.touch_smile), 0.0, 1.0)
    cuddle = _clamp(float(pose.cuddle), 0.0, 1.0)
    if happy_mix is None:
        h_default = 1.0 if (cuddle_eyes and irritation < 0.15) else 0.0
    else:
        h_default = _clamp(happy_mix, 0.0, 1.0)
    hl = h_default if happy_mix_l is None else _clamp(happy_mix_l, 0.0, 1.0)
    hr = h_default if happy_mix_r is None else _clamp(happy_mix_r, 0.0, 1.0)
    h_max = max(hl, hr)

    emo_yield = rig._emotion_yield(pose, irritation=irritation, chew_puff=chew_p)
    emo_blush = _clamp(float(pose.emotion_blush or 0.0), 0.0, 1.0) * emo_yield
    emo_brow = _clamp(float(pose.emotion_brow or 0.0), -1.0, 1.0) * emo_yield
    emo_eye_soft = _clamp(float(pose.emotion_eye_soft or 0.0), 0.0, 1.0) * emo_yield
    emo_surprise = _clamp(float(pose.emotion_surprise or 0.0), 0.0, 1.0) * emo_yield

    puff_amt = max(irritation, chew_p * 0.92)
    if puff_amt > 0.01:
        rig._puffed_head(p, box, puff_amt)
    else:
        p.drawImage(box, rig.parts["head_open"])

    blush = max(h_max, touch_smile, cuddle, smile_override, chew_p * 0.88, emo_blush) * (1.0 - irritation)
    if blush > (0.04 if emo_blush > 0.01 else 0.05):
        p.save()
        p.setOpacity(blush * (0.68 if emo_blush > 0.01 else 0.62))
        for cx_u in (0.28, 0.72):
            gw, gh = box.width() * 0.22, box.height() * 0.09
            p.drawImage(
                QRectF(box.x() + cx_u * box.width() - gw * 0.5, box.y() + 0.81 * box.height() - gh * 0.5, gw, gh),
                rig.cheek_glow,
            )
        if emo_blush > 0.42:
            hatch_a = min(1.0, (emo_blush - 0.42) / 0.50) * 0.40 * (1.0 - irritation)
            p.setOpacity(hatch_a)
            p.translate(box.topLeft())
            p.scale(box.width() / 186.0, box.height() / 244.0)
            p.setPen(QPen(QColor("#e08788"), 1.05, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for cx in (52.0, 134.0):
                for dx in (-4.2, 0.8, 5.8):
                    p.drawLine(QPointF(cx + dx - 1.4, 200.5), QPointF(cx + dx + 1.4, 195.5))
        p.restore()

    gx = float(pose.gaze_x) if gaze_x_override is None else float(gaze_x_override)
    gy = float(pose.gaze_y) if gaze_y_override is None else float(gaze_y_override)
    le = float(pose.look_eyes) if look_eyes_override is None else float(look_eyes_override)
    rig._paint_single_eye(p, box, rig.eye_assets[0], bl, gx, gy, le, hl)
    rig._paint_single_eye(p, box, rig.eye_assets[1], br, gx, gy, le, hr)
    if emo_eye_soft > 0.01 or emo_surprise > 0.01:
        rig._draw_emotion_eyes(p, box, emo_eye_soft, emo_surprise, bl, br, hl, hr)

    if irritation > 0.02 and h_max < 0.3:
        rig._draw_pinched_brows(p, box, irritation)
    elif abs(emo_brow) > 0.01 and h_max < 0.3:
        rig._draw_emotion_brows(p, box, emo_brow)

    rig._paint_mouth(
        p,
        box,
        pose,
        speaking,
        irritation=irritation,
        smile_override=smile_override,
        happy_open_override=happy_open_override,
        mouth_open_override=mouth_open_override,
        chew_puff=chew_p,
        chew_wave=chew_wave,
    )


__all__ = (
    "aperture_path",
    "draw_emotion_brows",
    "draw_emotion_eyes",
    "draw_morphed_lash",
    "draw_pinched_brows",
    "emotion_yield",
    "paint_chew_mouth",
    "paint_face",
    "paint_mouth",
    "paint_pout_mouth",
    "paint_single_eye",
    "puffed_head",
)

# -*- coding: utf-8 -*-
"""花间图鉴（时光收集册）矢量徽章绘制器。

包含未遇淡墨圆印、四季花笺、节气回退徽记、岁时礼遇、日常微光 16 枚及圆形贴图徽章绘制。
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

from miku_fonts import tabular_num_font, ui_sans_font

if TYPE_CHECKING:
    from miku_core.codex_catalog import CodexEntry

VERMILION_SEAL_COLOR = "#B84A39"


def _draw_sealed_medallion(
    p: QPainter,
    cx: float,
    cy: float,
    radius: float,
    label: str = "未遇",
) -> None:
    """绘制柔和淡墨圆印剪影（无锁链、无焦虑压迫感）。"""
    p.save()
    p.translate(cx, cy)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(229, 237, 232, 185))
    p.drawEllipse(QPointF(0.0, 0.0), radius, radius)

    p.setPen(QPen(QColor("#BCCEC5"), 1.05, Qt.PenStyle.DashLine))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(0.0, 0.0), radius - 2.6, radius - 2.6)

    p.setPen(QColor("#8EA39A"))
    px = max(11, int(round(radius * 0.56)))
    p.setFont(ui_sans_font(px, weight=QFont.Weight.DemiBold))
    p.drawText(QRectF(-radius, -radius, radius * 2.0, radius * 2.0), Qt.AlignmentFlag.AlignCenter, label)
    p.restore()


def _draw_flower_emblem(
    p: QPainter,
    cx: float,
    cy: float,
    radius: float,
    entry: CodexEntry,
) -> None:
    """为花笺卷绘制温润水彩感手绘风花卉徽记。"""
    accent = QColor(entry.accent or "#7ca492")
    if not accent.isValid():
        accent = QColor("#7ca492")

    p.save()
    p.translate(cx, cy)

    # 宣纸水彩柔晕底
    glow = QRadialGradient(QPointF(0.0, 0.0), radius)
    c_mid = QColor(accent)
    c_mid.setAlpha(42)
    c_edge = QColor(accent)
    c_edge.setAlpha(0)
    glow.setColorAt(0.0, c_mid)
    glow.setColorAt(0.75, QColor(accent.red(), accent.green(), accent.blue(), 18))
    glow.setColorAt(1.0, c_edge)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(glow)
    p.drawEllipse(QPointF(0.0, 0.0), radius, radius)

    key = entry.key
    petal_fill = QColor(accent)
    petal_fill.setAlpha(186)
    petal_stroke = QPen(accent.darker(118), 0.9)

    if key in ("aut_maple", "win_pine"):
        # 青枫 / 青松：三枝叶瓣或常青松针扇面
        p.setPen(QPen(accent.darker(125), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        count = 7 if key == "win_pine" else 5
        span = 110.0 if key == "win_pine" else 140.0
        for i in range(count):
            ang = math.radians(-90.0 - span / 2.0 + span * i / max(1, count - 1))
            r_len = radius * (0.72 if i % 2 == 0 else 0.58)
            p.drawLine(
                QPointF(0.0, radius * 0.28),
                QPointF(math.cos(ang) * r_len, math.sin(ang) * r_len + radius * 0.14),
            )
        if key == "aut_maple":
            p.setPen(petal_stroke)
            p.setBrush(petal_fill)
            for ang_deg in (-55, -20, 15, 50):
                p.save()
                p.rotate(ang_deg)
                p.drawEllipse(QRectF(-radius * 0.16, -radius * 0.62, radius * 0.32, radius * 0.56))
                p.restore()
    elif key in ("sum_lotus", "aut_chrysanthemum", "spr_peony", "win_camellia"):
        # 丰盈重瓣花卉
        petals = 8 if key in ("aut_chrysanthemum", "sum_lotus") else 6
        p.setPen(petal_stroke)
        p.setBrush(petal_fill)
        for i in range(petals):
            p.save()
            p.rotate(i * (360.0 / petals))
            p.drawEllipse(QRectF(-radius * 0.19, -radius * 0.68, radius * 0.38, radius * 0.56))
            p.restore()
        inner_fill = QColor(accent).lighter(128)
        inner_fill.setAlpha(210)
        p.setBrush(inner_fill)
        for i in range(petals):
            p.save()
            p.rotate(i * (360.0 / petals) + 180.0 / petals)
            p.drawEllipse(QRectF(-radius * 0.13, -radius * 0.44, radius * 0.26, radius * 0.36))
            p.restore()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#f4d88c"))
        p.drawEllipse(QPointF(0.0, 0.0), radius * 0.16, radius * 0.16)
    else:
        # 经典五瓣花信（樱、梅、玉兰、茉莉、金桂、水仙等）
        petals = 4 if key == "aut_osmanthus" else 5
        p.setPen(petal_stroke)
        p.setBrush(petal_fill)
        for i in range(petals):
            p.save()
            p.rotate(i * (360.0 / petals) - 18.0)
            p.drawEllipse(QRectF(-radius * 0.21, -radius * 0.66, radius * 0.42, radius * 0.52))
            p.restore()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#f7e3a6"))
        p.drawEllipse(QPointF(0.0, 0.0), radius * 0.18, radius * 0.18)
        p.setBrush(accent.darker(110))
        p.drawEllipse(QPointF(0.0, 0.0), radius * 0.07, radius * 0.07)

    p.restore()


def _draw_term_fallback_emblem(
    p: QPainter,
    cx: float,
    cy: float,
    radius: float,
    entry: CodexEntry,
) -> None:
    """为四个无 webp 贴图的主节气（春分/夏至/秋分/冬至）及资源缺失场景绘制专属水彩矢量徽记。"""
    accent = QColor(entry.accent or "#5d997f")
    p.save()
    p.translate(cx, cy)

    # 柔和宣纸圆晕
    p.setPen(Qt.PenStyle.NoPen)
    bg = QColor(accent)
    bg.setAlpha(30)
    p.setBrush(bg)
    p.drawEllipse(QPointF(0.0, 0.0), radius, radius)

    key = entry.icon_key
    if key == "petals":
        # 春分 · 樱吹雪：三瓣轻扬樱花
        p.setPen(QPen(QColor("#b86678"), 0.8))
        p.setBrush(QColor(222, 146, 162, 215))
        for dx, dy, rot, sc in ((-6, -5, -24, 1.0), (7, -2, 32, 0.92), (-1, 7, 12, 0.84)):
            p.save()
            p.translate(dx * radius / 20.0, dy * radius / 20.0)
            p.rotate(rot)
            p.scale(sc, sc)
            p.drawEllipse(QRectF(-radius * 0.20, -radius * 0.34, radius * 0.40, radius * 0.62))
            p.restore()
    elif key == "summer":
        # 夏至 · 萤火芦汀：柔弯芦叶与暖黄萤火光点
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#4f8d74"), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        reed1 = QPainterPath(QPointF(-radius * 0.30, radius * 0.56))
        reed1.quadTo(-radius * 0.24, 0.0, -radius * 0.04, -radius * 0.48)
        p.drawPath(reed1)
        reed2 = QPainterPath(QPointF(radius * 0.16, radius * 0.56))
        reed2.quadTo(radius * 0.12, radius * 0.08, radius * 0.32, -radius * 0.34)
        p.drawPath(reed2)
        reed3 = QPainterPath(QPointF(-radius * 0.08, radius * 0.54))
        reed3.quadTo(-radius * 0.38, radius * 0.14, -radius * 0.46, -radius * 0.16)
        p.drawPath(reed3)
        for fx, fy, r_glow in ((-0.26, -0.26, 0.24), (0.34, -0.18, 0.26), (0.08, 0.12, 0.20)):
            g = QRadialGradient(QPointF(fx * radius, fy * radius), r_glow * radius)
            g.setColorAt(0.0, QColor(255, 244, 165, 245))
            g.setColorAt(0.45, QColor(246, 212, 98, 170))
            g.setColorAt(1.0, QColor(240, 198, 86, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(g)
            p.drawEllipse(QPointF(fx * radius, fy * radius), r_glow * radius, r_glow * radius)
    elif key == "autumn":
        # 秋分 · 枫银共舞：红枫瓣与银杏扇叶
        p.setPen(QPen(QColor("#9c5439"), 0.9))
        p.setBrush(QColor(200, 108, 76, 215))
        for ang in (-55, -18, 18, 55):
            p.save()
            p.translate(-radius * 0.10, radius * 0.10)
            p.rotate(ang)
            p.drawEllipse(QRectF(-radius * 0.12, -radius * 0.56, radius * 0.24, radius * 0.52))
            p.restore()
        # 银杏叶
        p.setPen(QPen(QColor("#b68d3a"), 0.9))
        p.setBrush(QColor(232, 194, 98, 215))
        p.save()
        p.translate(radius * 0.26, radius * 0.18)
        p.rotate(26)
        p.drawPie(QRectF(-radius * 0.34, -radius * 0.34, radius * 0.68, radius * 0.68), 35 * 16, 110 * 16)
        p.restore()
    else:
        # 冬至 · 月下霜梅（及其他通用兜底）
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(246, 232, 190, 225))
        p.drawEllipse(QPointF(-radius * 0.14, -radius * 0.16), radius * 0.42, radius * 0.42)
        p.setPen(QPen(QColor("#6d4e58"), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(-radius * 0.58, radius * 0.48), QPointF(radius * 0.50, -radius * 0.10))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#c46d7a"))
        for mx, my in ((0.16, 0.08), (0.36, -0.08), (-0.06, 0.22)):
            p.drawEllipse(QPointF(mx * radius, my * radius), radius * 0.14, radius * 0.14)
    p.restore()


def _draw_encounter_vector_emblem(
    p: QPainter,
    cx: float,
    cy: float,
    radius: float,
    entry: CodexEntry,
) -> None:
    """为圣诞袜、热乎大米饭、陪伴里程碑与专注青灯绘制手绘质感矢量徽记。"""
    accent = QColor(entry.accent or "#478879")
    p.save()
    p.translate(cx, cy)

    # 宣纸暖光圆底
    bg = QColor(accent)
    bg.setAlpha(28)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawEllipse(QPointF(0.0, 0.0), radius, radius)

    key = entry.icon_key
    s = radius / 22.0

    if key == "christmas":
        # 圣诞长袜 + 白毛滚边 + 冬青微星
        sock = QPainterPath()
        sock.moveTo(-6 * s, -12 * s)
        sock.lineTo(5 * s, -12 * s)
        sock.lineTo(5 * s, 3 * s)
        sock.quadTo(6 * s, 12 * s, -2 * s, 13 * s)
        sock.lineTo(-10 * s, 13 * s)
        sock.quadTo(-15 * s, 12 * s, -14 * s, 7 * s)
        sock.quadTo(-13 * s, 2 * s, -6 * s, 3 * s)
        sock.closeSubpath()
        p.setPen(QPen(QColor("#8c3932"), 1.1))
        p.setBrush(QColor("#c4554b"))
        p.drawPath(sock)
        p.setPen(QPen(QColor("#d9d1c2"), 0.9))
        p.setBrush(QColor("#fcf9f2"))
        p.drawRoundedRect(QRectF(-8 * s, -14 * s, 15 * s, 5.5 * s), 2.5 * s, 2.5 * s)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#e9c56b"))
        p.drawEllipse(QPointF(10 * s, -9 * s), 2.4 * s, 2.4 * s)
    elif key == "gift_rice":
        # 热乎大米饭：圆润米山 + 青瓷碗 + 袅袅暖气
        p.setPen(QPen(QColor("#d4cbb8"), 1.0))
        p.setBrush(QColor("#fffdf8"))
        p.drawEllipse(QRectF(-11 * s, -7 * s, 22 * s, 13 * s))
        # 青瓷碗身
        bowl = QPainterPath()
        bowl.moveTo(-13 * s, 0.0)
        bowl.lineTo(13 * s, 0.0)
        bowl.quadTo(11 * s, 11 * s, 5 * s, 11.5 * s)
        bowl.lineTo(-5 * s, 11.5 * s)
        bowl.quadTo(-11 * s, 11 * s, -13 * s, 0.0)
        bowl.closeSubpath()
        p.setPen(QPen(QColor("#4a8272"), 1.1))
        p.setBrush(QColor("#8fc2b3"))
        p.drawPath(bowl)
        p.setPen(QPen(QColor("#d8b980"), 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for sx in (-5 * s, 0.0, 5 * s):
            steam = QPainterPath(QPointF(sx, -9 * s))
            steam.quadTo(sx - 2.2 * s, -12.5 * s, sx + 1.0 * s, -15.5 * s)
            p.drawPath(steam)
    elif key.startswith("milestone_"):
        # 陪伴里程碑：青竹/金环徽章 + 居中楷体数字天数
        days_text = key.split("_", 1)[1]
        ring_color = QColor(accent)
        p.setPen(QPen(ring_color, 1.8))
        p.setBrush(QColor(255, 252, 245, 225))
        p.drawEllipse(QPointF(0.0, 0.0), radius * 0.78, radius * 0.78)
        p.setPen(QPen(ring_color.lighter(128), 0.9, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(0.0, 0.0), radius * 0.62, radius * 0.62)
        p.setPen(ring_color.darker(118))
        days_px = max(11, int(round(radius * (0.48 if len(days_text) >= 3 else 0.58))))
        p.setFont(tabular_num_font(days_px, weight=QFont.Weight.Bold))
        p.drawText(QRectF(-radius, -radius * 0.5, radius * 2.0, radius), Qt.AlignmentFlag.AlignCenter, days_text)
        # 底部一点小叶装饰
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ring_color)
        p.drawEllipse(QPointF(-3.5 * s, 11.5 * s), 3.0 * s, 1.5 * s)
        p.drawEllipse(QPointF(3.5 * s, 11.5 * s), 3.0 * s, 1.5 * s)
    elif key in ("focus_first", "focus_10"):
        # 专注伴读灯盏（案头初灯 / 十卷青灯）
        glow = QRadialGradient(QPointF(0.0, -3 * s), radius * 0.85)
        glow.setColorAt(0.0, QColor(252, 232, 160, 210 if key == "focus_10" else 160))
        glow.setColorAt(1.0, QColor(252, 232, 160, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QPointF(0.0, -3 * s), radius * 0.85, radius * 0.85)
        # 灯罩（青灯）
        shade = QPainterPath()
        shade.moveTo(-7 * s, -11 * s)
        shade.lineTo(7 * s, -11 * s)
        shade.lineTo(11 * s, 0.0)
        shade.lineTo(-11 * s, 0.0)
        shade.closeSubpath()
        p.setPen(QPen(QColor("#2c6858"), 1.1))
        p.setBrush(QColor("#4f917f") if key == "focus_10" else QColor("#6ba695"))
        p.drawPath(shade)
        # 灯柱与底座
        p.setPen(QPen(QColor("#5d7b71"), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(0.0, 0.0), QPointF(0.0, 10 * s))
        p.setPen(QPen(QColor("#44665c"), 1.2))
        p.setBrush(QColor("#8cb3a6"))
        p.drawRoundedRect(QRectF(-8 * s, 9.5 * s, 16 * s, 3.6 * s), 1.8 * s, 1.8 * s)
        if key == "focus_10":
            # 十卷青灯额外添两点金星微光
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#e4b958"))
            p.drawEllipse(QPointF(-12 * s, -7 * s), 2.1 * s, 2.1 * s)
            p.drawEllipse(QPointF(12 * s, -8 * s), 2.1 * s, 2.1 * s)
    else:
        _draw_flower_emblem(p, 0.0, 0.0, radius, entry)

    p.restore()


def _draw_glimmer_vector_emblem(
    p: QPainter,
    cx: float,
    cy: float,
    radius: float,
    entry: CodexEntry,
    *,
    silhouette: bool = False,
) -> None:
    """为日常微光卷 16 枚条目绘制对应素雅古风剪影（未遇）与温润水彩点亮矢量微徽章。"""
    accent = QColor(entry.accent or "#5b9682")
    if not accent.isValid():
        accent = QColor("#5b9682")

    p.save()
    p.translate(cx, cy)

    if silhouette:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(229, 237, 232, 185))
        p.drawEllipse(QPointF(0.0, 0.0), radius, radius)
        p.setPen(QPen(QColor("#BCCEC5"), 1.0, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(0.0, 0.0), radius - 2.4, radius - 2.4)
        ink = QColor("#8DA399")
        fill_main = QColor(156, 177, 168, 125)
        fill_soft = QColor(186, 203, 195, 115)
        fill_hi = QColor(235, 241, 238, 170)
        warm = QColor(168, 184, 176, 130)
    else:
        glow = QRadialGradient(QPointF(0.0, 0.0), radius)
        glow.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 46))
        glow.setColorAt(0.75, QColor(accent.red(), accent.green(), accent.blue(), 18))
        glow.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QPointF(0.0, 0.0), radius, radius)
        ink = accent.darker(132)
        fill_main = QColor(accent)
        fill_main.setAlpha(205)
        fill_soft = QColor(accent).lighter(132)
        fill_soft.setAlpha(185)
        fill_hi = QColor("#FAF6EC")
        warm = QColor("#E4B95E")

    key = entry.icon_key or entry.key
    s = radius / 22.0

    def _star4(px: float, py: float, r_outer: float, color: QColor) -> None:
        path = QPainterPath()
        r_in = r_outer * 0.36
        for i in range(8):
            ang = math.radians(i * 45.0 - 90.0)
            rr = r_outer if i % 2 == 0 else r_in
            pt = QPointF(px + math.cos(ang) * rr, py + math.sin(ang) * rr)
            if i == 0:
                path.moveTo(pt)
            else:
                path.lineTo(pt)
        path.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawPath(path)

    if key == "glimmer_streak_3":
        # 三日初暖：三颗递升暖星与柔弧
        arc = QPainterPath(QPointF(-12 * s, 7 * s))
        arc.quadTo(0.0, -4 * s, 12 * s, -5 * s)
        p.setPen(QPen(ink, 1.15, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(arc)
        _star4(-9 * s, 4 * s, 4.2 * s, fill_soft)
        _star4(0.0, -1 * s, 5.2 * s, fill_main)
        _star4(9.5 * s, -6 * s, 6.2 * s, warm)
    elif key == "glimmer_streak_7":
        # 七日成诗：素雅诗笺折卷 + 细竹三叶
        p.setPen(QPen(ink, 1.1))
        p.setBrush(fill_hi)
        p.drawRoundedRect(QRectF(-10 * s, -11 * s, 20 * s, 22 * s), 3.0 * s, 3.0 * s)
        p.setPen(QPen(fill_main, 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for lx in (-4.5 * s, 0.5 * s, 5.0 * s):
            p.drawLine(QPointF(lx, -6.5 * s), QPointF(lx, 5.5 * s))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(warm)
        p.drawRoundedRect(QRectF(-7.5 * s, 6.2 * s, 4.2 * s, 3.2 * s), 1.0 * s, 1.0 * s)
    elif key == "glimmer_days_21":
        # 月满长伴：满月清辉与柔和云缕
        p.setPen(QPen(ink, 1.05))
        p.setBrush(warm if not silhouette else fill_soft)
        p.drawEllipse(QPointF(0.0, -2.5 * s), 9.2 * s, 9.2 * s)
        cloud = QPainterPath(QPointF(-13 * s, 7 * s))
        cloud.cubicTo(-9 * s, 2.5 * s, -3 * s, 3.0 * s, 0.0, 5.5 * s)
        cloud.cubicTo(4 * s, 2.8 * s, 10 * s, 3.5 * s, 13 * s, 7.5 * s)
        p.setPen(QPen(ink, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(cloud)
        _star4(11 * s, -9 * s, 3.2 * s, fill_main)
    elif key == "glimmer_music_10":
        # 十曲知音：单八分音符 + 声波微弧
        p.setPen(QPen(ink, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(-1 * s, 7 * s), QPointF(-1 * s, -10 * s))
        flag = QPainterPath(QPointF(-1 * s, -10 * s))
        flag.quadTo(8 * s, -8 * s, 6.5 * s, -1 * s)
        p.drawPath(flag)
        p.setBrush(fill_main)
        p.drawEllipse(QRectF(-8.5 * s, 4.5 * s, 8.2 * s, 5.8 * s))
        p.setPen(QPen(fill_soft, 1.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(4 * s, -6 * s, 9 * s, 12 * s), -45 * 16, 90 * 16)
    elif key == "glimmer_music_50":
        # 五十余韵：双连音符 + 水墨波纹
        p.setPen(QPen(ink, 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(-5 * s, 7 * s), QPointF(-5 * s, -9 * s))
        p.drawLine(QPointF(7 * s, 4.5 * s), QPointF(7 * s, -11 * s))
        p.drawLine(QPointF(-5 * s, -9 * s), QPointF(7 * s, -11 * s))
        p.drawLine(QPointF(-5 * s, -5.5 * s), QPointF(7 * s, -7.5 * s))
        p.setBrush(fill_main)
        p.drawEllipse(QRectF(-11.5 * s, 4.5 * s, 7.2 * s, 5.2 * s))
        p.drawEllipse(QRectF(0.5 * s, 2.2 * s, 7.2 * s, 5.2 * s))
    elif key == "glimmer_music_100":
        # 百曲长歌：古雅黑胶唱片 + 金纹中心标
        p.setPen(QPen(ink, 1.15))
        p.setBrush(QColor("#43474B") if not silhouette else fill_main)
        p.drawEllipse(QPointF(0.0, 0.0), 12.2 * s, 12.2 * s)
        p.setPen(QPen(fill_hi if not silhouette else QColor("#DCE4E0"), 0.75))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(0.0, 0.0), 9.0 * s, 9.0 * s)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(warm)
        p.drawEllipse(QPointF(0.0, 0.0), 4.4 * s, 4.4 * s)
        p.setBrush(fill_hi)
        p.drawEllipse(QPointF(0.0, 0.0), 1.4 * s, 1.4 * s)
    elif key == "glimmer_cover_1":
        # 初试新声：复古小话筒 + 轻声圈
        p.setPen(QPen(ink, 1.15))
        p.setBrush(fill_main)
        p.drawRoundedRect(QRectF(-4.5 * s, -12 * s, 9 * s, 13.5 * s), 4.5 * s, 4.5 * s)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(-8.2 * s, -6.5 * s, 16.4 * s, 13.5 * s), 195 * 16, 150 * 16)
        p.drawLine(QPointF(0.0, 7.0 * s), QPointF(0.0, 12.0 * s))
        p.drawLine(QPointF(-5.5 * s, 12.0 * s), QPointF(5.5 * s, 12.0 * s))
    elif key == "glimmer_cover_5":
        # 五音相和：五线涟漪 + 音符小星
        p.setPen(QPen(fill_soft, 0.95, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for dy in (-6.0, -3.0, 0.0, 3.0, 6.0):
            wave = QPainterPath(QPointF(-13 * s, dy * s))
            wave.quadTo(0.0, (dy - 2.6) * s, 13 * s, dy * s)
            p.drawPath(wave)
        p.setPen(QPen(ink, 1.1))
        p.setBrush(fill_main)
        p.drawEllipse(QPointF(-5 * s, 2.5 * s), 2.8 * s, 2.1 * s)
        p.drawEllipse(QPointF(4.5 * s, -2.5 * s), 2.8 * s, 2.1 * s)
        p.drawLine(QPointF(-2.5 * s, 2.5 * s), QPointF(-2.5 * s, -7.5 * s))
        p.drawLine(QPointF(7.0 * s, -2.5 * s), QPointF(7.0 * s, -11.0 * s))
    elif key == "glimmer_cover_10":
        # 十曲安可：舞台星光 + 葱绿双音符
        _star4(0.0, -6.5 * s, 6.8 * s, warm)
        _star4(-10 * s, -2 * s, 3.2 * s, fill_soft)
        _star4(10 * s, -2 * s, 3.2 * s, fill_soft)
        p.setPen(QPen(ink, 1.25, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(-4 * s, 10 * s), QPointF(-4 * s, 1 * s))
        p.drawLine(QPointF(5 * s, 9 * s), QPointF(5 * s, 0.0))
        p.drawLine(QPointF(-4 * s, 1 * s), QPointF(5 * s, 0.0))
        p.setBrush(fill_main)
        p.drawEllipse(QRectF(-9.2 * s, 7.6 * s, 5.8 * s, 4.2 * s))
        p.drawEllipse(QRectF(-0.2 * s, 6.6 * s, 5.8 * s, 4.2 * s))
    elif key == "glimmer_focus_5h":
        # 盏茶静心：冰裂青瓷茶盏 + 袅袅热气
        p.setPen(QPen(ink, 1.0))
        p.setBrush(QColor("#A47E58") if not silhouette else fill_soft)
        p.drawEllipse(QRectF(-12 * s, 6.2 * s, 24 * s, 5.2 * s))
        cup = QPainterPath(QPointF(-9.5 * s, -2.0 * s))
        cup.lineTo(9.5 * s, -2.0 * s)
        cup.quadTo(8.5 * s, 8.2 * s, 0.0, 8.4 * s)
        cup.quadTo(-8.5 * s, 8.2 * s, -9.5 * s, -2.0 * s)
        cup.closeSubpath()
        p.setPen(QPen(ink, 1.1))
        p.setBrush(fill_main)
        p.drawPath(cup)
        p.setPen(QPen(fill_soft, 1.15, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for sx in (-3.2 * s, 2.8 * s):
            st = QPainterPath(QPointF(sx, -4.5 * s))
            st.quadTo(sx - 2.0 * s, -8.5 * s, sx + 1.2 * s, -12.0 * s)
            p.drawPath(st)
    elif key == "glimmer_focus_15h":
        # 笔底生花：素白笔筒 + 细竹笔与葱绿小笔帽
        p.setPen(QPen(ink, 1.15, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(-4.5 * s, -2.0 * s), QPointF(-8.0 * s, -12.0 * s))
        p.setPen(QPen(fill_main, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(3.5 * s, -2.0 * s), QPointF(6.5 * s, -11.5 * s))
        p.setPen(QPen(ink, 1.1))
        p.setBrush(fill_hi)
        p.drawRoundedRect(QRectF(-8.0 * s, -2.5 * s, 16.0 * s, 14.5 * s), 3.0 * s, 3.0 * s)
        p.setPen(QPen(fill_main, 1.4))
        p.drawLine(QPointF(-7.2 * s, 7.5 * s), QPointF(7.2 * s, 7.5 * s))
    elif key == "glimmer_focus_30h":
        # 青翠常在：素陶小盆 + 薄荷青多肉莲座
        pot = QPainterPath(QPointF(-8.5 * s, 2.0 * s))
        pot.lineTo(8.5 * s, 2.0 * s)
        pot.lineTo(6.2 * s, 11.5 * s)
        pot.lineTo(-6.2 * s, 11.5 * s)
        pot.closeSubpath()
        p.setPen(QPen(ink, 1.05))
        p.setBrush(QColor("#C89670") if not silhouette else fill_soft)
        p.drawPath(pot)
        p.setBrush(fill_main)
        for ang in (-52, -22, 0, 22, 52):
            p.save()
            p.translate(0.0, 2.5 * s)
            p.rotate(ang)
            p.drawEllipse(QRectF(-3.0 * s, -11.0 * s, 6.0 * s, 9.5 * s))
            p.restore()
        p.setBrush(fill_soft)
        p.drawEllipse(QPointF(0.0, -3.0 * s), 3.5 * s, 4.2 * s)
    elif key == "glimmer_focus_night":
        # 深夜孤灯：弯月微星 + 案头暖光小台灯
        moon = QPainterPath()
        moon.addEllipse(QPointF(-7.5 * s, -7.5 * s), 5.2 * s, 5.2 * s)
        cut = QPainterPath()
        cut.addEllipse(QPointF(-5.2 * s, -8.8 * s), 4.6 * s, 4.6 * s)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(warm)
        p.drawPath(moon.subtracted(cut))
        shade = QPainterPath(QPointF(-2 * s, -5 * s))
        shade.lineTo(8 * s, -5 * s)
        shade.lineTo(11 * s, 2.5 * s)
        shade.lineTo(-5 * s, 2.5 * s)
        shade.closeSubpath()
        p.setPen(QPen(ink, 1.05))
        p.setBrush(fill_main)
        p.drawPath(shade)
        p.drawLine(QPointF(3 * s, 2.5 * s), QPointF(3 * s, 10.5 * s))
        p.drawLine(QPointF(-2 * s, 10.5 * s), QPointF(8 * s, 10.5 * s))
    elif key == "glimmer_todo_10":
        # 十件小事：素笺清单 + 三道小勾
        p.setPen(QPen(ink, 1.1))
        p.setBrush(fill_hi)
        p.drawRoundedRect(QRectF(-9.5 * s, -11.5 * s, 19.0 * s, 23.0 * s), 3.0 * s, 3.0 * s)
        for row_y in (-5.5 * s, 0.0, 5.5 * s):
            p.setPen(
                QPen(
                    fill_main,
                    1.35,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            p.drawLine(QPointF(-6.2 * s, row_y), QPointF(-4.2 * s, row_y + 2.0 * s))
            p.drawLine(QPointF(-4.2 * s, row_y + 2.0 * s), QPointF(-1.4 * s, row_y - 1.8 * s))
            p.setPen(QPen(ink, 1.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(1.2 * s, row_y + 0.3 * s), QPointF(6.5 * s, row_y + 0.3 * s))
    elif key == "glimmer_letter_first":
        # 青鸟来信：宣纸信封 + 朱红小封缄
        p.setPen(QPen(ink, 1.1))
        p.setBrush(fill_hi)
        p.drawRoundedRect(QRectF(-12 * s, -8 * s, 24 * s, 16 * s), 2.5 * s, 2.5 * s)
        flap = QPainterPath(QPointF(-11.5 * s, -7.5 * s))
        flap.lineTo(0.0, 1.5 * s)
        flap.lineTo(11.5 * s, -7.5 * s)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(flap)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(VERMILION_SEAL_COLOR) if not silhouette else fill_main)
        p.drawEllipse(QPointF(0.0, 1.2 * s), 3.1 * s, 3.1 * s)
    else:
        # 上上吉光（及其他兜底）：祥云暖金花笺与吉光星芒
        p.setPen(QPen(ink, 1.1))
        p.setBrush(fill_hi)
        p.drawRoundedRect(QRectF(-6.5 * s, -12.0 * s, 13.0 * s, 24.0 * s), 2.8 * s, 2.8 * s)
        p.setPen(QPen(warm, 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(-4.2 * s, -9.5 * s, 8.4 * s, 19.0 * s), 1.6 * s, 1.6 * s)
        _star4(0.0, -1.5 * s, 4.6 * s, warm)
        _star4(-10.5 * s, -6.5 * s, 2.8 * s, fill_main)
        _star4(10.5 * s, 5.5 * s, 2.8 * s, fill_main)

    p.restore()


def _draw_badge_in_circle(
    p: QPainter,
    cx: float,
    cy: float,
    radius: float,
    img: QImage,
    accent_hex: str,
    *,
    box_ratio: float = 1.78,
) -> None:
    """在圆形底晕内按比例居中绘制高质感贴图徽章。"""
    p.save()
    accent = QColor(accent_hex or "#7ca492")
    if not accent.isValid():
        accent = QColor("#7ca492")
    bg = QColor(accent)
    bg.setAlpha(24)
    p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 68), 0.9))
    p.setBrush(bg)
    p.drawEllipse(QPointF(cx, cy), radius, radius)

    box = radius * box_ratio
    iw, ih = max(1, img.width()), max(1, img.height())
    scale = min(box / iw, box / ih)
    dw, dh = iw * scale, ih * scale
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    p.drawImage(QRectF(cx - dw / 2.0, cy - dh / 2.0, dw, dh), img)
    p.restore()


__all__ = (
    "VERMILION_SEAL_COLOR",
    "_draw_badge_in_circle",
    "_draw_encounter_vector_emblem",
    "_draw_flower_emblem",
    "_draw_glimmer_vector_emblem",
    "_draw_sealed_medallion",
    "_draw_term_fallback_emblem",
)

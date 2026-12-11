# -*- coding: utf-8 -*-
"""专注书桌 4 阶段无焦虑轻养成摆件（水彩精绘资产 + 矢量缺图兜底 + 活态微动效 + 自由陈列）。

在 512×512 逻辑画布上锁死 4 处经逐像素校验的 0 重叠安全区域（与汉服/冬装/睡衣共用桌面协调比例）：
- tier >= 1（5h） 青瓷茶盏：QRectF(56, 369, 23, 18)
- tier >= 2（15h）小葱笔筒：QRectF(90, 330, 19, 29)
- tier >= 3（30h）桌面小多肉：QRectF(456, 371, 22, 20)
- tier >= 4（60h）迷你黑胶唱机：QRectF(386, 364, 52, 32)

优先加载 ``assets/focus-study/props/<key>.webp`` 水彩摆件并结合左侧台灯 ``(69, 311)`` 或四时段光影
绘制贴地核心 AO + 方向性柔和投影 + ``SourceAtop`` 零外溢边缘受光，缺图时自动无损回退至原矢量手绘；
按 ``(scale_bucket, desk_tier, hidden_props, light_token)`` 缓存紧凑透明层 ``QImage``，静息零开销。
"""
from __future__ import annotations

from collections import OrderedDict
import math
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

from app_paths import app_root

if TYPE_CHECKING:
    from render_effects import DaylightProfile


MAX_DESK_TIER = 4
_CACHE_MAX_ITEMS = 32
_IMAGE_FORMAT = QImage.Format.Format_ARGB32_Premultiplied

DESK_PROP_KEYS: tuple[str, ...] = ("tea_cup", "pen_holder", "succulent", "vinyl_player")
DESK_PROP_LABELS: dict[str, str] = {
    "tea_cup": "青瓷茶盏",
    "pen_holder": "青瓷笔筒",
    "succulent": "桌面多肉",
    "vinyl_player": "黑胶唱机",
}
TIER_TO_PROP_KEY: dict[int, str] = {
    1: "tea_cup",
    2: "pen_holder",
    3: "succulent",
    4: "vinyl_player",
}
PROP_KEY_TO_TIER: dict[str, int] = {key: tier for tier, key in TIER_TO_PROP_KEY.items()}
_VALID_SEASONS: frozenset[str] = frozenset({"spring", "summer", "autumn", "winter"})

# 严格锁定的 4 处 0 重叠安全坐标（512×512 逻辑画布，修复黑胶唱机高度与比例倒挂，适配汉服/睡衣共用桌面）
PROP_RECTS: dict[int, QRectF] = {
    1: QRectF(56.0, 369.0, 23.0, 18.0),   # 青瓷茶盏（5h）
    2: QRectF(90.0, 330.0, 19.0, 29.0),   # 小葱笔筒（15h）
    3: QRectF(456.0, 371.0, 22.0, 20.0),  # 桌面小多肉（30h）
    4: QRectF(386.0, 364.0, 52.0, 32.0),  # 迷你黑胶唱机（60h）
}

# 书桌左侧黄铜台灯主光源中心（与 focus_performance.py / pajama_focus.py 共享坐标）
_LAMP_LIGHT_POS = QPointF(69.0, 311.0)

# 活态微动效安全裁剪框（严格落于书桌不透明木面之上，远离人物脸部、翻页框与 (84, 360) 采样点）
_TEA_STEAM_CLIP = QRectF(60.0, 355.0, 16.0, 19.0)
_VINYL_OVERLAY_CLIP = QRectF(386.0, 351.0, 52.0, 45.0)
# 60h 满阶桌面右后空隙四季微景安全裁剪框（逐像素实测 desk alpha >= 251，与 4 阶摆件/阴影/书本 0 重叠）
SEASONAL_VIGNETTE_RECT = QRectF(440.0, 340.0, 30.0, 22.0)

# 紧凑透明缓存条带：完整包络 4 枚摆件及向右拉伸柔和接触投影，且严格停留在桌面不透明木面内部
PROP_LAYER_RECT = QRectF(52.0, 326.0, 442.0, 72.0)

# 与 assets/focus-study/desk.webp 同源的温润棕褐淡墨描边与暖木投影色板
_INK_BROWN = QColor("#675340")
_INK_SOFT = QColor(103, 83, 64, 175)
_SHADOW_CENTER = QColor(92, 66, 38, 72)
_SHADOW_MID = QColor(92, 66, 38, 32)
_SHADOW_EDGE = QColor(92, 66, 38, 0)

_LAYER_CACHE: OrderedDict[tuple[int, int, frozenset[str], tuple], QImage] = OrderedDict()
_PROP_ART_CACHE: dict[str, QImage | None] = {}
_CACHE_HITS = 0
_CACHE_MISSES = 0


def normalize_hidden_props(hidden_props) -> frozenset[str]:
    """将自由陈列隐藏摆件列表/集合规整为合法键名的 frozenset。"""
    if not hidden_props:
        return frozenset()
    if isinstance(hidden_props, str):
        token = hidden_props.strip()
        return frozenset((token,)) if token in PROP_KEY_TO_TIER else frozenset()
    out: set[str] = set()
    try:
        iterator = iter(hidden_props)
    except TypeError:
        return frozenset()
    for item in iterator:
        key = str(item or "").strip()
        if key in PROP_KEY_TO_TIER:
            out.add(key)
    return frozenset(out)


def _normalize_season(season) -> str:
    token = str(season or "").strip().lower()
    return token if token in _VALID_SEASONS else ""


def visible_prop_tiers(desk_tier: int, hidden_props=None) -> tuple[int, ...]:
    """返回在当前档位与自由陈列隐藏集合下实际可见的摆件档位序列。"""
    tier = normalize_desk_tier(desk_tier)
    if tier <= 0:
        return ()
    hidden = normalize_hidden_props(hidden_props)
    return tuple(t for t in range(1, tier + 1) if TIER_TO_PROP_KEY[t] not in hidden)


def _props_assets_dir() -> Path:
    return app_root() / "assets" / "focus-study" / "props"


def _trim_transparent_margins(img: QImage, *, pad: int = 2, alpha_threshold: int = 10) -> QImage:
    """紧凑裁切透明四边距，让 256×256 水彩原画在小尺寸安全矩形中保持饱满清晰比例。"""
    rgba = img if img.format() == QImage.Format.Format_RGBA8888 else img.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()
    if w <= 2 or h <= 2:
        return img
    bpl = rgba.bytesPerLine()
    raw = memoryview(rgba.constBits())
    min_x, min_y = w, h
    max_x, max_y = -1, -1
    for y in range(h):
        row_alpha = raw[y * bpl + 3 : y * bpl + w * 4 : 4]
        if max(row_alpha) <= alpha_threshold:
            continue
        if y < min_y:
            min_y = y
        max_y = y
        for x, a in enumerate(row_alpha):
            if a > alpha_threshold:
                if x < min_x:
                    min_x = x
                break
        for x in range(w - 1, -1, -1):
            if row_alpha[x] > alpha_threshold:
                if x > max_x:
                    max_x = x
                break
    if max_x < min_x or max_y < min_y:
        return img
    x0 = max(0, min_x - pad)
    y0 = max(0, min_y - pad)
    x1 = min(w - 1, max_x + pad)
    y1 = min(h - 1, max_y + pad)
    return img.copy(QRect(x0, y0, x1 - x0 + 1, y1 - y0 + 1))


def _load_prop_artwork(prop_key: str) -> QImage | None:
    """进程级缓存加载水彩摆件 WebP；缺失或损坏时返回 None 由矢量函数兜底。"""
    key = str(prop_key or "").strip()
    if key not in PROP_KEY_TO_TIER:
        return None
    if key in _PROP_ART_CACHE:
        return _PROP_ART_CACHE[key]
    path = _props_assets_dir() / f"{key}.webp"
    art: QImage | None = None
    try:
        if path.is_file() and path.stat().st_size > 0:
            raw = QImage(str(path))
            if not raw.isNull():
                trimmed = _trim_transparent_margins(raw)
                art = trimmed.convertToFormat(_IMAGE_FORMAT)
    except OSError:
        art = None
    _PROP_ART_CACHE[key] = art
    return art


def normalize_desk_tier(desk_tier) -> int:
    """将任意输入安全规整至 [0, 4] 整数档位。"""
    try:
        val = int(desk_tier or 0)
    except (TypeError, ValueError):
        return 0
    if val <= 0:
        return 0
    return min(MAX_DESK_TIER, val)


def _scale_bucket(scale: float) -> int:
    try:
        s = float(scale)
    except (TypeError, ValueError):
        s = 1.0
    if not math.isfinite(s) or s <= 0.0:
        s = 1.0
    s = max(0.25, min(6.0, s))
    return max(8, int(round(s * 32.0)))


def _draw_soft_shadow(
    p: QPainter,
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    *,
    opacity: float = 1.0,
    rgb: tuple[int, int, int] = (92, 66, 38),
) -> None:
    if opacity <= 0.01 or rx <= 0.5 or ry <= 0.4:
        return
    r, g, b = rgb
    p.save()
    p.translate(cx, cy)
    p.scale(max(0.5, rx), max(0.5, ry))
    grad = QRadialGradient(QPointF(0.0, 0.0), 1.0)
    c0 = QColor(r, g, b, min(255, int(round(72.0 * opacity))))
    c1 = QColor(r, g, b, min(255, int(round(32.0 * opacity))))
    grad.setColorAt(0.0, c0)
    grad.setColorAt(0.58, c1)
    grad.setColorAt(1.0, QColor(r, g, b, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawEllipse(QRectF(-1.0, -1.0, 2.0, 2.0))
    p.restore()


def _lighting_cache_token(lamp_on: bool, lighting_profile: DaylightProfile | None) -> tuple:
    """将台灯开关与四时段光影归约为可哈希缓存签名。"""
    if lamp_on:
        return ("lamp",)
    if lighting_profile is not None and lighting_profile.enabled:
        period = str(lighting_profile.period or "")
        bucket = int(lighting_profile.bucket or 0)
        sx = round(float(lighting_profile.shadow_offset_x or 0.0), 2)
        rim_op = round(float(lighting_profile.rim_opacity or 0.0), 2)
        sh_rgb = tuple(int(v) for v in lighting_profile.shadow_rgb)
        rim_rgb = tuple(int(v) for v in lighting_profile.rim_color)
        return ("env", period, bucket, sx, rim_op, sh_rgb, rim_rgb)
    return ("neutral",)


def _blend_rgb(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    u = max(0.0, min(1.0, float(t)))
    return (
        int(round(a[0] + (b[0] - a[0]) * u)),
        int(round(a[1] + (b[1] - a[1]) * u)),
        int(round(a[2] + (b[2] - a[2]) * u)),
    )


def _paint_celadon_teacup(p: QPainter, rect: QRectF) -> None:
    """tier 1（5h）：冰裂青瓷茶盏 + 胡桃木茶托 + 极淡缥缈热气曲线。"""
    p.save()
    p.setClipRect(rect)

    cx = rect.center().x()
    # 1) 柔和落地影
    _draw_soft_shadow(p, cx, rect.bottom() - 2.3, 12.6, 2.2, opacity=0.95)

    # 2) 胡桃木浅茶托
    saucer_rect = QRectF(cx - 11.4, rect.bottom() - 6.0, 22.8, 4.6)
    saucer_grad = QLinearGradient(saucer_rect.left(), saucer_rect.top(), saucer_rect.right(), saucer_rect.bottom())
    saucer_grad.setColorAt(0.0, QColor("#b38b61"))
    saucer_grad.setColorAt(0.5, QColor("#956d48"))
    saucer_grad.setColorAt(1.0, QColor("#785538"))
    p.setPen(QPen(_INK_BROWN, 0.78))
    p.setBrush(saucer_grad)
    p.drawEllipse(saucer_rect)

    # 茶托内凹温润木晕
    p.setPen(QPen(QColor(112, 82, 54, 130), 0.55))
    p.setBrush(QColor(138, 102, 68, 95))
    p.drawEllipse(saucer_rect.adjusted(3.6, 1.0, -3.6, -1.1))

    # 3) 龙泉冰裂青瓷杯身
    cup_top_y = rect.top() + 7.2
    cup_bot_y = rect.bottom() - 3.7
    cup_path = QPainterPath(QPointF(cx - 8.2, cup_top_y))
    cup_path.cubicTo(cx - 8.0, cup_bot_y - 1.2, cx - 5.2, cup_bot_y, cx, cup_bot_y)
    cup_path.cubicTo(cx + 5.2, cup_bot_y, cx + 8.0, cup_bot_y - 1.2, cx + 8.2, cup_top_y)
    cup_path.closeSubpath()

    cup_grad = QLinearGradient(cx - 8.5, cup_top_y, cx + 8.5, cup_bot_y)
    cup_grad.setColorAt(0.0, QColor("#d5e7dd"))
    cup_grad.setColorAt(0.42, QColor("#a8cbb9"))
    cup_grad.setColorAt(0.82, QColor("#87af9e"))
    cup_grad.setColorAt(1.0, QColor("#749989"))
    p.setPen(QPen(_INK_BROWN, 0.82, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(cup_grad)
    p.drawPath(cup_path)

    # 杯腹极细冰裂纹与水彩高光
    p.setPen(QPen(QColor(246, 252, 248, 128), 0.52, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    crack = QPainterPath(QPointF(cx - 3.6, cup_top_y + 2.8))
    crack.lineTo(cx - 1.6, cup_top_y + 5.6)
    crack.lineTo(cx - 3.0, cup_top_y + 8.0)
    crack.moveTo(cx - 1.6, cup_top_y + 5.6)
    crack.lineTo(cx + 1.4, cup_top_y + 6.6)
    p.drawPath(crack)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(250, 253, 248, 115))
    p.drawEllipse(QRectF(cx - 6.0, cup_top_y + 2.6, 2.4, 5.2))

    # 4) 杯口椭圆与琥珀淡茶汤
    rim_rect = QRectF(cx - 8.2, cup_top_y - 1.7, 16.4, 3.5)
    p.setPen(QPen(_INK_BROWN, 0.78))
    p.setBrush(QColor("#e3eee7"))
    p.drawEllipse(rim_rect)
    tea_rect = rim_rect.adjusted(1.5, 0.7, -1.5, -0.5)
    tea_grad = QRadialGradient(QPointF(cx - 1.5, tea_rect.center().y()), 6.5)
    tea_grad.setColorAt(0.0, QColor("#dfc17e"))
    tea_grad.setColorAt(0.75, QColor("#bc9655"))
    tea_grad.setColorAt(1.0, QColor("#9a7741"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(tea_grad)
    p.drawEllipse(tea_rect)
    p.setBrush(QColor(255, 250, 232, 130))
    p.drawEllipse(QRectF(cx - 3.8, tea_rect.top() + 0.4, 3.6, 0.9))

    # 5) 极淡缥缈热气曲线（严格留在 rect 内部 y >= 368.8）
    steam_pen = QPen(QColor(248, 245, 236, 112), 0.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    p.setPen(steam_pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    s1 = QPainterPath(QPointF(cx - 2.6, cup_top_y - 1.5))
    s1.cubicTo(cx - 4.4, rect.top() + 3.8, cx - 1.0, rect.top() + 2.6, cx - 2.0, rect.top() + 1.0)
    s2 = QPainterPath(QPointF(cx + 2.2, cup_top_y - 1.6))
    s2.cubicTo(cx + 3.8, rect.top() + 4.0, cx + 0.8, rect.top() + 2.8, cx + 2.0, rect.top() + 1.2)
    p.drawPath(s1)
    p.drawPath(s2)

    p.restore()


def _paint_leek_pen_holder(p: QPainter, rect: QRectF) -> None:
    """tier 2（15h）：素白陶笔筒 + 细竹笔 + 一支淡葱绿小笔帽。"""
    p.save()
    p.setClipRect(rect)

    cx = rect.center().x()
    bot_y = rect.bottom() - 2.6
    top_y = rect.top() + 12.2

    # 1) 柔和落地影
    _draw_soft_shadow(p, cx, rect.bottom() - 2.0, 9.2, 1.9, opacity=0.92)

    # 2) 笔筒后方探出的细竹笔与淡葱绿小笔帽（先画笔杆，再画前壁遮挡更自然）
    # 左侧：细竹木笔杆 + 柔墨毛笔尖
    bamboo_pen = QPainterPath()
    bamboo_pen.moveTo(cx - 2.6, top_y + 2.5)
    bamboo_pen.lineTo(cx - 6.8, rect.top() + 3.0)
    p.setPen(QPen(_INK_BROWN, 2.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawPath(bamboo_pen)
    p.setPen(QPen(QColor("#c8a36c"), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawPath(bamboo_pen)
    # 细竹节微线
    p.setPen(QPen(QColor("#8e6d44"), 0.7))
    p.drawLine(QPointF(cx - 5.4, rect.top() + 7.2), QPointF(cx - 3.6, rect.top() + 6.4))

    # 右侧：淡葱绿小笔帽铅笔/小葱笔
    leek_shaft = QPainterPath()
    leek_shaft.moveTo(cx + 1.6, top_y + 2.5)
    leek_shaft.lineTo(cx + 5.6, rect.top() + 5.2)
    p.setPen(QPen(_INK_BROWN, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawPath(leek_shaft)
    p.setPen(QPen(QColor("#e7eadc"), 1.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawPath(leek_shaft)
    # 葱绿小笔帽（呼应初音葱绿，柔和低饱和水彩）
    cap_path = QPainterPath()
    cap_path.moveTo(cx + 3.9, rect.top() + 7.4)
    cap_path.lineTo(cx + 6.4, rect.top() + 1.6)
    p.setPen(QPen(QColor("#4a7766"), 3.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawPath(cap_path)
    p.setPen(QPen(QColor("#69b399"), 1.95, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawPath(cap_path)
    # 笔帽顶小分叉葱叶尖
    p.setPen(QPen(QColor("#52957d"), 1.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(cx + 6.2, rect.top() + 2.0), QPointF(cx + 8.0, rect.top() + 1.0))

    # 中间细木杆
    mid_pen = QPainterPath()
    mid_pen.moveTo(cx - 0.3, top_y + 2.2)
    mid_pen.lineTo(cx - 0.8, rect.top() + 5.6)
    p.setPen(QPen(_INK_BROWN, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawPath(mid_pen)
    p.setPen(QPen(QColor("#b88f64"), 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawPath(mid_pen)

    # 3) 素白陶筒主体
    body_rect = QRectF(cx - 7.6, top_y, 15.2, bot_y - top_y)
    body_path = QPainterPath()
    body_path.moveTo(body_rect.left(), top_y + 1.2)
    body_path.lineTo(body_rect.left() + 0.8, bot_y - 1.2)
    body_path.quadTo(cx, bot_y + 1.2, body_rect.right() - 0.8, bot_y - 1.2)
    body_path.lineTo(body_rect.right(), top_y + 1.2)
    body_path.closeSubpath()

    ceramic_grad = QLinearGradient(body_rect.left(), top_y, body_rect.right(), top_y)
    ceramic_grad.setColorAt(0.0, QColor("#efe7d7"))
    ceramic_grad.setColorAt(0.32, QColor("#faf5e9"))
    ceramic_grad.setColorAt(0.75, QColor("#e3d6be"))
    ceramic_grad.setColorAt(1.0, QColor("#cbbba0"))
    p.setPen(QPen(_INK_BROWN, 0.82, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(ceramic_grad)
    p.drawPath(body_path)

    # 筒身温润豆青腰线（呼应 desk.webp 书桌豆青装饰）
    band_y = bot_y - 5.2
    band = QPainterPath(QPointF(body_rect.left() + 0.9, band_y))
    band.quadTo(cx, band_y + 1.4, body_rect.right() - 0.9, band_y)
    p.setPen(QPen(QColor("#7e9f87"), 1.25, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(band)

    # 筒口椭圆（略带阴影深槽）
    mouth_rect = QRectF(body_rect.left(), top_y - 1.5, body_rect.width(), 3.2)
    p.setPen(QPen(_INK_BROWN, 0.76))
    p.setBrush(QColor("#b8a890"))
    p.drawEllipse(mouth_rect)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(250, 247, 238, 125))
    p.drawRoundedRect(QRectF(cx - 4.8, top_y + 3.2, 2.2, 10.5), 1.0, 1.0)

    p.restore()


def _paint_desk_succulent(p: QPainter, rect: QRectF) -> None:
    """tier 3（30h）：素陶圆盆 + 薄荷青渐变莲座多肉叶片。"""
    p.save()
    p.setClipRect(rect)

    cx = rect.center().x()
    bot_y = rect.bottom() - 2.3
    pot_top_y = rect.bottom() - 10.2

    # 1) 柔和落地影
    _draw_soft_shadow(p, cx, rect.bottom() - 1.9, 10.2, 2.0, opacity=0.95)

    # 2) 素陶小圆盆
    pot_path = QPainterPath(QPointF(cx - 8.2, pot_top_y))
    pot_path.lineTo(cx - 6.3, bot_y - 0.6)
    pot_path.quadTo(cx, bot_y + 1.1, cx + 6.3, bot_y - 0.6)
    pot_path.lineTo(cx + 8.2, pot_top_y)
    pot_path.closeSubpath()

    pot_grad = QLinearGradient(cx - 8.2, pot_top_y, cx + 8.2, pot_top_y)
    pot_grad.setColorAt(0.0, QColor("#d9ab85"))
    pot_grad.setColorAt(0.36, QColor("#e2ba96"))
    pot_grad.setColorAt(0.80, QColor("#bf8a64"))
    pot_grad.setColorAt(1.0, QColor("#a5724f"))
    p.setPen(QPen(_INK_BROWN, 0.80, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(pot_grad)
    p.drawPath(pot_path)

    # 盆沿小唇边
    lip_rect = QRectF(cx - 8.8, pot_top_y - 1.7, 17.6, 3.0)
    p.setPen(QPen(_INK_BROWN, 0.78))
    p.setBrush(QColor("#ddb18c"))
    p.drawRoundedRect(lip_rect, 1.4, 1.4)

    # 3) 薄荷青渐变莲座多肉叶片（外圈 -> 中圈 -> 嫩心）
    base_y = pot_top_y - 0.6

    def _draw_petal(angle_deg: float, length: float, width: float, c_base: str, c_tip: str, tip_blush: bool = True):
        p.save()
        p.translate(cx, base_y)
        p.rotate(angle_deg)
        leaf = QPainterPath(QPointF(0.0, 0.5))
        leaf.cubicTo(-width * 0.68, -length * 0.28, -width * 0.55, -length * 0.84, 0.0, -length)
        leaf.cubicTo(width * 0.55, -length * 0.84, width * 0.68, -length * 0.28, 0.0, 0.5)
        leaf.closeSubpath()
        lg = QLinearGradient(0.0, 0.0, 0.0, -length)
        lg.setColorAt(0.0, QColor(c_base))
        lg.setColorAt(0.82, QColor(c_tip))
        lg.setColorAt(1.0, QColor("#ce9c96") if tip_blush else QColor(c_tip))
        p.setPen(QPen(QColor(82, 99, 86, 185), 0.65))
        p.setBrush(lg)
        p.drawPath(leaf)
        p.restore()

    # 外圈大瓣
    for ang, ln, wd in ((-68, 9.6, 5.2), (-36, 10.2, 5.4), (0, 10.6, 5.4), (36, 10.2, 5.4), (68, 9.6, 5.2)):
        _draw_petal(ang, ln, wd, "#679782", "#8ec0aa", tip_blush=True)
    # 中圈饱满叶片
    for ang, ln, wd in ((-48, 7.6, 4.4), (-18, 8.2, 4.6), (18, 8.2, 4.6), (48, 7.6, 4.4)):
        _draw_petal(ang, ln, wd, "#7fb29b", "#a9d4be", tip_blush=True)
    # 中心嫩芽
    for ang, ln, wd in ((-20, 5.0, 3.2), (0, 5.4, 3.4), (20, 5.0, 3.2)):
        _draw_petal(ang, ln, wd, "#99cbb4", "#c5e4d4", tip_blush=False)

    p.restore()


def _paint_mini_turntable(p: QPainter, rect: QRectF) -> None:
    """tier 4（60h）：胡桃木薄机身 + 精致黑胶盘 + 极细黄铜唱臂。"""
    p.save()
    p.setClipRect(rect)

    x0 = rect.left() + 1.4
    y0 = rect.top() + 1.2
    w = rect.width() - 2.8
    h = rect.height() - 2.4

    # 1) 柔和落地影
    _draw_soft_shadow(p, rect.center().x(), rect.bottom() - 1.9, w * 0.49, 2.2, opacity=0.96)

    # 2) 胡桃木薄机身（轻微透视盒体：前侧木壁 + 顶板）
    side_rect = QRectF(x0 + 0.5, y0 + 5.2, w - 1.0, h - 6.6)
    side_grad = QLinearGradient(side_rect.left(), side_rect.top(), side_rect.right(), side_rect.bottom())
    side_grad.setColorAt(0.0, QColor("#876040"))
    side_grad.setColorAt(0.55, QColor("#745136"))
    side_grad.setColorAt(1.0, QColor("#5f412a"))
    p.setPen(QPen(_INK_BROWN, 0.80))
    p.setBrush(side_grad)
    p.drawRoundedRect(side_rect, 2.2, 2.2)

    top_path = QPainterPath()
    top_path.moveTo(x0 + 3.2, y0 + 1.0)
    top_path.lineTo(x0 + w - 3.2, y0 + 1.0)
    top_path.quadTo(x0 + w - 0.6, y0 + 1.0, x0 + w - 0.4, y0 + 3.2)
    top_path.lineTo(x0 + w - 0.4, y0 + 9.2)
    top_path.quadTo(x0 + w - 0.4, y0 + 10.6, x0 + w - 2.2, y0 + 10.6)
    top_path.lineTo(x0 + 2.2, y0 + 10.6)
    top_path.quadTo(x0 + 0.4, y0 + 10.6, x0 + 0.4, y0 + 9.2)
    top_path.lineTo(x0 + 0.4, y0 + 3.2)
    top_path.quadTo(x0 + 0.6, y0 + 1.0, x0 + 3.2, y0 + 1.0)
    top_path.closeSubpath()

    top_grad = QLinearGradient(x0, y0 + 1.0, x0 + w, y0 + 10.6)
    top_grad.setColorAt(0.0, QColor("#b78d62"))
    top_grad.setColorAt(0.45, QColor("#a1774f"))
    top_grad.setColorAt(1.0, QColor("#89623f"))
    p.setPen(QPen(_INK_BROWN, 0.80))
    p.setBrush(top_grad)
    p.drawPath(top_path)

    # 3) 精致黑胶唱片（位于机身偏左，透视椭圆）
    disc_rect = QRectF(x0 + 4.4, y0 + 1.8, 22.8, 8.0)
    disc_grad = QLinearGradient(disc_rect.left(), disc_rect.top(), disc_rect.right(), disc_rect.bottom())
    disc_grad.setColorAt(0.0, QColor("#4d4a49"))
    disc_grad.setColorAt(0.48, QColor("#2f2e30"))
    disc_grad.setColorAt(1.0, QColor("#43403f"))
    p.setPen(QPen(QColor("#2c2928"), 0.72))
    p.setBrush(disc_grad)
    p.drawEllipse(disc_rect)

    # 细腻唱片反光沟纹
    p.setPen(QPen(QColor(225, 220, 208, 72), 0.48))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(disc_rect.adjusted(2.2, 0.85, -2.2, -0.85))
    p.drawEllipse(disc_rect.adjusted(4.6, 1.75, -4.6, -1.75))

    # 唱片中央温润葱青圆标与黄铜轴心
    label_rect = QRectF(disc_rect.center().x() - 4.0, disc_rect.center().y() - 1.45, 8.0, 2.9)
    p.setPen(QPen(QColor("#4f7c6d"), 0.45))
    p.setBrush(QColor("#78baa4"))
    p.drawEllipse(label_rect)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#e8cf8a"))
    p.drawEllipse(disc_rect.center(), 0.9, 0.5)

    # 4) 右侧古铜黄铜唱臂与前板旋钮
    pivot = QPointF(x0 + w - 7.0, y0 + 3.0)
    p.setPen(QPen(_INK_BROWN, 0.65))
    p.setBrush(QColor("#cfb06f"))
    p.drawEllipse(pivot, 2.1, 1.35)

    arm = QPainterPath(pivot)
    arm.lineTo(x0 + w - 10.6, y0 + 6.9)
    arm.lineTo(x0 + 25.0, y0 + 7.2)
    p.setPen(QPen(QColor("#7b6236"), 1.45, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPath(arm)
    p.setPen(QPen(QColor("#e3c782"), 0.78, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPath(arm)
    # 唱头
    p.setPen(QPen(_INK_BROWN, 0.55))
    p.setBrush(QColor("#927545"))
    p.drawRoundedRect(QRectF(x0 + 23.2, y0 + 6.4, 2.6, 1.6), 0.5, 0.5)

    # 前侧两个极小古铜旋钮
    p.setPen(QPen(_INK_BROWN, 0.55))
    p.setBrush(QColor("#d4b472"))
    p.drawEllipse(QPointF(x0 + w - 8.2, side_rect.center().y() + 1.1), 1.15, 1.15)
    p.drawEllipse(QPointF(x0 + w - 4.4, side_rect.center().y() + 1.1), 1.0, 1.0)

    p.restore()


_VECTOR_PAINTERS = {
    1: _paint_celadon_teacup,
    2: _paint_leek_pen_holder,
    3: _paint_desk_succulent,
    4: _paint_mini_turntable,
}

_ARTWORK_SHADOW_SPECS: dict[int, tuple[float, float, float, float]] = {
    # (rx, ry, bottom_offset, opacity)
    1: (9.4, 1.9, 1.8, 0.78),
    2: (7.8, 1.7, 1.8, 0.76),
    3: (8.4, 1.8, 1.8, 0.78),
    4: (19.6, 2.4, 1.8, 0.82),
}

# 各摆件落地投影安全裁剪区（严格停留在桌面不透明木面内，绝不越界污染其他摆件或 (84, 360) 采样点）
_PROP_SHADOW_CLIPS: dict[int, QRectF] = {
    1: QRectF(53.0, 380.0, 34.0, 10.0),   # tea_cup：y>=380 远离 (84,360) 与 pen_holder
    2: QRectF(88.0, 353.0, 30.0, 9.0),    # pen_holder：向右延伸停在 x<=118 远离摊开书页
    3: QRectF(454.0, 384.0, 38.0, 10.0),  # succulent：向右延伸停在 x<=492 严守桌面木面内
    4: QRectF(384.0, 386.0, 68.0, 11.0),  # vinyl_player：向右延伸停在 x<=452 严守 succulent 左侧
}


def _prop_draw_rect(rect: QRectF, img: QImage) -> QRectF:
    """计算水彩摆件在安全矩形内的保持宽高比、贴底居中绘制框。"""
    pad_x = 0.8
    pad_top = 0.5
    pad_bot = 1.6
    avail_w = max(2.0, rect.width() - pad_x * 2.0)
    avail_h = max(2.0, rect.height() - pad_top - pad_bot)
    iw, ih = max(1.0, float(img.width())), max(1.0, float(img.height()))
    scale = min(avail_w / iw, avail_h / ih)
    dw, dh = iw * scale, ih * scale
    dx = rect.center().x() - dw * 0.5
    dy = rect.bottom() - pad_bot - dh
    return QRectF(dx, dy, dw, dh)


def _paint_prop_contact_and_cast_shadow(
    p: QPainter,
    rect: QRectF,
    tier: int,
    *,
    lamp_on: bool = False,
    lighting_profile: DaylightProfile | None = None,
) -> None:
    """绘制贴地核心 AO 影与光源方向柔和投影（开灯时沿左侧台灯 (69,311) 向右偏斜拉伸）。"""
    rx, ry, bot_off, sh_op = _ARTWORK_SHADOW_SPECS.get(tier, (9.5, 1.9, 1.8, 0.78))
    base_cx = rect.center().x()
    base_cy = rect.bottom() - bot_off
    clip_rect = _PROP_SHADOW_CLIPS.get(tier, rect)

    p.save()
    p.setClipRect(clip_rect)

    if lamp_on:
        # 左侧黄铜台灯 (69, 311) 为主光源：距灯越远的右侧摆件投射角越低、向右拉伸更舒展
        lamp_dx = max(10.0, base_cx - (_LAMP_LIGHT_POS.x() - 14.0))
        dist_norm = max(0.0, min(1.0, (lamp_dx - 18.0) / 390.0))
        warm_core_rgb = (78, 50, 26)
        warm_cast_rgb = (86, 54, 28)

        # 1) 贴地核心 AO（略微偏右 +1.0..+2.0px，稳固桌面触感）
        _draw_soft_shadow(
            p,
            base_cx + 1.0 + 1.1 * dist_norm,
            base_cy,
            rx * 0.96,
            ry * 0.98,
            opacity=sh_op * 0.98,
            rgb=warm_core_rgb,
        )
        # 2) 沿台灯光线向右偏斜拉伸的柔和暖棕投影（绝不画成生硬黑块）
        cast_shift_x = 3.2 + 7.2 * dist_norm
        cast_rx = rx * (1.06 + 0.34 * dist_norm)
        cast_ry = ry * (1.02 + 0.14 * dist_norm)
        cast_op = sh_op * (0.68 + 0.12 * dist_norm)
        _draw_soft_shadow(
            p,
            base_cx + cast_shift_x,
            base_cy + 0.45,
            cast_rx,
            cast_ry,
            opacity=cast_op,
            rgb=warm_cast_rgb,
        )
    elif lighting_profile is not None and lighting_profile.enabled:
        sh_off = max(-0.25, min(0.25, float(lighting_profile.shadow_offset_x or 0.0)))
        sh_mul = max(0.80, min(1.15, float(lighting_profile.shadow_opacity_mul or 1.0)))
        raw_rgb = lighting_profile.shadow_rgb
        prof_rgb: tuple[int, int, int] = (int(raw_rgb[0]), int(raw_rgb[1]), int(raw_rgb[2]))
        tinted_rgb = _blend_rgb((92, 66, 38), prof_rgb, 0.58)
        # 贴地核心 AO
        _draw_soft_shadow(p, base_cx, base_cy, rx, ry, opacity=sh_op * sh_mul, rgb=tinted_rgb)
        # 随昼夜主光方向微偏的柔和环境投影
        if abs(sh_off) > 0.02:
            env_shift = sh_off * rx * 1.65
            _draw_soft_shadow(
                p,
                base_cx + env_shift,
                base_cy + 0.25,
                rx * 1.10,
                ry * 1.02,
                opacity=sh_op * 0.46 * sh_mul,
                rgb=tinted_rgb,
            )
    else:
        _draw_soft_shadow(p, base_cx, base_cy, rx, ry, opacity=sh_op)

    p.restore()


def _shade_prop_image(
    img: QImage,
    rect: QRectF,
    scale: float,
    *,
    lamp_on: bool = False,
    lighting_profile: DaylightProfile | None = None,
) -> QImage:
    """在局部离屏缓冲内以 CompositionMode_SourceAtop 施加方向受光，严格零透明外溢。"""
    need_lamp = bool(lamp_on)
    need_env = (not need_lamp) and lighting_profile is not None and lighting_profile.enabled
    if not (need_lamp or need_env):
        return img

    dst = _prop_draw_rect(rect, img)
    bw = max(8, int(math.ceil(dst.width() * max(1.0, scale))))
    bh = max(8, int(math.ceil(dst.height() * max(1.0, scale))))
    buf = QImage(bw, bh, _IMAGE_FORMAT)
    buf.fill(Qt.GlobalColor.transparent)
    with QPainter(buf) as bp:
        bp.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        bp.drawImage(QRectF(0.0, 0.0, float(bw), float(bh)), img)
        bp.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
        bp.setPen(Qt.PenStyle.NoPen)

        if need_lamp:
            # 距左侧台灯 (69, 311) 越近受暖边缘光越足，背光右侧统一柔和暖褐压暗
            dist = max(0.0, min(1.0, (rect.center().x() - _LAMP_LIGHT_POS.x()) / 400.0))
            lit_alpha = int(round(92.0 - 28.0 * dist))
            shade_alpha = int(round(46.0 + 14.0 * dist))
            rim_grad = QLinearGradient(0.0, bh * 0.20, float(bw), bh * 0.78)
            rim_grad.setColorAt(0.0, QColor(255, 224, 146, lit_alpha))
            rim_grad.setColorAt(0.28, QColor(255, 214, 134, int(lit_alpha * 0.48)))
            rim_grad.setColorAt(0.52, QColor(255, 210, 128, 0))
            rim_grad.setColorAt(0.76, QColor(78, 50, 28, int(shade_alpha * 0.52)))
            rim_grad.setColorAt(1.0, QColor(68, 42, 24, shade_alpha))
            bp.fillRect(QRectF(0.0, 0.0, float(bw), float(bh)), rim_grad)
        elif lighting_profile is not None:
            rim_op = max(0.0, min(0.45, float(lighting_profile.rim_opacity or 0.0)))
            if rim_op > 0.02:
                dx = float(lighting_profile.rim_dir_x or 0.0)
                dy = float(lighting_profile.rim_dir_y or -1.0)
                r, g, b = (int(v) for v in lighting_profile.rim_color)
                sr, sg, sb = (int(v) for v in lighting_profile.shadow_rgb)
                cx, cy = bw * 0.5, bh * 0.5
                span = 0.58 * math.hypot(float(bw), float(bh))
                lit_pt = QPointF(cx + dx * span, cy + dy * span)
                dark_pt = QPointF(cx - dx * span, cy - dy * span)
                lit_a = int(round(max(14.0, min(52.0, rim_op * 145.0))))
                dark_a = int(round(max(10.0, min(32.0, rim_op * 95.0))))
                env_grad = QLinearGradient(lit_pt, dark_pt)
                env_grad.setColorAt(0.0, QColor(r, g, b, lit_a))
                env_grad.setColorAt(0.42, QColor(r, g, b, 0))
                env_grad.setColorAt(0.72, QColor(sr, sg, sb, int(dark_a * 0.45)))
                env_grad.setColorAt(1.0, QColor(sr, sg, sb, dark_a))
                bp.fillRect(QRectF(0.0, 0.0, float(bw), float(bh)), env_grad)
    return buf


def _paint_prop_artwork(
    p: QPainter,
    rect: QRectF,
    img: QImage,
    tier: int,
    *,
    scale: float = 1.0,
    lamp_on: bool = False,
    lighting_profile=None,
) -> None:
    """绘入水彩摆件：先画落地 AO + 光源方向投影，再以 SourceAtop 局部受光后 SmoothPixmapTransform 合成。"""
    _paint_prop_contact_and_cast_shadow(
        p,
        rect,
        tier,
        lamp_on=lamp_on,
        lighting_profile=lighting_profile,
    )
    dst = _prop_draw_rect(rect, img)
    lit_img = _shade_prop_image(img, rect, scale, lamp_on=lamp_on, lighting_profile=lighting_profile)
    p.save()
    p.setClipRect(rect)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    p.drawImage(dst, lit_img)
    p.restore()


def _paint_single_prop(
    p: QPainter,
    tier: int,
    *,
    scale: float = 1.0,
    lamp_on: bool = False,
    lighting_profile: DaylightProfile | None = None,
) -> None:
    prop_key = TIER_TO_PROP_KEY.get(tier)
    rect = PROP_RECTS.get(tier)
    if prop_key is None or rect is None:
        return
    art = _load_prop_artwork(prop_key)
    if art is not None:
        _paint_prop_artwork(
            p,
            rect,
            art,
            tier,
            scale=scale,
            lamp_on=lamp_on,
            lighting_profile=lighting_profile,
        )
        return
    fallback = _VECTOR_PAINTERS.get(tier)
    if callable(fallback):
        if lamp_on or (lighting_profile is not None and lighting_profile.enabled):
            _paint_prop_contact_and_cast_shadow(
                p,
                rect,
                tier,
                lamp_on=lamp_on,
                lighting_profile=lighting_profile,
            )
        fallback(p, rect)


def _render_props_strip(
    tier: int,
    bucket: int,
    hidden: frozenset[str] = frozenset(),
    *,
    lamp_on: bool = False,
    lighting_profile=None,
) -> QImage:
    scale = bucket / 32.0
    w_px = max(16, int(math.ceil(PROP_LAYER_RECT.width() * scale)))
    h_px = max(16, int(math.ceil(PROP_LAYER_RECT.height() * scale)))
    img = QImage(w_px, h_px, _IMAGE_FORMAT)
    img.fill(Qt.GlobalColor.transparent)
    visible_tiers = visible_prop_tiers(tier, hidden)
    if not visible_tiers:
        return img
    with QPainter(img) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.scale(w_px / PROP_LAYER_RECT.width(), h_px / PROP_LAYER_RECT.height())
        p.translate(-PROP_LAYER_RECT.left(), -PROP_LAYER_RECT.top())
        for t_idx in visible_tiers:
            _paint_single_prop(
                p,
                t_idx,
                scale=scale,
                lamp_on=lamp_on,
                lighting_profile=lighting_profile,
            )
    return img


def get_focus_desk_props_layer(
    desk_tier: int,
    scale: float = 1.0,
    *,
    hidden_props=None,
    lamp_on: bool = False,
    lighting_profile=None,
) -> tuple[QImage, QRectF] | None:
    """获取按 (scale_bucket, desk_tier, hidden_props, light_token) 缓存的透明摆件图块与逻辑目标矩形。"""
    global _CACHE_HITS, _CACHE_MISSES
    tier = normalize_desk_tier(desk_tier)
    if tier <= 0:
        return None
    hidden = normalize_hidden_props(hidden_props)
    if not visible_prop_tiers(tier, hidden):
        return None
    bucket = _scale_bucket(scale)
    light_token = _lighting_cache_token(bool(lamp_on), lighting_profile)
    key = (bucket, tier, hidden, light_token)
    cached = _LAYER_CACHE.get(key)
    if cached is not None:
        _LAYER_CACHE.move_to_end(key)
        _CACHE_HITS += 1
        return cached, PROP_LAYER_RECT
    _CACHE_MISSES += 1
    img = _render_props_strip(
        tier,
        bucket,
        hidden,
        lamp_on=bool(lamp_on),
        lighting_profile=lighting_profile,
    )
    _LAYER_CACHE[key] = img
    while len(_LAYER_CACHE) > _CACHE_MAX_ITEMS:
        _LAYER_CACHE.popitem(last=False)
    return img, PROP_LAYER_RECT


def _paint_tea_steam_overlay(p: QPainter, elapsed: float) -> None:
    """青瓷茶盏杯口上方 1–2 条极淡半透明乳白正弦轻烟，缓缓升腾淡隐且绝不越界。"""
    p.save()
    p.setClipRect(_TEA_STEAM_CLIP)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(Qt.BrushStyle.NoBrush)

    tea_rect = PROP_RECTS[1]
    base_x = tea_rect.center().x() + 0.6
    base_y = tea_rect.top() + 3.4
    for idx, (x_off, phase_off, period, sway_amp, height_span) in enumerate(
        (
            (-2.0, 0.0, 3.8, 1.35, 12.5),
            (2.1, 0.52, 4.3, 1.25, 11.2),
        )
    ):
        u = ((elapsed / period) + phase_off) % 1.0
        env = math.sin(math.pi * u)
        if env <= 0.02:
            continue
        alpha = int(round(82.0 * (env ** 1.15)))
        if alpha <= 2:
            continue
        rise = u * height_span
        y0 = base_y - rise * 0.42
        y1 = base_y - 5.2 - rise * 0.72
        y2 = base_y - 9.2 - rise * 0.85
        phase_ang = elapsed * 1.35 + idx * 2.1
        dx1 = math.sin(phase_ang) * sway_amp
        dx2 = math.sin(phase_ang + 1.45) * (sway_amp * 1.15)
        sx = base_x + x_off
        path = QPainterPath(QPointF(sx, y0))
        path.cubicTo(
            sx + dx1,
            (y0 + y1) * 0.5,
            sx - dx1 * 0.75,
            y1,
            sx + dx2 * 0.85,
            y2,
        )
        p.setPen(QPen(QColor(252, 248, 238, alpha), 1.05, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawPath(path)
    p.restore()


def _vinyl_disc_geometry() -> tuple[QRectF, QPointF]:
    """按当前 PROP_RECTS[4] 与黑胶原画盘面归一化比例精确推算旋转高光椭圆与音符起飞中心。"""
    rect = PROP_RECTS[4]
    art = _load_prop_artwork("vinyl_player")
    if art is not None:
        dst = _prop_draw_rect(rect, art)
        # 经像素实测：trimmed vinyl_player.webp 黑胶圆盘占 u∈[0.177..0.733], v∈[0.066..0.530]
        disc_rect = QRectF(
            dst.x() + dst.width() * 0.190,
            dst.y() + dst.height() * 0.095,
            dst.width() * 0.535,
            dst.height() * 0.410,
        )
        origin = QPointF(dst.x() + dst.width() * 0.457, dst.y() + dst.height() * 0.283)
        return disc_rect, origin
    # 矢量兜底唱机盘面比例
    x0 = rect.left() + 1.4
    y0 = rect.top() + 1.2
    w = rect.width() - 2.8
    h = rect.height() - 2.4
    disc_rect = QRectF(x0 + w * 0.14, y0 + h * 0.14, w * 0.52, h * 0.38)
    return disc_rect, disc_rect.center()


def _paint_vinyl_living_overlay(p: QPainter, elapsed: float) -> None:
    """黑胶唱机随歌转动：唱盘区域温和旋转高光弧 + 每 ~2.6s 轻柔飘起 1 枚淡青绿小音符。"""
    p.save()
    p.setClipRect(_VINYL_OVERLAY_CLIP)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    # 1) 唱盘椭圆上的温和双弧旋转反光（精准贴合新黑胶唱盘中心）
    disc_rect, disc_center = _vinyl_disc_geometry()
    angle_deg = (elapsed * 68.0) % 360.0
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(255, 252, 242, 134), 1.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawArc(disc_rect, int(round(angle_deg * 16.0)), int(round(42.0 * 16.0)))
    p.setPen(
        QPen(
            QColor(150, 220, 200, 102),
            0.85,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
        )
    )
    p.drawArc(
        disc_rect.adjusted(2.5, 1.2, -2.5, -1.2),
        int(round(((angle_deg + 180.0) % 360.0) * 16.0)),
        int(round(36.0 * 16.0)),
    )

    # 2) 每隔 ~2.6s 从黑胶唱盘圆心轻柔升起一枚极淡青绿小音符（全程停留在书桌上方安全区域）
    cycle = 2.6
    u = (elapsed % cycle) / cycle
    if 0.04 < u < 0.94:
        norm = (u - 0.04) / 0.90
        env = math.sin(math.pi * norm)
        alpha = int(round(145.0 * (env ** 1.1)))
        if alpha > 4:
            note_x = disc_center.x() - 1.2 + math.sin(norm * math.tau * 0.85) * 3.0
            note_y = disc_center.y() - 2.0 - norm * 16.0
            teal = QColor(72, 168, 146, alpha)
            glow = QColor(248, 253, 250, int(alpha * 0.55))

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(QPointF(note_x, note_y), 3.4, 3.0)

            p.setBrush(teal)
            p.drawEllipse(QRectF(note_x - 2.1, note_y - 0.9, 3.2, 2.3))
            p.setPen(QPen(teal, 0.95, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(note_x + 0.9, note_y + 0.1), QPointF(note_x + 0.9, note_y - 4.8))
            flag = QPainterPath(QPointF(note_x + 0.9, note_y - 4.8))
            flag.quadTo(note_x + 3.4, note_y - 4.1, note_x + 3.0, note_y - 2.0)
            p.drawPath(flag)
    p.restore()


def _paint_succulent_season_overlay(p: QPainter, season: str, elapsed: float) -> None:
    """多肉四季细微芽/花点缀：严格裁剪于 PROP_RECTS[3] 盆顶区域内。"""
    rect = PROP_RECTS[3]
    p.save()
    p.setClipRect(rect)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    cx = rect.center().x()
    cy = rect.top() + 5.2
    sway = math.sin(elapsed * 1.35) * 0.35 if elapsed > 0.0 else 0.0

    if season == "spring":
        # 春日嫩绿小芽（盆顶一左一右两片极小新芽尖）
        p.setPen(QPen(QColor(84, 144, 86, 185), 0.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(QColor(156, 214, 128, 220))
        sprout_l = QPainterPath(QPointF(cx - 0.4, cy + 1.4))
        sprout_l.quadTo(cx - 2.5 + sway, cy - 0.5, cx - 1.7 + sway, cy - 1.9)
        sprout_l.quadTo(cx - 0.3 + sway, cy - 0.6, cx - 0.4, cy + 1.4)
        p.drawPath(sprout_l)
        sprout_r = QPainterPath(QPointF(cx + 0.3, cy + 1.3))
        sprout_r.quadTo(cx + 2.4 + sway, cy - 0.4, cx + 1.8 + sway, cy - 1.6)
        sprout_r.quadTo(cx + 0.4 + sway, cy - 0.4, cx + 0.3, cy + 1.3)
        p.drawPath(sprout_r)
    elif season == "summer":
        # 夏日淡粉小花苞（两颗精致粉润小花蕾 + 柔白高光）
        for bx, by, r_bud in ((cx - 2.2 + sway, cy + 0.4, 1.55), (cx + 2.1 + sway, cy - 0.4, 1.35)):
            p.setPen(QPen(QColor(196, 118, 134, 185), 0.45))
            p.setBrush(QColor(246, 182, 198, 228))
            p.drawEllipse(QPointF(bx, by), r_bud, r_bud * 1.12)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 246, 248, 225))
            p.drawEllipse(QPointF(bx - 0.35, by - 0.35), r_bud * 0.42, r_bud * 0.42)
    elif season == "autumn":
        # 秋日暖琥珀叶尖微光（3 枚温润琥珀叶尖微滴）
        p.setPen(Qt.PenStyle.NoPen)
        for ax, ay, r_dot in (
            (cx - 4.2, cy + 2.4, 1.3),
            (cx + 0.4, cy - 0.6, 1.45),
            (cx + 4.3, cy + 2.2, 1.25),
        ):
            p.setBrush(QColor(232, 162, 78, 195))
            p.drawEllipse(QPointF(ax, ay), r_dot, r_dot)
            p.setBrush(QColor(255, 232, 178, 205))
            p.drawEllipse(QPointF(ax - 0.25, ay - 0.25), r_dot * 0.45, r_dot * 0.45)
    elif season == "winter":
        # 冬日轻盈霜白星点（3 枚微晶雪霜星芒）
        twinkle = 0.85 + 0.15 * math.sin(elapsed * 2.0) if elapsed > 0.0 else 1.0
        for wx, wy, r_star in (
            (cx - 3.6, cy + 1.6, 1.45),
            (cx + 0.5, cy - 0.7, 1.6),
            (cx + 3.8, cy + 1.8, 1.35),
        ):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(200, 228, 246, int(135 * twinkle)))
            p.drawEllipse(QPointF(wx, wy), r_star * 1.15, r_star * 1.15)
            p.setPen(QPen(QColor(248, 253, 255, int(230 * twinkle)), 0.62, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(wx - r_star, wy), QPointF(wx + r_star, wy))
            p.drawLine(QPointF(wx, wy - r_star), QPointF(wx, wy + r_star))
    p.restore()


def _paint_seasonal_desk_vignette(p: QPainter, season: str, elapsed: float = 0.0) -> None:
    """60h 满阶四季桌面微景轮换：严格裁剪在右后桌面不透明木面 SEASONAL_VIGNETTE_RECT 内，四角 100% 零渗漏。"""
    rect = SEASONAL_VIGNETTE_RECT
    p.save()
    p.setClipRect(rect)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    sway = math.sin(elapsed * 0.9) * 0.35 if elapsed > 0.0 else 0.0
    x0, y0 = rect.left(), rect.top()

    if season == "spring":
        # 春：3 枚淡粉水彩樱瓣轻落木面（含极淡接触影与微缺瓣尖）
        petals = (
            (x0 + 9.2 + sway * 0.6, y0 + 11.4, -22.0, 4.1, 2.3),
            (x0 + 18.6 - sway * 0.5, y0 + 8.6, 28.0, 3.6, 2.0),
            (x0 + 23.2 + sway * 0.4, y0 + 15.8, -40.0, 3.2, 1.8),
        )
        for px, py, ang, rx, ry in petals:
            _draw_soft_shadow(p, px + 0.7, py + 1.0, rx * 0.95, ry * 0.75, opacity=0.42)
            p.save()
            p.translate(px, py)
            p.rotate(ang)
            petal = QPainterPath(QPointF(-rx, 0.0))
            petal.cubicTo(-rx * 0.4, -ry * 1.15, rx * 0.6, -ry * 1.05, rx, -ry * 0.25)
            petal.lineTo(rx * 0.72, 0.0)
            petal.lineTo(rx, ry * 0.25)
            petal.cubicTo(rx * 0.6, ry * 1.05, -rx * 0.4, ry * 1.15, -rx, 0.0)
            petal.closeSubpath()
            grad = QLinearGradient(-rx, 0.0, rx, 0.0)
            grad.setColorAt(0.0, QColor(246, 206, 218, 224))
            grad.setColorAt(0.65, QColor(238, 174, 192, 218))
            grad.setColorAt(1.0, QColor(224, 148, 168, 210))
            p.setPen(QPen(QColor(178, 114, 130, 145), 0.52))
            p.setBrush(grad)
            p.drawPath(petal)
            p.restore()
    elif season == "summer":
        # 夏：浅绿竹叶影与两枚清雅细竹叶
        p.setPen(Qt.PenStyle.NoPen)
        for sx, sy, sang, slen, swid in (
            (x0 + 11.5 + sway * 0.5, y0 + 13.8, -26.0, 9.8, 2.5),
            (x0 + 18.4 + sway * 0.7, y0 + 11.8, -10.0, 8.6, 2.2),
        ):
            p.save()
            p.translate(sx, sy)
            p.rotate(sang)
            shadow_leaf = QPainterPath(QPointF(-slen * 0.5, 0.0))
            shadow_leaf.quadTo(0.0, -swid, slen * 0.5, 0.0)
            shadow_leaf.quadTo(0.0, swid, -slen * 0.5, 0.0)
            shadow_leaf.closeSubpath()
            p.setBrush(QColor(66, 108, 84, 62))
            p.drawPath(shadow_leaf)
            p.restore()
        for lx, ly, lang, llen, lwid in (
            (x0 + 10.4 + sway * 0.4, y0 + 11.4, -30.0, 9.2, 2.2),
            (x0 + 17.6 + sway * 0.6, y0 + 9.4, -12.0, 8.0, 2.0),
        ):
            p.save()
            p.translate(lx, ly)
            p.rotate(lang)
            leaf = QPainterPath(QPointF(-llen * 0.5, 0.0))
            leaf.quadTo(0.0, -lwid, llen * 0.5, 0.0)
            leaf.quadTo(0.0, lwid, -llen * 0.5, 0.0)
            leaf.closeSubpath()
            lg = QLinearGradient(-llen * 0.5, 0.0, llen * 0.5, 0.0)
            lg.setColorAt(0.0, QColor(126, 178, 146, 212))
            lg.setColorAt(0.65, QColor(162, 208, 178, 216))
            lg.setColorAt(1.0, QColor(112, 166, 134, 200))
            p.setPen(QPen(QColor(84, 128, 102, 152), 0.50))
            p.setBrush(lg)
            p.drawPath(leaf)
            p.setPen(QPen(QColor(228, 246, 232, 130), 0.45))
            p.drawLine(QPointF(-llen * 0.32, 0.0), QPointF(llen * 0.34, 0.0))
            p.restore()
    elif season == "autumn":
        # 秋：两枚暖金水彩银杏扇叶
        leaves = (
            (x0 + 11.4 + sway * 0.4, y0 + 13.0, -18.0, 6.2),
            (x0 + 21.2 - sway * 0.3, y0 + 10.6, 24.0, 5.0),
        )
        for gx, gy, ang, size in leaves:
            _draw_soft_shadow(p, gx + 0.8, gy + 1.4, size * 0.88, size * 0.38, opacity=0.48)
            p.save()
            p.translate(gx, gy)
            p.rotate(ang)
            p.setPen(QPen(QColor(138, 102, 52, 185), 0.72, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(0.0, size * 0.25), QPointF(-size * 0.28, size * 0.92))
            fan = QPainterPath(QPointF(0.0, size * 0.25))
            fan.cubicTo(-size * 0.95, -size * 0.10, -size * 0.92, -size * 0.90, -size * 0.14, -size * 0.86)
            fan.lineTo(0.0, -size * 0.56)
            fan.lineTo(size * 0.14, -size * 0.86)
            fan.cubicTo(size * 0.92, -size * 0.90, size * 0.95, -size * 0.10, 0.0, size * 0.25)
            fan.closeSubpath()
            gg = QLinearGradient(0.0, size * 0.25, 0.0, -size * 0.9)
            gg.setColorAt(0.0, QColor(204, 152, 62, 224))
            gg.setColorAt(0.55, QColor(232, 188, 92, 226))
            gg.setColorAt(1.0, QColor(244, 210, 126, 218))
            p.setPen(QPen(QColor(148, 106, 48, 160), 0.52))
            p.setBrush(gg)
            p.drawPath(fan)
            p.restore()
    elif season == "winter":
        # 冬：霜青小松针小枝 + 极淡微霜星点
        _draw_soft_shadow(p, x0 + 15.0, y0 + 13.8, 9.6, 2.4, opacity=0.45)
        twig = QPainterPath(QPointF(x0 + 5.8, y0 + 14.8))
        twig.quadTo(x0 + 14.2, y0 + 12.2, x0 + 22.8, y0 + 9.8)
        p.setPen(QPen(QColor(118, 92, 66, 190), 0.95, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(twig)
        needles = (
            (x0 + 10.6, y0 + 13.4, -138.0, 5.8),
            (x0 + 10.8, y0 + 13.3, -112.0, 6.2),
            (x0 + 11.0, y0 + 13.2, -78.0, 5.6),
            (x0 + 15.6, y0 + 11.8, -130.0, 6.0),
            (x0 + 15.8, y0 + 11.7, -96.0, 6.4),
            (x0 + 16.0, y0 + 11.7, -58.0, 5.5),
            (x0 + 20.2, y0 + 10.5, -118.0, 5.4),
            (x0 + 20.4, y0 + 10.4, -76.0, 5.8),
            (x0 + 20.6, y0 + 10.4, -36.0, 5.2),
        )
        for nx, ny, nang, nlen in needles:
            rad = math.radians(nang)
            ex = nx + math.cos(rad) * nlen + sway * 0.25
            ey = ny + math.sin(rad) * nlen
            p.setPen(QPen(QColor(96, 146, 134, 214), 0.92, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(nx, ny), QPointF(ex, ey))
            p.setPen(QPen(QColor(178, 214, 208, 165), 0.45, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF((nx + ex) * 0.5, (ny + ey) * 0.5), QPointF(ex, ey))
        # 2 枚极淡霜白光点
        p.setPen(Qt.PenStyle.NoPen)
        for fx, fy, fr in ((x0 + 13.2, y0 + 9.2, 1.05), (x0 + 21.8, y0 + 8.4, 0.95)):
            p.setBrush(QColor(238, 248, 252, 210))
            p.drawEllipse(QPointF(fx, fy), fr, fr)
    p.restore()


def paint_desk_props_living_overlay(
    painter: QPainter,
    desk_tier: int,
    *,
    elapsed: float = 0.0,
    music_active: bool = False,
    season: str = "",
    hidden_props=None,
) -> bool:
    """在书桌摆件之上叠加极轻量活态微动效（茶烟 / 黑胶转动音符 / 多肉四季微点缀 / 满阶四季桌面微景）。

    静息（``elapsed == 0`` 且无季节微点缀）或对应摆件被隐藏/未解锁时严格零开销返回 False。
    """
    tier = normalize_desk_tier(desk_tier)
    if tier <= 0:
        return False
    try:
        t = float(elapsed or 0.0)
    except (TypeError, ValueError):
        t = 0.0
    if not math.isfinite(t) or t < 0.0:
        t = 0.0

    norm_season = _normalize_season(season)
    hidden = normalize_hidden_props(hidden_props)

    show_tea = (tier >= 1) and ("tea_cup" not in hidden) and (t > 0.0)
    show_succulent = (tier >= 3) and ("succulent" not in hidden) and bool(norm_season)
    show_vinyl = (tier >= 4) and ("vinyl_player" not in hidden) and bool(music_active) and (t > 0.0)
    show_vignette = (tier >= MAX_DESK_TIER) and bool(norm_season)
    if not (show_tea or show_succulent or show_vinyl or show_vignette):
        return False

    if show_vignette:
        _paint_seasonal_desk_vignette(painter, norm_season, t)
    if show_tea:
        _paint_tea_steam_overlay(painter, t)
    if show_succulent:
        _paint_succulent_season_overlay(painter, norm_season, t)
    if show_vinyl:
        _paint_vinyl_living_overlay(painter, t)
    return True


def _infer_painter_scale(painter: QPainter) -> float:
    tr = painter.worldTransform()
    sx = math.hypot(tr.m11(), tr.m12())
    sy = math.hypot(tr.m21(), tr.m22())
    base = max(sx, sy, 0.25)
    dev = painter.device()
    dpr = 1.0
    if dev is not None:
        try:
            dpr = max(1.0, float(dev.devicePixelRatioF()))
        except (TypeError, ValueError):
            dpr = 1.0
    return base * dpr


def paint_focus_desk_props(
    painter: QPainter,
    desk_tier: int,
    *,
    scale: float | None = None,
    elapsed: float = 0.0,
    music_active: bool = False,
    season: str = "",
    hidden_props=None,
    lamp_on: bool = False,
    lighting_profile=None,
) -> bool:
    """在 512×512 逻辑书桌坐标系上合成已解锁的养成摆件层与可选活态微动效；tier <= 0 时零绘制返回 False。"""
    tier = normalize_desk_tier(desk_tier)
    if tier <= 0:
        return False
    hidden = normalize_hidden_props(hidden_props)
    eff_scale = _infer_painter_scale(painter) if scale is None else float(scale)
    layer = get_focus_desk_props_layer(
        tier,
        eff_scale,
        hidden_props=hidden,
        lamp_on=bool(lamp_on),
        lighting_profile=lighting_profile,
    )
    painted_static = False
    if layer is not None:
        img, target_rect = layer
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(target_rect, img)
        painter.restore()
        painted_static = True
    painted_living = paint_desk_props_living_overlay(
        painter,
        tier,
        elapsed=elapsed,
        music_active=music_active,
        season=season,
        hidden_props=hidden,
    )
    return painted_static or painted_living


paint_desk_props = paint_focus_desk_props


def clear_cache() -> None:
    """释放专注书桌摆件离屏缓存、原画缓存并重置命中统计。"""
    global _CACHE_HITS, _CACHE_MISSES
    _LAYER_CACHE.clear()
    _PROP_ART_CACHE.clear()
    _CACHE_HITS = 0
    _CACHE_MISSES = 0


def cache_info() -> dict[str, int]:
    """返回当前透明层缓存项数及命中/未命中统计。"""
    return {
        "size": len(_LAYER_CACHE),
        "hits": _CACHE_HITS,
        "misses": _CACHE_MISSES,
    }

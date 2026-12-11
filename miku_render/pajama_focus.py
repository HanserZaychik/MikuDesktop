"""居家睡衣夜间专注书桌舞台：复用 focus-study 椅桌底图、4 阶养成摆件与 PajamaPuppetRig 坐姿。"""
from __future__ import annotations

from dataclasses import replace
import math
from pathlib import Path
import sys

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

from motion import Pose, _smooth
from miku_render.pajama_rig import PajamaPuppetRig
from render_effects import DaylightProfile, apply_directional_rim_light, capture_contact_shadows, draw_contact_shadow


PAGE_PERIOD = 15.0
FIRST_TURN = 4.3
PAGE_SECONDS = 1.8
_FORMAT = QImage.Format.Format_ARGB32_Premultiplied
_READER = QRectF(112.0, 199.0, 288.0, 192.0)

# 睡衣坐姿对齐书桌坐标参数（512×512 逻辑画布）
_PAJAMA_SEAT_SCALE = 0.85
_PAJAMA_SEAT_ANCHOR_X = 256.0
_PAJAMA_SEAT_ANCHOR_Y = 370.0
_PAJAMA_READER_ANCHOR_Y = 360.0
_PAJAMA_RIG_SEAT_Y = 390.0

_EMOTION_CHANNEL_FIELDS = (
    ("blush", "emotion_blush", 0.0, 1.0),
    ("smile", "emotion_smile", 0.0, 1.0),
    ("brow", "emotion_brow", -1.0, 1.0),
    ("eye_soft", "emotion_eye_soft", 0.0, 1.0),
    ("pout", "emotion_pout", 0.0, 1.0),
    ("surprise", "emotion_surprise", 0.0, 1.0),
)


def _texture(directory: Path, name: str) -> QImage:
    image = QImage(str(directory / f"{name}.webp"))
    if image.isNull():
        raise ValueError(f"Missing focus study artwork: {name}")
    return image.convertToFormat(_FORMAT)


def _normalize_companion_cue(companion_cue, resting: bool) -> tuple[str, float] | None:
    if resting or not isinstance(companion_cue, (tuple, list)) or len(companion_cue) != 2:
        return None
    kind, raw_prog = companion_cue
    if not isinstance(kind, str) or kind not in ("nod", "page_turn"):
        return None
    try:
        prog = float(raw_prog)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(prog):
        return None
    return (kind, max(0.0, min(1.0, prog)))


def _normalize_emotion_channels(emotion_channels) -> dict[str, float] | None:
    if not isinstance(emotion_channels, dict) or not emotion_channels:
        return None
    out: dict[str, float] = {}
    for short_key, pose_field, lo, hi in _EMOTION_CHANNEL_FIELDS:
        raw = emotion_channels.get(short_key)
        if raw is None:
            raw = emotion_channels.get(pose_field)
        if raw is None:
            continue
        try:
            val = float(raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(val):
            continue
        clamped = max(lo, min(hi, val))
        if abs(clamped) > 1e-4:
            out[pose_field] = clamped
    return out or None


def _normalize_mouth_width(mouth_width) -> float | None:
    if mouth_width is None:
        return None
    try:
        val = float(mouth_width)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return max(0.76, min(1.18, val))


def _pool(p: QPainter, center: QPointF, width: float, height: float, tint: QColor) -> None:
    p.save()
    p.translate(center)
    p.scale(width, height)
    light = QRadialGradient(QPointF(0.0, 0.0), 1.0)
    light.setColorAt(0.0, tint)
    light.setColorAt(0.48, QColor(tint.red(), tint.green(), tint.blue(), round(tint.alpha() * 0.42)))
    light.setColorAt(1.0, QColor(tint.red(), tint.green(), tint.blue(), 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(light)
    p.drawEllipse(QRectF(-1.0, -1.0, 2.0, 2.0))
    p.restore()


def _pajama_focus_face_guard_rect(pose: Pose, *, has_reader: bool = False) -> QRectF:
    """根据睡衣坐姿头部偏移计算归一化面部保护框，防止昼夜边光/暗面误染睡衣脸心。"""
    head_x = float(pose.head_x or 0.0)
    head_y = float(pose.head_y or 0.0)
    bob = float(pose.bob or 0.0)
    factor = (512.0 / 300.0) * _PAJAMA_SEAT_SCALE
    dx_norm = (head_x * factor) / 512.0
    dy_norm = ((head_y + bob * 0.45) * factor) / 526.0
    base_gy = 0.172 if has_reader else 0.19
    gx = max(0.08, min(0.56, 0.32 + dx_norm))
    gy = max(0.06, min(0.54, base_gy + dy_norm))
    return QRectF(gx, gy, 0.36, 0.30)


def _pajama_focus_pose(
    t: float,
    resting: bool,
    *,
    companion_cue=None,
    mouth_width=None,
    emotion_channels=None,
) -> tuple[Pose, float]:
    """构建睡衣夜读书桌姿态：温和呼吸、打字节奏点头/翻页、休息微伸懒腰与完整微表情。"""
    phase = (t - FIRST_TURN) % PAGE_PERIOD
    turning = (not resting) and (phase < PAGE_SECONDS)
    page = _smooth(phase / PAGE_SECONDS) if turning else 0.0
    cue = _normalize_companion_cue(companion_cue, resting)
    if cue is not None and cue[0] == "page_turn":
        page = max(page, _smooth(cue[1]))

    breath = math.sin(t * 1.38)
    blink_raw = max(0.0, 1.0 - abs((t + 0.7) % 4.36 - 0.16) / 0.155)
    blink = _smooth(blink_raw)
    hair_l: tuple[float, float, float, float] = (
        0.55 * math.sin(t * 0.92 - 0.36 * 0 - 0.7),
        0.55 * math.sin(t * 0.92 - 0.36 * 1 - 0.7),
        0.55 * math.sin(t * 0.92 - 0.36 * 2 - 0.7),
        0.55 * math.sin(t * 0.92 - 0.36 * 3 - 0.7),
    )
    hair_r: tuple[float, float, float, float] = (
        0.55 * math.sin(t * 0.92 - 0.36 * 0 + 0.7),
        0.55 * math.sin(t * 0.92 - 0.36 * 1 + 0.7),
        0.55 * math.sin(t * 0.92 - 0.36 * 2 + 0.7),
        0.55 * math.sin(t * 0.92 - 0.36 * 3 + 0.7),
    )

    mw = _normalize_mouth_width(mouth_width)
    emo = _normalize_emotion_channels(emotion_channels)
    eff_mouth_width = mw if mw is not None else 1.0
    emo_map = emo or {}
    emo_blush = emo_map.get("emotion_blush", 0.0)
    emo_smile = emo_map.get("emotion_smile", 0.0)
    emo_brow = emo_map.get("emotion_brow", 0.0)
    emo_eye_soft = emo_map.get("emotion_eye_soft", 0.0)
    emo_pout = emo_map.get("emotion_pout", 0.0)
    emo_surprise = emo_map.get("emotion_surprise", 0.0)

    if resting:
        stretch = 0.5 + 0.5 * math.sin(t * 0.62 - 0.5)
        sway = math.sin(t * 0.58)
        pose = Pose(
            time=t,
            breath=breath,
            bob=-0.45 * breath - 0.55 * stretch,
            body_angle=1.35 * sway,
            head_x=0.35 * sway,
            head_y=-1.45 - 0.65 * stretch + 0.40 * math.sin(t * 0.72),
            head_angle=-2.2 + 1.55 * math.sin(t * 0.64),
            gaze_x=0.28 * math.sin(t * 0.48),
            gaze_y=-0.28,
            blink=blink,
            touch_smile=0.52,
            look_yaw=0.07 * math.sin(t * 0.52),
            gesture_l=-6.2 * stretch,
            gesture_r=6.2 * stretch,
            sleeve_left=-4.5 * stretch,
            sleeve_right=4.5 * stretch,
            hair_left=hair_l,
            hair_right=hair_r,
            mouth_width=eff_mouth_width,
            emotion_blush=emo_blush,
            emotion_smile=emo_smile,
            emotion_brow=emo_brow,
            emotion_eye_soft=emo_eye_soft,
            emotion_pout=emo_pout,
            emotion_surprise=emo_surprise,
        )
        return pose, 0.0

    line = (t / 2.95) % 1.0
    eye = -0.38 + 0.76 * (_smooth(line / 0.84) if line < 0.84 else 1.0 - _smooth((line - 0.84) / 0.16))
    glance = math.sin(math.pi * page)
    head_y = 2.4 + 0.48 * math.sin(t * 0.80) - 0.95 * glance
    head_angle = 1.9 * eye + 1.15 * glance
    touch_smile = 0.10
    gesture_r = 4.2 * glance

    if cue is not None and cue[0] == "nod":
        s = math.sin(math.pi * cue[1])
        head_y += 2.3 * s
        head_angle += 2.5 * s
        touch_smile = max(touch_smile, 0.36 * s)

    pose = Pose(
        time=t,
        breath=breath,
        bob=-0.30 * breath,
        body_angle=0.55 * eye,
        head_x=0.95 * eye,
        head_y=head_y,
        head_angle=head_angle,
        gaze_x=1.18 * eye + 0.15 * glance,
        gaze_y=1.45 - 0.25 * glance,
        blink=max(0.14 + 0.02 * math.sin(t * 0.82), blink),
        touch_smile=touch_smile,
        look_yaw=0.075 * eye,
        look_eyes=0.26 * eye,
        gesture_r=gesture_r,
        hair_left=hair_l,
        hair_right=hair_r,
        mouth_width=eff_mouth_width,
        emotion_blush=emo_blush,
        emotion_smile=emo_smile,
        emotion_brow=emo_brow,
        emotion_eye_soft=emo_eye_soft,
        emotion_pout=emo_pout,
        emotion_surprise=emo_surprise,
    )
    return pose, page


def _paint_open_study_book(p: QPainter, page: float, *, lamp_on: bool) -> None:
    """在书桌中央安全区绘制柔和古风水彩摊开笔记本（严格零重叠全部 4 枚养成摆件）。"""
    p.save()
    # 桌面中央安全区：x ∈ [184, 328], y ∈ [342, 388]，远离左茶盏/笔筒与右唱机/多肉
    cx = 256.0
    base_y = 374.0

    # 1) 轻柔书底接触影
    sh = QRadialGradient(QPointF(cx, base_y + 4.5), 68.0)
    sh.setColorAt(0.0, QColor(92, 66, 38, 64))
    sh.setColorAt(0.65, QColor(92, 66, 38, 24))
    sh.setColorAt(1.0, QColor(92, 66, 38, 0))
    p.save()
    p.translate(cx, base_y + 4.5)
    p.scale(1.0, 0.22)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(sh)
    p.drawEllipse(QRectF(-68.0, -68.0, 136.0, 136.0))
    p.restore()

    ink = QColor("#675340")

    # 2) 薄荷浅青布面封皮底托
    cover = QPainterPath()
    cover.moveTo(192.0, 353.0)
    cover.lineTo(320.0, 353.0)
    cover.lineTo(328.0, 383.5)
    cover.quadTo(cx, 387.5, 184.0, 383.5)
    cover.closeSubpath()
    cover_grad = QLinearGradient(184.0, 353.0, 328.0, 386.0)
    cover_grad.setColorAt(0.0, QColor("#8db8a8"))
    cover_grad.setColorAt(0.5, QColor("#7aa595"))
    cover_grad.setColorAt(1.0, QColor("#689082"))
    p.setPen(QPen(ink, 1.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(cover_grad)
    p.drawPath(cover)

    # 3) 左右摊开米白书页
    page_top = QColor("#fffdf5") if lamp_on else QColor("#fdf9ee")
    page_mid = QColor("#f7eed7") if lamp_on else QColor("#f3ead6")
    page_gutter = QColor("#e2d4b7")

    left_page = QPainterPath(QPointF(cx, 354.5))
    left_page.quadTo(226.0, 348.0, 197.0, 351.0)
    left_page.lineTo(189.0, 379.5)
    left_page.quadTo(224.0, 376.5, cx, 382.5)
    left_page.closeSubpath()

    lg = QLinearGradient(189.0, 365.0, cx, 365.0)
    lg.setColorAt(0.0, page_mid)
    lg.setColorAt(0.75, page_top)
    lg.setColorAt(1.0, page_gutter)
    p.setPen(QPen(ink, 0.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(lg)
    p.drawPath(left_page)

    right_page = QPainterPath(QPointF(cx, 354.5))
    right_page.quadTo(286.0, 348.0, 315.0, 351.0)
    right_page.lineTo(323.0, 379.5)
    right_page.quadTo(288.0, 376.5, cx, 382.5)
    right_page.closeSubpath()

    rg = QLinearGradient(cx, 365.0, 323.0, 365.0)
    rg.setColorAt(0.0, page_gutter)
    rg.setColorAt(0.25, page_top)
    rg.setColorAt(1.0, page_mid)
    p.setBrush(rg)
    p.drawPath(right_page)

    # 4) 柔和淡墨笔记横线与薄荷色丝带书签
    p.setPen(QPen(QColor(138, 118, 96, 95), 0.75, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for i in range(4):
        ly = 358.2 + i * 4.8
        p.drawLine(QPointF(204.0 - i * 1.4, ly), QPointF(247.0, ly + 1.0))
        p.drawLine(QPointF(265.0, ly + 1.0), QPointF(307.0 + i * 1.4, ly))

    ribbon = QPainterPath(QPointF(cx + 1.5, 355.0))
    ribbon.lineTo(cx + 5.5, 388.0)
    ribbon.lineTo(cx + 2.2, 385.8)
    ribbon.lineTo(cx - 0.8, 388.5)
    ribbon.closeSubpath()
    p.setPen(QPen(QColor("#5b8a7b"), 0.55))
    p.setBrush(QColor("#8ad4be"))
    p.drawPath(ribbon)

    # 5) 翻页微弧（伴读 page_turn 或定时翻页时自然拱起一页纸弧）
    if 0.02 < page < 0.98:
        arc_h = math.sin(math.pi * page)
        tip_x = 315.0 - 118.0 * page
        tip_y = 351.0 - 16.5 * arc_h
        leaf = QPainterPath(QPointF(cx, 354.5))
        leaf.quadTo(cx + (tip_x - cx) * 0.55, tip_y - 3.5 * arc_h, tip_x, tip_y)
        leaf.lineTo(tip_x + (4.0 if page > 0.5 else -4.0), tip_y + 24.0)
        leaf.quadTo(cx + (tip_x - cx) * 0.45, 376.0 - 9.0 * arc_h, cx, 382.5)
        leaf.closeSubpath()
        p.setPen(QPen(ink, 0.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(QColor(255, 252, 242, round(215 + 35 * arc_h)))
        p.drawPath(leaf)

    # 6) 晚间台灯开书柔和暖晕
    if lamp_on:
        _pool(p, QPointF(cx, 366.0), 68.0, 22.0, QColor(255, 232, 174, 58))

    p.restore()


def _paint_reader_page_turn_arc(p: QPainter, page: float, *, lamp_on: bool) -> None:
    """在 reader_pajama.webp 摊开日记本上叠绘轻柔水彩翻页纸弧与暖色折影（零越出书页范围）。"""
    if not (0.02 < page < 0.98):
        return
    arc_h = math.sin(math.pi * page)
    if arc_h <= 0.02:
        return
    cx = 256.0
    # reader_pajama.webp 摊开日记本页面区（_READER=(112,199,288,192) 中约 x∈[144..368], y∈[326..374]）
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setClipRect(QRectF(140.0, 300.0, 232.0, 76.0))

    tip_x = 344.0 - 176.0 * page
    tip_y = 332.0 - 18.5 * arc_h
    ctrl_x = cx + (tip_x - cx) * 0.56

    # 1) 翻起书页在下方纸面投下的极轻柔折影
    sh_cx = cx + (tip_x - cx) * 0.44
    _pool(
        p,
        QPointF(sh_cx, 355.0 - 4.0 * arc_h),
        max(14.0, abs(tip_x - cx) * 0.55 + 14.0),
        9.5,
        QColor(118, 92, 68, round(46 * arc_h)),
    )

    # 2) 柔润米白水彩翻页纸弧
    leaf = QPainterPath(QPointF(cx, 336.0))
    leaf.quadTo(ctrl_x, tip_y - 3.0 * arc_h, tip_x, tip_y)
    leaf.lineTo(tip_x + (6.0 if page > 0.5 else -6.0), 366.0 - 8.5 * arc_h)
    leaf.quadTo(cx + (tip_x - cx) * 0.45, 369.0 - 6.0 * arc_h, cx, 372.5)
    leaf.closeSubpath()

    leaf_grad = QLinearGradient(cx, 350.0, tip_x, tip_y)
    c_gutter = QColor("#e8dbc4") if not lamp_on else QColor("#eedec0")
    c_mid = QColor("#fffaf0") if not lamp_on else QColor("#fffcf0")
    c_tip = QColor("#f7eddc") if not lamp_on else QColor("#fcefd8")
    c_gutter.setAlpha(round(205 + 42 * arc_h))
    c_mid.setAlpha(round(218 + 34 * arc_h))
    c_tip.setAlpha(round(208 + 40 * arc_h))
    leaf_grad.setColorAt(0.0, c_gutter)
    leaf_grad.setColorAt(0.55, c_mid)
    leaf_grad.setColorAt(1.0, c_tip)

    p.setPen(
        QPen(
            QColor(112, 92, 74, round(150 * arc_h)),
            0.85,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    p.setBrush(leaf_grad)
    p.drawPath(leaf)

    # 3) 翻页背脊柔和亮缘弧光
    p.setPen(
        QPen(
            QColor(255, 252, 240, round(128 * arc_h)),
            1.05,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
        )
    )
    p.setBrush(Qt.BrushStyle.NoBrush)
    ridge = QPainterPath(QPointF(cx, 336.5))
    ridge.quadTo(ctrl_x, tip_y - 2.2 * arc_h, tip_x, tip_y + 0.8)
    p.drawPath(ridge)

    p.restore()


class PajamaFocusPerformance:
    """Q 版居家睡衣夜读书桌舞台：兼容 FocusPerformance.render(...) 全参数与缓存控制。"""

    def __init__(self, assets_dir, pajama_rig: PajamaPuppetRig | None = None):
        root = Path(assets_dir)
        self.assets_dir = root
        directory = root / "focus-study"
        self.desk = _texture(directory, "desk")
        self.chair = _texture(directory, "chair")
        self.directory = directory
        if pajama_rig is not None:
            self.pajama_rig = pajama_rig
        else:
            self.pajama_rig = PajamaPuppetRig(root / "skins" / "pajama" / "rig")
        self._reader_pajama: QImage | None = self._load_reader_pajama(root)
        self._last_render_key = None
        self._last_render_vec = None
        self._last_image = QImage()
        self._rim_buffers: dict = {}
        self._work_buffers: dict[tuple, QImage] = {}

    @staticmethod
    def _load_reader_pajama(assets_root: Path) -> QImage | None:
        """加载居家睡衣伏案夜读前景图（淡紫荷叶边翻领双袖 + 黑猫口袋 + 摊开日记本）；缺失时优雅回退。"""
        path = Path(assets_root) / "skins" / "pajama" / "reader_pajama.webp"
        try:
            if path.is_file() and path.stat().st_size > 0:
                img = QImage(str(path))
                if not img.isNull():
                    return img.convertToFormat(_FORMAT)
        except OSError:
            return None
        return None

    @staticmethod
    def _paint_book_lamp_shadow(p: QPainter) -> None:
        """开灯时在摊开日记本右侧及底边补绘极轻柔向右暖棕书影，严守桌面木面内。"""
        p.save()
        p.setClipRect(QRectF(124.0, 354.0, 286.0, 32.0))
        _pool(p, QPointF(384.0, 376.5), 24.0, 5.2, QColor(78, 48, 24, 52))
        _pool(p, QPointF(268.0, 380.0), 132.0, 4.2, QColor(76, 48, 24, 34))
        p.restore()

    @staticmethod
    def _paint_reader_lamp_rim(p: QPainter) -> None:
        """开灯时以 SourceAtop 给左侧荷叶边睡衣袖口与摊开左页叠暖边缘光，右侧微弱暖褐收暗。"""
        p.save()
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
        _pool(p, QPointF(164.0, 326.0), 58.0, 40.0, QColor(255, 224, 148, 42))
        _pool(p, QPointF(196.0, 272.0), 42.0, 32.0, QColor(255, 220, 142, 28))
        _pool(p, QPointF(374.0, 328.0), 44.0, 34.0, QColor(68, 44, 28, 24))
        p.restore()

    @staticmethod
    def _paint_neck_collar_ao(p: QPainter, pose: Pose) -> None:
        """在下巴与 reader_pajama.webp 颈口衔接处叠极轻柔暖肤 AO，消除拼贴硬边。"""
        hx = float(pose.head_x or 0.0) * (512.0 / 300.0) * _PAJAMA_SEAT_SCALE
        hy = float(pose.head_y or 0.0) * (512.0 / 300.0) * _PAJAMA_SEAT_SCALE
        p.save()
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
        _pool(p, QPointF(256.0 + hx * 0.45, 221.0 + hy * 0.45), 20.0, 7.5, QColor(148, 108, 96, 44))
        p.restore()

    def _borrow_work_image(self, name: str, qsize, density: float) -> QImage:
        key = (name, int(qsize.width()), int(qsize.height()))
        img = self._work_buffers.get(key)
        if img is None:
            if len(self._work_buffers) >= 6:
                self._work_buffers.clear()
            img = QImage(qsize, _FORMAT)
            self._work_buffers[key] = img
        img.setDevicePixelRatio(density)
        img.fill(Qt.GlobalColor.transparent)
        return img

    def clear_buffers(self) -> None:
        """显式释放静息帧缓存、离屏工作缓冲、轮廓光缓冲与书桌养成摆件缓存。"""
        self._last_render_key = None
        self._last_render_vec = None
        self._last_image = QImage()
        self._rim_buffers.clear()
        self._work_buffers.clear()
        if "miku_render.focus_desk_props" in sys.modules:
            from miku_render.focus_desk_props import clear_cache
            clear_cache()

    def _table(self, p: QPainter) -> None:
        source = (0.0, 249.0 / 724.0, 421.0 / 724.0, 1.0)
        target = (265.0, 328.0, 398.0, 487.0)
        for i in range(3):
            top = source[i] * self.desk.height()
            bottom = source[i + 1] * self.desk.height()
            p.drawImage(
                QRectF(9.0, target[i], 494.0, target[i + 1] - target[i] + 0.12),
                self.desk,
                QRectF(0.0, top, self.desk.width(), bottom - top + 0.12),
            )

    def render(
        self,
        size,
        elapsed,
        dpr=1.0,
        *,
        lamp_on=False,
        on_break=False,
        quant_px: float = 0.0,
        speaking: bool = False,
        mouth_open: float | None = None,
        mouth_width: float | None = None,
        emotion_channels: dict | None = None,
        companion_cue=None,
        lighting_profile: DaylightProfile | None = None,
        desk_tier: int = 0,
        music_active: bool = False,
        season: str = "",
        hidden_props=None,
    ) -> QImage:
        t = max(0.0, float(elapsed))
        size = max(64, int(size))
        dpr = max(1.0, min(4.0, float(dpr)))
        try:
            norm_tier = max(0, min(4, int(desk_tier or 0)))
        except (TypeError, ValueError):
            norm_tier = 0
        norm_music = bool(music_active)
        norm_season = str(season or "").strip().lower()
        if norm_season not in ("spring", "summer", "autumn", "winter"):
            norm_season = ""
        if hidden_props:
            from miku_render.focus_desk_props import normalize_hidden_props
            norm_hidden = normalize_hidden_props(hidden_props)
        else:
            norm_hidden = frozenset()

        eff_profile: DaylightProfile | None = lighting_profile
        if eff_profile is not None and eff_profile.enabled and lamp_on:
            eff_profile = eff_profile.for_lamp_active()
        light_key = eff_profile.cache_key() if eff_profile is not None else None

        is_speaking = bool(speaking)
        audio_mouth: float | None = None
        if mouth_open is not None:
            try:
                val = float(mouth_open)
                audio_mouth = max(0.0, min(1.0, val)) if math.isfinite(val) else 0.0
            except (TypeError, ValueError):
                audio_mouth = 0.0
        norm_mw = _normalize_mouth_width(mouth_width)
        norm_emo = _normalize_emotion_channels(emotion_channels)
        norm_cue = _normalize_companion_cue(companion_cue, bool(on_break))

        pose, page = _pajama_focus_pose(
            t,
            bool(on_break),
            companion_cue=norm_cue,
            mouth_width=norm_mw,
            emotion_channels=norm_emo,
        )
        if audio_mouth is not None:
            pose = replace(pose, mouth_open=audio_mouth, mouth_from_audio=True)

        sit_age = 2.0 + t * (0.42 if on_break else 0.24)
        sit_play = 0.22 * math.sin(t * 0.65) if on_break else 0.0
        has_reader = self._reader_pajama is not None and not self._reader_pajama.isNull()

        qpx = float(quant_px) if quant_px else 0.0
        cache_key = None
        cache_vec = None
        if qpx > 0.0:
            page_slot = round(page * 48.0)
            blink = max(0.0, min(1.0, float(pose.blink)))
            blink_cel = 0 if blink <= 0.001 else (35 if blink >= 0.999 else round(blink * 35.0))
            speak_slot = round(t * 30.0) if (is_speaking and audio_mouth is None) else 0
            mouth_slot = None if audio_mouth is None else round(audio_mouth * 100.0)
            mw_slot = None if norm_mw is None else round(norm_mw * 50.0)
            emo_slot = (
                tuple(round(norm_emo.get(field, 0.0) * 100.0) for _, field, _, _ in _EMOTION_CHANNEL_FIELDS)
                if norm_emo
                else None
            )
            cue_slot = None if norm_cue is None else (norm_cue[0], round(norm_cue[1] * 60.0))
            show_tea = norm_tier >= 1 and "tea_cup" not in norm_hidden
            show_vinyl = norm_tier >= 4 and norm_music and "vinyl_player" not in norm_hidden
            succ_season = norm_season if (norm_tier >= 3 and "succulent" not in norm_hidden) else ""
            cache_key = (
                "pajama_focus",
                size,
                round(dpr, 3),
                bool(lamp_on),
                bool(on_break),
                has_reader,
                is_speaking,
                speak_slot,
                mouth_slot,
                mw_slot,
                emo_slot,
                cue_slot,
                page_slot,
                blink_cel,
                light_key,
                norm_tier,
                norm_hidden,
                succ_season,
                show_vinyl,
            )
            tea_dx = math.sin(t * 1.35) * 2.2 if show_tea else 0.0
            tea_dy = math.cos(t * 1.35) * 2.2 if show_tea else 0.0
            vinyl_dx = math.sin(t * 2.4) * 3.8 if show_vinyl else 0.0
            vinyl_dy = math.cos(t * 2.4) * 3.8 if show_vinyl else 0.0
            cache_vec = (
                pose.head_x * 1.5,
                pose.head_y * 1.5,
                pose.head_angle * 3.2,
                pose.gaze_x * 2.2,
                pose.gaze_y * 1.4,
                pose.body_angle * 2.5,
                pose.bob * 1.4,
                pose.breath * 1.2,
                math.sin(sit_age * 3.15) * 4.5,
                math.sin(sit_age * 3.15 + 2.25) * 4.5,
                pose.hair_left[0] * 1.8,
                pose.hair_right[0] * 1.8,
                tea_dx,
                tea_dy,
                vinyl_dx,
                vinyl_dy,
            )
            if (
                self._last_render_key == cache_key
                and self._last_render_vec is not None
                and not self._last_image.isNull()
            ):
                scale = (size / 512.0) * dpr
                drift = max(abs(a - b) * scale for a, b in zip(cache_vec, self._last_render_vec, strict=False))
                eff_qpx = min(qpx, 0.25) if (is_speaking or audio_mouth is not None) else qpx
                if drift < eff_qpx:
                    return self._last_image

        density = max(dpr, min(2.0, 512.0 / size))
        image = QImage(round(size * density), round((size + 14) * density), _FORMAT)
        image.setDevicePixelRatio(density)
        image.fill(Qt.GlobalColor.transparent)
        use_rim = (
            eff_profile is not None
            and eff_profile.enabled
            and float(eff_profile.rim_opacity or 0.0) > 0.005
        )

        def _paint_foreground(target_img: QImage, tp: QPainter) -> None:
            # 1) 椅背与坐垫
            tp.drawImage(QRectF(174.0, 226.0, 164.0, 240.0), self.chair)

            if has_reader and self._reader_pajama is not None:
                # 2) 伏案夜读模式：椅后绘制双腿、蓬松物理双马尾与无臂躯干（严格零垂手露边）
                eff_pose: Pose = pose
                if abs(sit_play) > 1e-4:
                    eff_pose = replace(
                        pose,
                        head_angle=float(pose.head_angle) - 2.6 * sit_play,
                        head_x=float(pose.head_x) - 1.1 * sit_play,
                    )
                pendulum = math.sin(sit_age * 3.15 + 0.22 * math.sin(sit_age * 1.15))
                right_swing = math.sin(sit_age * 3.15 + 2.25)
                bob_px = float(eff_pose.bob) * 0.35 * 512.0 / 300.0
                body_ang = float(eff_pose.body_angle) * 0.28
                head_matrix = self.pajama_rig._head_transform(
                    eff_pose,
                    extra_y=8.5 + 0.8 * abs(sit_play),
                    extra_angle=0.6,
                )

                tp.save()
                tp.translate(_PAJAMA_SEAT_ANCHOR_X, _PAJAMA_READER_ANCHOR_Y)
                tp.scale(_PAJAMA_SEAT_SCALE, _PAJAMA_SEAT_SCALE)
                tp.translate(-_PAJAMA_SEAT_ANCHOR_X, -_PAJAMA_RIG_SEAT_Y)
                with capture_contact_shadows():
                    tp.save()
                    tp.translate(0.0, bob_px)
                    self.pajama_rig._paint_seated_leg(tp, "left", -1, pendulum, 1.0, sit_play)
                    self.pajama_rig._paint_seated_leg(tp, "right", 1, right_swing, 1.0, sit_play)
                    self.pajama_rig._around(tp, 256.0, _PAJAMA_RIG_SEAT_Y, body_ang)
                    self.pajama_rig._paint_hair(
                        tp,
                        "left_hair",
                        eff_pose.hair_left,
                        eff_pose,
                        head_matrix=head_matrix,
                        length_scale=0.92,
                        extra_flare=2.2,
                    )
                    self.pajama_rig._paint_hair(
                        tp,
                        "right_hair",
                        eff_pose.hair_right,
                        eff_pose,
                        head_matrix=head_matrix,
                        length_scale=0.92,
                        extra_flare=2.2,
                    )
                    self.pajama_rig._paint_body(
                        tp,
                        eff_pose,
                        armless=True,
                        squash_y=0.975,
                        seated_mix=1.0,
                    )
                    tp.restore()
                tp.restore()

                # 3) 书桌主体（与 focus_performance.py 保持完全一致的图层顺序）
                self._table(tp)

                # 4) 4 阶书桌养成摆件与统一左侧台灯/昼夜光影（100% 复用 focus_desk_props）
                if norm_tier > 0:
                    from miku_render.focus_desk_props import paint_focus_desk_props
                    paint_focus_desk_props(
                        tp,
                        norm_tier,
                        scale=(size / 512.0) * density,
                        elapsed=t,
                        music_active=norm_music,
                        season=norm_season,
                        hidden_props=norm_hidden,
                        lamp_on=bool(lamp_on),
                        lighting_profile=eff_profile,
                    )

                # 5) 睡衣伏案双袖 + 黑猫口袋 + 摊开日记本前景层（含翻页微弧与台灯暖边缘光）
                if lamp_on:
                    self._paint_book_lamp_shadow(tp)
                tp.drawImage(_READER, self._reader_pajama)
                _paint_reader_page_turn_arc(tp, page, lamp_on=bool(lamp_on))
                if lamp_on:
                    self._paint_reader_lamp_rim(tp)

                # 6) 颈口柔影 AO + 睡衣灵动头部（下巴自然覆于荷叶边领口之上，保留完整眨眼/口型/微表情）
                self._paint_neck_collar_ao(tp, eff_pose)
                tp.save()
                tp.translate(_PAJAMA_SEAT_ANCHOR_X, _PAJAMA_READER_ANCHOR_Y)
                tp.scale(_PAJAMA_SEAT_SCALE, _PAJAMA_SEAT_SCALE)
                tp.translate(-_PAJAMA_SEAT_ANCHOR_X, -_PAJAMA_RIG_SEAT_Y)
                tp.translate(0.0, bob_px)
                self.pajama_rig._around(tp, 256.0, _PAJAMA_RIG_SEAT_Y, body_ang)
                self.pajama_rig._paint_head(tp, eff_pose, is_speaking, head_matrix)
                tp.restore()
            else:
                # 缺图优雅回退：保留原有端坐骨骼 + 程序化摊开笔记本，保障精简资产单测不崩
                tp.save()
                tp.translate(_PAJAMA_SEAT_ANCHOR_X, _PAJAMA_SEAT_ANCHOR_Y)
                tp.scale(_PAJAMA_SEAT_SCALE, _PAJAMA_SEAT_SCALE)
                tp.translate(-_PAJAMA_SEAT_ANCHOR_X, -_PAJAMA_RIG_SEAT_Y)
                with capture_contact_shadows():
                    self.pajama_rig._paint_edge_sit(
                        tp,
                        pose,
                        sit_age,
                        is_speaking,
                        play=sit_play,
                        seat_y=_PAJAMA_RIG_SEAT_Y,
                        settle_seconds=0.44,
                    )
                tp.restore()

                self._table(tp)
                if norm_tier > 0:
                    from miku_render.focus_desk_props import paint_focus_desk_props
                    paint_focus_desk_props(
                        tp,
                        norm_tier,
                        scale=(size / 512.0) * density,
                        elapsed=t,
                        music_active=norm_music,
                        season=norm_season,
                        hidden_props=norm_hidden,
                        lamp_on=bool(lamp_on),
                        lighting_profile=eff_profile,
                    )
                _paint_open_study_book(tp, page, lamp_on=bool(lamp_on))

            # 7) 晚间台灯暖琥珀光晕（对齐 focus_performance.py：DestinationIn 裁切后 CompositionMode_Screen 透亮叠加）
            if lamp_on:
                tp.save()
                tp.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
                dusk = QLinearGradient(28.0, 336.0, 476.0, 148.0)
                dusk.setColorAt(0.0, QColor(82, 62, 58, 12))
                dusk.setColorAt(0.55, QColor(56, 54, 78, 25))
                dusk.setColorAt(1.0, QColor(44, 52, 84, 52))
                tp.fillRect(QRectF(0.0, 0.0, 512.0, 512.0), dusk)

                _pool(tp, QPointF(156.0, 344.0), 192.0, 92.0, QColor(255, 198, 98, 124))
                _pool(tp, QPointF(214.0, 224.0), 112.0, 102.0, QColor(255, 222, 156, 62))
                _pool(tp, QPointF(72.0, 306.0), 34.0, 31.0, QColor(255, 246, 184, 236))
                tp.restore()

                glow = self._borrow_work_image("glow", target_img.size(), density)
                with QPainter(glow) as gp:
                    gp.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
                    gp.save()
                    gp.translate(0.0, 5.0)
                    gp.scale(size / 512.0, size / 512.0)
                    _pool(gp, QPointF(192.0, 342.0), 165.0, 72.0, QColor(255, 214, 134, 52))
                    _pool(gp, QPointF(224.0, 208.0), 96.0, 86.0, QColor(255, 224, 166, 38))
                    _pool(gp, QPointF(74.0, 308.0), 52.0, 42.0, QColor(255, 238, 172, 58))
                    gp.restore()
                    gp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
                    gp.drawImage(0, 0, target_img)
                tp.save()
                tp.resetTransform()
                tp.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
                tp.drawImage(0, 0, glow)
                tp.restore()

        with QPainter(image) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            p.translate(0.0, 5.0)
            p.scale(size / 512.0, size / 512.0)
            draw_contact_shadow(
                p, 256.0, 474.0, 206.0, 21.0,
                opacity=0.95, warm_tint=bool(lamp_on), lighting_profile=eff_profile, max_bottom_y=505.0,
            )
            draw_contact_shadow(
                p, 38.5, 480.0, 26.0, 8.5,
                opacity=0.85, warm_tint=bool(lamp_on), lighting_profile=eff_profile, max_bottom_y=505.0,
            )
            draw_contact_shadow(
                p, 472.5, 480.0, 26.0, 8.5,
                opacity=0.85, warm_tint=bool(lamp_on), lighting_profile=eff_profile, max_bottom_y=505.0,
            )
            if not use_rim:
                _paint_foreground(image, p)
            else:
                fg = self._borrow_work_image("fg", image.size(), density)
                with QPainter(fg) as fp:
                    fp.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
                    fp.translate(0.0, 5.0)
                    fp.scale(size / 512.0, size / 512.0)
                    _paint_foreground(fg, fp)
                fg_lit = apply_directional_rim_light(
                    fg,
                    eff_profile,
                    face_guard_rect=_pajama_focus_face_guard_rect(pose, has_reader=has_reader),
                    work_buffers=self._rim_buffers,
                )
                p.save()
                p.resetTransform()
                p.drawImage(QPointF(0.0, 0.0), fg_lit)
                p.restore()
            if lamp_on:
                # 与 focus_performance.py:614-617 完全一致的双层 SourceOver 灯罩外溢暖光晕
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
                _pool(p, QPointF(69.0, 311.0), 74.0, 53.0, QColor(255, 208, 114, 140))
                _pool(p, QPointF(69.0, 316.0), 15.0, 9.0, QColor(255, 248, 194, 222))

        if density != dpr:
            image = image.scaled(
                round(size * dpr),
                round((size + 14) * dpr),
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        image.setDevicePixelRatio(dpr)
        if qpx > 0.0:
            self._last_render_key = cache_key
            self._last_render_vec = cache_vec
            self._last_image = image
        else:
            self._last_render_key = None
            self._last_render_vec = None
            self._last_image = QImage()
        return image

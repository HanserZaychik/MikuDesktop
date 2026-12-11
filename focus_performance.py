"""Miku reading at a low desk, in the desktop rig's coordinates."""
from dataclasses import replace
from functools import lru_cache
import math
from pathlib import Path
import sys
from zipfile import ZipFile

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient

from motion import Pose, _smooth
from render_effects import apply_directional_rim_light, draw_contact_shadow
from rig import PuppetRenderer
from screen_edge import _sitting_leg, render_edge


PAGE_PERIOD = 15.
FIRST_TURN = 4.3
PAGE_SECONDS = 1.8
_FORMAT = QImage.Format_ARGB32_Premultiplied
_READER = QRectF(112, 199, 288, 192)


def _texture(directory, name):
    image = QImage(str(directory / (name + ".webp")))
    if image.isNull():
        raise ValueError(f"Missing focus study artwork: {name}")
    return image.convertToFormat(_FORMAT)


def _hand(side):
    if side == "left":
        p = QPainterPath(QPointF(391, 674))
        p.cubicTo(368,639,336,651,300,666)
        p.cubicTo(245,686,205,724,185,765)
        p.cubicTo(165,791,185,811,206,804)
        p.cubicTo(220,823,240,810,254,802)
        p.cubicTo(278,804,288,782,308,771)
        p.cubicTo(305,795,322,787,342,774)
        p.cubicTo(383,752,389,713,391,674)
    else:
        p = QPainterPath(QPointF(1232, 684))
        p.cubicTo(1247,661,1271,655,1290,667)
        p.cubicTo(1342,691,1382,714,1394,749)
        p.cubicTo(1407,782,1404,802,1384,816)
        p.cubicTo(1363,832,1339,836,1320,837)
        p.lineTo(1331,808)
        p.lineTo(1314,788)
        p.cubicTo(1319,818,1285,841,1281,806)
        p.cubicTo(1271,779,1248,773,1238,754)
        p.cubicTo(1221,730,1223,709,1232,684)
    p.closeSubpath()
    return p


def _dressed_reader(reader, key):
    if not key:
        return reader
    from festival_costume import shade_fabric
    # The cuffs have their own reading pose. Keep the lit cream pages, the
    # collar opening and both bare hands out of the festival sleeve dye.
    mask = QImage(reader.size(), QImage.Format_Grayscale8)
    mask.fill(255)
    book = QPainterPath(QPointF(0,1024))
    book.lineTo(35,936)
    book.lineTo(184,775)
    book.cubicTo(321,740,451,724,548,690)
    book.cubicTo(648,655,729,681,769,716)
    book.cubicTo(831,653,934,669,990,680)
    book.cubicTo(1023,729,1105,751,1213,763)
    book.lineTo(1401,809)
    book.lineTo(1508,945)
    book.lineTo(1536,1024)
    book.closeSubpath()
    with QPainter(mask) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(reader.width()/1536, reader.height()/1024)
        p.setBrush(Qt.black)
        p.setPen(QPen(Qt.black,6,Qt.SolidLine,Qt.RoundCap,Qt.RoundJoin))
        p.drawPath(book)
        p.drawPath(_hand("left"))
        p.drawPath(_hand("right"))
        neck = QPainterPath(QPointF(683,45))
        neck.lineTo(854,45)
        neck.lineTo(851,94)
        neck.lineTo(766,178)
        neck.lineTo(685,95)
        neck.closeSubpath()
        p.drawPath(neck)
    return shade_fabric(reader,key,mask)


@lru_cache(maxsize=18)
def _page_drawing(directory, festival, index):
    # One exposure contains the bent sleeve, its connected hand and the paper it
    # actually holds. Close the archive after loading so the installation can move.
    with ZipFile(directory / "page-turn.zip") as drawings:
        image = QImage.fromData(drawings.read(f"{index:02d}.webp"), "WEBP").convertToFormat(_FORMAT)
        if image.isNull():
            raise ValueError(f"Invalid focus page drawing {index}")
        if festival:
            from festival_costume import shade_fabric
            mask = QImage.fromData(drawings.read(f"cloth-{index:02d}.png"), "PNG")
            if mask.size() != image.size():
                raise ValueError(f"Invalid focus garment mask {index}")
            image = shade_fabric(image, festival, mask)
    return image


@lru_cache(maxsize=24)
def _custom_page_turn_overlay(directory: Path, index: int) -> QImage | None:
    """为自定义皮肤阅读前景（如明制冬装 reader_winter.webp）构建局部羽化翻页层。

    严格以 ``cloth-{index:02d}.png`` 反选剔除全部春装领口、腰花与衣袖，再按内页多边形与
    顶部柔和羽化带（v ∈ [0.590..0.665]）裁剪，仅保留下方摊开书页与翻页弧面，彻底根治翻页闪回春装穿帮。
    """
    if index <= 0 or index >= 46:
        return None
    zip_path = Path(directory) / "page-turn.zip"
    if not zip_path.is_file():
        return None
    with ZipFile(zip_path) as drawings:
        cel = QImage.fromData(drawings.read(f"{index:02d}.webp"), "WEBP").convertToFormat(_FORMAT)
        cloth_mask = QImage.fromData(drawings.read(f"cloth-{index:02d}.png"), "PNG").convertToFormat(
            QImage.Format_Grayscale8
        )
    if cel.isNull() or cloth_mask.isNull() or cloth_mask.size() != cel.size():
        return None

    cw, ch = cel.width(), cel.height()
    cb = bytes(cloth_mask.constBits())
    cbpl = cloth_mask.bytesPerLine()

    # 1) 仅保留非春装衣物（cloth == 0）的下半区域，从数学上杜绝春装领口/腰花/袖口泄漏
    mask_buf = bytearray(cw * ch * 4)
    y_start = int(ch * 0.50)
    for y in range(y_start, ch):
        row = y * cbpl
        drow = y * cw * 4
        for x in range(cw):
            a = 255 - cb[row + x]
            if a > 0:
                off = drow + x * 4
                mask_buf[off] = a
                mask_buf[off + 1] = a
                mask_buf[off + 2] = a
                mask_buf[off + 3] = a
    mask_img = QImage(mask_buf, cw, ch, cw * 4, _FORMAT).copy()

    # 2) 内页轮廓多边形（完整保留冬装冰蓝书封、书签与左手）+ 顶部 ~25px 柔和羽化带
    poly_img = QImage(cw, ch, _FORMAT)
    poly_img.fill(Qt.transparent)
    with QPainter(poly_img) as pp:
        pp.setRenderHint(QPainter.Antialiasing, True)
        poly = QPainterPath(QPointF(cw * 0.25, ch * 0.50))
        poly.lineTo(cw * 0.89, ch * 0.50)
        poly.lineTo(cw * 0.945, ch * 0.885)
        poly.quadTo(cw * 0.72, ch * 0.882, cw * 0.50, ch * 0.910)
        poly.quadTo(cw * 0.28, ch * 0.882, cw * 0.055, ch * 0.885)
        poly.lineTo(cw * 0.14, ch * 0.78)
        poly.lineTo(cw * 0.25, ch * 0.72)
        poly.closeSubpath()
        pp.setPen(Qt.NoPen)
        pp.setBrush(QColor(255, 255, 255, 255))
        pp.drawPath(poly)

    with QPainter(mask_img) as mp:
        mp.setRenderHint(QPainter.Antialiasing, True)
        mp.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        mp.drawImage(0, 0, poly_img)
        vg = QLinearGradient(0.0, ch * 0.590, 0.0, ch * 0.665)
        vg.setColorAt(0.0, QColor(255, 255, 255, 0))
        vg.setColorAt(0.55, QColor(255, 255, 255, 165))
        vg.setColorAt(1.0, QColor(255, 255, 255, 255))
        mp.fillRect(QRectF(0.0, 0.0, float(cw), float(ch)), vg)

    soft_mask = mask_img.scaled(
        max(8, cw // 2), max(8, ch // 2), Qt.IgnoreAspectRatio, Qt.SmoothTransformation
    ).scaled(cw, ch, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)

    overlay = cel.copy()
    with QPainter(overlay) as op:
        op.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        op.drawImage(0, 0, soft_mask)
    return overlay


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


_EMOTION_CHANNEL_FIELDS = (
    ("blush", "emotion_blush", 0.0, 1.0),
    ("smile", "emotion_smile", 0.0, 1.0),
    ("brow", "emotion_brow", -1.0, 1.0),
    ("eye_soft", "emotion_eye_soft", 0.0, 1.0),
    ("pout", "emotion_pout", 0.0, 1.0),
    ("surprise", "emotion_surprise", 0.0, 1.0),
)


def _normalize_emotion_channels(emotion_channels) -> dict[str, float] | None:
    """规范化 6 通道 AI 微表情字典（兼容短键名如 'blush' 与完整字段名如 'emotion_blush'）。"""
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


def _focus_face_guard_rect(pose: Pose) -> QRectF:
    """根据当前专注姿态的点头/翻页低头/休息抬头偏移动态微调归一化面部保护框。"""
    head_x = float(pose.head_x or 0.0)
    head_y = float(pose.head_y or 0.0)
    dx_norm = head_x / 300.0
    dy_norm = (head_y * 512.0 / 300.0) / 526.0
    gx = max(0.05, min(0.55, 0.30 + dx_norm))
    gy = max(0.04, min(0.55, 0.16 + dy_norm))
    return QRectF(gx, gy, 0.40, 0.34)


def _reading(t, resting, *, companion_cue=None, mouth_width=None, emotion_channels=None):
    phase = (t-FIRST_TURN) % PAGE_PERIOD
    turning = (not resting and phase < PAGE_SECONDS)
    page = _smooth(phase/PAGE_SECONDS) if turning else 0.
    cue = _normalize_companion_cue(companion_cue, resting)
    if cue is not None and cue[0] == "page_turn":
        page = max(page, _smooth(cue[1]))
    # Follow a line and return to its start quickly enough to feel like a saccade.
    line = (t/2.85) % 1.
    eye = -.41 + .83*(_smooth(line/.84) if line < .84 else 1.-_smooth((line-.84)/.16))
    glance = math.sin(math.pi*page)
    blink = max(0., 1.-abs((t+.7) % 4.36-.16)/.155)
    mw = _normalize_mouth_width(mouth_width)
    emo = _normalize_emotion_channels(emotion_channels)
    extra: dict[str, float] = {}
    if mw is not None:
        extra["mouth_width"] = mw
    if emo:
        extra.update(emo)
    if resting:
        return Pose(time=t, head_y=-1.5+.65*math.sin(t*.68), head_angle=-3.3+1.4*math.sin(t*.61),
                    gaze_x=.24*math.sin(t*.51), gaze_y=-.32, blink=_smooth(blink),
                    touch_smile=.53, look_yaw=.10*math.sin(t*.55), **extra), 0.
    head_y = 5.2+.65*math.sin(t*.78)-1.2*glance
    head_angle = 2.5*eye+1.35*glance
    touch_smile = .08
    if cue is not None and cue[0] == "nod":
        s = math.sin(math.pi * cue[1])
        head_y += 2.2 * s
        head_angle += 2.6 * s
        touch_smile = max(touch_smile, 0.34 * s)
    return Pose(time=t, head_y=head_y,
                head_x=1.1*eye, head_angle=head_angle,
                gaze_x=1.32*eye+.17*glance, gaze_y=2.15-.28*glance,
                blink=max(.22+.025*math.sin(t*.82),_smooth(blink)), touch_smile=touch_smile,
                look_yaw=.095*eye, look_eyes=.32*eye, **extra), page


def _pool(p, center, width, height, tint):
    p.save()
    p.translate(center)
    p.scale(width, height)
    light = QRadialGradient(QPointF(0,0), 1.)
    light.setColorAt(0,tint)
    light.setColorAt(.48, QColor(tint.red(), tint.green(), tint.blue(), round(tint.alpha()*.42)))
    light.setColorAt(1, QColor(tint.red(), tint.green(), tint.blue(), 0))
    p.setPen(Qt.NoPen)
    p.setBrush(light)
    p.drawEllipse(QRectF(-1,-1,2,2))
    p.restore()


class FocusPerformance:
    def __init__(self, assets_dir, puppet=None):
        root = Path(assets_dir)
        self.puppet = puppet if puppet is not None else PuppetRenderer(root)
        directory = root / "focus-study"
        self.desk = _texture(directory, "desk")
        self.chair = _texture(directory, "chair")
        self.directory = directory
        self.festival = getattr(self.puppet, "festival_key", "")
        self._default_reader = _dressed_reader(_texture(directory, "reader"), self.festival)
        self._custom_reader_key = None
        self._custom_reader_img = None
        self.reader = self._resolve_reader_image()
        # A single crop of the seated skirt keeps the painted lap behind the
        # table. Both shoes can still swing independently underneath the hem.
        seat = render_edge(self.puppet, 512, Pose(), 2., "sit", 2.0)
        self.lap = seat.copy(140*2, 353*2, 235*2, 53*2)
        self._last_render_key = None
        self._last_render_vec = None
        self._last_image = QImage()
        self._rim_buffers = {}
        self._work_buffers: dict[tuple, QImage] = {}

    def _custom_reader_image(self) -> QImage | None:
        custom = getattr(self.puppet, "reader_image", None)
        return custom if isinstance(custom, QImage) and not custom.isNull() else None

    def _resolve_reader_image(self) -> QImage:
        """优先读取皮肤专供 ``puppet.reader_image``（如明制冬装琵琶袖），否则回退默认 reader.webp。"""
        custom = self._custom_reader_image()
        if custom is not None:
            ck = int(custom.cacheKey())
            if self._custom_reader_key != ck or self._custom_reader_img is None:
                self._custom_reader_img = (
                    custom if custom.format() == _FORMAT else custom.convertToFormat(_FORMAT)
                )
                self._custom_reader_key = ck
            return self._custom_reader_img
        return self._default_reader

    def _head_accessory_image(self) -> QImage | None:
        parts = self.puppet.parts
        if not isinstance(parts, dict):
            return None
        acc = parts.get("head_accessory")
        if isinstance(acc, QImage) and not acc.isNull():
            return acc
        return None

    def _puppet_head_handles_accessory(self) -> bool:
        """检测 puppet._head 是否已原生叠绘 head_accessory，避免双层重绘导致毛球边缘叠暗。"""
        head_fn = self.puppet._head
        code = getattr(head_fn, "__code__", None)
        if code is None:
            func = getattr(head_fn, "__func__", None)
            code = getattr(func, "__code__", None)
        consts = code.co_consts if code is not None else ()
        return "head_accessory" in consts

    def _paint_head_accessory(self, p: QPainter, pose: Pose) -> None:
        """沿与 PuppetRenderer._head 一致的头部变换精准叠绘皮肤头饰（如冬装绒球+银铃兰）。"""
        acc = self._head_accessory_image()
        if acc is None or self._puppet_head_handles_accessory():
            return
        boxes = self.puppet._boxes
        if isinstance(boxes, dict) and "head_accessory" in boxes:
            box = self.puppet.box("head_accessory")
        else:
            box = self.puppet.box("head_open")
        p.save()
        try:
            p.setWorldTransform(self.puppet._head_transform(pose), True)
            yaw = float(pose.look_yaw or 0.0)
            if abs(yaw) > 0.002:
                def mapping(u, v):
                    x = u + self.puppet._look_offset(u, v, yaw)
                    return box.x() + x * box.width(), box.y() + v * box.height()
                p.setRenderHint(QPainter.Antialiasing, False)
                self.puppet._warp(p, acc, mapping, columns=8, rows=6)
            else:
                p.setRenderHint(QPainter.SmoothPixmapTransform, True)
                p.drawImage(box, acc)
        finally:
            p.restore()

    def _borrow_work_image(self, name: str, qsize, density: float) -> QImage:
        """按 (name, width, height) 复用离屏工作画布，减少专注模式每帧 QImage 堆分配。"""
        key = (name, int(qsize.width()), int(qsize.height()))
        img = self._work_buffers.get(key)
        if img is None:
            if len(self._work_buffers) >= 6:
                self._work_buffers.clear()
            img = QImage(qsize, _FORMAT)
            self._work_buffers[key] = img
        img.setDevicePixelRatio(density)
        img.fill(Qt.transparent)
        return img

    def clear_buffers(self):
        """显式释放专注书桌静息同构帧缓存、摆件透明层缓存、离屏工作缓冲与轮廓光工作缓冲。"""
        self._last_render_key = None
        self._last_render_vec = None
        self._last_image = QImage()
        self._custom_reader_key = None
        self._custom_reader_img = None
        self._rim_buffers.clear()
        self._work_buffers.clear()
        props_mod = sys.modules.get("miku_render.focus_desk_props")
        clear_props = getattr(props_mod, "clear_cache", None) if props_mod is not None else None
        if callable(clear_props):
            clear_props()

    def _table(self, p):
        # Map the back edge, front lip and feet separately. The flat paper now
        # has the same vanishing line as the painted hands and open book.
        source, target = (0., 249/724, 421/724, 1.), (265., 328., 398., 487.)
        for i in range(3):
            top, bottom = source[i]*self.desk.height(), source[i+1]*self.desk.height()
            p.drawImage(QRectF(9,target[i],494,target[i+1]-target[i]+.12),
                        self.desk,QRectF(0,top,self.desk.width(),bottom-top+.12))

    def _has_custom_reader_image(self) -> bool:
        return self._custom_reader_image() is not None

    def _book_and_arms(self, p, page):
        index = round(64 * page)
        if self._has_custom_reader_image():
            # 明制冬装等自定义阅读前景：始终保持上衣、领口与双袖 100% 纹丝不动，
            # 翻页期间仅叠加剔除衣物后的羽化书页弧面层，彻底杜绝闪回春装穿帮。
            p.drawImage(_READER, self._resolve_reader_image())
            if 0 < index < 46:
                overlay = _custom_page_turn_overlay(self.directory, index)
                if overlay is not None:
                    fade_start = 1.0 if index >= 5 else index / 5.0
                    fade_end = 1.0 if index <= 40 else max(0.0, (46 - index) / 6.0)
                    op = fade_start * fade_end
                    if op > 0.01:
                        p.save()
                        p.setOpacity(op)
                        p.drawImage(_READER, overlay)
                        p.restore()
            return
        image = self._default_reader if index in (0, 64) else _page_drawing(self.directory, self.festival, index)
        p.drawImage(_READER, image)

    @staticmethod
    def _paint_book_lamp_shadow(p: QPainter) -> None:
        """开灯时在摊开书本右侧及右底边接触处补绘极轻柔向右暖棕书影，严守桌面木面内。"""
        p.save()
        p.setClipRect(QRectF(124.0, 354.0, 286.0, 32.0))
        _pool(p, QPointF(384.0, 376.5), 24.0, 5.2, QColor(78, 48, 24, 52))
        _pool(p, QPointF(268.0, 380.0), 132.0, 4.2, QColor(76, 48, 24, 34))
        p.restore()

    @staticmethod
    def _paint_book_sleeve_lamp_rim(p: QPainter) -> None:
        """开灯时以 SourceAtop 统一左侧朝灯衣袖暖边缘高光与远端右侧衣袖微弱暖褐收暗。"""
        p.save()
        p.setCompositionMode(QPainter.CompositionMode_SourceAtop)
        _pool(p, QPointF(164.0, 326.0), 60.0, 42.0, QColor(255, 224, 148, 44))
        _pool(p, QPointF(192.0, 274.0), 44.0, 34.0, QColor(255, 220, 142, 30))
        _pool(p, QPointF(378.0, 328.0), 46.0, 36.0, QColor(68, 44, 28, 24))
        p.restore()

    def render(
        self,
        size,
        elapsed,
        dpr=1.,
        *,
        lamp_on=False,
        on_break=False,
        quant_px: float = 0.0,
        speaking: bool = False,
        mouth_open: float | None = None,
        mouth_width: float | None = None,
        emotion_channels: dict | None = None,
        companion_cue=None,
        lighting_profile=None,
        desk_tier: int = 0,
        music_active: bool = False,
        season: str = "",
        hidden_props=None,
    ):
        t = max(0., float(elapsed))
        size, dpr = max(64, int(size)), max(1., min(4., float(dpr)))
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
        eff_profile = lighting_profile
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
        pose, page = _reading(
            t,
            on_break,
            companion_cue=norm_cue,
            mouth_width=norm_mw,
            emotion_channels=norm_emo,
        )
        if audio_mouth is not None:
            pose = replace(pose, mouth_open=audio_mouth, mouth_from_audio=True)
        qpx = float(quant_px) if quant_px else 0.0
        cache_key = None
        cache_vec = None
        if qpx > 0.0:
            page_idx = round(64 * page)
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
            custom_reader = self._custom_reader_image()
            reader_ck = int(custom_reader.cacheKey()) if custom_reader is not None else 0
            head_acc = self._head_accessory_image()
            head_acc_ck = int(head_acc.cacheKey()) if head_acc is not None else 0
            show_tea = norm_tier >= 1 and "tea_cup" not in norm_hidden
            show_vinyl = norm_tier >= 4 and norm_music and "vinyl_player" not in norm_hidden
            succ_season = norm_season if (norm_tier >= 3 and "succulent" not in norm_hidden) else ""
            cache_key = (
                size,
                round(dpr, 3),
                bool(lamp_on),
                bool(on_break),
                is_speaking,
                speak_slot,
                mouth_slot,
                mw_slot,
                emo_slot,
                cue_slot,
                self.festival,
                reader_ck,
                head_acc_ck,
                page_idx,
                blink_cel,
                light_key,
                norm_tier,
                norm_hidden,
                succ_season,
                show_vinyl,
            )
            freq = 1.2 if on_break else 0.67
            tea_dx = math.sin(t * 1.35) * 2.2 if show_tea else 0.0
            tea_dy = math.cos(t * 1.35) * 2.2 if show_tea else 0.0
            vinyl_dx = math.sin(t * 2.4) * 3.8 if show_vinyl else 0.0
            vinyl_dy = math.cos(t * 2.4) * 3.8 if show_vinyl else 0.0
            cache_vec = (
                pose.head_x * 1.71,
                pose.head_y * 1.71,
                pose.head_angle * 3.84,
                pose.gaze_x * 2.4,
                pose.gaze_y * 1.45,
                pose.look_yaw * 23.4,
                pose.look_eyes * 4.8,
                0.14 * math.sin(t * freq - 1.0) * 18.0,
                0.14 * math.sin(t * freq + 1.0) * 18.0,
                math.sin(t * 0.95) * 1.8,
                math.cos(t * 0.95) * 1.8,
                math.sin(t * 0.7) * 0.8,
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
                drift = max(abs(a - b) * scale for a, b in zip(cache_vec, self._last_render_vec))
                eff_qpx = min(qpx, 0.25) if (is_speaking or audio_mouth is not None) else qpx
                if drift < eff_qpx:
                    return self._last_image
        density = max(dpr, min(2., 512/size))
        image = QImage(round(size*density), round((size+14)*density), _FORMAT)
        image.setDevicePixelRatio(density)
        image.fill(Qt.transparent)
        use_rim = (
            eff_profile is not None
            and eff_profile.enabled
            and float(eff_profile.rim_opacity or 0.0) > 0.005
        )

        def _paint_foreground(target_img: QImage, tp: QPainter) -> None:
            tp.drawImage(QRectF(174, 226, 164, 240), self.chair)
            for side, sign in (("left", -1), ("right", 1)):
                swing = .14*math.sin(t*(1.2 if on_break else .67)+sign)
                _sitting_leg(self.puppet, tp, side, sign, swing, 1.)
            tp.drawImage(QRectF(140, 348, 235, 53), self.lap)
            tp.save()
            tp.translate(0, 90)
            tp.scale(1., .86)
            tp.translate(0, -90)
            for side, sign in (("left", -1), ("right", 1)):
                angles = tuple(.44*math.sin(t*.95-.37*j+sign) for j in range(4))
                self.puppet._hair(tp, side+"_hair", angles, pose)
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
            if lamp_on:
                self._paint_book_lamp_shadow(tp)
            self._book_and_arms(tp, page)
            if lamp_on:
                self._paint_book_sleeve_lamp_rim(tp)
            tp.save()
            if not on_break:
                # Pivot close to the collar: a reading nod foreshortens the
                # portrait slightly while keeping the chin joined to the neck.
                tp.translate(0, 217)
                tp.scale(1., .953+.004*math.sin(t*.7))
                tp.translate(0, -217)
            self.puppet.draw_neck_collar_ao(tp, pose)
            self.puppet._head(tp, pose, is_speaking)
            self._paint_head_accessory(tp, pose)
            tp.restore()
            if lamp_on:
                tp.setCompositionMode(QPainter.CompositionMode_SourceAtop)
                # 温和斜向夜色过渡：左下台灯侧近乎通透，右上远端轻染微冷夜蓝，避免压灰脸部与浅色发丝
                dusk = QLinearGradient(28, 336, 476, 148)
                dusk.setColorAt(0.0, QColor(82, 62, 58, 12))
                dusk.setColorAt(0.55, QColor(56, 54, 78, 25))
                dusk.setColorAt(1.0, QColor(44, 52, 84, 52))
                tp.fillRect(QRectF(0, 0, 512, 512), dusk)
                # 柔和暖琥珀台灯光池覆盖书本、桌面与脸颊下部，保留立体明暗层次
                _pool(tp, QPointF(156, 344), 192, 92, QColor(255, 198, 98, 124))
                _pool(tp, QPointF(214, 224), 112, 102, QColor(255, 222, 156, 62))
                _pool(tp, QPointF(72, 306), 34, 31, QColor(255, 246, 184, 236))

                # 暖金高光层严格按当前不透明轮廓裁剪后再 Screen 叠加，提亮书页、灯罩与脸颊受光面且零背景渗漏
                glow = self._borrow_work_image("glow", target_img.size(), density)
                with QPainter(glow) as gp:
                    gp.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                    gp.save()
                    gp.translate(0, 5)
                    gp.scale(size/512, size/512)
                    _pool(gp, QPointF(192, 342), 165, 72, QColor(255, 214, 134, 52))
                    _pool(gp, QPointF(224, 208), 96, 86, QColor(255, 224, 166, 38))
                    _pool(gp, QPointF(74, 308), 52, 42, QColor(255, 238, 172, 58))
                    gp.restore()
                    gp.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                    gp.drawImage(0, 0, target_img)
                tp.save()
                tp.resetTransform()
                tp.setCompositionMode(QPainter.CompositionMode_Screen)
                tp.drawImage(0, 0, glow)
                tp.restore()

        with QPainter(image) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.translate(0, 5)
            p.scale(size/512, size/512)
            # 书桌与椅脚柔和接地投影（两侧桌腿处局部加固接触 AO，告别悬空感）
            draw_contact_shadow(
                p, 256.0, 474.0, 206.0, 21.0,
                opacity=0.95, warm_tint=lamp_on, lighting_profile=eff_profile, max_bottom_y=505.0,
            )
            draw_contact_shadow(
                p, 38.5, 480.0, 26.0, 8.5,
                opacity=0.85, warm_tint=lamp_on, lighting_profile=eff_profile, max_bottom_y=505.0,
            )
            draw_contact_shadow(
                p, 472.5, 480.0, 26.0, 8.5,
                opacity=0.85, warm_tint=lamp_on, lighting_profile=eff_profile, max_bottom_y=505.0,
            )
            if not use_rim:
                _paint_foreground(image, p)
            else:
                fg = self._borrow_work_image("fg", image.size(), density)
                with QPainter(fg) as fp:
                    fp.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                    fp.translate(0, 5)
                    fp.scale(size/512, size/512)
                    _paint_foreground(fg, fp)
                fg_lit = apply_directional_rim_light(
                    fg,
                    eff_profile,
                    face_guard_rect=_focus_face_guard_rect(pose),
                    work_buffers=self._rim_buffers,
                )
                p.save()
                p.resetTransform()
                p.drawImage(QPointF(0.0, 0.0), fg_lit)
                p.restore()
            if lamp_on:
                p.setCompositionMode(QPainter.CompositionMode_SourceOver)
                _pool(p, QPointF(69, 311), 74, 53, QColor(255, 208, 114, 140))
                _pool(p, QPointF(69, 316), 15, 9, QColor(255, 248, 194, 222))
        if density != dpr:
            image = image.scaled(round(size*dpr), round((size+14)*dpr), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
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

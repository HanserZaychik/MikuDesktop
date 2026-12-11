"""Layered 2D puppet renderer: continuous deformation, eyelids and hair physics.

The artwork is a real split-layer PNG. This is a local Qt puppet renderer, not
a proprietary Cubism .moc3 model. All geometry is authored in a 512px canvas.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import math
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF, QRadialGradient, QTransform

from idle_choreography import Scene
from idle_props import paint as paint_idle_prop
from miku_render.render_common import body_pivot_y, resolve_image_path as _resolve_image_path
import painted_idle
from render_effects import apply_directional_rim_light, draw_contact_shadow

if TYPE_CHECKING:
    from typing import Any
    from motion import Pose
    from render_effects import DaylightProfile


def pose_visual_signature(size, pose: Pose, dpr=1.0, *, speaking=False, offset_x=0.0, quant_px=0.45):
    """按物理像素尺度量化连续微动通道并保留离散/表情状态，生成亚像素感知视觉指纹。"""
    size = max(64, int(size))
    dpr = max(1.0, min(4.0, float(dpr)))
    scale = (size / 512.0) * dpr
    q = max(1e-6, float(quant_px))
    inv_q = scale / q

    def qv(val, canvas_px):
        return round(float(val or 0.0) * canvas_px * inv_q)

    def q_expr(val):
        v = float(val or 0.0)
        if abs(v) <= 0.001:
            return 0
        q_int = round(v * 100.0)
        if q_int == 0:
            return 1 if v > 0.0 else -1
        return q_int

    blink = max(0.0, min(1.0, float(pose.blink or 0.0)))
    blink_cel = 0 if blink <= 0.001 else (35 if blink >= 0.999 else round(blink * 35.0))
    hl = pose.hair_left
    hr = pose.hair_right
    walk_mix = float(pose.walk_mix or 0.0)

    fufu_show = float(pose.fufu_show or 0.0)
    fufu_grip = float(pose.fufu_grip or 0.0)
    fufu_support = pose.fufu_support
    fufu_lift = float(pose.fufu_lift or 0.0)
    fufu_sig = None
    if fufu_show > 0.0 or fufu_grip > 0.0 or (fufu_support or 0.0) > 0.0 or fufu_lift > 0.0:
        fufu_sig = (
            round(fufu_show * 200.0),
            round(fufu_lift * 200.0),
            round(fufu_grip * 200.0),
            None if fufu_support is None else round(float(fufu_support) * 200.0),
            None if pose.fufu_settle is None else round(float(pose.fufu_settle) * 200.0),
            round(float(pose.fufu_nuzzle or 0.0) * 200.0),
            round(float(pose.fufu_press or 0.0) * 200.0),
            round(float(pose.fufu_ear_l or 0.0) * 20.0),
            round(float(pose.fufu_ear_r or 0.0) * 20.0),
        )

    idle_scene = int(pose.idle_scene or 0)
    idle_vis = float(pose.idle_visibility or 0.0)
    idle_sig = (
        (
            idle_scene,
            round(float(pose.idle_elapsed or 0.0) * 24.0),
            round(idle_vis * 200.0),
            round(float(pose.idle_release or 0.0) * 200.0),
        )
        if idle_scene != 0 and idle_vis > 0.001
        else 0
    )

    mouth_from_audio = bool(pose.mouth_from_audio)
    raw_mw = pose.mouth_width
    mouth_width_q = round((1.0 if raw_mw is None else max(0.76, min(1.18, float(raw_mw)))) * 50.0)

    return (
        size,
        round(dpr, 3),
        bool(speaking),
        mouth_from_audio,
        round(float(pose.time or 0.0) * 30.0) if (speaking and not mouth_from_audio) else 0,
        round(max(-1.0, min(1.0, float(offset_x))) * dpr / q),
        qv(pose.breath, 1.55),
        qv(pose.bob, 1.71),
        qv(pose.body_angle, 6.63),
        qv(pose.head_angle, 3.84),
        qv(pose.head_x, 1.71),
        qv(pose.head_y, 1.71),
        qv(pose.gaze_x, 2.4),
        qv(pose.gaze_y, 1.45),
        qv(pose.look_eyes, 4.8),
        qv(pose.look_yaw, 23.4),
        blink_cel,
        qv(hl[0], 3.5), qv(hl[1], 2.5), qv(hl[2], 1.8), qv(hl[3], 1.2),
        qv(hr[0], 3.5), qv(hr[1], 2.5), qv(hr[2], 1.8), qv(hr[3], 1.2),
        qv(pose.sleeve_left, 0.62),
        qv(pose.sleeve_right, 0.62),
        qv(pose.turn, 16.0),
        qv(walk_mix, 20.0),
        qv(pose.walk_phase, 30.0) if walk_mix > 0.001 else 0,
        qv(pose.left_foot_x, 1.71),
        qv(pose.left_foot_y, 1.71),
        qv(pose.left_foot_angle, 0.8),
        qv(pose.right_foot_x, 1.71),
        qv(pose.right_foot_y, 1.71),
        qv(pose.right_foot_angle, 0.8),
        qv(pose.gesture_l, 3.0),
        qv(pose.gesture_r, 3.0),
        qv(pose.wrist_l, 1.8),
        qv(pose.wrist_r, 1.8),
        qv(pose.cloth_l, 1.5),
        qv(pose.cloth_r, 1.5),
        qv(pose.carry_mix, 20.0),
        qv(pose.skirt_raise, 32.0),
        qv(pose.skirt_sweep, 32.0),
        q_expr(pose.mouth_open),
        mouth_width_q,
        q_expr(pose.action_mix),
        q_expr(pose.touch_smile),
        q_expr(pose.surprise),
        q_expr(pose.irritation),
        q_expr(pose.huff),
        q_expr(pose.cuddle),
        q_expr(pose.sung_vowel_width),
        q_expr(pose.tasting),
        q_expr(pose.gift_bite),
        q_expr(pose.emotion_blush),
        q_expr(pose.emotion_smile),
        q_expr(pose.emotion_brow),
        q_expr(pose.emotion_eye_soft),
        q_expr(pose.emotion_pout),
        q_expr(pose.emotion_surprise),
        bool(pose.cuddle_eyes),
        bool(pose.fufu_preparing),
        fufu_sig,
        idle_sig,
    )


class PuppetRenderer:
    festival_key: str = ""
    skin_variant_key: str = ""
    _last_render_sig: tuple[Any, ...] | None = None
    _active_lighting_profile: DaylightProfile | None = None
    _scratch_pool: dict[Any, Any] | None = None
    _rim_buffers: dict[Any, Any] | None = None
    _body_mips: dict[Any, Any] | None = None
    _body_mid_mips: dict[Any, Any] | None = None
    _emotion_eye_skin_cache: tuple[tuple[int, int, int], tuple[int, int, int]] | None = None
    _hug_preparation: Any = None

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.config = json.loads((self.directory / "rig.json").read_text("utf-8"))
        atlas = QImage(str(_resolve_image_path(self.directory / self.config["image"])))
        if atlas.isNull():
            raise ValueError("Miku layered artwork is missing")
        self.parts = {}
        for name, spec in self.config["parts"].items():
            source = QImage(str(_resolve_image_path(self.directory / spec["image"]))) if "image" in spec else atlas
            self.parts[name] = source.copy(*spec["source"]).convertToFormat(QImage.Format_ARGB32_Premultiplied)
        self._boxes = {name: QRectF(*spec["target"]) for name, spec in self.config["parts"].items()}
        self._meshes = {}
        self._body_geometry = {}
        self._body_mips = {}
        self._scratch_pool = {}
        self._rim_buffers = {}
        self._active_lighting_profile = None
        self._fufu_art = None
        self._head_key = None
        self._head_matrix = QTransform()
        head = self.parts["head_open"]
        # The same full eye artwork used for the slow bedtime blink includes
        # the entire open lash and its fringe overlap, down to the cheek.
        atlas = QImage(str(_resolve_image_path(self.directory / "sleep-eyelids.png"))).convertToFormat(QImage.Format_ARGB32_Premultiplied)
        if atlas.size().toTuple() != (1140, 462):
            raise ValueError("Missing registered eyelid artwork")
        self.eyes = []
        for x, y, w, h in ((108, 223, 71, 69), (228, 222, 65, 68)):
            bounds = x/head.width(), y/head.height(), w/head.width(), h/head.height()
            cels = tuple(atlas.copy(x-105+190*(step%6), y-218+77*(step//6), w, h) for step in range(36))
            self.eyes.append((bounds, cels[0], cels))
        mouth = self.config.get("mouth", [.50, .78, .18, .15])
        mx, my = round((mouth[0]-mouth[2]/2)*head.width()), round((mouth[1]-mouth[3]/2)*head.height())
        mw, mh = round(mouth[2]*head.width()), round(mouth[3]*head.height())
        self.mouth_bounds = (mx/head.width(), my/head.height(), mw/head.width(), mh/head.height())
        self.mouth_open = self.parts["head_talk"].copy(mx, my, mw, mh)
        self.mouth_neutral = head.copy(mx, my, mw, mh)
        self.cheek_top = round(.735*head.height()) / head.height()
        # 二阶表情纹理（气鼓鼓、摸头、抱抱、说话遮罩等）首帧无需构建，全部惰性按需生成并支持后台预热
        self._sulky_eyes_cache = None
        self._cuddle_skin_cache = None
        self._pickup_lid_cache = None
        self._pickup_ink_cache = None
        self._brow_skin_cache = None
        self._mouth_skin_cache = None
        self._touch_mouths_cache = None
        self._cuddle_mouth_cache = None
        self._pout_base_cache = None
        self._pout_cheeks_cache = None
        self._cheek_glow_cache = None
        self._pout_lip_skin_cache = None
        self._emotion_eye_skin_cache = None
        self.last_image = QImage()
        self._last_render_sig = None

    @property
    def sulky_eyes(self):
        if self._sulky_eyes_cache is None:
            self._sulky_eyes_cache = self._sulky_eyes(self.parts["head_open"], self.parts["head_closed"])
        return self._sulky_eyes_cache

    @sulky_eyes.setter
    def sulky_eyes(self, value):
        self._sulky_eyes_cache = value

    @property
    def cuddle_skin(self):
        if self._cuddle_skin_cache is None:
            head = self.parts["head_open"]
            self._cuddle_skin_cache = [
                self._cuddle_skin(head, eye, mirror)
                for eye, mirror in zip(self.sulky_eyes, (False, True))
            ]
        return self._cuddle_skin_cache

    @cuddle_skin.setter
    def cuddle_skin(self, value):
        self._cuddle_skin_cache = value

    def _ensure_pickup_lid(self):
        if self._pickup_lid_cache is None or self._pickup_ink_cache is None:
            lid, ink = self._pickup_lid()
            if self._pickup_lid_cache is None:
                self._pickup_lid_cache = lid
            if self._pickup_ink_cache is None:
                self._pickup_ink_cache = ink

    @property
    def pickup_lid(self):
        self._ensure_pickup_lid()
        return self._pickup_lid_cache

    @pickup_lid.setter
    def pickup_lid(self, value):
        self._pickup_lid_cache = value

    @property
    def pickup_ink(self):
        self._ensure_pickup_lid()
        return self._pickup_ink_cache

    @pickup_ink.setter
    def pickup_ink(self, value):
        self._pickup_ink_cache = value

    @property
    def brow_skin(self):
        if self._brow_skin_cache is None:
            # Only exposed skin receives the knitted brow. Her fringe stays in
            # front of it, exactly as it does in the original illustration.
            head = self.parts["head_open"]
            path = QPainterPath()
            for py in range(202, 244):
                start = None
                for px in range(118, 291):
                    c = head.pixelColor(px, py)
                    skin = px < 290 and c.red() > c.blue()+11 and c.red() > c.green()+9
                    if skin and start is None:
                        start = px
                    elif not skin and start is not None:
                        path.addRect(start, py, px-start, 1)
                        start = None
            self._brow_skin_cache = path
        return self._brow_skin_cache

    @brow_skin.setter
    def brow_skin(self, value):
        self._brow_skin_cache = value

    @property
    def mouth_skin(self):
        if self._mouth_skin_cache is None:
            # An opaque skin underlay removes the original smile before opening the
            # mouth. It is sampled from the same local cheek artwork, never a flat box.
            mw, mh = self.mouth_neutral.width(), self.mouth_neutral.height()
            skin = QImage(mw, mh, QImage.Format_ARGB32_Premultiplied)
            for px in range(mw):
                top = self.mouth_neutral.pixelColor(px, min(5, mh-1))
                bottom = self.mouth_neutral.pixelColor(px, max(0, mh-6))
                for py in range(mh):
                    mix = py/max(1, mh-1)
                    skin.setPixelColor(px, py, QColor(*(round(a+(b-a)*mix) for a, b in zip(top.getRgb(), bottom.getRgb()))))
            self._mouth_skin_cache = skin
        return self._mouth_skin_cache

    @mouth_skin.setter
    def mouth_skin(self, value):
        self._mouth_skin_cache = value

    @property
    def touch_mouths(self):
        if self._touch_mouths_cache is None:
            self._touch_mouths_cache = self._touch_mouths()
        return self._touch_mouths_cache

    @touch_mouths.setter
    def touch_mouths(self, value):
        self._touch_mouths_cache = value

    @property
    def cuddle_mouth(self):
        if self._cuddle_mouth_cache is None:
            self._cuddle_mouth_cache = self._cuddle_mouth()
        return self._cuddle_mouth_cache

    @cuddle_mouth.setter
    def cuddle_mouth(self, value):
        self._cuddle_mouth_cache = value

    def _ensure_pout_cheeks(self):
        if self._pout_base_cache is None or self._pout_cheeks_cache is None:
            # Keep the original face and sidelocks in the same cheek tile. Moving
            # their shared contour lets her cheeks round out under the fringe.
            head = self.parts["head_open"]
            base = head.copy()
            cheeks = []
            erase = QPainter(base)
            erase.setCompositionMode(QPainter.CompositionMode_Clear)
            for u, side in ((.216, -1), (.566, 1)):
                tile = QRect(round(u*head.width()), round(self.cheek_top*head.height()),
                             round(.232*head.width()), round(.122*head.height()))
                cheeks.append((QRectF(tile), head.copy(tile), side))
                # The tile edges are pinned. A narrow overlap keeps subpixel
                # antialiasing from cutting a bright seam across a moving cheek.
                erase.fillRect(tile.adjusted(2, 2, -2, -2), Qt.transparent)
            erase.end()
            if self._pout_base_cache is None:
                self._pout_base_cache = base
            if self._pout_cheeks_cache is None:
                self._pout_cheeks_cache = cheeks

    @property
    def pout_base(self):
        self._ensure_pout_cheeks()
        return self._pout_base_cache

    @pout_base.setter
    def pout_base(self, value):
        self._pout_base_cache = value

    @property
    def pout_cheeks(self):
        self._ensure_pout_cheeks()
        return self._pout_cheeks_cache

    @pout_cheeks.setter
    def pout_cheeks(self, value):
        self._pout_cheeks_cache = value

    @property
    def cheek_glow(self):
        if self._cheek_glow_cache is None:
            glow_img = QImage(64, 36, QImage.Format_ARGB32_Premultiplied)
            glow_img.fill(Qt.transparent)
            glow = QPainter(glow_img)
            glow.scale(64, 36)
            wash = QRadialGradient(QPointF(.5, .5), .5)
            wash.setColorAt(0, QColor(231, 122, 120, 108))
            wash.setColorAt(.55, QColor(242, 149, 138, 65))
            wash.setColorAt(1, QColor(248, 173, 158, 0))
            glow.fillRect(QRectF(0, 0, 1, 1), wash)
            glow.end()
            self._cheek_glow_cache = glow_img
        return self._cheek_glow_cache

    @cheek_glow.setter
    def cheek_glow(self, value):
        self._cheek_glow_cache = value

    @property
    def pout_lip_skin(self):
        if self._pout_lip_skin_cache is None:
            # Inpaint only the original smile line. Sampling the skin immediately
            # above and below keeps the nose shadow and cheek colours intact.
            mw, mh = self.mouth_neutral.width(), self.mouth_neutral.height()
            lip_skin = self.mouth_neutral.copy()
            top_y, bottom_y = round(.44*mh), round(.70*mh)
            for x in range(round(.21*mw), round(.77*mw)):
                upper = self.mouth_neutral.pixelColor(x, top_y).getRgb()
                lower = self.mouth_neutral.pixelColor(x, bottom_y).getRgb()
                for y in range(top_y+1, bottom_y):
                    t = (y-top_y)/(bottom_y-top_y)
                    lip_skin.setPixelColor(x, y, QColor(*(round(a+(b-a)*t) for a, b in zip(upper, lower))))
            self._pout_lip_skin_cache = lip_skin
        return self._pout_lip_skin_cache

    @pout_lip_skin.setter
    def pout_lip_skin(self, value):
        self._pout_lip_skin_cache = value

    def warm_expression_assets(self):
        """在首帧展示后的后台空闲期静默预热全部二阶表情纹理，避免首次生气/抱抱/摸头首帧卡顿。"""
        _ = (
            self.sulky_eyes,
            self.cuddle_skin,
            self.pickup_lid,
            self.pickup_ink,
            self.brow_skin,
            self.mouth_skin,
            self.touch_mouths,
            self.cuddle_mouth,
            self.pout_base,
            self.pout_cheeks,
            self.cheek_glow,
            self.pout_lip_skin,
        )

    def _puffed_head(self, p, box, amount):
        head = self.parts["head_open"]
        p.drawImage(box, self.pout_base)
        sx, sy = box.width()/head.width(), box.height()/head.height()
        for tile, artwork, side in self.pout_cheeks:
            def mapping(u, v):
                # Pin all four edges. The largest movement is beneath the
                # lateral face contour; her chin and eyes stay in place.
                peak = .43 if side < 0 else .38
                rise = v/peak if v < peak else (1-v)/(1-peak)
                bulge = math.sin(math.pi*u)**2 * (.5-.5*math.cos(math.pi*rise))*amount
                stretch = -.190 if side < 0 else .125
                x = tile.x() + tile.width()*(u + stretch*bulge)
                droop = .030 if side < 0 else .015
                y = tile.y() + tile.height()*(v + droop*bulge)
                return box.x()+x*sx, box.y()+y*sy
            # 关闭三角网格变形期间的抗锯齿，消除相邻切片拼接缝，同时不影响后续 cheek_glow 抗锯齿
            p.save()
            p.setRenderHint(QPainter.Antialiasing, False)
            self._warp(p, artwork, mapping, columns=5, rows=6)
            p.restore()
            # Colour follows the expanding pad while the original blush hatching
            # remains visible through this light, watercolour-like wash.
            x, y = mapping(.56 if side < 0 else .42, .21)
            w, h = tile.width()*sx*.60, tile.height()*sy*.53
            p.save()
            p.setOpacity(amount)
            p.drawImage(QRectF(x-w/2, y-h/2, w, h), self.cheek_glow)
            p.restore()

    def _pout_mouth(self, p, rect, amount, opening):
        p.save()
        p.translate(rect.topLeft())
        p.scale(rect.width(), rect.height())
        p.setOpacity(min(1.0, 3.5*amount))
        p.drawImage(QRectF(0, 0, 1, 1), self.pout_lip_skin)
        # When she holds her breath the fuller left cheek pushes the mouth
        # off centre. The lip seal flattens and a crease forms at each end.
        # These are the pinched corners in her own 气鼓鼓 drawing.
        cx, y = .494+.058*amount, .52+.033*amount
        w = .208-.063*amount
        left, right = QPointF(cx-w, y+.034*amount), QPointF(cx+w, y-.043*amount)
        lip = QPainterPath(left)
        curve = .14*(1-amount)
        lip.cubicTo(cx-.60*w, y+curve-.014, cx+.32*w, y+curve-.062*amount,
                    right.x(), right.y())
        if opening > .02:
            lip.cubicTo(cx+.68*w, y+.48*opening,
                        cx-.52*w, y+.54*opening, left.x(), left.y())
            p.setBrush(QColor("#d59592"))
            p.setPen(QPen(QColor("#a06163"), .032, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        else:
            # A tapered far tip and fuller near end read as a lip instead
            # of a uniformly inked dash when the face is seen close up.
            lip.cubicTo(cx+.32*w, y+curve+.007*amount, cx-.60*w, y+curve+.070, left.x(), left.y())
            p.setBrush(QColor("#a06163"))
            p.setPen(Qt.NoPen)
        p.drawPath(lip)
        pinched = amount*(1-.65*opening)
        folds = QPainterPath()
        folds.moveTo(left.x()-.044*pinched, left.y()-.065*pinched)
        folds.quadTo(left.x()+.015*pinched, left.y()-.022*pinched,
                     left.x()+.024*pinched, left.y())
        folds.quadTo(left.x()+.019*pinched, left.y()+.043*pinched,
                     left.x()-.043*pinched, left.y()+.117*pinched)
        p.setPen(QPen(QColor("#bd7a78"), .028, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(folds)
        p.restore()

    def _touch_mouths(self):
        # Paint at texture resolution once. Both shapes inherit the local skin
        # shading, so their opacity can follow the same springs as the eyelids.
        patches = []
        for startled in (False, True):
            patch = self.mouth_skin.copy()
            p = QPainter(patch)
            p.setRenderHint(QPainter.Antialiasing)
            p.scale(patch.width(), patch.height())
            lip = QPen(QColor("#a66465"), .038)
            lip.setCapStyle(Qt.RoundCap)
            p.setPen(lip)
            if startled:
                p.setBrush(QColor("#cf8584"))
                p.drawEllipse(QRectF(.38, .30, .25, .40))
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#eeacaa"))
                p.drawEllipse(QRectF(.435, .53, .13, .11))
            else:
                lip.setWidthF(.032)
                smile = QPainterPath(QPointF(.25, .45))
                smile.cubicTo(.38, .60, .60, .63, .75, .44)
                p.setPen(lip)
                p.drawPath(smile)
            p.end()
            patches.append(patch)
        return tuple(patches)

    def _cuddle_mouth(self):
        patch = self.mouth_skin.copy()
        p = QPainter(patch)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(patch.width()/73, patch.height()/58)
        mouth = QPainterPath(QPointF(21.7, 29.8))
        mouth.cubicTo(27.3, 32.3, 39.0, 32.9, 50.7, 26.9)
        mouth.cubicTo(48.0, 32.6, 43.2, 37.4, 37.1, 37.7)
        mouth.cubicTo(30.2, 38.1, 25.0, 34.4, 21.7, 29.8)
        shades = QLinearGradient(35, 29, 35, 38.5)
        for at, color in ((0, "#b97573"), (.28, "#da8b87"), (.58, "#efaaa3"), (1, "#f7c0b3")):
            shades.setColorAt(at, QColor(color))
        p.fillPath(mouth, shades)
        rim = QPainterPath(QPointF(21.7, 29.8))
        rim.cubicTo(26.3, 31.9, 30.6, 32.0, 34.6, 32.0)
        rim.moveTo(41.3, 31.0)
        rim.cubicTo(45.3, 29.9, 48.9, 28.3, 50.7, 26.9)
        p.setPen(QPen(QColor("#a76565"), .74, Qt.SolidLine, Qt.RoundCap))
        p.drawPath(rim)
        glint = QPainterPath(QPointF(26.0, 32.0))
        glint.quadTo(34.0, 35.2, 42.7, 31.0)
        p.setPen(QPen(QColor(255, 220, 207, 193), .85, Qt.SolidLine, Qt.RoundCap))
        p.drawPath(glint)
        p.end()
        return patch

    def box(self, name):
        return self._boxes[name]

    @staticmethod
    def hit_test(image, x, y, threshold=16):
        if image.isNull() or x < 0 or y < 0:
            return False
        dpr = image.devicePixelRatio()
        px, py = int(x*dpr), int(y*dpr)
        return 0 <= px < image.width() and 0 <= py < image.height() and image.pixelColor(px, py).alpha() >= threshold

    def head_hit(self, size, pose, x, y, offset_x=0.0):
        """Map logical window coordinates back to the foreground head texture."""
        scale = max(64, int(size))/512
        if painted_idle.active(self, pose):
            offset = max(-1., min(1., offset_x))
            return painted_idle.head_hit(self, pose, (x-offset)/scale, (y-5)/scale)
        body = QTransform()
        body.translate(max(-1.0, min(1.0, offset_x)), 5)
        body.scale(scale, scale)
        if pose.skirt_sweep:
            self._project_step(body, pose.skirt_sweep)
        body.translate(0, pose.bob*512/300)
        self._around(body, 256, self._body_pivot_y(pose), pose.body_angle)
        inverse, ok = (self._head_transform(pose)*body).inverted()
        if not ok:
            return False
        point = inverse.map(QPointF(x, y))
        box = self.box("head_open")
        head = self.parts["head_open"]
        u = (point.x()-box.x())/box.width()
        v = (point.y()-box.y())/box.height()
        if abs(pose.look_yaw) > .002:
            # Undo the same horizontal deformation used to draw the face.
            # Its slope is small, so fixed-point inversion converges quickly.
            projected = u
            for _ in range(6):
                u = projected - self._look_offset(u, v, pose.look_yaw)
        return self.hit_test(head, u*head.width(), v*head.height())

    def render(
        self,
        size,
        pose,
        dpr=1.0,
        speaking=False,
        offset_x=0.0,
        quant_px: float = 0.0,
        lighting_profile=None,
        max_phys_width: int | None = None,
    ):
        size = max(64, int(size))
        dpr = max(1.0, min(4.0, float(dpr)))
        if max_phys_width is not None:
            cap = max(64, int(max_phys_width))
            if size * dpr > cap:
                dpr = max(1.0, min(dpr, cap / float(size)))
        qpx = float(quant_px) if quant_px else 0.0
        light_key = lighting_profile.cache_key() if lighting_profile is not None else None
        if qpx > 0.0:
            sig = (
                self.festival_key,
                self.skin_variant_key,
                light_key,
                pose_visual_signature(size, pose, dpr, speaking=speaking, offset_x=offset_x, quant_px=qpx),
            )
            if sig == self._last_render_sig and not self.last_image.isNull():
                return self.last_image
        else:
            sig = None
        image = self._render_frame(size, pose, dpr, speaking, offset_x, lighting_profile=lighting_profile)
        self.last_image = image
        self._last_render_sig = sig
        return image

    def _face_guard_rect(self, size: int, pose: Pose, offset_x: float) -> QRectF | None:
        """计算当前姿态下的面部中心保护椭圆（逻辑画布坐标），确保刘海微缝不误亮且发冠迎光保留。"""
        if painted_idle.active(self, pose):
            return None
        scale = size / 512.0
        ox = max(-1.0, min(1.0, float(offset_x)))
        head_x = float(pose.head_x or 0.0)
        head_y = float(pose.head_y or 0.0)
        bob = float(pose.bob or 0.0)
        cx = ox + (256.0 + head_x * 512.0 / 300.0) * scale
        cy = 5.0 + (176.0 + (bob + head_y) * 512.0 / 300.0) * scale
        w = 186.0 * scale
        h = 152.0 * scale
        return QRectF(cx - w * 0.5, cy - h * 0.5, w, h)

    def _render_frame(
        self,
        size,
        pose: Pose,
        dpr,
        speaking,
        offset_x,
        lighting_profile: DaylightProfile | None = None,
    ):
        height = size + 14
        pw, ph = round(size * dpr), round(height * dpr)
        image = QImage(pw, ph, QImage.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(dpr)
        image.fill(Qt.transparent)
        ox = max(-1.0, min(1.0, offset_x))
        scale = size / 512.0
        use_rim = (
            lighting_profile is not None
            and lighting_profile.enabled
            and float(lighting_profile.rim_opacity or 0.0) > 0.005
        )
        prev_light = self._active_lighting_profile
        self._active_lighting_profile = lighting_profile
        try:
            painter = QPainter(image)
            painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            painter.translate(ox, 5)
            painter.scale(scale, scale)
            if not use_rim:
                self.paint(painter, pose, speaking)
            else:
                # 先绘接触影，再离屏绘纯角色层并施加方向性轮廓微光后合回（绝不染亮阴影，保持 shadow -> cel 调用序）
                self._contact_shadow(painter, pose)
                with self._scratch_image(pw, ph, QImage.Format_ARGB32_Premultiplied) as char_img:
                    char_img.setDevicePixelRatio(dpr)
                    try:
                        with QPainter(char_img) as cp:
                            cp.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                            cp.translate(ox, 5)
                            cp.scale(scale, scale)
                            self._paint_character(cp, pose, speaking)
                        rim_bufs = self._rim_buffers
                        if rim_bufs is None:
                            rim_bufs = self._rim_buffers = {}
                        lit_char = apply_directional_rim_light(
                            char_img,
                            lighting_profile,
                            face_guard_rect=self._face_guard_rect(size, pose, ox),
                            work_buffers=rim_bufs,
                        )
                    finally:
                        char_img.setDevicePixelRatio(1.0)
                painter.resetTransform()
                painter.drawImage(QPointF(0.0, 0.0), lit_char)
            painter.end()
        finally:
            self._active_lighting_profile = prev_light
        return image

    @staticmethod
    def _around(p, x, y, angle):
        p.translate(x, y)
        p.rotate(angle)
        p.translate(-x, -y)

    @staticmethod
    def _body_pivot_y(pose):
        # The feet support the standing pose. A lifted doll swings below
        # the grip, so move the pivot up as her weight leaves the ground.
        return body_pivot_y(pose)

    @contextmanager
    def _scratch_image(self, width: int, height: int, fmt=QImage.Format_ARGB32_Premultiplied):
        """按 (width, height, format) 借用并归还纯临时中间工作画布，减少每帧堆分配。"""
        pool = self._scratch_pool
        if pool is None:
            pool = self._scratch_pool = {}
        key = (int(width), int(height), fmt)
        bucket = pool.get(key)
        image = bucket.pop() if bucket else QImage(key[0], key[1], fmt)
        image.fill(Qt.transparent)
        try:
            yield image
        finally:
            bucket = pool.setdefault(key, [])
            if len(bucket) < 2:
                if len(pool) > 8:
                    oldest = next(iter(pool))
                    if oldest != key:
                        pool.pop(oldest, None)
                bucket.append(image)

    def clear_buffers(self):
        """显式释放渲染管线内部复用的临时 QImage 缓冲池、半尺寸 Mipmap 与脏检帧缓存。"""
        if self._scratch_pool is not None:
            self._scratch_pool.clear()
        if self._rim_buffers is not None:
            self._rim_buffers.clear()
        if self._body_mips is not None:
            self._body_mips.clear()
        if self._body_mid_mips is not None:
            self._body_mid_mips.clear()
        self._last_render_sig = None
        self.last_image = QImage()

    def _body_mip_for(self, body_img: QImage) -> QImage:
        """为高分 body 图（如 1154x1071）惰性生成并按 cacheKey 缓存半尺寸平滑 Mipmap，自动兼容节日换装。"""
        if body_img.isNull() or body_img.width() < 700 or body_img.height() < 700:
            return body_img
        cache = self._body_mips
        if cache is None:
            cache = self._body_mips = {}
        key = body_img.cacheKey()
        cached = cache.get(key)
        if cached is not None:
            return cached
        mw = (body_img.width() + 1) // 2
        mh = (body_img.height() + 1) // 2
        mip = body_img.scaled(mw, mh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        if mip.format() != QImage.Format_ARGB32_Premultiplied:
            mip = mip.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        if len(cache) >= 12:
            cache.pop(next(iter(cache)), None)
        cache[key] = mip
        return mip

    def _body_mid_mip_for(self, body_img: QImage) -> QImage:
        """为 432~508px 过渡尺度（含 306px@150%）惰性生成 3/4 分辨率中间 Mipmap，消除滑块切级突跳。"""
        if body_img.isNull() or body_img.width() < 700 or body_img.height() < 700:
            return body_img
        cache = self._body_mid_mips
        if cache is None:
            cache = self._body_mid_mips = {}
        key = body_img.cacheKey()
        cached = cache.get(key)
        if cached is not None:
            return cached
        mw = max(1, (body_img.width() * 3 + 2) // 4)
        mh = max(1, (body_img.height() * 3 + 2) // 4)
        mip = body_img.scaled(mw, mh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        if mip.format() != QImage.Format_ARGB32_Premultiplied:
            mip = mip.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        if len(cache) >= 12:
            cache.pop(next(iter(cache)), None)
        cache[key] = mip
        return mip

    def _contact_shadow(self, p, pose: Pose):
        """绘制脚底双层接触投影：行走支撑期稳贴脚下，跳跃/拎起时按离地高度自然淡隐。"""
        carry = float(pose.carry_mix or 0.0)
        bob = float(pose.bob or 0.0)
        walk_mix = float(pose.walk_mix or 0.0)
        left_y = float(pose.left_foot_y or 0.0) + bob * walk_mix
        right_y = float(pose.right_foot_y or 0.0) + bob * walk_mix
        foot_lift = max(0.0, -max(left_y, right_y))
        body_lift = max(0.0, -bob) * max(0.0, 1.0 - walk_mix)
        elevation = max(carry, max(foot_lift, body_lift) / 18.0)
        cx = 256.0 + 18.0 * float(pose.skirt_sweep or 0.0)
        profile = self._active_lighting_profile
        draw_contact_shadow(
            p, cx, 483.0, 112.0, 17.5,
            opacity=0.95, elevation=elevation,
            lighting_profile=profile, max_bottom_y=505.0,
        )

    def _mesh(self, image, columns, rows):
        """缓存源网格与共享顶点拓扑；仅共享顶点映射坐标随每帧姿态变化。"""
        width, height = image.width(), image.height()
        key = (width, height, columns, rows)
        cached = self._meshes.get(key)
        if cached is not None:
            return cached
        us = tuple(col / columns for col in range(columns + 1))
        vs = tuple(row / rows for row in range(rows + 1))
        stride = columns + 1
        cells = []
        for row in range(rows):
            sy0 = row * height / rows
            sy1 = (row + 1) * height / rows
            oy0 = max(0.0, sy0 - 0.3)
            oy1 = min(float(height), sy1 + 0.3)
            sh = oy1 - oy0
            ly0, ly1 = sy0 - oy0, sy1 - oy0
            row_base = row * stride
            next_row = row_base + stride
            for col in range(columns):
                sx0 = col * width / columns
                sx1 = (col + 1) * width / columns
                ox0 = max(0.0, sx0 - 0.3)
                ox1 = min(float(width), sx1 + 0.3)
                sw = ox1 - ox0
                lx0, lx1 = sx0 - ox0, sx1 - ox0
                # 用正规网格四角对齐共享变形顶点，绘制矩形保留 0.3px 亚像素重叠自动沿射影矩阵外推消缝
                source = QPolygonF([
                    QPointF(lx0, ly0), QPointF(lx1, ly0),
                    QPointF(lx1, ly1), QPointF(lx0, ly1),
                ])
                i00 = row_base + col
                i01 = next_row + col
                cells.append((
                    source,
                    QRectF(0.0, 0.0, sw, sh),
                    QRectF(ox0, oy0, sw, sh),
                    i00, i00 + 1, i01 + 1, i01,
                ))
        mesh = (us, vs, tuple(cells))
        self._meshes[key] = mesh
        return mesh

    def _warp(self, painter, image, mapping, columns=1, rows=18):
        """使用预计算的 (cols+1)x(rows+1) 共享顶点网格做射影纹理变形，保留亚像素重叠消缝。"""
        us, vs, cells = self._mesh(image, columns, rows)
        points = [QPointF(*mapping(u, v)) for v in vs for u in us]
        dest = QPolygonF([QPointF(), QPointF(), QPointF(), QPointF()])
        transform = QTransform()
        quad_to_quad = QTransform.quadToQuad
        save = painter.save
        restore = painter.restore
        set_transform = painter.setWorldTransform
        draw_image = painter.drawImage
        for source, target_rect, source_rect, i00, i10, i11, i01 in cells:
            dest[0] = points[i00]
            dest[1] = points[i10]
            dest[2] = points[i11]
            dest[3] = points[i01]
            if not quad_to_quad(source, dest, transform):
                continue
            save()
            set_transform(transform, True)
            draw_image(target_rect, image, source_rect)
            restore()

    @staticmethod
    def _turn(pose: Pose):
        return max(-1.0, min(1.0, pose.turn))

    @staticmethod
    def _look_offset(u, v, yaw):
        # Approximate the depth of the rounded, front-facing drawing. The
        # bridge of the nose and centre fringe project forward of the temples.
        # Compression on the receding side follows from that depth gradient.
        side = max(-1., min(1., 2*u-1))
        dome = (1-side*side)**2
        front = max(0., 1-((v-.65)/.69)**2)
        return yaw*dome*(.012+.066*front) - .030*yaw*yaw*side

    def _head_transform(self, pose):
        turn = self._turn(pose)
        key = (pose.head_x, pose.head_y, pose.head_angle, turn)
        if key != self._head_key:
            box = self.box("head_open")
            pivot_x, pivot_y = box.center().x(), box.bottom()-16
            matrix = QTransform()
            matrix.translate(pose.head_x*512/300+turn*4, pose.head_y*512/300)
            matrix.translate(pivot_x, pivot_y)
            matrix.rotate(pose.head_angle)
            matrix.scale(1-.055*abs(turn), 1.0)
            matrix.translate(-pivot_x, -pivot_y)
            self._head_key, self._head_matrix = key, matrix
        return self._head_matrix

    def _hair(self, painter, name, angles, pose):
        box = self.box(name)
        pivot = self.config["parts"][name].get("pivot", [.5, 0])
        root_x = box.x()+box.width()*pivot[0]
        root_y = box.y()+box.height()*pivot[1]
        joints = len(angles)
        # Project the painted hair tie along with its temple, then apply the
        # shared neck transform. Distal hair still follows the spring chain.
        yaw = pose.look_yaw
        if abs(yaw) > .002:
            head = self.box("head_open")
            u, v = (root_x-head.x())/head.width(), (root_y-head.y())/head.height()
            root_x += self._look_offset(u, v, yaw)*head.width()
        root = self._head_transform(pose).map(QPointF(root_x, root_y))
        root_x, root_y = root.x(), root.y()
        turn = self._turn(pose)
        def direction(t):
            root_blend = min(1.0, t/.18)
            root_blend = root_blend*root_blend*(3-2*root_blend)
            value = -pose.head_angle*math.exp(-t*3.0)+angles[0]*root_blend
            for index, angle in enumerate(angles[1:], 1):
                mix = max(0.0, min(1.0, (t*joints-index+.45)/.9))
                value += angle*mix*mix*(3-2*mix)
            return value
        # Continuous tangent field across joints; no hard bends or cracks.
        samples = [(0.0, 0.0)]
        segments = 64
        for i in range(segments):
            rad = math.radians(direction((i+.5)/segments))
            samples.append((samples[-1][0]+math.sin(rad)*box.height()/segments,
                            samples[-1][1]+math.cos(rad)*box.height()/segments))
        def spine(t):
            index = min(segments-1, int(t*segments))
            frac = t*segments-index
            x = samples[index][0]*(1-frac)+samples[index+1][0]*frac
            y = samples[index][1]*(1-frac)+samples[index+1][1]*frac
            return x, y, direction(t)
        body_angle = math.radians(pose.body_angle)
        body_cos, body_sin = math.cos(body_angle), math.sin(body_angle)
        pivot_y = self._body_pivot_y(pose)
        left_tail = name == "left_hair"
        spine_cache = {}
        def mapping(u, v):
            if v not in spine_cache:
                offset_x, offset_y, angle = spine(v)
                angle = math.radians(angle)
                cosine, sine = math.cos(angle), math.sin(angle)
                width = box.width()*(1-.055*abs(turn)*(1-v))
                cx, cy = root_x+offset_x, root_y+offset_y
                # 接近左右边界（clearance < 18）时采用 C1 平滑 tanh 软收束，并温和衰减外扩倾角，
                # 既守住画布边界绝不硬裁，又保持发束蓬松自然不被贴边压扁。
                distance = ((0 if left_tail else 1)-pivot[0])*width
                outer_x, outer_y = cx+cosine*distance, cy-sine*distance
                frame_x = 256+(outer_x-256)*body_cos-(outer_y-pivot_y)*body_sin
                clearance = frame_x if left_tail else 512-frame_x
                if clearance < 18.0:
                    edge_span = 14.0
                    edge_t = math.tanh((18.0 - clearance) / edge_span)
                    if v > 0.0:
                        outward = -angle if left_tail else angle
                        if outward > 0.0:
                            # C1 连续温和收敛外扩倾角（在 clearance=18 处值与一阶导均为 0）
                            angle *= 1.0 - 0.34 * (edge_t * edge_t)
                            cosine, sine = math.cos(angle), math.sin(angle)
                            outer_x, outer_y = cx+cosine*distance, cy-sine*distance
                            frame_x = 256+(outer_x-256)*body_cos-(outer_y-pivot_y)*body_sin
                            clearance = frame_x if left_tail else 512-frame_x
                    if clearance < 18.0:
                        clamped = 18.0 - edge_span * math.tanh((18.0 - clearance) / edge_span)
                        push = (clamped - clearance) * (1.0 if left_tail else -1.0)
                        cx += push*body_cos
                        cy -= push*body_sin
                spine_cache[v] = cx, cy, cosine, sine, width
            cx, cy, cosine, sine, width = spine_cache[v]
            distance = (u-pivot[0])*width
            return cx+cosine*distance, cy-sine*distance
        # The hair PNG already carries the antialiased outer silhouette. Applying
        # vector coverage again to each internal strip opens faint horizontal seams.
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, False)
        self._warp(painter, self.parts[name], mapping, columns=3, rows=22)
        painter.restore()

    def _foot(self, p, side, pose: Pose):
        name = side+"_foot"
        box = self.box(name)
        factor = 512/300
        if side == "left":
            fx, fy, angle = pose.left_foot_x, pose.left_foot_y, pose.left_foot_angle
        else:
            fx, fy, angle = pose.right_foot_x, pose.right_foot_y, pose.right_foot_angle
        x = fx*factor
        y = (fy+pose.bob*pose.walk_mix)*factor
        p.save()
        if pose.carry_mix > 0:
            self._around(p, 256, self._body_pivot_y(pose), pose.body_angle*pose.carry_mix)
        p.translate(256, 0)
        p.scale(1-.035*abs(self._turn(pose)), 1)
        p.translate(-256, 0)
        p.translate(x, y)
        self._around(p, box.center().x(), box.y()+5, angle)
        p.drawImage(box, self.parts[name])
        p.restore()

    def _body(self, p, pose: Pose, body_image=None, *, seated_drape=None):
        box = self.box("body")
        turn = self._turn(pose)
        # 裙摆随步伐轻柔滞后摇曳，并与行走方向自然呼应
        wave = math.sin(pose.walk_phase*math.tau-.45)*pose.walk_mix - turn*.28*pose.walk_mix
        # 区分外展扬手与向内拢袖：左侧 gesture<0 为外扬、>0 为内拢；右侧反之
        lift_limit = 23. if pose.sung_vowel_width is not None else 16.
        gestures = (
            max(-lift_limit, min(lift_limit, pose.gesture_l)),
            max(-lift_limit, min(lift_limit, pose.gesture_r)),
        )
        wrists = (
            max(-9.0, min(9.0, pose.wrist_l)),
            max(-9.0, min(9.0, pose.wrist_r)),
        )
        cloth = (
            max(-4.5, min(4.5, pose.cloth_l)),
            max(-4.5, min(4.5, pose.cloth_r)),
        )
        def rotation(degrees):
            radians = math.radians(degrees)
            return math.cos(radians), math.sin(radians)
        signed_lifts = (-gestures[0], gestures[1])
        drumming = pose.idle_visibility if pose.idle_scene == Scene.RHYTHM else 0.
        arm_angles = []
        effective_wrists = []
        for index, lift in enumerate(signed_lifts):
            sign = 1 if index == 0 else -1
            if lift >= 0:
                arm_angles.append(lift*1.38*sign)
                # 抬手时手腕自然微翘，避免手掌死板水平平戳
                effective_wrists.append(wrists[index] + lift*.18*sign)
            else:
                tuck = -lift
                arm_angles.append(-tuck*.82*sign)
                effective_wrists.append(wrists[index] - tuck*.22*sign)
            if drumming:
                # The elbow rotates about the painted shoulder. The wrist
                # finishes the downbeat in the opposite direction.
                arm_angles[-1] *= 1.+.90*drumming
                effective_wrists[-1] *= 1.+.55*drumming
        arms = tuple(rotation(angle) for angle in arm_angles)
        hand_turns = tuple(rotation(value) for value in effective_wrists)
        cloth_turns = tuple(rotation(value) for value in cloth)
        skirt_raise, skirt_sweep = pose.skirt_raise, pose.skirt_sweep
        hem_cos, hem_sin = rotation(-15.*skirt_sweep) if skirt_sweep else (1.,0.)
        def smooth(value):
            value = max(0.0, min(1.0, value))
            return value*value*(3-2*value)
        def mapping(u, v):
            key = (u, v)
            if key not in self._body_geometry:
                side = 0 if u < .5 else 1
                outward = abs(u-.5)
                sleeve = math.sin(v*math.pi)*(outward*2)**3
                arm_weight = smooth((outward-.13)/.22)
                arm_weight *= smooth((v-.045)/.12)*(1-smooth((v-.48)/.34))
                shoulder_u = .31 if side == 0 else .69
                wrist_u = .185 if side == 0 else .815
                # 完整覆盖整只手掌与手指末端，避免摆腕时指尖被拉扯变形
                hand_weight = smooth((outward-.29)/.10)
                hand_weight *= smooth((v-.22)/.07)*(1-smooth((v-.42)/.09))
                cloth_weight = smooth((outward-.175)/.19)
                cloth_weight *= smooth((v-.40)/.16)*(1-smooth((v-.68)/.18))
                self._body_geometry[key] = (
                    side, sleeve, max(0, (v-.5)*2), arm_weight,
                    (u-shoulder_u)*box.width(), (v-.14)*box.height(),
                    hand_weight, (u-wrist_u)*box.width(), (v-.315)*box.height(),
                    cloth_weight, (u-wrist_u)*box.width(), (v-.33)*box.height())
            (side, sleeve, skirt, arm_weight, arm_dx, arm_dy,
             hand_weight, hand_dx, hand_dy, cloth_weight, cloth_dx, cloth_dy) = self._body_geometry[key]
            sleeve_angle = pose.sleeve_left if side == 0 else pose.sleeve_right
            x = box.x()+u*box.width()+sleeve*sleeve_angle*.62 + skirt*wave*2.0
            y = box.y()+v*box.height() - pose.breath*1.55*(1-v) + sleeve*abs(sleeve_angle)*.10
            cosine, sine = arms[side]
            gesture = gestures[side]
            lift = signed_lifts[side]
            if gesture:
                # 领口、中央花朵腰封与裙底保持锚定；外扬轻提、内收向胸前柔和拢袖
                if lift >= 0:
                    shift_x = gesture*.18
                    shift_y = -lift*.76
                else:
                    tuck = -lift
                    shift_x = gesture*.42
                    shift_y = -tuck*.96
                x += arm_weight*(arm_dx*(cosine-1)-arm_dy*sine+shift_x)
                y += arm_weight*(arm_dx*sine+arm_dy*(cosine-1)+shift_y)
            if effective_wrists[side] and hand_weight:
                wc, ws = hand_turns[side]
                dx = hand_weight*(hand_dx*(wc-1)-hand_dy*ws)
                dy = hand_weight*(hand_dx*ws+hand_dy*(wc-1))
                x += dx*cosine-dy*sine
                y += dx*sine+dy*cosine
            if cloth[side] and cloth_weight:
                cc, cs = cloth_turns[side]
                x += cloth_weight*(cloth_dx*(cc-1)-cloth_dy*cs)
                y += cloth_weight*(cloth_dx*cs+cloth_dy*(cc-1))
            x = 256+(x-256)*(1-.035*abs(turn))+turn*4*(1-v)
            y += turn*(u-.5)*1.8*(1-v)
            if skirt_raise:
                # Long side panels lift and trail the turn. The sash stays pinned;
                # the central underskirt moves less than the embroidered edges.
                hem = skirt*skirt
                edge = 2.*u-1.
                dx, dy = x-256., y-317.
                x += hem*(dx*(hem_cos-1.)-dy*hem_sin+edge*31.*skirt_raise)
                y += hem*(dx*hem_sin+dy*(hem_cos-1.)-24.*abs(edge)*skirt_raise)
            if seated_drape is not None:
                return seated_drape(u, v, x, y)
            return x, y
        target_image = self.parts["body"] if body_image is None else body_image
        device = p.deviceTransform()
        scale_px = math.hypot(device.m11(), device.m12())
        if scale_px > 0.0:
            phys_w = 512.0 * scale_px
            if phys_w <= 432.0:
                target_image = self._body_mip_for(target_image)
            elif phys_w < 508.0:
                target_image = self._body_mid_mip_for(target_image)
        is_idle_body = (
            seated_drape is None
            and pose.walk_mix < 0.002
            and abs(gestures[0]) < 0.01
            and abs(gestures[1]) < 0.01
            and abs(wrists[0]) < 0.01
            and abs(wrists[1]) < 0.01
            and abs(cloth[0]) < 0.015
            and abs(cloth[1]) < 0.015
            and abs(turn) < 0.002
            and abs(skirt_raise) < 0.002
            and abs(skirt_sweep) < 0.002
            and drumming < 0.001
        )
        # 贴图自身 RGBA 通道已携带外轮廓抗锯齿；关闭网格内部矢量抗锯齿避免接缝灰线并降低静息光栅化开销
        p.save()
        p.setRenderHint(QPainter.Antialiasing, False)
        try:
            if is_idle_body:
                max_sleeve = max(abs(pose.sleeve_left), abs(pose.sleeve_right))
                if max_sleeve < 0.08:
                    dy = pose.breath * 1.55
                    p.drawImage(QRectF(box.x(), box.y() - dy, box.width(), box.height() + dy), target_image)
                elif max_sleeve <= 3.0:
                    self._warp(p, target_image, mapping, columns=4, rows=6)
                else:
                    self._warp(p, target_image, mapping, columns=12, rows=14)
            else:
                # 运动/抬手/转身/掀裙/坐姿态保持全精度 12x14（坐姿 12x16）网格拓扑
                self._warp(p, target_image, mapping, columns=12, rows=16 if seated_drape is not None else 14)
        finally:
            p.restore()
        if pose.idle_scene in (Scene.PETAL, Scene.RHYTHM, Scene.PINWHEEL) and pose.idle_visibility > .001:
            return QPointF(*mapping(.125,.327)), QPointF(*mapping(.875,.327))

    @staticmethod
    def _sulky_eyes(head, shut):
        """Keep the painted upper lashes, but let their inside ends pinch down."""
        result = []
        # Native art landmarks from outer canthus to nose, in the 403x388 head.
        for x0, mirror, height_offset in ((106, False, 0), (219, True, -2)):
            width, y0, height = 84, 222, 65
            opened = head.copy(x0, y0, width, height)
            closed = shut.copy(x0, y0, width, height)
            skin = closed.copy()
            ridge = ((0, 251), (8, 254), (16, 249), (23, 243), (30, 239),
                     (39, 236), (49, 236), (57, 238), (64, 243), (71, 249), (84, 251))
            orbital_bottom = ((0,247), (6,251), (12,264), (17,269), (24,274),
                              (36,280), (47,284), (56,282), (63,278), (70,268), (84,250))
            def height_at(x, keys=ridge):
                for (a, ya), (b, yb) in zip(keys, keys[1:]):
                    if x <= b:
                        return ya+(yb-ya)*(x-a)/(b-a)
                return keys[-1][1]
            lash = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
            lash.fill(Qt.transparent)
            original, closed_line, tilt = [], [], []
            for px in range(width):
                x = width-1-px if mirror else px
                center = height_at(x) + height_offset - y0
                original.append(center/height)
                dark = [y for y in range(40,height) if sum(closed.pixelColor(px,y).getRgb()[:3]) < 405]
                closed_line.append((sum(dark)/len(dark) if dark else 52)/height)
                if 5 <= x <= 73:
                    # The shut lash can reach the very bottom of the eye
                    # tile. Sample actual cheek skin beyond the tile, never
                    # stretch a dark edge or coloured crease into a streak.
                    sample_x = min(168, max(142, x0+px)) if not mirror else min(265,max(241,x0+px))
                    hi, lo = shut.pixelColor(sample_x, y0+38), shut.pixelColor(sample_x, y0+73)
                    for y in range(39, height):
                        old, other = closed.pixelColor(px,y), opened.pixelColor(px,y)
                        k = (y-38)/35
                        target = [a+(b-a)*k for a,b in zip(hi.getRgb()[:3],lo.getRgb()[:3])]
                        if y+y0 >= height_at(x, orbital_bottom)+2+height_offset:
                            # Cheek, loose hair and silhouette below the open
                            # eye are already a perfect clean plate.
                            target = other.getRgb()[:3]
                        distance = y-closed_line[-1]*height
                        mask = max(0., min(1., (distance+16)/5, (17-distance)/5,
                                           (x-4)/3, (74-x)/3))
                        skin.setPixelColor(px,y,QColor(*(round(a+(b-a)*mask) for a,b in zip(old.getRgb()[:3],target))))
                # Keep the rounded arch over the iris; gather most of the
                # frown at the inner corner instead of raising the outer wing.
                u = max(0, min(1, (x-7)/62))
                end_y = 244+13*u-7.5*math.sin(math.pi*u) + height_offset-y0
                tilt.append((end_y-center)/height)
                # A thin strip preserves the painted lash, its specular flecks
                # and warm crease. Feather its margins into the closed lid.
                if 7 <= x <= 70:
                    for py in range(max(0, math.floor(center-11)), min(height, math.ceil(center+5))):
                        color = opened.pixelColor(px,py)
                        # The open artwork has a bang crossing the outer lash.
                        # Continue the neighbouring ink under it before moving
                        # the lash; leave the actual strand on the head layer.
                        if (25 <= x <= 40) if mirror else (20 <= x <= 32):
                            sample = 45 if mirror else 36
                            sx = width-1-sample if mirror else sample
                            sy = round(py+height_at(sample)-height_at(x))
                            color = opened.pixelColor(sx, sy)
                        fade = min(1., (x-6)/5, (71-x)/5,
                                   max(0., (py-center+11)/3), max(0., (center+5-py)/2))
                        color.setAlpha(round(color.alpha()*fade))
                        lash.setPixelColor(px, py, color)
            # The original outer wing would show through wherever the new wing
            # rises. Restore skin outside the actual eye, and extend its white
            # at the rim, so the moving eyelid is the only lash in every frame.
            for px in range(width):
                x = width-1-px if mirror else px
                center = original[px]*height
                if x < 6 or x > 70:
                    continue
                if x <= 21:
                    for py in range(17,height):
                        opened.setPixelColor(px,py,skin.pixelColor(px,py))
                    continue
                rim = opened.pixelColor(px,min(height-1,round(center+10)))
                for py in range(max(0,round(center-18)), min(height,round(center+8))):
                    opened.setPixelColor(px,py,rim)
            bounds = x0/head.width(), y0/head.height(), width/head.width(), height/head.height()
            result.append((bounds, opened, closed, closed_line, lash, original, tilt, skin))
        return result

    @staticmethod
    def _cuddle_skin(head, eye, mirror):
        bounds, closed, skin = eye[0], eye[2], eye[7]
        x0, y0 = round(bounds[0]*head.width()), round(bounds[1]*head.height())
        plate = skin.copy()
        # A lash touches the sidelock in the closed drawing. Fill that short
        # section along the slope of the hair, preserving its painted outline.
        above, below, slope = (41, 62, -.30) if mirror else (43, 64, .36)
        for x in range(plate.width()):
            outward = 81-x if mirror else x
            weight = max(0., min(1., (24-outward)/6))
            if not weight:
                continue
            for y in range(38, plate.height()):
                k = max(0., min(1., (y-above)/(below-above)))
                samples = []
                for row in (min(y, above), max(y, below)):
                    sx = max(0, min(plate.width()-1, round(x+(row-y)*slope)))
                    samples.append(closed.pixelColor(sx, row).getRgb()[:3])
                edge = [a+(b-a)*k for a,b in zip(*samples)]
                base = skin.pixelColor(x,y).getRgb()[:3]
                plate.setPixelColor(x,y,QColor(*(round(b+(e-b)*weight) for b,e in zip(base,edge))))
        # Bake the feather onto the native cheek, outside the iris. An opaque
        # tile avoids a one-frame seam when the old shut lash finishes fading.
        w, h = plate.width(), plate.height()
        for y in range(h):
            for x in range(w):
                alpha = min(1., (x+.5)/3, (w-x-.5)/3, (y+.5)/3, (h-y-.5)/2)
                if alpha < 1:
                    cheek = head.pixelColor(x0+x, y0+y).getRgb()
                    shade = plate.pixelColor(x, y).getRgb()
                    plate.setPixelColor(x, y, QColor(*(round(a+(b-a)*alpha) for a,b in zip(cheek,shade))))
        return plate

    @staticmethod
    def _pickup_lid():
        # One filled stroke around both lids: tapered ends at the temple and
        # a shared, rounded canthus. Coordinates run outwards from the nose.
        path = QPainterPath(QPointF(40.1, -20.3))
        path.cubicTo(41.0,-18.9, 37.2,-15.1, 33.8,-13.1)
        path.cubicTo(27.1,-9.1, 20.0,-6.8, 12.9,-3.8)
        path.cubicTo(8.7,-2.0, 8.0,-.4, 11.7,1.7)
        path.cubicTo(17.5,5.1, 25.4,8.2, 30.0,10.8)
        path.cubicTo(32.9,12.5, 35.6,14.4, 35.0,15.4)
        path.cubicTo(34.1,16.8, 30.8,15.9, 27.2,14.9)
        path.cubicTo(20.0,12.9, 11.0,8.4, 4.8,5.2)
        path.cubicTo(1.1,3.3, -1.2,2.5, -1.2,.1)
        path.cubicTo(-1.3,-2.0, 1.4,-3.7, 5.9,-5.8)
        path.cubicTo(13.3,-9.3, 24.7,-14.4, 32.6,-17.9)
        path.cubicTo(36.3,-19.5, 39.6,-21.2, 40.1,-20.3)
        path.closeSubpath()
        ink = QLinearGradient(0, 0, 44, 0)
        ink.setColorAt(0, QColor("#67464a"))
        ink.setColorAt(.56, QColor("#784e52"))
        ink.setColorAt(1, QColor("#98666b"))
        return path, ink

    def _cuddle_eyes(self, p, box):
        p.save()
        p.translate(box.topLeft())
        p.scale(box.width()/403, box.height()/388)
        for eye, skin, (tip, outward, y) in zip(
            self.sulky_eyes, self.cuddle_skin, ((169.5, -1, 264), (236.5, 1, 263))
        ):
            u, v, _, _ = eye[0]
            p.drawImage(QPointF(round(u*403), round(v*388)), skin)
            p.save()
            p.translate(tip, y)
            p.scale(outward, 1)
            p.fillPath(self.pickup_lid, self.pickup_ink)
            p.restore()
        p.restore()

    def _draw_pinched_brows(self, p, box, amount):
        p.save()
        p.translate(box.topLeft())
        p.scale(box.width()/403, box.height()/388)
        p.setClipPath(self.brow_skin, Qt.IntersectClip)
        p.setOpacity(amount*.79)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ac7c7c"))
        for side in (0, 1):
            p.save()
            if side:
                p.translate(408, -2)
                p.scale(-1,1)
            y = 216+9*amount
            brow = QPainterPath(QPointF(132, 216))
            brow.cubicTo(143, 211, 156, y-6, 170, y+1)
            brow.quadTo(173, y+3, 171, y+4)
            brow.cubicTo(160, y+1, 145, 214, 132, 216)
            p.drawPath(brow)
            p.restore()
        p.restore()

    @staticmethod
    def _aperture(rect, line, blink, open_line, tilt=(), irritation=0.0):
        """Opaque lid occlusion: iris pixels are clipped, never faded or squashed."""
        path = QPainterPath()
        count = 18
        top, bottom = [], []
        for index in range(count+1):
            u = index/count
            center = line[min(len(line)-1, round(u*(len(line)-1)))]
            original = open_line[min(len(open_line)-1, round(u*(len(open_line)-1)))]
            # line is normalised into local eye height by the caller.
            if tilt:
                original += tilt[min(len(tilt)-1, round(u*(len(tilt)-1)))]*irritation
            top.append(QPointF(rect.x()+u*rect.width(), rect.y()+(original+(center-original)*blink)*rect.height()))
            bottom.append(QPointF(rect.x()+u*rect.width(), rect.y()+(1+(center-1)*blink)*rect.height()))
        path.moveTo(top[0])
        for point in top[1:]:
            path.lineTo(point)
        for point in reversed(bottom):
            path.lineTo(point)
        path.closeSubpath()
        return path

    def _head(self, p, pose, speaking):
        box = self.box("head_open")
        head_acc = self.parts.get("head_accessory")
        has_acc = head_acc is not None and not head_acc.isNull()
        p.save()
        try:
            p.setWorldTransform(self._head_transform(pose), True)
            yaw = pose.look_yaw
            if abs(yaw) <= .002:
                self._paint_face(p, box, pose, speaking)
                if has_acc:
                    p.drawImage(box, head_acc)
            else:
                # Composite at the illustration's native resolution so blinking,
                # lips and cheek outlines share a single, continuous deformation.
                head = self.parts["head_open"]
                with self._scratch_image(head.width(), head.height(), head.format()) as artwork:
                    with QPainter(artwork) as layer:
                        layer.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                        self._paint_face(layer, QRectF(artwork.rect()), pose, speaking)
                        if has_acc:
                            layer.drawImage(QRectF(artwork.rect()), head_acc)
                    def mapping(u, v):
                        x = u + self._look_offset(u, v, yaw)
                        return box.x()+x*box.width(), box.y()+v*box.height()
                    # Alpha in the source handles the silhouette. Rasterizing these
                    # internal quad edges with vector coverage would leave fine seams.
                    p.setRenderHint(QPainter.Antialiasing, False)
                    self._warp(p, artwork, mapping, columns=8, rows=6)
        finally:
            p.restore()

    @staticmethod
    def _emotion_yield(pose: Pose) -> float:
        """强硬交互（抱抱/生气/拎起/吃零食/惊吓）活跃时平滑让步，避免微表情与交互表情打架。"""
        cuddle = max(0.0, min(1.0, float(pose.cuddle or 0.0)))
        irritation = max(0.0, min(1.0, float(pose.irritation or 0.0)))
        carry = max(0.0, min(1.0, float(pose.carry_mix or 0.0)))
        tasting = max(0.0, min(1.0, float(pose.tasting or 0.0)))
        surprise = max(0.0, min(1.0, float(pose.surprise or 0.0)))
        return max(0.0, 1.0 - max(cuddle, irritation, carry, tasting, surprise) * 1.25)

    def _emotion_eye_skin_rgb(self) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
        cached = self._emotion_eye_skin_cache
        if cached is None:
            head = self.parts["head_open"]
            left = head.pixelColor(145, 286).getRgb()[:3]
            right = head.pixelColor(258, 285).getRgb()[:3]
            cached = (left, right)
            self._emotion_eye_skin_cache = cached
        return cached

    def _draw_emotion_blush(self, p, box, amount: float, irritation: float) -> None:
        """复用 cheek_glow 在双颊叠画克制水彩淡红晕，避免与生气腮红重叠加深成脏块。"""
        eff = max(0.0, min(1.0, amount) - irritation * 0.70)
        if eff <= 0.01:
            return
        p.save()
        p.translate(box.topLeft())
        p.scale(box.width() / 403.0, box.height() / 388.0)
        p.setOpacity(eff * 0.80)
        for cx, cy in ((138.0, 294.0), (266.0, 294.0)):
            p.drawImage(QRectF(cx - 32.0, cy - 16.0, 64.0, 32.0), self.cheek_glow)
        if eff > 0.42:
            hatch_alpha = min(1.0, (eff - 0.42) / 0.50) * 0.42
            p.setOpacity(hatch_alpha)
            p.setPen(QPen(QColor("#e08788"), 1.3, Qt.SolidLine, Qt.RoundCap))
            p.setBrush(Qt.NoBrush)
            for cx, cy in ((138.0, 295.0), (266.0, 295.0)):
                for dx in (-7.0, 1.5, 10.0):
                    p.drawLine(QPointF(cx + dx - 2.0, cy + 4.0), QPointF(cx + dx + 2.2, cy - 4.0))
        p.restore()

    def _draw_emotion_brows(self, p, box, amount: float) -> None:
        """严格剪裁在 brow_skin 内绘制情绪微眉（正值轻扬、负值柔蹙），刘海始终保持在前层。"""
        val = max(-1.0, min(1.0, float(amount)))
        if abs(val) <= 0.01:
            return
        p.save()
        p.translate(box.topLeft())
        p.scale(box.width() / 403.0, box.height() / 388.0)
        p.setClipPath(self.brow_skin, Qt.IntersectClip)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#9f6f72"))
        if val > 0.0:
            p.setOpacity(min(0.84, 0.24 + 0.62 * val))
            for side in (0, 1):
                p.save()
                if side:
                    p.translate(408.0, -2.0)
                    p.scale(-1.0, 1.0)
                y_out = 219.0 - 3.5 * val
                y_mid = 211.0 - 6.5 * val
                y_in = 215.0 - 4.5 * val
                brow = QPainterPath(QPointF(136.0, y_out))
                brow.cubicTo(145.0, y_mid - 1.4, 160.0, y_mid - 0.8, 172.0, y_in)
                brow.quadTo(174.0, y_in + 1.4, 171.5, y_in + 2.4)
                brow.cubicTo(160.0, y_mid + 2.2, 145.0, y_mid + 1.8, 136.0, y_out + 1.2)
                brow.closeSubpath()
                p.drawPath(brow)
                p.restore()
        else:
            neg = -val
            p.setOpacity(min(0.78, 0.24 + 0.56 * neg))
            for side in (0, 1):
                p.save()
                if side:
                    p.translate(408.0, -2.0)
                    p.scale(-1.0, 1.0)
                y_out = 217.0 - 1.2 * neg
                y_mid = 214.0 + 3.2 * neg
                y_in = 217.0 + 7.5 * neg
                brow = QPainterPath(QPointF(135.0, y_out))
                brow.cubicTo(146.0, y_mid - 1.5, 160.0, y_mid + 0.8, 172.0, y_in)
                brow.quadTo(174.0, y_in + 1.8, 171.5, y_in + 2.8)
                brow.cubicTo(160.0, y_mid + 3.4, 146.0, y_mid + 1.4, 135.0, y_out + 1.2)
                brow.closeSubpath()
                p.drawPath(brow)
                p.restore()
        p.restore()

    def _draw_emotion_eyes(self, p, box, eye_soft: float, surprise: float, blink: float) -> None:
        """非闭眼态绘制克制柔和弯笑下睑与惊觉清亮高光，眨眼闭合期间平滑隐退。"""
        open_vis = max(0.0, 1.0 - max(0.0, blink - 0.15) / 0.57)
        if open_vis <= 0.01:
            return
        soft = max(0.0, min(1.0, eye_soft)) * open_vis
        surp = max(0.0, min(1.0, surprise)) * open_vis
        if soft <= 0.01 and surp <= 0.01:
            return
        p.save()
        p.translate(box.topLeft())
        p.scale(box.width() / 403.0, box.height() / 388.0)
        if soft > 0.01:
            skin_pair = self._emotion_eye_skin_rgb()
            for (cx, cy, rx), (sr, sg, sb) in zip(((147.0, 282.0, 27.5), (256.0, 281.0, 26.5)), skin_pair):
                lift = 6.2 * soft
                cushion = QPainterPath(QPointF(cx - rx, cy + 1.5))
                cushion.quadTo(QPointF(cx, cy - lift), QPointF(cx + rx, cy + 1.5))
                cushion.lineTo(QPointF(cx + rx, cy + 7.0))
                cushion.lineTo(QPointF(cx - rx, cy + 7.0))
                cushion.closeSubpath()
                grad = QLinearGradient(QPointF(cx, cy - lift), QPointF(cx, cy + 6.8))
                grad.setColorAt(0.0, QColor(sr, sg, sb, round(218 * soft)))
                grad.setColorAt(0.55, QColor(sr, sg, sb, round(155 * soft)))
                grad.setColorAt(1.0, QColor(sr, sg, sb, 0))
                p.setPen(Qt.NoPen)
                p.setBrush(grad)
                p.drawPath(cushion)

                rim = QPainterPath(QPointF(cx - rx * 0.84, cy + 0.6))
                rim.quadTo(QPointF(cx, cy - lift + 0.4), QPointF(cx + rx * 0.84, cy + 0.6))
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(184, 126, 128, round(158 * soft)), 1.35, Qt.SolidLine, Qt.RoundCap))
                p.drawPath(rim)
        if surp > 0.01:
            for cx, cy in ((148.0, 255.0), (256.0, 254.0)):
                p.setPen(Qt.NoPen)
                halo = QRadialGradient(QPointF(cx, cy - 3.0), 15.0)
                halo.setColorAt(0.0, QColor(255, 255, 250, round(92 * surp)))
                halo.setColorAt(0.65, QColor(244, 255, 250, round(38 * surp)))
                halo.setColorAt(1.0, QColor(255, 255, 255, 0))
                p.setBrush(halo)
                p.drawEllipse(QPointF(cx, cy - 3.0), 14.5, 11.5)

                p.setBrush(QColor(255, 255, 253, round(215 * surp)))
                r1 = 3.2 + 1.1 * surp
                p.drawEllipse(QPointF(cx - 8.5, cy - 6.0), r1, r1 * 0.88)
                r2 = 1.6 + 0.6 * surp
                p.drawEllipse(QPointF(cx + 7.5, cy + 5.0), r2, r2)
        p.restore()

    def _draw_emotion_pout_mouth(self, p, rect, amount: float) -> None:
        """轻嘟嘴/小委屈情绪嘴型：复用 pout_lip_skin 保留原画肤色过渡，画短而软的微噘唇线。"""
        amt = max(0.0, min(1.0, float(amount)))
        if amt <= 0.01:
            return
        p.save()
        p.translate(rect.topLeft())
        p.scale(rect.width(), rect.height())
        p.setOpacity(min(1.0, amt * 1.35))
        p.drawImage(QRectF(0.0, 0.0, 1.0, 1.0), self.pout_lip_skin)
        cx, cy = 0.50, 0.535 + 0.025 * amt
        w = 0.165 - 0.042 * amt
        lip = QPainterPath(QPointF(cx - w, cy + 0.030 * amt))
        lip.cubicTo(cx - 0.45 * w, cy - 0.055 * amt, cx + 0.45 * w, cy - 0.055 * amt, cx + w, cy + 0.024 * amt)
        p.setPen(QPen(QColor("#a06163"), 0.036, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(lip)
        if amt > 0.30:
            fold_a = min(1.0, (amt - 0.30) / 0.55) * 0.68
            p.setOpacity(fold_a)
            p.setPen(QPen(QColor("#bd7a78"), 0.024, Qt.SolidLine, Qt.RoundCap))
            for sign in (-1.0, 1.0):
                fx = cx + sign * (w + 0.038)
                fold = QPainterPath(QPointF(fx, cy - 0.045))
                fold.quadTo(QPointF(fx - sign * 0.020, cy + 0.005), QPointF(fx, cy + 0.055))
                p.drawPath(fold)
        p.restore()

    def _paint_face(self, p, box, pose: Pose, speaking):
        cuddle_eyes = pose.cuddle_eyes
        blink = max(0, min(1, pose.blink))
        irritation = max(0.0, min(1.0, pose.irritation))
        emo_yield = self._emotion_yield(pose)
        emo_blush = max(0.0, min(1.0, float(pose.emotion_blush or 0.0))) * emo_yield
        emo_brow = max(-1.0, min(1.0, float(pose.emotion_brow or 0.0))) * emo_yield
        emo_eye_soft = max(0.0, min(1.0, float(pose.emotion_eye_soft or 0.0))) * emo_yield
        emo_surprise = max(0.0, min(1.0, float(pose.emotion_surprise or 0.0))) * emo_yield
        if irritation > .001:
            self._puffed_head(p, box, irritation)
        else:
            p.drawImage(box, self.parts["head_open"])
        if cuddle_eyes:
            self._cuddle_eyes(p, box)
        elif 0 < irritation < .22:
            # Ease between two slightly different native lash silhouettes right
            # at onset. Compose once, so the iris and lid share one opacity.
            self._paint_eyes(p, box, pose, blink, 0)
            with self._scratch_image(220, 66, QImage.Format_ARGB32_Premultiplied) as tile:
                with QPainter(tile) as layer:
                    layer.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                    self._paint_eyes(layer, QRectF(-100, -221, 403, 388), pose, blink, irritation)
                sx, sy = box.width()/403, box.height()/388
                p.save()
                t = irritation/.22
                p.setOpacity(t*t*(3-2*t))
                p.drawImage(QRectF(box.x()+100*sx, box.y()+221*sy, tile.width()*sx, tile.height()*sy), tile)
                p.restore()
        else:
            self._paint_eyes(p, box, pose, blink, irritation)
        if not cuddle_eyes and (emo_eye_soft > 0.01 or emo_surprise > 0.01):
            self._draw_emotion_eyes(p, box, emo_eye_soft, emo_surprise, blink)
        if emo_blush > 0.01:
            self._draw_emotion_blush(p, box, emo_blush, irritation)
        if irritation > .001 and not cuddle_eyes:
            self._draw_pinched_brows(p, box, irritation)
        elif abs(emo_brow) > 0.01 and not cuddle_eyes:
            self._draw_emotion_brows(p, box, emo_brow)
        self._paint_mouth(p, box, pose, speaking, irritation)

    def _paint_eyes(self, p, box, pose, blink, irritation):
        shifting = abs(pose.gaze_x)+abs(pose.gaze_y) > .03 or abs(pose.look_eyes) > .02
        iris_x = pose.gaze_x*.008 + pose.look_eyes*.016
        if irritation <= .001:
            if blink <= .001 and not shifting:
                return
            for bounds, _, cels in self.eyes:
                u0, v0, uw, vh = bounds
                rect = QRectF(box.x()+u0*box.width(), box.y()+v0*box.height(), uw*box.width(), vh*box.height())
                cel = cels[round(blink*(len(cels)-1))]
                if not shifting or blink >= .96:
                    p.drawImage(rect, cel)
                    continue
                def gaze_mapping(u, v):
                    # Iris travel dies away at the rim and as the lids meet.
                    weight = (1.-blink)*math.sin(math.pi*u)**2*math.sin(math.pi*v)**2
                    return (rect.x()+u*rect.width()+box.width()*iris_x*weight,
                            rect.y()+v*rect.height()+box.height()*pose.gaze_y*.005*weight)
                p.save()
                p.setRenderHint(QPainter.Antialiasing, False)
                self._warp(p, cel, gaze_mapping, columns=4, rows=4)
                p.restore()
            return
        for eye in self.sulky_eyes:
            bounds, opened, closed, line, lash, open_line, tilt, skin = eye
            u0, v0, uw, vh = bounds
            rect = QRectF(box.x()+u0*box.width(), box.y()+v0*box.height(), uw*box.width(), vh*box.height())
            p.save()
            # The lower margin of the eye textures contains cheek artwork.
            # Only the eye itself should replace the rounded cheek below it.
            eye_clip = QRectF(rect)
            if irritation > .001:
                eye_clip.setBottom(box.y()+box.height()*self.cheek_top)
            p.setClipRect(eye_clip)
            p.drawImage(rect, skin if blink < .999 else closed)
            if blink >= .999:
                p.restore()
                continue
            p.save()
            if blink > .001 or tilt:
                p.setClipPath(self._aperture(rect, line, blink, open_line, tilt, irritation), Qt.IntersectClip)
            def mapping(u, v):
                weight = math.sin(math.pi*u)**2 * math.sin(math.pi*v)**2
                x = u0+u*uw + iris_x*weight
                y = v0+v*vh + pose.gaze_y*.005*weight
                return box.x()+x*box.width(), box.y()+y*box.height()
            if shifting:
                self._warp(p, opened, mapping, columns=3, rows=4)
            else:
                p.drawImage(rect, opened)
            p.restore()
            if blink > .001 or tilt:
                def lid_mapping(u, v):
                    center = line[min(len(line)-1, round(u*(len(line)-1)))]
                    original = open_line[min(len(open_line)-1, round(u*(len(open_line)-1)))]
                    y = v+(center-original)*blink
                    if tilt:
                        y += tilt[min(len(tilt)-1, round(u*(len(tilt)-1)))]*irritation*(1-blink)
                    return rect.x()+u*rect.width(), rect.y()+y*rect.height()
                lash_fade = 1.0
                if blink > .86:
                    u_fade = min(1.0, (blink - .86) / .13)
                    lash_fade = 1.0 - u_fade*u_fade*(3 - 2*u_fade)
                if lash_fade > .005:
                    p.save()
                    p.setOpacity(lash_fade)
                    self._warp(p, lash, lid_mapping, columns=6, rows=1)
                    p.restore()
                if blink > .86:
                    # 闭合末段平滑交接至原画闭眼睫毛，底层已用无睫毛眼睑皮底消除双层睫毛重影
                    t = min(1.0, (blink - .86) / .13)
                    p.setOpacity(t*t*(3 - 2*t))
                    p.drawImage(rect, closed)
            p.restore()

    def _paint_sung_mouth(self, p, box, opening, width):
        if opening <= 0:
            return
        # The regular talk tile includes part of the jaw at the bottom. Moving
        # that whole tile into an 'oo' compresses the jaw into stray dark ink.
        # Only resample the actual painted lips, retaining the native chin.
        u,v,w,h = self.mouth_bounds
        p.save()
        p.translate(box.x()+u*box.width(),box.y()+v*box.height())
        p.scale(box.width()*w/self.mouth_open.width(),box.height()*h/self.mouth_open.height())
        contact = min(1.,opening/.15)
        p.setOpacity(contact*contact*(3.-2.*contact))
        seam = QRectF(13,22,45,21)
        p.drawImage(seam,self.pout_lip_skin,seam)
        lips = QRectF(12,15,48,31)
        widened = width*(.82+.18*opening)
        destination = QRectF(36+(lips.x()-36)*widened,
                             32+(lips.y()-32)*opening,
                             lips.width()*widened,lips.height()*opening)
        p.drawImage(destination,self.mouth_open,lips)
        p.restore()

    def _paint_mouth(self, p, box, pose: Pose, speaking, irritation):
        mouth_level = max(0.0, min(1.0, float(pose.mouth_open or 0.0)))
        mouth_from_audio = bool(pose.mouth_from_audio)
        vowel = pose.sung_vowel_width
        if pose.idle_scene == Scene.PINWHEEL and not speaking and irritation < .01:
            vowel = 1.-.61*min(1., mouth_level/.22)*pose.idle_visibility
            mouth_level = min(.83, mouth_level*1.65)
        if vowel > 0.:
            self._paint_sung_mouth(p,box,mouth_level,vowel)
            return
        if speaking and not mouth_from_audio:
            # 多谐波自然语流包络：兼顾音节轻重与词间微敛，告别单一正弦机械开合
            syllable = .5+.5*math.sin(pose.time*13.5)
            cadence = .68+.32*math.sin(pose.time*4.7+.4)
            mouth_level = max(mouth_level, .78*(syllable**.65)*cadence)
        cuddle = max(0., min(1., pose.cuddle)) * (1-irritation)
        # touch_smile includes the pickup contribution. When a pat is
        # interrupted, let one lip relax before shaping the other.
        pat = max(0., pose.touch_smile-cuddle)
        pickup = cuddle > pat
        smile, surprise = abs(cuddle-pat), pose.surprise
        emo_yield = self._emotion_yield(pose)
        # 真实声波发声张嘴期间按 mouth_calm 平滑退让嘴部情绪造型，杜绝双嘴鬼影，换气停顿自动恢复
        mouth_calm = max(0.0, min(1.0, 1.0 - mouth_level * 1.45))
        emo_smile = max(0.0, min(1.0, float(pose.emotion_smile or 0.0))) * emo_yield * mouth_calm
        emo_pout = max(0.0, min(1.0, float(pose.emotion_pout or 0.0))) * emo_yield * mouth_calm
        emo_surprise = max(0.0, min(1.0, float(pose.emotion_surprise or 0.0))) * emo_yield * mouth_calm
        emo_mouth_max = max(emo_smile, emo_pout, emo_surprise)
        if mouth_level > .015 or max(smile, surprise, emo_mouth_max) > .01 or irritation > .001:
            u, v, w, h = self.mouth_bounds
            rect = QRectF(box.x()+u*box.width(), box.y()+v*box.height(), w*box.width(), h*box.height())
            p.save()
            mask = QPainterPath()
            mask.addEllipse(rect)
            p.setClipPath(mask)
            # Stop layering the earlier expression once the pout covers it.
            underlay = 1-min(1.0, 3.5*irritation)
            existing_mouth = max(smile, surprise, float(pose.tasting or 0.0))
            emo_gate = underlay * max(0.0, 1.0 - existing_mouth * 1.5)
            has_emo_mouth = emo_mouth_max > .01 and emo_gate > .01
            if has_emo_mouth:
                if emo_pout > 0.05:
                    self._draw_emotion_pout_mouth(p, rect, emo_pout * emo_gate)
                elif emo_surprise > emo_smile + 0.05:
                    p.setOpacity(emo_surprise * emo_gate)
                    p.drawImage(rect, self.touch_mouths[1])
                elif emo_smile > 0.01:
                    p.setOpacity(min(1.0, emo_smile * 1.1) * emo_gate)
                    p.drawImage(rect, self.touch_mouths[0])
                    if emo_smile > 0.50:
                        warm_u = min(1.0, (emo_smile - 0.50) / 0.40)
                        p.setOpacity(warm_u * warm_u * (3.0 - 2.0 * warm_u) * 0.72 * emo_gate)
                        p.drawImage(rect, self.cuddle_mouth)
            if mouth_level > .015 and underlay > 0:
                open_opacity = underlay
                if has_emo_mouth and mouth_level < 0.115:
                    open_opacity *= min(1.0, (mouth_level - 0.015) / 0.10)
                p.setOpacity(open_opacity)
                p.drawImage(rect, self.mouth_skin)
                raw_mw = pose.mouth_width
                mw = 1.0 if raw_mw is None else max(0.76, min(1.18, float(raw_mw)))
                width_scale = (.82 + .18 * mouth_level) * mw
                height_comp = max(0.86, min(1.12, 1.0 + (1.0 - mw) * 0.38))
                opened_w = rect.width() * width_scale
                opened_h = min(rect.height() * 1.06, rect.height() * mouth_level * height_comp)
                opened = QRectF(rect.center().x() - opened_w / 2, rect.center().y() - opened_h / 2,
                                opened_w, opened_h)
                p.drawImage(opened, self.mouth_open)
            # Keep lip sync readable while she talks through either reaction.
            expression_weight = underlay*(1-mouth_level if speaking else 1)
            if smile > .01 and underlay > 0:
                lips = QRectF(rect)
                if speaking and pickup:
                    # Open the same painted smile around its upper lip as she
                    # speaks. One opaque mouth plate carries the whole syllable.
                    extra = rect.height()*1.30*mouth_level
                    lips.adjust(0, -.51*extra, 0, .49*extra)
                p.setOpacity(smile*(underlay if pickup else expression_weight))
                p.drawImage(lips, self.cuddle_mouth if pickup else self.touch_mouths[0])
            if surprise > .01 and expression_weight > 0:
                p.setOpacity(expression_weight*surprise)
                p.drawImage(rect, self.touch_mouths[1])
            tasting_alpha = pose.tasting
            if speaking and mouth_level > 0.08:
                # 说话开口期间平滑抑制咀嚼叠层，避免双嘴叠画抽搐；停口间隙自然恢复咀嚼
                tasting_alpha *= max(0.0, 1.0 - (mouth_level - 0.08) * 2.7)
            if tasting_alpha > (0.02 if speaking else 0.001):
                p.save()
                p.setOpacity(tasting_alpha)
                # Remove the smile from just around the lips. The source patch
                # retains the cheek shading and chin from the original painting.
                lx = rect.width()/self.mouth_open.width()
                ly = rect.height()/self.mouth_open.height()
                p.translate(rect.topLeft())
                p.scale(lx, ly)
                seam = QRectF(12, 20, 47, 24)
                p.drawImage(seam, self.pout_lip_skin, seam)
                # Keep a softly curved seal at the bottom of each chew. Both
                # corners stay attached as the lower lip drops and rounds.
                jaw = mouth_level
                p.translate(36+1.6*jaw, 30)
                width = 14.-3.2*jaw
                top = QPainterPath(QPointF(-width, -1.))
                top.cubicTo(-7., 5.-10.*jaw, 5., 5.-10.*jaw, width, -1.8)
                lips = QPainterPath(top)
                lips.cubicTo(7.8, 6.+15.*jaw, -6.9, 5.+14.*jaw, -width, -1.)
                wash = QLinearGradient(0., -3., 0., 12.)
                wash.setColorAt(0., QColor("#ce8986"))
                wash.setColorAt(.58, QColor("#edaaa1"))
                wash.setColorAt(1., QColor("#f4c1b3"))
                p.setRenderHint(QPainter.Antialiasing)
                p.fillPath(lips, wash)
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor("#ac7472"), 1.65, Qt.SolidLine, Qt.RoundCap))
                p.drawPath(top)
                p.restore()
            if irritation > .001:
                self._pout_mouth(p, rect, irritation, mouth_level if speaking else 0)
            p.restore()

    def _breath_wisp(self, p, pose, phase):
        age = abs(phase)
        side = 1 if phase > 0 else -1
        head = self.box("head_open")
        mouth_x, mouth_y = self.config["mouth"][:2]
        p.save()
        try:
            p.setWorldTransform(self._head_transform(pose), True)
            distance = 8 + 75*age*(2-age)
            p.translate(head.x()+head.width()*mouth_x+side*distance,
                        head.y()+head.height()*mouth_y+3+3*math.sin(math.pi*age)-8*age*age)
            spread = .69 + 1.00*age
            p.scale(side*spread, spread)
            p.rotate(-11*age)
            p.setOpacity(math.sin(math.pi*age)**.74)
            # A thin stream opens into a ragged, translucent curl, then disperses.
            mist = QPainterPath(QPointF(-15, 2))
            mist.cubicTo(-9, 2, -6, -1, -4, -4)
            mist.cubicTo(-2, -8, 2, -9, 6, -7)
            mist.cubicTo(11, -9, 17, -5, 16, -1)
            mist.cubicTo(20, 3, 14, 8, 9, 6)
            mist.cubicTo(4, 9, 0, 5, -3, 4)
            mist.cubicTo(-7, 2, -10, 4, -15, 2)
            gradient = QRadialGradient(QPointF(4, -1), 20)
            gradient.setColorAt(0, QColor(255, 248, 227, 246))
            gradient.setColorAt(.67, QColor(255, 247, 224, 224))
            gradient.setColorAt(1, QColor(255, 249, 231, 18))
            p.fillPath(mist, gradient)
            stroke = QPainterPath(QPointF(-19, 2))
            stroke.cubicTo(-9, 5, -8, -4, -3, -5)
            stroke.moveTo(6, -7)
            stroke.cubicTo(11, -9, 17, -5, 16, -2)
            stroke.moveTo(16, 3)
            stroke.quadTo(11, 8, 8, 6)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(133, 108, 100, 204), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(stroke)
        finally:
            p.restore()

    @staticmethod
    def _project_step(target, sweep):
        # Project the shoulders about the planted foot. Mouse contact uses
        # precisely the same matrix as the artist's head and hair layers.
        pivot = 256.-19.*sweep
        target.translate(pivot,432.)
        target.rotate(3.3*sweep)
        target.scale(1.-.125*abs(sweep),1.)
        target.translate(-pivot,-432.)

    def paint(self, p, pose, speaking=False, supersampled_mesh=False):
        self._contact_shadow(p, pose)
        self._paint_character(p, pose, speaking, supersampled_mesh=supersampled_mesh)

    def draw_neck_collar_ao(self, p, pose):
        """明制冬装下颌-白毛领动态接触 AO：仅在已有身体不透明像素内叠画冷灰蓝柔影，透明背景 0px 渗灰。"""
        if (
            pose is None
            or self.skin_variant_key != "winter_hanfu"
            or self.festival_key
        ):
            return
        anchor = self._head_transform(pose).map(QPointF(256.0, 219.5))
        bob = float(pose.bob or 0.0)
        head_angle = float(getattr(pose, "head_angle", getattr(pose, "tilt", 0.0)) or 0.0)
        dy = (anchor.y() - 219.5) + max(-3.0, min(3.0, bob * 0.25))
        nod_t = max(-1.0, min(1.0, dy / 5.5))
        lift_t = max(0.0, min(1.0, -dy / 4.5))

        cx = 256.0 + max(-14.0, min(14.0, (anchor.x() - 256.0) * 0.78))
        cy = 219.5 + max(-4.5, min(6.0, dy * 0.65))
        rx = (58.0 + max(-4.0, min(6.0, dy * 0.75))) * 0.5
        ry = (16.0 + max(-2.5, min(3.0, -dy * 0.25))) * 0.5
        rot = max(-10.0, min(10.0, head_angle * 0.45))
        collar_alpha = round(max(36.0, min(116.0, 72.0 + 36.0 * nod_t)))

        cx_neck = 256.0 + max(-8.0, min(8.0, (anchor.x() - 256.0) * 0.45))
        cy_neck = 207.5 + max(-3.0, min(2.0, dy * 0.35))
        neck_alpha = round(26.0 + 46.0 * lift_t)

        p.save()
        try:
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setCompositionMode(QPainter.CompositionMode_SourceAtop)
            p.setPen(Qt.NoPen)
            if neck_alpha > 1:
                p.save()
                p.translate(cx_neck, cy_neck)
                p.scale(18.0, 7.0)
                neck_grad = QRadialGradient(QPointF(0.0, 0.0), 1.0)
                neck_grad.setColorAt(0.0, QColor(52, 72, 92, neck_alpha))
                neck_grad.setColorAt(0.55, QColor(52, 72, 92, round(neck_alpha * 0.48)))
                neck_grad.setColorAt(1.0, QColor(52, 72, 92, 0))
                p.setBrush(neck_grad)
                p.drawEllipse(QPointF(0.0, 0.0), 1.0, 1.0)
                p.restore()
            p.save()
            p.translate(cx, cy)
            if abs(rot) > 0.01:
                p.rotate(rot)
            p.scale(rx, ry)
            grad = QRadialGradient(QPointF(0.0, 0.0), 1.0)
            grad.setColorAt(0.0, QColor(52, 72, 92, collar_alpha))
            grad.setColorAt(0.55, QColor(52, 72, 92, round(collar_alpha * 0.50)))
            grad.setColorAt(1.0, QColor(52, 72, 92, 0))
            p.setBrush(grad)
            p.drawEllipse(QPointF(0.0, 0.0), 1.0, 1.0)
            p.restore()
        finally:
            p.restore()

    def _paint_character(self, p, pose, speaking=False, supersampled_mesh=False):
        if painted_idle.active(self, pose):
            painted_idle.draw(p, self, pose)
            return
        self._foot(p, "left", pose)
        self._foot(p, "right", pose)
        p.save()
        try:
            if pose.skirt_sweep:
                self._project_step(p, pose.skirt_sweep)
            p.translate(0, pose.bob*512/300)
            self._around(p, 256, self._body_pivot_y(pose), pose.body_angle)
            if supersampled_mesh:
                # Silhouettes already live in the bilinearly filtered RGBA texture.
                # Applying vector coverage to all internal quad edges a second time
                # adds fine seams and is expensive on a supersampled Qt raster.
                p.save()
                p.setRenderHint(QPainter.Antialiasing,False)
            try:
                self._hair(p, "left_hair", pose.hair_left, pose)
                self._hair(p, "right_hair", pose.hair_right, pose)
                # At a resting endpoint keep the live idle kimono, including its exact
                # breathing and sleeve samples. Switch to the separate, opaque sleeve
                # surfaces once wrist travel is visible at this display's pixel scale.
                grip = max(pose.fufu_grip, pose.fufu_support or 0.)
                device = p.deviceTransform()
                wrist_pixels = 69 * grip * math.hypot(device.m11(), device.m12())
                holding_fufu = pose.fufu_show > 0 or wrist_pixels >= .35
                hands = None
                if pose.fufu_preparing and self._fufu_art is None:
                    from painted_day_hug import prepare
                    prepare(self)
                if holding_fufu:
                    if self._fufu_art is None:
                        from painted_day_hug import PaintedDayHug
                        pending = self._hug_preparation
                        self._fufu_art = pending.result() if pending is not None else PaintedDayHug(self)
                        self._hug_preparation = None
                    self._fufu_art.draw(p, pose, self._head_transform(pose))
                else:
                    hands = self._body(p, pose)
            finally:
                if supersampled_mesh:
                    p.restore()
            self.draw_neck_collar_ao(p, pose)
            if hands and pose.idle_scene == Scene.PINWHEEL:
                paint_idle_prop(p, pose, hands)
            self._head(p, pose, speaking)
            if hands and pose.idle_scene != Scene.PINWHEEL:
                paint_idle_prop(p, pose, hands)
            if holding_fufu and pose.tasting and hasattr(self._fufu_art, "draw_bite"):
                self._fufu_art.draw_bite(p, pose)
            if pose.huff:
                self._breath_wisp(p, pose, pose.huff)
        finally:
            p.restore()

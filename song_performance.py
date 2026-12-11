"""A short vocal performance, played by the desktop pet's ordinary layered rig."""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPicture

from motion import Pose, _curve
from render_effects import apply_directional_rim_light
from rig import PuppetRenderer
from sing_audio import BEAT_SECONDS, LOOP_SECONDS, singing_viseme


# Positive values lift the palm on either side. The phrases alternate between
# a small gesture toward the stand, a response with the free hand, the high
# note with one palm extended, and a low final note leaning into the mic.
_LEFT = ((0,2),(.7,3),(2.5,14),(5.7,4),(7.8,-2),(10.6,-4),(13.4,2),
         (16,1),(18.5,-7),(20.4,-3),(22.8,3),(25,7),(28,1),(30.5,-5),(32,2))
_RIGHT = ((0,0),(2.6,-3),(4.2,1),(7.8,2),(9.8,7),(11,10),(14.6,3),
          (16,-3),(17.4,3),(18.3,23),(19,22),(20.8,10),(22.6,2),(25.6,3),
          (27.8,-2),(30.8,-7),(32,0))
_LEAN = ((0,-.6),(2.8,-2.2),(6.7,-.7),(10.7,1.4),(14.8,.1),
         (16.6,-1.5),(18.6,.95),(22.6,.3),(25.8,1.5),(29.7,-3.7),(31.1,-3.5),(32,-.6))
_BOW = ((0,0),(27,0),(29.8,1),(30.9,.85),(32,0))


def _blink(time):
    # Three blinks of slightly different duration just before or after phrases.
    for beat, down, held, up in ((7.59,.085,.038,.16),(15.63,.10,.035,.20),(30.93,.11,.075,.20)):
        t = time - beat*BEAT_SECONDS
        if 0 <= t < down + held + up:
            if t < down:
                return .5-.5*math.cos(math.pi*t/down)
            if t < down + held:
                return 1.
            return .5+.5*math.cos(math.pi*(t-down-held)/up)
    return 0.


def performance_pose(elapsed, sound_level=None, beat_pulse=0.0, *, body_level=None, mouth_width=None):
    t = elapsed % LOOP_SECONDS
    beat = t / BEAT_SECONDS
    pulse = math.tau*beat
    sway = math.sin(pulse/8-.19*math.sin(pulse/16))
    breath = math.sin(pulse/8+.85)
    opening, accent, width = singing_viseme(t)
    pose_mouth_width = 1.0
    if mouth_width is not None:
        try:
            mw_val = float(mouth_width)
            if math.isfinite(mw_val):
                live_w = max(0.60, min(1.20, mw_val))
                pose_mouth_width = max(0.76, min(1.18, live_w))
                width = live_w
        except (TypeError, ValueError):
            pass
    motion_gain = 1.
    if sound_level is not None:
        level = min(1., max(0., sound_level))
        # A QQ song has its own phrasing. Let its live dynamics open the
        # lips even during a rest in our fallback score; retain vowel shape.
        opening = level * (.79 + .21*opening)
        # 躯干/头部/手臂/发丝律动可与快口型分离，使用慢包络 body_level 消除高频抽动
        body_lvl = level if body_level is None else min(1., max(0., float(body_level)))
        accent = body_lvl
        motion_gain = .24 + 1.14*body_lvl
    elif body_level is not None:
        body_lvl = min(1., max(0., float(body_level)))
        accent = body_lvl
        motion_gain = .24 + 1.14*body_lvl
    try:
        bp = float(beat_pulse or 0.0)
        if not math.isfinite(bp):
            bp = 0.0
    except (TypeError, ValueError):
        bp = 0.0
    bp = min(1., max(0., bp))
    # 使用平滑 tanh 替代硬符号跳变，消除 sway 过零瞬间躯干角度突然反跳
    sway_dir = math.tanh(sway * 2.5)
    def left(at):
        return _curve(at % 32, _LEFT)
    def right(at):
        return _curve(at % 32, _RIGHT)
    la, ra, bow = left(beat), right(beat), _curve(beat,_BOW)
    # Joint rotations are local. A progressively delayed root-to-tip wave lets
    # the ends drift past the reversal while the roots stay on the hair bows.
    def tail(side):
        return tuple(motion_gain*(amount*math.sin(pulse/8-lag)+side*.50*math.sin(pulse/4-lag-.36))
                     for amount,lag in ((2.7,.62),(2.25,.96),(1.65,1.34),(1.0,1.79)))

    return Pose(
        time=t, breath=breath, body_angle=motion_gain*(_curve(beat,_LEAN)+.76*sway)+.45*bp*sway_dir,
        bob=-.44*breath+motion_gain*.28*math.cos(pulse/2+.3)+.55*bp,
        head_angle=-1.5+motion_gain*(-.92*sway+.68*math.cos(pulse/4-.36)-1.4*bow)-1.15*bp,
        head_x=-1.15+.36*sway-1.25*bow, head_y=-.3*breath+.42*accent+2.7*bow+1.45*bp,
        turn=0., blink=_blink(t), mouth_open=opening, mouth_width=pose_mouth_width, sung_vowel_width=width,
        hair_left=tail(1), hair_right=tail(-1),
        gesture_l=-la*motion_gain-2.2*bp, gesture_r=ra*motion_gain+2.6*bp,
        wrist_l=.28*left(beat-.30)+1.2*math.sin(pulse/4-.2)-3.5*bow+1.8*bp,
        wrist_r=-.25*right(beat-.34)-1.4*math.sin(pulse/8-.73)+2.2*bow-1.8*bp,
        sleeve_left=-.20*left(beat-.48)-1.1*bp, sleeve_right=.21*right(beat-.51)+1.1*bp,
        cloth_l=.16*left(beat-.60)+.63*math.sin(pulse/8-.92)+1.35*bp,
        cloth_r=-.18*right(beat-.64)-.58*math.sin(pulse/8-1.24)-1.35*bp)


def _stand():
    """Stationary stage prop in the same 512-unit art space as the character."""
    drawing = QPicture()
    p = QPainter(drawing)
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)

    def line(x, y, x2, y2, color, width):
        p.setPen(QPen(QColor(color),width,Qt.SolidLine,Qt.RoundCap,Qt.RoundJoin))
        p.drawLine(QPointF(x,y),QPointF(x2,y2))

    def alloy(x,y,x2,y2,width):
        line(x,y,x2,y2,"#57656c",width)
        line(x-.12,y-.15,x2-.12,y2-.15,"#a0c3bb",width*.62)
        line(x-.52,y-.38,x2-.52,y2-.38,"#e0e9da",width*.19)

    # A compact tripod with staggered feet reads on dark and light desktops.
    for x,y in ((121,469),(94,486),(145,488)):
        alloy(118,460,x,y,3.7)
        line(x-1.0,y,x+1.4,y+.5,"#596671",3.8)
    alloy(118,462,118,285,5.1)
    line(116.9,368,119.1,368,"#667a7c",6.3)
    line(116.9,364,119.1,364,"#8aaba8",5.8)
    alloy(105,292,200,232,3.9)
    line(103,293,109,289,"#728589",5.1)
    p.setBrush(QColor("#839c98"))
    p.setPen(QPen(QColor("#59686f"),1.1))
    p.drawEllipse(QPointF(118,284),4.4,4.4)
    p.setBrush(QColor("#d7ded1"))
    p.drawEllipse(QPointF(117.9,283.8),1.6,1.6)

    # A small stage microphone. The local X axis runs along its shaft and
    # grille, so every ink seam follows the boom angle. The tip ends just
    # below her cheek and leaves the original mouth and eyes visible.
    p.translate(197,234)
    p.rotate(-34)
    grip = QPainterPath(QPointF(-3,-2.8))
    grip.quadTo(-5,0,-3,2.7)
    grip.lineTo(14.5,4.1)
    grip.lineTo(14.5,-4.1)
    grip.closeSubpath()
    enamel = QLinearGradient(0,-4,0,4)
    for pos,color in ((0,"#9bb4b0"),(.32,"#c0d5c8"),(.72,"#7c9d9e"),(1,"#627882")):
        enamel.setColorAt(pos,QColor(color))
    p.setBrush(enamel)
    p.setPen(QPen(QColor("#576271"),1.2))
    p.drawPath(grip)
    p.drawLine(QPointF(9.8,-3.6),QPointF(9.8,3.6))
    grille = QRectF(12,-7.3,17.8,14.6)
    ink = QLinearGradient(17,-7,20,7)
    for pos,color in ((0,"#d7dcda"),(.32,"#b1b7bd"),(.7,"#8b909e"),(1,"#697483")):
        ink.setColorAt(pos,QColor(color))
    p.setBrush(ink)
    p.drawRoundedRect(grille,6.5,6.5)
    bounds = QPainterPath()
    bounds.addRoundedRect(grille.adjusted(1.2,1.2,-1.2,-1.2),5.1,5.1)
    p.setClipPath(bounds)
    for x in range(4,39,3):
        line(x,-7,x+8,7,"#849099",.62)
        line(x,7,x+8,-7,"#bdc5c4",.65)
    p.setClipping(False)
    line(13.2,-4.5,13.2,4.5,"#79858b",1.5)
    p.end()
    return drawing


class SongPerformance:
    def __init__(self, assets_dir, puppet=None):
        self.puppet = puppet if puppet is not None else PuppetRenderer(assets_dir)
        self.stand = _stand()
        self._rim_buffers = {}
        self._char_buf: QImage | None = None

    def _borrow_char_image(self, pw: int, ph: int, density: float) -> QImage:
        """复用离屏角色画布缓冲，消除唱歌模式每帧 2x 超采样 QImage 堆分配。"""
        buf = self._char_buf
        if buf is None or buf.width() != pw or buf.height() != ph:
            buf = QImage(pw, ph, QImage.Format_ARGB32_Premultiplied)
            self._char_buf = buf
        buf.setDevicePixelRatio(density)
        buf.fill(Qt.transparent)
        return buf

    def clear_buffers(self):
        """显式释放唱歌场景的方向性轮廓微光与角色离屏工作缓冲。"""
        self._rim_buffers.clear()
        self._char_buf = None

    def render(
        self,
        size,
        elapsed,
        dpr=1.,
        sound_level=None,
        beat_pulse=0.0,
        lighting_profile=None,
        *,
        body_level=None,
        mouth_width=None,
    ):
        size = max(64, int(size))
        dpr = max(1., min(4., float(dpr)))
        density = max(2., dpr)
        pw, ph = round(size * density), round((size + 14) * density)
        image = QImage(pw, ph, QImage.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(density)
        image.fill(Qt.transparent)
        pose = performance_pose(
            elapsed,
            sound_level,
            beat_pulse=beat_pulse,
            body_level=body_level,
            mouth_width=mouth_width,
        )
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
            image = image.scaled(round(size * dpr), round((size + 14) * dpr),
                                 Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        image.setDevicePixelRatio(dpr)
        return image

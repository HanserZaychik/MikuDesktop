"""Hand-authored night and morning gestures on the desktop puppet's original head."""
import math
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath

from motion import Pose, _curve, _smooth


BEDTIME_SECONDS = 5.4
WAKE_SECONDS = 4.6
# Original 1254px body-illustration coordinates, before the rig's crop.
_LEFT_CROP = (84,275)
_RIGHT_CROP = (759,275)
_SHOULDER = (458,305)
_WRIST = (225,435)
_KNUCKLE = (159,467)


def _festival_sleeve(rig, source, index):
    """Retain the open or rubbing hand while transferring its registered sleeve print."""
    from festival_costume import shade_fabric
    # All three cels use the same cuff registration. The third is the folded
    # left hand. Exclude the whole hand opening including the space between fingers.
    skin = QPainterPath(QPointF(0, 117))
    skin.lineTo(124, 125)
    skin.cubicTo(145, 133, 163, 166, 169, 197)
    skin.cubicTo(145, 211, 133, 241, 110, 250)
    skin.lineTo(0, 250)
    skin.closeSubpath()
    fabric = QImage(source.size(), QImage.Format_Grayscale8)
    fabric.fill(255)
    with QPainter(fabric) as painter:
        painter.setRenderHint(QPainter.Antialiasing)
        if index == 1:
            painter.translate(source.width(), 0)
            painter.scale(-1, 1)
        painter.fillPath(skin, QColor("black"))
    from festival_costume import fabric_key_for_rig
    sleeve = shade_fabric(source, fabric_key_for_rig(rig), fabric)
    origin_x = (_RIGHT_CROP if index == 1 else _LEFT_CROP)[0] - 50
    embroidery = rig.parts["body"].copy(origin_x, _LEFT_CROP[1]-108, source.width(), source.height())
    fabric.reinterpretAsFormat(QImage.Format_Alpha8)
    embroidery.setAlphaChannel(fabric)
    with QPainter(sleeve) as painter:
        painter.setCompositionMode(QPainter.CompositionMode_SourceAtop)
        painter.drawImage(0, 0, embroidery)
    return sleeve


def _bedtime(t):
    reach = _curve(t, ((0,0),(.72,0),(1.12,.09),(1.67,.91),(1.94,1),
                       (3.58,1),(4.10,.76),(4.72,.05),(5,0)))
    tired = _curve(t, ((0,0),(.62,.48),(1.12,.70),(1.41,.42),(1.89,.92),
                       (2.12,1),(3.57,1),(4.26,.78),(4.64,.63),(5.28,1)))
    slump = _curve(t, ((0,0),(.92,.42),(1.84,.78),(2.20,1),(3.70,1),
                       (4.58,.42),(5.4,.59)))
    rub = _smooth((t-1.91)/.26) * _smooth((3.62-t)/.25)
    phase = (t-1.99)*math.tau/.70
    rock = math.sin(phase)*rub
    hair = math.sin(math.pi*slump)
    pose = Pose(time=t, blink=tired, head_angle=-5.2*slump-.55*rock,
                head_x=-1.05*slump, head_y=3.35*slump+.35*rock,
                body_angle=-1.18*slump, bob=1.10*slump,
                hair_left=(-.42*slump,-.7*hair,-.65*hair,-.5*hair),
                hair_right=(.48*slump,.76*hair,.69*hair,.59*hair))
    curl = _smooth((t-.88)/.67) * _smooth((4.89-t)/.67)
    return pose, (reach*118., -3.4*slump), curl, rub, phase


def _wake(t):
    def arm(delay):
        return _curve(t-delay,((0,0),(.32,0),(.66,-8),(1.09,28),(1.66,70),
                               (2.02,81),(2.58,80),(2.91,73),(3.63,31),
                               (4.09,-3),(4.47,0)))
    stretch = _curve(t,((0,0),(.5,-.25),(1.14,.28),(1.93,1),(2.58,1),
                        (3,.80),(3.84,-.1),(4.5,0)))
    lids = _curve(t,((0,1),(.52,.81),(.84,.55),(1.38,.94),(1.71,1),
                     (2.63,1),(3.13,.63),(3.63,.12),(3.93,0)))
    inhale = max(0.,stretch)
    tilt = _curve(t,((0,-2.5),(.62,-4.6),(1.92,3.6),(2.55,4.2),(3.61,.6),(4.6,0)))
    ripple = math.sin(math.pi*stretch)
    pose = Pose(time=t, blink=lids, body_angle=tilt*.47, head_angle=tilt,
                head_y=2.1*(1-_smooth(t/1.34))-2.9*stretch, bob=-3.0*stretch,
                mouth_open=.44*inhale, sung_vowel_width=1.-.31*inhale,
                left_foot_y=-.65*inhale, right_foot_y=-.55*inhale,
                left_foot_angle=-1.4*inhale, right_foot_angle=1.2*inhale,
                hair_left=(-.87*stretch,-1.4*ripple,-.95*ripple,-.66*ripple),
                hair_right=(1.1*stretch,1.36*ripple,1.07*ripple,.72*ripple))
    return pose, (arm(.08), arm(0)), 0., 0., 0.


def _resolve_image_path(path: Path) -> Path:
    """原 PNG 缺失时自动回退读取同名 WebP。"""
    if path.is_file():
        return path
    webp = path.with_suffix(".webp")
    return webp if webp.is_file() else path


def _load_skin_sleep_sleeves(puppet) -> QImage | None:
    """非节日态下优先加载皮肤原生 1233×1584 入睡过渡图集（顶部无袖体 + 底部 3 格原生袖）。"""
    if getattr(puppet, "festival_key", ""):
        return None
    raw = getattr(puppet, "skin_assets_dir", None)
    skin_dir = Path(raw) if raw else None
    if skin_dir is None:
        variant = getattr(puppet, "skin_variant_key", "")
        if isinstance(variant, str) and variant.strip():
            cand = Path(puppet.directory) / "skins" / variant.strip()
            if cand.is_dir():
                skin_dir = cand
    if skin_dir is None:
        return None
    path = skin_dir / "sleep_sleeves.webp"
    if not path.is_file():
        return None
    atlas = QImage(str(path))
    if atlas.isNull() or atlas.size().toTuple() != (1233, 1584):
        return None
    return atlas.convertToFormat(QImage.Format_ARGB32_Premultiplied)


class SleepTransition:
    def __init__(self, puppet):
        self.puppet = puppet
        skin_atlas = _load_skin_sleep_sleeves(puppet)
        if skin_atlas is not None:
            self.body = skin_atlas.copy(0, 0, 1154, 1071)
            self.arms = tuple(skin_atlas.copy(411 * i, 1071, 411, 513) for i in range(3))
        else:
            atlas = QImage(str(_resolve_image_path(Path(puppet.directory)/"sleep-sleeves.png")))
            if atlas.size().toTuple() != (1233,1584):
                raise ValueError("Missing registered sleep-transition sleeves")
            atlas = atlas.convertToFormat(QImage.Format_ARGB32_Premultiplied)
            self.body = atlas.copy(0,0,1154,1071)
            self.arms = tuple(atlas.copy(411*i,1071,411,513) for i in range(3))
            from festival_costume import fabric_key_for_rig
            if fabric_key_for_rig(puppet):
                from festival_costume import bare_garment
                self.body = bare_garment(puppet)
                self.arms = tuple(_festival_sleeve(puppet, arm, index) for index, arm in enumerate(self.arms))
        self.box = puppet.box("body")
        self.eyes = QImage(str(_resolve_image_path(Path(puppet.directory)/"sleep-eyelids.png"))).convertToFormat(
            QImage.Format_ARGB32_Premultiplied)
        if self.eyes.size().toTuple() != (1140,462):
            raise ValueError("Missing registered slow eyelids")

    def _head(self, p, pose):
        rig = self.puppet
        rig._head(p,replace(pose,blink=0.),False)
        if pose.blink <= 0:
            return
        p.save()
        p.setWorldTransform(rig._head_transform(pose),True)
        head = rig.box("head_open")
        p.translate(head.topLeft())
        p.scale(head.width()/403,head.height()/388)
        level = 35.*pose.blink
        first = int(level)
        for step,opacity in ((first,1.),(min(35,first+1),level-first)):
            if opacity <= 0:
                continue
            p.setOpacity(opacity)
            for native in (QRectF(108,223,71,69),QRectF(228,222,65,68)):
                src = native.translated(-105+190*(step%6),-218+77*(step//6))
                p.drawImage(native,self.eyes,src)
        p.restore()

    def _original(self,x,y):
        return (self.box.left() + (x-50)*self.box.width()/1154,
                self.box.top() + (y-108)*self.box.height()/1071)

    def _arm_mapping(self, side, lift, target, contact, stretch):
        ox,oy = _LEFT_CROP if side==0 else _RIGHT_CROP
        sx,sy = self._original(*_SHOULDER)
        wx,wy = self._original(*_WRIST)
        angle = math.radians(lift)
        sine,cosine = math.sin(angle),math.cos(angle)
        hang = math.radians(lift - min(56.,max(0.,lift)*.64))
        hs,hc = math.sin(hang),math.cos(hang)
        # The first centimetre of the cuff follows the wrist; the rest of its
        # hanging panel bends under gravity while the arm passes the shoulder.
        gather = 1.-.28*_smooth(lift/115.)
        def point(x,y):
            u = (x-sx)/(wx-sx)
            line_y = sy+(wy-sy)*u
            depth = y-line_y
            dx,dy = x-sx,line_y-sy
            base_x = sx + cosine*dx - sine*dy
            base_y = sy + sine*dx + cosine*dy
            firm = depth if depth < 0 else 8.5*(1.-math.exp(-depth/8.5))
            soft = (depth-firm)*gather
            return base_x-sine*firm-hs*soft, base_y+cosine*firm+hc*soft
        kx,ky = point(*self._original(*_KNUCKLE))
        offset_x,offset_y = (target.x()-kx)*contact,(target.y()-ky)*contact
        def mapping(u,v):
            raw_x = ox+411*u
            if side:
                raw_x = 1254-raw_x
            x,y = self._original(raw_x,oy+513*v)
            px,py = point(x,y)
            weight = _smooth((sx-x)/(sx-wx))
            # On waking she lifts her shoulders first, then extends her bent
            # elbows into a wide V. The palm and cuff travel together at the tip.
            elbow = math.sin(math.pi*weight)
            px += weight*offset_x - stretch*(23.*weight+6.*elbow)
            py += weight*offset_y - stretch*(35.*weight+4.*elbow)
            return (512-px if side else px),py
        return mapping

    def render(self, kind, size, elapsed, dpr=1.):
        t = max(0.,float(elapsed))
        if kind == "bedtime":
            pose, arms, curl, rub, phase = _bedtime(min(BEDTIME_SECONDS,t))
        elif kind == "wake":
            pose, arms, curl, rub, phase = _wake(min(WAKE_SECONDS,t))
        else:
            raise ValueError(f"Unknown sleep transition: {kind}")
        size = max(64,int(size))
        dpr = max(1.,min(4.,float(dpr)))
        density = max(2.,dpr)
        image = QImage(round(size*density),round((size+14)*density),QImage.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(density)
        image.fill(Qt.transparent)
        p = QPainter(image)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.translate(0,5)
        p.scale(size/512,size/512)
        rig = self.puppet
        rig._foot(p,"left",pose)
        rig._foot(p,"right",pose)
        p.translate(0,pose.bob*512/300)
        rig._around(p,256,rig._body_pivot_y(pose),pose.body_angle)
        p.setRenderHint(QPainter.Antialiasing,False)
        rig._hair(p,"left_hair",pose.hair_left,pose)
        rig._hair(p,"right_hair",pose.hair_right,pose)
        p.drawImage(self.box,self.body)
        p.setRenderHint(QPainter.Antialiasing,True)
        ao_fn = getattr(rig, "draw_neck_collar_ao", None)
        if callable(ao_fn):
            ao_fn(p, pose)
        self._head(p,pose)
        # The small arc is attached to the actual eyelid after head rotation.
        # The sleeve reaches the cheek slightly before the knuckles begin rubbing.
        eye = rig._head_transform(pose).map(QPointF(225,176))
        eye += QPointF(2.7*math.sin(phase)*rub,1.65*math.cos(phase)*rub)
        p.setRenderHint(QPainter.Antialiasing,False)
        for side, lift in enumerate(arms):
            contact = _smooth((lift-46)/64) if kind=="bedtime" and side==0 else 0.
            stretch = _smooth(lift/80.) if kind=="wake" else 0.
            mapping = self._arm_mapping(side,lift,eye,contact,stretch)
            texture = self.arms[side]
            if side == 0 and curl:
                if curl >= 1.:
                    texture = self.arms[2]
                else:
                    # Interpolate only the small registered hand patch.
                    texture = texture.copy()
                    patch = QPainter(texture)
                    patch.setCompositionMode(QPainter.CompositionMode_Source)
                    patch.setOpacity(curl)
                    patch.drawImage(12,122,self.arms[2],12,122,160,135)
                    patch.end()
            rig._warp(p,texture,mapping,columns=8,rows=10)
        p.end()
        if density != dpr:
            image = image.scaled(round(size*dpr),round((size+14)*dpr),
                                 Qt.IgnoreAspectRatio,Qt.SmoothTransformation)
        image.setDevicePixelRatio(dpr)
        return image

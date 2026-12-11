"""Painted swing poses projected along a fore-and-aft pendulum arc."""
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path
from zipfile import ZipFile

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen

from festival_costume import fabric_key_for_rig, shade_fabric


SWING_PERIOD = 3.90
STAGE = 512.
PAINT_CENTER = QPointF(362., 583.)
from app_paths import app_root
DEFAULT_ARCHIVE = app_root() / "assets/swing/swing-cels.zip"
FORMAT = QImage.Format_ARGB32_Premultiplied


@lru_cache(maxsize=3)
def _registration(path):
    with ZipFile(path) as bank:
        return json.loads(bank.read("registration.json"))


@dataclass(frozen=True)
class SwingFrame:
    index: int
    scale: float
    seat_y: float
    marks: dict

    def project(self, point):
        return QPointF(256.,self.seat_y)+(point-PAINT_CENTER)*self.scale

    def mark(self, name):
        return self.project(QPointF(*self.marks[name]))


def _frame(elapsed, registration):
    t = max(0., float(elapsed))
    # Ease out of being put on the seat during the first half-second.
    start = min(1.,t/.6)
    phase = t*(start*(2.-start))*math.tau/SWING_PERIOD
    travel = math.sin(phase)
    angle = .54*travel
    depth = 288.*math.sin(angle)
    zoom = 1370./(1370.-depth)
    # Both ends climb above the low middle of the arc. The painted body
    # supplies most of the perspective change, particularly the tilted
    # face, rounded knees, overlapping hems and rotation of the shoes.
    seat_y = 401. - 301.*(1.-math.cos(angle)) + .095*depth
    index = round(phase/math.tau*len(registration)) % len(registration)
    return SwingFrame(index, .56*zoom, seat_y, registration[index])


def swing_head_anchor(size, elapsed):
    crown = _frame(elapsed,_registration(DEFAULT_ARCHIVE)).mark("tuft-top")*(size/STAGE)
    return QPoint(round(crown.x()),round(crown.y()))


def swing_rider_contact(size, elapsed, point):
    factor = max(1,size)/STAGE
    frame = _frame(elapsed,_registration(DEFAULT_ARCHIVE))
    source = (QPointF(point)/factor-QPointF(256.,frame.seat_y))/frame.scale+PAINT_CENTER
    marks=frame.marks
    crown,chin=QPointF(*marks["tuft-top"]),QPointF(*marks["chin"])
    left,right=marks["left-temple"][0],marks["right-temple"][0]
    # Match the moving painted head to the existing standing touch matte.
    # Below the jaw the torso and the shoes span a different range.
    x=256.+(source.x()-(left+right)*.5)*175./max(1.,right-left)
    if source.y()<=chin.y():
        y=10.+(source.y()-crown.y())*173./max(1.,chin.y()-crown.y())
    else:
        toe=max(marks["left-toe"][1],marks["right-toe"][1],608.)
        y=183.+(source.y()-chin.y())*304./max(1.,toe-chin.y())
    return QPointF(max(12.,min(500.,x))*factor,5.+max(4.,min(490.,y))*factor)


def _suspension(painter, anchor, grip):
    """Draw the part of each swinging cord above the painted grip."""
    v=grip-anchor
    length=max(1.,math.hypot(v.x(),v.y()))
    tangent=v/length
    normal=QPointF(-tangent.y(),tangent.x())
    for color,width in (("#82684f",4.),("#d9bd87",2.7)):
        painter.setPen(QPen(QColor(color),width,Qt.SolidLine,Qt.RoundCap))
        painter.drawLine(anchor,grip)
    painter.setPen(QPen(QColor("#a88963"),.85))
    for distance in range(8,round(length),8):
        at=anchor+distance*tangent
        painter.drawLine(at-normal,at+normal+1.8*tangent)
    x=anchor.x()
    painter.setPen(QPen(QColor("#866f59"),1.))
    painter.setBrush(QColor("#c8b18f"))
    painter.drawRoundedRect(QRectF(x-5.,-2.,10.,6.),2.,2.)
    painter.setBrush(QColor("#eadac0"))
    painter.drawEllipse(anchor,3.25,3.35)
    painter.setBrush(QColor("#997c61"))
    painter.drawEllipse(anchor,1.1,1.15)


class SwingPerformance:
    def __init__(self, assets_dir, puppet=None):
        self._path=Path(assets_dir)/"swing/swing-cels.zip"
        self.registration=_registration(self._path)
        self.bank=ZipFile(self._path)
        self.cache=OrderedDict()
        self._last_frame_key=None
        self._last_frame_image=None
        self.festival=fabric_key_for_rig(puppet) or ""

    def close(self):
        """显式关闭 ZipFile 句柄并释放缓存帧，避免长期占用资产文件。"""
        self.cache.clear()
        self._last_frame_key=None
        self._last_frame_image=None
        bank, self.bank = self.bank, None
        if bank is not None:
            try:
                bank.close()
            except OSError:
                pass

    def _read(self, part, index):
        if self.bank is None:
            self.bank = ZipFile(self._path)
        data=self.bank.read(f"{part}/{index:03d}.webp")
        image=QImage.fromData(data,"WEBP")
        if image.isNull():
            raise ValueError(f"Invalid painted swing cel {part}/{index:03d}")
        return image

    def _image(self, part, frame):
        key=(part,frame.index)
        if key not in self.cache:
            image=self._read(part,frame.index)
            if part in ("body","body-small") and self.festival:
                # The material matte is in sheet coordinates. Translate its
                # compact rectangle into the cropped character texture.
                bx,by,bw,bh=frame.marks["body"]
                fx,fy,_,_=frame.marks["fabric"]
                matte=QImage(bw,bh,QImage.Format_Grayscale8)
                matte.fill(0)
                with QPainter(matte) as p:
                    p.drawImage(fx-bx,fy-by,self._read("fabric",frame.index))
                image=shade_fabric(image,self.festival,matte)
            self.cache[key]=image.convertToFormat(FORMAT)
            if len(self.cache)>12:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        return self.cache[key]

    def render(self, size, elapsed, dpr=1., *, pose=None, speaking=False):
        size=max(64,int(size))
        dpr=max(1.,min(4.,float(dpr)))
        frame=_frame(elapsed,self.registration)
        blink=max(getattr(pose,"blink",0.),1.-abs((elapsed+.49)%4.66-.13)/.13)
        smiling=getattr(pose,"touch_smile",0.)>.56
        pout=getattr(pose,"irritation",0.)>.32
        mouth=max(0., min(1., float(getattr(pose,"mouth_open",0.) or 0.)))
        mouth_from_audio=bool(getattr(pose,"mouth_from_audio",False))
        layers=["body"]
        if pout:
            layers.append("pout")
        if blink>.50 or smiling and not pout:
            layers.append("eyes")
        if not pout:
            if mouth_from_audio:
                if mouth > 0.12:
                    layers.append("mouth")
            elif speaking:
                # 荡秋千期间 Pose.mouth_open 恒为 0，叠合自然语流包络驱动韵律张合口型
                syllable = max(0., 0.5 + 0.5 * math.sin(elapsed * 13.5))
                cadence = 0.68 + 0.32 * math.sin(elapsed * 4.7 + 0.4)
                effective_mouth = max(mouth, 0.78 * (syllable ** 0.65) * cadence)
                if effective_mouth > 0.15:
                    layers.append("mouth")
        render_key=(size, round(dpr, 3), frame.index, round(frame.seat_y, 2), round(frame.scale, 4), tuple(layers), self.festival)
        if render_key == self._last_frame_key and self._last_frame_image is not None:
            return self._last_frame_image
        image=QImage(round(size*dpr),round((size+14)*dpr),FORMAT)
        image.setDevicePixelRatio(dpr)
        image.fill(Qt.transparent)
        with QPainter(image) as p:
            p.setRenderHints(QPainter.Antialiasing|QPainter.SmoothPixmapTransform)
            p.scale(size/STAGE,size/STAGE)
            for label,sign in (("left",-1.),("right",1.)):
                _suspension(p,QPointF(256.+sign*58.,4.),frame.mark(label+"-grip"))
            p.translate(256.,frame.seat_y)
            p.scale(frame.scale,frame.scale)
            p.translate(-PAINT_CENTER)
            for layer in layers:
                bounds=QRectF(*frame.marks[layer])
                texture=("body-small" if layer=="body" and size*dpr*.63/STAGE<=.625 else layer)
                p.drawImage(bounds,self._image(texture,frame))
        self._last_frame_key=render_key
        self._last_frame_image=image
        return image

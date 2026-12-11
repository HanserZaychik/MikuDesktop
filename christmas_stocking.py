"""A Christmas stocking suspended from the sleeping scene's near footboard."""
from functools import lru_cache
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen

from app_paths import app_root
from sleep_performance import bed_transform


GIFT_SECONDS = 1.65
_ART = app_root() / "assets" / "christmas-stocking"
_PIN = QPointF(1420, 581)
_LOOP = QPointF(856, 52)
_SCALE = .29
_SHEET = QRectF(0, 0, 1024, 1536)


@lru_cache(maxsize=2)
def _drawing(name):
    image = QImage(str(_ART / (name + ".webp")))
    if image.isNull():
        raise ValueError(f"Missing Christmas stocking artwork: {name}")
    return image.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def _smooth(value):
    value = max(0., min(1., value))
    return value*value*(3-2*value)


def _placement(size, angle=0., swell=0., bounce=0.):
    view = bed_transform(size)
    view.translate(_PIN.x(), _PIN.y())
    view.rotate(angle)
    view.scale(_SCALE*(1+.15*swell-.035*bounce), _SCALE*(1-.03*swell+.04*bounce))
    view.translate(-_LOOP.x(), -_LOOP.y())
    return view


def stocking_bounds(size):
    """Resting cloth bounds in pet-local coordinates, excluding the approach arc."""
    return _placement(size).mapRect(QRectF(73, 24, 827, 1490))


def stocking_hit(size, point):
    """Accept the visible cloth plus a small tolerance for sway and tiny sizes."""
    bounds = stocking_bounds(size)
    point = QPointF(point)
    if not bounds.adjusted(-4, -4, 4, 4).contains(point):
        return False
    image = _drawing("stocking")
    transform, ok = _placement(size).inverted()
    if not ok:
        return False
    # Sample neighbours in logical pixels so the click target remains usable
    # even when the pet is set to her minimum size.
    for dx, dy in ((0,0),(-3,0),(3,0),(0,-3),(0,3)):
        local = transform.map(point + QPointF(dx,dy))
        px = math.floor(local.x()*image.width()/_SHEET.width())
        py = math.floor(local.y()*image.height()/_SHEET.height())
        if image.valid(px, py) and image.pixelColor(px, py).alpha() >= 50:
            return True
    return False


@lru_cache(maxsize=1)
def _opening():
    # The ellipse follows the embroidered cuff's front edge. The parcel
    # passes behind that lip and in front of the dark back of the opening.
    path = QPainterPath(QPointF(-1100, -1100))
    path.lineTo(1900, -1100)
    path.lineTo(1900, 218)
    path.lineTo(839, 249)
    path.cubicTo(722, 290, 512, 329, 298, 280)
    path.lineTo(-1100, 249)
    path.closeSubpath()
    return path


def paint_stocking(painter, size, elapsed, *, filled=False, gift_age=None):
    """Paint on the pet after the bed. A missing age shows the persisted state."""
    age = max(0., gift_age) if filled and gift_age is not None else None
    arriving = age is not None and age < GIFT_SECONDS
    drop = _smooth((age-.04)/.91) if arriving else 1.
    swell = _smooth((age-.66)/.5) if arriving else float(filled)
    impact = max(0., age-.70) if arriving else 0.
    bounce = math.sin(impact*14)*math.exp(-impact*5.5) if impact else 0.
    angle = 1.2*math.sin(elapsed*1.10) + .34*math.sin(elapsed*1.76) + 3.8*bounce

    painter.save()
    painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    painter.setWorldTransform(_placement(size, angle, swell, bounce), True)
    painter.drawImage(_SHEET, _drawing("stocking"))
    if filled:
        painter.save()
        painter.setClipPath(_opening(), Qt.IntersectClip)
        painter.setOpacity(_smooth(age/.22) if arriving else 1.)
        # The package glides in from above the blanket, dips, then settles
        # with its ribbon still peeking out when the scene is reopened.
        painter.translate(554-200*(1-drop), 195-442*(1-drop)+38*bounce)
        painter.rotate(-9.-15*(1-drop)+2*bounce)
        painter.drawImage(QRectF(-207, -222, 414, 444), _drawing("parcel"))
        painter.restore()
    painter.restore()

    # A small fixed brass button registers the loop against the bed rail.
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setWorldTransform(bed_transform(size), True)
    painter.setPen(QPen(QColor("#8c7060"), 2.4))
    painter.setBrush(QColor("#d7ae76"))
    painter.drawEllipse(_PIN, 7.8, 7.8)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#f7dfac"))
    painter.drawEllipse(_PIN+QPointF(-2,-2), 2.8, 2.8)
    painter.restore()

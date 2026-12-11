"""Painting and registration for the little pivot step at the hem of Miku's kimono."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath, QTransform

from motion import Pose
from .skirt_lining import tint_lining
from .skirt_step import Drawing, KEYS, sample
from .skirt_step_cloth import garment_point, paint_garment


@lru_cache(maxsize=7)
def _lining(directory: Path, festival_key) -> QImage:
    image = QImage(str(directory.parent/"art-source"/"skirt-step"/"turn-lining.png"))
    if image.size().toTuple() != (1680,936):
        raise ValueError("Skirt turn lining drawing is missing or unregistered")
    image = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    # Clear the artist's pale leg guide between the two rolled hems. The
    # actual ankle is animated independently behind this opening.
    opening = QPainterPath(QPointF(905,828))
    opening.cubicTo(920,783,942,712,954,690)
    opening.cubicTo(982,680,1033,638,1080,632)
    opening.cubicTo(1061,692,1017,777,995,819)
    opening.lineTo(991,855)
    opening.lineTo(900,855)
    opening.closeSubpath()
    with QPainter(image) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.setCompositionMode(QPainter.CompositionMode_Clear)
        p.fillPath(opening,Qt.black)
    cropped = image.copy(63,46,1481,844).scaledToWidth(660,Qt.SmoothTransformation)
    return tint_lining(cropped,festival_key)


def _upper(d: Drawing) -> QTransform:
    tr = QTransform()
    tr.translate(d.weight,d.dip)
    tr.translate(256,330)
    tr.rotate(d.lean)
    tr.translate(-256,-330)
    return tr


def _pose(d: Drawing) -> Pose:
    k = d.hair
    return Pose(blink=d.eyelid,
                hair_left=(2.2*k,3.2*k,2.5*k,1.8*k),
                hair_right=(1.8*k,2.5*k,2.4*k,2.0*k))


def _head_mount(upper: QTransform) -> QTransform:
    # Keep the jaw on the moving neckline while the standing face stays frontal.
    neck = QPointF(256.,219.)
    offset = upper.map(neck) - neck
    return QTransform.fromTranslate(offset.x(),offset.y())


def _paint_lining(p,rig,d):
    if d.lift < .01:
        return
    image = _lining(rig.directory,getattr(rig,"festival_key",None))
    # The directional folds are already drawn in perspective. Swing this
    # layer from its concealed waistband; its embroidery retains one scale.
    width = 232.
    height = width*image.height()/image.width()
    p.save()
    p.translate(275.-43.*d.lift,306.+10.*d.lift)
    p.rotate(-10.+4.*d.trail)
    p.drawImage(QRectF(-.68*width,0.,width,height),image)
    p.restore()


def paint(painter: QPainter, rig, d: Drawing):
    from tools.skirt_step_shoes import draw_shoe
    for left, foot in ((False,d.right),(True,d.left)):
        draw_shoe(painter,rig,left,foot.yaw,foot.heel,foot.x,foot.y)
    upper = _upper(d)
    head = _head_mount(upper)
    painter.save()
    painter.setWorldTransform(head,True)
    painter.setRenderHint(QPainter.Antialiasing,False)
    pose = _pose(d)
    rig._hair(painter,"right_hair",pose.hair_right,pose)
    rig._hair(painter,"left_hair",pose.hair_left,pose)
    painter.restore()
    painter.save()
    painter.setWorldTransform(upper,True)
    painter.setRenderHint(QPainter.Antialiasing,False)
    _paint_lining(painter,rig,d)
    paint_garment(painter,rig,d)
    painter.restore()
    painter.save()
    painter.setWorldTransform(head,True)
    rig._paint_face(painter,rig.box("head_open"),pose,False)
    painter.restore()


def render_cel(rig, a: int, b: int, t: float, pixel_size=512, supersample=2) -> QImage:
    """Render one normal or already costumed rig at the atlas' native size."""
    side = pixel_size*supersample
    image = QImage(side, side, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.scale(side/512., side/512.)
        paint(painter, rig, sample(a, b, t))
    if supersample == 1:
        return image
    return image.scaled(pixel_size, pixel_size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)


def landmarks(rig, index: int) -> dict:
    """Measure ink points with the actual head, foot, and cloth transforms."""
    d = KEYS[index]
    upper = _upper(d)
    head = _head_mount(upper)

    def projected(matrix, xy):
        point = matrix.map(QPointF(*xy))
        return [round(point.x(), 2), round(point.y(), 2)]

    marks = {name: projected(head, xy) for name, xy in {
        "left_eye": (226, 171), "right_eye": (287, 171), "eye": (256, 171),
        "chin": (257, 219), "hairline": (256, 55),
    }.items()}
    marks["left_foot"] = [round(230.+d.left.x,2),round(484.+d.left.y,2)]
    marks["right_foot"] = [round(282.+d.right.x,2),round(484.+d.right.y,2)]
    measure = {"left_hand": (141, 293), "right_hand": (372, 293),
               "left_wrist": (152, 286), "right_wrist": (360, 286),
               "left_shoulder": (207, 237), "right_shoulder": (305, 237),
               "collar": (257, 255)}
    for name, point in measure.items():
        marks[name] = projected(upper,garment_point(d,*point))
    return marks

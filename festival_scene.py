"""Floating festival hangings and New Year calligraphy, in Qt logical pixels."""
from functools import lru_cache
import logging
import math
from pathlib import Path
import time

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient, QRawFont
from PySide6.QtWidgets import QWidget

from app_paths import app_root
from festival_calendar import FESTIVAL_NAMES

_LOG = logging.getLogger(__name__)
_LOGGED_MISSING: set[str] = set()
ART = app_root() / "assets" / "festival-decor"
# In the viewer's coordinates the upper verse hangs on the right. The plaque
# reads from right to left, to match the traditional direction of this pair.
INSCRIPTIONS = {"upper": "瑞雪迎新岁", "lower": "春风入万家", "plaque": "岁岁平安"}


def _metrics(width):
    return max(.76, min(1.4, width/270.))


def _box(x, y, w, h):
    return QRect(round(x),round(y),round(w),round(h))


def _arrange(key, pet, arrangement="frame"):
    unit = _metrics(pet.width())
    left, top, right = pet.left(), pet.top(), pet.x()+pet.width()
    mid = (left+right)/2.
    if key == "new_year":
        slot, sign_w, sign_h = 57*unit, 31*unit, 126*unit
        plaque_w, plaque_h = 120*unit, 33*unit
        if arrangement == "frame":
            x1, x2 = left-slot/2-2*unit, right+slot/2+2*unit
            y = top+max(5.,pet.width()*.07)
            plaque_x, plaque_y = mid, top-plaque_h-6*unit
        else:
            # The pair stays together at the edges of the monitor.
            room = 141*unit
            start = left-room-4*unit if arrangement == "left" else right+4*unit
            x1, x2 = start+33*unit, start+room-33*unit
            plaque_x, plaque_y = start+room/2, top+6*unit
            y = plaque_y+plaque_h+4*unit
        return {"left": _box(x1-slot/2,y,slot,54*unit),
                "right": _box(x2-slot/2,y,slot,54*unit),
                "lower": _box(x1-sign_w/2,y+56*unit,sign_w,sign_h),
                "upper": _box(x2-sign_w/2,y+56*unit,sign_w,sign_h),
                "plaque": _box(plaque_x-plaque_w/2,plaque_y,plaque_w,plaque_h)}
    w = 77*unit
    if arrangement == "frame":
        return {"left": _box(left-w-3*unit,top+.12*pet.width(),w,w),
                "right": _box(right+3*unit,top+.43*pet.width(),w,w)}
    x = left-w-3*unit if arrangement == "left" else right+3*unit
    return {"left": _box(x,top+.09*pet.width(),w,w),
            "right": _box(x,top+.09*pet.width()+w+9*unit,w,w)}


def _bounds(layout):
    bound = QRect()
    for part in layout.values():
        bound = bound.united(part)
    return bound.adjusted(-7,-7,7,7)


def festival_preview_rect(pet_width):
    pet = QRect(0,0,pet_width,pet_width+14)
    return pet.united(_bounds(_arrange("new_year",pet))).united(_bounds(_arrange("mid_autumn",pet)))


def _area(rect):
    return max(0,rect.width())*max(0,rect.height())


def scene_layout(key, pet, available, avoid=(), peek=""):
    """Fit the whole pair, then slide along the free side of a bubble or player."""
    visible = QRect(pet)
    if peek in ("left","right"):
        if peek == "left":
            visible.setRight(pet.left()+round(.34*pet.width()))
        else:
            visible.setLeft(pet.right()-round(.34*pet.width()))
    face = visible.adjusted(round(.2*visible.width()),0,-round(.2*visible.width()),-round(.43*pet.height()))
    area = available.adjusted(2,2,-2,-2)
    best, best_score = {}, None
    for style in ("frame","left","right"):
        layout = _arrange(key,pet,style)
        if peek in ("left","right") and style != "frame":
            # A peek exposes only the part of the portrait close to the edge.
            delta = visible.right()-pet.right() if style == "right" else visible.left()-pet.left()
            layout = {k:r.translated(delta,0) for k,r in layout.items()}
        bounds = _bounds(layout)
        dx = max(area.left(),min(bounds.x(),area.right()-bounds.width()+1))-bounds.x()
        shifts = [0]
        if style != "frame":
            for r in avoid:
                shifts.extend((r.bottom()+5-bounds.top(),r.top()-5-bounds.bottom()))
        for shift in shifts:
            dy = max(area.top(),min(bounds.y()+shift,area.bottom()-bounds.height()+1))-bounds.y()
            boxes = {k:r.translated(dx,dy) for k,r in layout.items()}
            blocked = sum(_area(b.intersected(r)) for b in boxes.values() for r in avoid)
            features = sum(_area(b.intersected(face)) for b in boxes.values())
            actor = sum(_area(b.intersected(visible)) for b in boxes.values())
            score = (blocked + features, actor, abs(dx)+abs(dy), style != "frame")
            if best_score is None or score < best_score:
                best, best_score = boxes, score
            if score == (0,0,0,False):
                return boxes
    return best


@lru_cache(maxsize=1)
def _font():
    return QRawFont(str(ART/"festival-brush.ttf"),72,QFont.PreferNoHinting)


def _letter(p, char, box, color):
    font = _font()
    if not font.isValid():
        return
    glyphs = font.glyphIndexesForString(char)
    if not glyphs or glyphs[0] == 0:
        return
    glyph = font.pathForGlyph(glyphs[0])
    ink = glyph.boundingRect()
    if ink.width() <= 0 or ink.height() <= 0:
        return
    scale = min(box.width()/ink.width(),box.height()/ink.height())
    p.save()
    p.translate(box.center())
    p.scale(scale,scale)
    p.translate(-ink.center())
    p.fillPath(glyph,color)
    p.restore()


@lru_cache(maxsize=36)
def _panel(kind, width, height):
    result = QImage(width,height,QImage.Format_ARGB32_Premultiplied)
    result.fill(Qt.transparent)
    horiz = kind == "plaque"
    w,h = (120.,33.) if horiz else (31.,126.)
    with QPainter(result) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.scale(width/w,height/h)
        rect = QRectF(1.5,2.,w-3.,h-4.)
        wash = QLinearGradient(0,0,w,h)
        for at,pigment in ((0.,"#ab3e35"),(.28,"#c65945"),(.65,"#b74538"),(1.,"#99372f")):
            wash.setColorAt(at,QColor(pigment))
        p.setBrush(wash)
        p.setPen(QPen(QColor("#804234"),1.0))
        p.drawRoundedRect(rect,1.1,1.1)
        p.setPen(QPen(QColor("#eac48b"),.8))
        p.setBrush(Qt.NoBrush)
        p.drawRect(rect.adjusted(2.3,1.8,-2.3,-1.8))
        p.setPen(QPen(QColor(255,224,167,69),.6))
        for i in range(19):
            x,y = 4+(i*13.39)%(w-8), 5+(i*19.15)%(h-10)
            p.drawLine(QPointF(x,y),QPointF(x+.9,y-.5))
        text = INSCRIPTIONS[kind]
        if horiz:
            for i,char in enumerate(reversed(text)):
                _letter(p,char,QRectF(9+i*26,6,23,20.5),QColor("#fff0bf"))
        else:
            for i,char in enumerate(text):
                _letter(p,char,QRectF(5.4,7.3+i*22.6,20.2,21.),QColor("#ffe8b7"))
        # The top and bottom rods are gently highlighted lacquered wood.
        for y in (1.8,h-2.3):
            p.setPen(QPen(QColor("#85523d"),2.6,Qt.SolidLine,Qt.RoundCap))
            p.drawLine(QPointF(1.5,y),QPointF(w-1.5,y))
            p.setPen(QPen(QColor("#e5bd82"),.75))
            p.drawLine(QPointF(2.,y-.5),QPointF(w-2.,y-.5))
    return result


@lru_cache(maxsize=36)
def _ornament_cached(art_dir_str, key, side, pixel_size):
    art_path = Path(art_dir_str) / (key + "-" + side + ".webp")
    try:
        if not art_path.is_file() or art_path.stat().st_size <= 0:
            return None
        art = QImage(str(art_path))
    except OSError:
        return None
    if art.isNull():
        return None
    return art.scaled(pixel_size, pixel_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)


def _ornament(key, side, pixel_size):
    art_path = Path(ART) / (key + "-" + side + ".webp")
    if not art_path.is_file():
        token = f"ornament:{art_path}"
        if token not in _LOGGED_MISSING:
            _LOGGED_MISSING.add(token)
            _LOG.warning("节日装饰图缺失，已安全跳过绘制: %s", art_path)
        return QImage()
    img = _ornament_cached(str(ART), key, side, pixel_size)
    if img is None or img.isNull():
        token = f"ornament-bad:{art_path}"
        if token not in _LOGGED_MISSING:
            _LOGGED_MISSING.add(token)
            _LOG.warning("节日装饰图无效，已安全跳过绘制: %s", art_path)
        return QImage()
    return img


_ornament.cache_clear = _ornament_cached.cache_clear
_ornament.cache_info = _ornament_cached.cache_info


def _boat_ripples(p, box, t):
    """Two short washes spread away from the painted hull."""
    p.save()
    p.setBrush(Qt.NoBrush)
    for delay in (0., .48):
        progress = (t*.34 + delay) % 1.
        spread = box.width()*(.16 + .20*progress)
        x = box.center().x()-.02*box.width()
        y = box.bottom()-box.height()*.07 + progress*3
        wave = QPainterPath(QPointF(x-spread, y))
        wave.quadTo(QPointF(x, y+2.8), QPointF(x+spread, y-.4))
        pigment = QColor(75, 139, 135, round(115*math.sin(math.pi*progress)))
        p.setPen(QPen(pigment, .85, Qt.SolidLine, Qt.RoundCap))
        p.drawPath(wave)
    p.restore()


def _lamplight(p, box, part, t):
    # Keep the light in the translucent paper, clear of the tassel and cord.
    center = QPointF(box.x()+box.width()*(.61 if part=="left" else .50),
                     box.y()+box.height()*(.50 if part=="left" else .52))
    radius = min(box.width(), box.height())*.21
    phase = .6 if part=="left" else 2.4
    flicker = .5 + .32*math.sin(1.9*t+phase) + .18*math.sin(3.1*t+phase)
    wash = QRadialGradient(center, radius)
    wash.setColorAt(0, QColor(255, 240, 171, round(54+86*flicker)))
    wash.setColorAt(1, QColor(255, 213, 133, 0))
    p.setPen(Qt.NoPen)
    p.setBrush(wash)
    p.drawEllipse(center, radius, radius)


def _draw(p, key, boxes, t):
    p.save()
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    dpr = p.device().devicePixelRatioF()
    for part, rect in boxes.items():
        r = QRectF(rect)
        p.save()
        if part in INSCRIPTIONS:
            # A very small flutter keeps the calligraphy readable.
            angle = .5*math.sin(t*.9+(1.7 if part=="lower" else .4)) if part!="plaque" else 0.
            pivot = QPointF(r.center().x(),r.top())
            p.translate(pivot)
            p.rotate(angle)
            p.translate(-pivot)
            p.drawImage(r,_panel(part,max(1,round(r.width()*dpr)),max(1,round(r.height()*dpr))))
        else:
            phase = .65 if part=="left" else 2.3
            wave = math.sin(t*1.09+phase)
            if key == "dragon_boat" and part=="left":
                p.translate(1.4*wave,1.6*math.cos(t*1.32))
                angle = 3.2*wave
            elif key == "lantern_festival":
                angle = (3.8*math.sin(t*.86) + .9*math.sin(t*1.55) if part=="left"
                         else 2.4*math.sin(t*.69+1.3))
            elif key == "halloween" and part=="right":
                p.translate(2.5*wave,2.8*math.cos(t*1.1))
                angle = 2.5*wave
            elif key == "mid_autumn" and part=="left":
                # The lunar disc drifts; the paper hare on the other side hangs.
                p.translate(1.2*math.sin(t*.47),.9*math.cos(t*.37))
                angle = 0.
            elif key == "christmas" and part=="right":
                # A brief pair of swings followed by a quiet interval.
                beat = t % 6.4
                angle = 5.5*math.exp(-beat*1.45)*math.sin(beat*6.9)
            else:
                angle = (2.2 if key=="new_year" else 3.)*wave
                p.translate(0,1.1*math.cos(t*.81+phase))
            art = _ornament(key,part,max(1,round(max(r.width(),r.height())*dpr*1.15)))
            if art.isNull():
                p.restore()
                continue
            drawn = art.size().scaled(rect.size(),Qt.KeepAspectRatio)
            box = QRectF(0,0,drawn.width(),drawn.height())
            box.moveCenter(r.center())
            pivot = QPointF(box.center().x(),box.top()+box.height()*.08)
            if key == "lantern_festival":
                pivot = QPointF(box.x()+box.width()*(.60 if part=="left" else .50), box.top())
            p.translate(pivot)
            p.rotate(angle)
            p.translate(-pivot)
            p.drawImage(box,art)
            if key == "dragon_boat" and part == "left":
                _boat_ripples(p,box,t)
            elif key == "lantern_festival":
                _lamplight(p,box,part,t)
        p.restore()
    p.restore()


def paint_festival_preview(painter,pet_width,key,elapsed):
    if key in FESTIVAL_NAMES:
        _draw(painter,key,_arrange(key,QRect(0,0,pet_width,pet_width+14)),elapsed)


class FestivalScene(QWidget):
    """Mouse-transparent companion window, including while dragging the pet."""
    def __init__(self,pet,avoid=()):
        super().__init__(pet,Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.pet, self.avoid = pet, tuple(avoid)
        self.key, self.boxes = "", {}
        self.peek = ""
        self.start = time.monotonic()
        self.timer = QTimer(self)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self._tick)
        for window in (pet,*self.avoid):
            window.installEventFilter(self)

    def set_festival(self,key):
        key = key if key in FESTIVAL_NAMES else ""
        if key != self.key:
            self.key = key
            self.start = time.monotonic()
            self.setWindowTitle(FESTIVAL_NAMES.get(key,"")+"节景")
            self.setAccessibleName(FESTIVAL_NAMES.get(key,""))
        self._sync()

    def _sync(self):
        if not self.key or not self.pet.isVisible():
            self.hide()
            return
        blocked = [w.frameGeometry().adjusted(-4,-4,4,4) for w in self.avoid if w.isVisible()]
        self.peek = self._peek_side()
        boxes = scene_layout(self.key,self.pet.frameGeometry(),self.pet.area(),blocked,self.peek)
        rect = _bounds(boxes)
        self.boxes = {k:box.translated(-rect.topLeft()) for k,box in boxes.items()}
        if self.geometry() != rect:
            self.setGeometry(rect)
        if not self.isVisible():
            self.show()
        self.update()

    def _peek_side(self):
        edge = getattr(self.pet, "edge", None)
        return edge.kind if edge and edge.kind in ("left", "right") and edge.painted_age >= .6 else ""

    def _tick(self):
        # The artwork can retract into the edge without moving its native window.
        if self.peek != self._peek_side():
            self._sync()
        else:
            self.update()

    def eventFilter(self,watched,event):
        if self.key and event.type() in (QEvent.Move,QEvent.Resize,QEvent.Show,QEvent.Hide,
                                         QEvent.Type.ScreenChangeInternal):
            if watched is self.pet and event.type()==QEvent.Hide:
                self.hide()
            else:
                self._sync()
        return super().eventFilter(watched,event)

    def showEvent(self,event):
        super().showEvent(event)
        self.timer.start()

    def hideEvent(self,event):
        self.timer.stop()
        super().hideEvent(event)

    def paintEvent(self,event):
        if self.key:
            with QPainter(self) as p:
                _draw(p,self.key,self.boxes,time.monotonic()-self.start)

"""Miku's Halloween invitation and short, click-through desktop prank."""
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
import math
import time

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from miku_fonts import ceremony_css_font_stack, ceremony_font, ui_sans_css_font_stack


FIRST_WAIT = 40.
ANSWER_SECONDS = 32.
PRANK_SECONDS = 7.
REPLAY_WAIT = 8.
_FLAGS = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus


def _halloween_day(day):
    try:
        day = date.fromisoformat(str(day))
    except ValueError:
        return ""
    return day.isoformat() if (day.month, day.day) == (10, 31) else ""


@dataclass
class HalloweenRound:
    day: str = ""
    phase: str = "idle"
    deadline: float = 0.
    auto_at: float | None = None
    manual_at: float = 0.
    played: bool = False
    last_poll: float | None = None

    def interrupt(self):
        self.phase, self.deadline, self.auto_at = "idle", 0., None

    def set_day(self, day):
        key = _halloween_day(day)
        if key != self.day:
            self.interrupt()
            self.day, self.played, self.manual_at, self.last_poll = key, False, 0., None

    def ask(self, now):
        if not self.day or self.phase == "prank" or now < self.manual_at:
            return False
        if self.phase == "idle":
            self.phase, self.deadline, self.auto_at = "asking", now + ANSWER_SECONDS, None
        return True

    def finish(self, now, outcome):
        self.phase = "idle" if outcome == "treat" else "prank"
        self.deadline = now + PRANK_SECONDS if self.phase == "prank" else 0.
        self.played, self.manual_at, self.auto_at = True, now + REPLAY_WAIT, None
        return outcome

    def poll(self, day, now, *, available, automatic, completed):
        self.set_day(day)
        # The computer may resume from standby with the same civil date.
        if self.last_poll is not None and now - self.last_poll > 120.:
            self.interrupt()
        self.last_poll = now
        if not self.day or not available:
            self.interrupt()
        elif self.phase == "asking" and now >= self.deadline:
            return self.finish(now, "timeout")
        elif self.phase == "prank" and now >= self.deadline:
            self.interrupt()
        elif self.phase == "idle":
            if not automatic or completed or self.played:
                self.auto_at = None
            elif self.auto_at is None:
                self.auto_at = now + FIRST_WAIT
            elif now >= self.auto_at:
                self.ask(now)
        return ""


def _clamp(value, low, high):
    return max(low, min(value, high))


def _inside(rect, area):
    return QRect(_clamp(rect.x(), area.left(), area.right() - rect.width() + 1),
                 _clamp(rect.y(), area.top(), area.bottom() - rect.height() + 1),
                 rect.width(), rect.height())


def _overlap(a, b):
    rect = a.intersected(b)
    return max(0, rect.width()) * max(0, rect.height())


def _prompt_rect(pet, area, size, obstacles):
    w, h = size.width(), size.height()
    cx = pet.center().x() - w//2
    cy = pet.top() + pet.height()//4 - h//2
    places = ((cx, pet.top()-h-8), (pet.left()-w-7, cy), (pet.right()+8, cy),
              (cx, pet.bottom()+8))
    candidates = [_inside(QRect(x,y,w,h),area) for x,y in places]
    head = pet.adjusted(pet.width()//5, 0, -pet.width()//5, -pet.height()//2)
    return min(candidates, key=lambda r: _overlap(r, head)*6 + sum(_overlap(r, o) for o in obstacles))


@lru_cache(maxsize=1)
def _lantern():
    from app_paths import app_root
    path = app_root() / "assets" / "festival-decor" / "halloween-left.webp"
    return QImage(str(path)).scaled(132, 132, Qt.KeepAspectRatio, Qt.SmoothTransformation)


class _Invitation(QWidget):
    answered = Signal(bool)

    def __init__(self, pet, avoid):
        super().__init__(pet, _FLAGS)
        self.pet, self.avoid, self.remaining = pet, avoid, 1.
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setObjectName("mikuTrickOrTreat")
        self.setFocusPolicy(Qt.NoFocus)
        self.setWindowTitle("Miku · 不给糖就捣蛋")
        ui_sans_css = ui_sans_css_font_stack()
        ceremony_css = ceremony_css_font_stack()
        self.setStyleSheet(f"""
            QWidget#mikuTrickOrTreat {{ font-family: {ui_sans_css}; font-size: 13px; }}
            QWidget#mikuTrickOrTreat QLabel {{ background: transparent; color: #584253; font-family: {ui_sans_css}; }}
            QLabel#halloweenHeading {{ font-family: {ceremony_css}; font-size: 17px; font-weight: 700; color: #62445e; }}
            QLabel#halloweenQuestion {{ font-family: {ui_sans_css}; font-size: 13px; }}
            QWidget#mikuTrickOrTreat QPushButton {{
                border: 1px solid #d6beaa; background: #fff6e6; color: #624657;
                border-radius: 9px; padding: 4px 8px; min-height: 21px;
                font-family: {ui_sans_css}; font-size: 12px;
            }}
            QWidget#mikuTrickOrTreat QPushButton#giveHalloweenCandy {{
                background: #765470; color: #fff8ed; border-color: #765470;
            }}
            QWidget#mikuTrickOrTreat QPushButton:hover {{ border: 1px solid #977082; }}
            QWidget#mikuTrickOrTreat QPushButton:pressed {{ background: #e8cbbf; color: #503e50; }}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 10, 15, 11)
        layout.setSpacing(4)
        self.heading = QLabel("Trick or treat!")
        self.heading.setObjectName("halloweenHeading")
        self.heading.setFont(ceremony_font(17, weight=QFont.Bold))
        self.question = QLabel("给我一颗糖嘛？小蝙蝠们正等着呢。")
        self.question.setObjectName("halloweenQuestion")
        self.question.setWordWrap(True)
        self.question.setTextFormat(Qt.PlainText)
        layout.addWidget(self.heading)
        layout.addWidget(self.question)
        choices = QHBoxLayout()
        choices.setSpacing(7)
        self.give, self.decline = QPushButton("给她糖"), QPushButton("这次不给")
        self.give.setObjectName("giveHalloweenCandy")
        for button, decision in ((self.give, True), (self.decline, False)):
            button.setFocusPolicy(Qt.NoFocus)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda checked=False, value=decision: self.answered.emit(value))
            choices.addWidget(button)
        layout.addLayout(choices)

    def reposition(self):
        area = self.pet.area().adjusted(3,3,-3,-3)
        self.setFixedWidth(max(1, min(253, area.width())))
        self.adjustSize()
        obstacles = [w.frameGeometry() for w in self.avoid if w.isVisible()]
        self.move(_prompt_rect(self.pet.frameGeometry(),area,self.size(),obstacles).topLeft())

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            body = QRectF(self.rect()).adjusted(1,1,-1,-1)
            p.setPen(QPen(QColor("#bc9ca2"), 1.2))
            p.setBrush(QColor("#fff9ee"))
            p.drawRoundedRect(body, 14, 14)
            width = max(0., self.width()-32.)
            y = self.height()-5.
            p.setPen(QPen(QColor("#efdfd4"), 2., Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(16,y),QPointF(16+width,y))
            p.setPen(QPen(QColor("#b9878d"), 2., Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(16,y),QPointF(16+width*self.remaining,y))
            art = _lantern()
            w = 20*art.width()/max(1,art.height())
            p.drawImage(QRectF(self.width()-w-14,7,w,20),art)


def _eased(x):
    x = _clamp(x, 0., 1.)
    return x*x*(3.-2.*x)


def _bat(p, x, y, scale, flap, angle):
    p.save()
    p.translate(x, y)
    p.rotate(angle)
    p.scale(scale, scale)
    ink = QColor("#6d536e")
    p.setPen(QPen(ink, .9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    wash = QLinearGradient(0,-9,0,8)
    wash.setColorAt(0, QColor("#9586ad"))
    wash.setColorAt(.7, QColor("#b6a4c7"))
    wash.setColorAt(1, QColor("#ddbbbc"))
    p.setBrush(wash)
    for side in (-1, 1):
        p.save()
        p.scale(side, 1)
        wing = QPainterPath(QPointF(1.8,-.5))
        wing.cubicTo(5,-3.,6,-6.-4*flap,10,-6.2-4.5*flap)
        wing.quadTo(15,-6.3-4*flap,20,-10.-5*flap)
        wing.quadTo(18,-4.*flap,18,2.-3.*flap)
        wing.quadTo(14,-1.-3.*flap,12,4.5-2.*flap)
        wing.quadTo(8,1.8-flap,7,6.-flap)
        wing.quadTo(5,3.4,2,4.)
        wing.closeSubpath()
        p.drawPath(wing)
        p.setPen(QPen(QColor(228,206,212,185),.7))
        p.drawLine(QPointF(3,1),QPointF(10,-4.-3.8*flap))
        p.restore()
    face = QPainterPath(QPointF(-3.4,-1.8))
    face.lineTo(-3.8,-6.7)
    face.lineTo(-.9,-4.)
    face.quadTo(0,-4.2,1.1,-4.)
    face.lineTo(3.6,-6.9)
    face.lineTo(3.2,-1.8)
    face.cubicTo(5.5,2.8,2.9,6.,.1,6.6)
    face.cubicTo(-3.1,5.9,-5.2,2.,-3.4,-1.8)
    p.setBrush(QColor("#8b738f"))
    p.drawPath(face)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#ffe6a7"))
    p.drawEllipse(QPointF(-1.5,-.3),.65,.8)
    p.drawEllipse(QPointF(1.45,-.3),.65,.8)
    p.restore()


def paint_prank(p, bounds, start, direction, elapsed):
    """Fly from the pet toward the free desk, then fade the lantern trail."""
    if not 0. < elapsed < PRANK_SECONDS:
        return
    p.save()
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    width, height = bounds.width(), bounds.height()
    sx, sy = start.x(), start.y()
    distance = max(1., (width-sx if direction > 0 else sx) - 35.)
    size = _clamp(width / 560., .68, 1.28)
    rhythm = 2 * math.pi
    fade = 1.-_eased((elapsed-5.85)/1.1)
    # The flock releases one after another. Individual beats and arcs keep the
    # bats recognizable as they briefly cross the lanterns' wider path.
    for i in range(7):
        age = elapsed - i*.17
        t = _clamp(age/(3.15+.14*(i%3)), 0., 1.)
        if not 0. < t < 1.:
            continue
        x = sx + direction*distance*(t + .095*math.sin(t*math.pi))*(1.-.045*(i%3))
        lane = (i%4 - 1.5)*height*.094
        loft = _clamp(sy+lane-height*.19,20.,height-22.)-sy
        y = sy + loft*_eased(t*2.6) + height*.09*math.sin(t*rhythm*1.16+i*.74)*math.sin(t*math.pi)
        p.setOpacity(_eased(age/.32)*(1.-_eased((t-.84)/.16)) * fade)
        _bat(p,x,y,size*(.72+.13*(i%4)),math.sin(age*9.5+i),direction*11*math.sin(age*2.5+i))
    art = _lantern()
    for i in range(4):
        age = elapsed - .5 - i*.68
        if age <= 0.:
            continue
        travel = _eased(age/.69)
        target = distance*(.18+.215*i)
        x = sx + direction*target*travel
        floor = _clamp(sy+height*(.15+.066*(i%2)),30.,height-32.)
        y = sy+(floor-sy)*travel-height*.17*math.sin(math.pi*travel)
        bounce = max(0., age-.67)
        y -= 8*size*abs(math.sin(bounce*6.4))*math.exp(-bounce*3.)
        p.setOpacity(fade*_eased(age/.23))
        p.save()
        p.translate(x,y)
        p.rotate(direction*(14*math.sin(travel*math.pi)+4*math.sin(bounce*3.)*math.exp(-bounce)))
        h = size*(29+4*(i%2))*(.75+.25*travel)
        w = h*art.width()/max(1,art.height())
        p.drawImage(QRectF(-w/2,-h/2,w,h),art)
        p.restore()
        for j in range(3):
            pulse = .5+.5*math.sin(elapsed*3.4+j+i*.8)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(210,146+12*j,91,round(120+85*pulse)))
            dx,dy = ((-18,-12),(19,-7),(8,17))[j]
            p.drawEllipse(QPointF(x+dx*size,y+dy*size),size*(1.+pulse),size*(1.+pulse))
    p.restore()


class _Prank(QWidget):
    def __init__(self, pet, clock):
        super().__init__(pet, _FLAGS | Qt.WindowTransparentForInput)
        self.pet, self.clock = pet, clock
        self.setWindowTitle("Miku · 蝙蝠出动")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self._advance)
        self.started, self.origin, self.direction = 0., QPointF(), 1

    def release(self, now):
        pet, area = self.pet.frameGeometry(), self.pet.area()
        self.direction = 1 if pet.center().x() < area.center().x() else -1
        sx = _clamp(pet.center().x()+self.direction*round(pet.width()*.16),area.left()+1,area.right()-1)
        sy = _clamp(pet.top()+round(pet.height()*.53),area.top()+1,area.bottom()-1)
        size = _clamp(pet.width()/270., .8, 1.3)
        w,h = min(area.width(),round(530*size)), min(area.height(),round(238*size))
        x = sx-round(34*size) if self.direction>0 else sx-w+round(34*size)
        rect = _inside(QRect(x, sy-round(h*.54), w, h), area)
        self.setGeometry(rect)
        self.origin = QPointF(sx-rect.x(),sy-rect.y())
        self.started = now
        self.show()
        self.timer.start()
        self.update()

    def _advance(self):
        if self.clock()-self.started >= PRANK_SECONDS:
            self.hide()
        else:
            self.update()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        with QPainter(self) as p:
            paint_prank(p,self.rect(),self.origin,self.direction,self.clock()-self.started)


class HalloweenVisit(QObject):
    invited = Signal()
    resolved = Signal(str, str)

    def __init__(self, pet, *, eligible, give_candy, avoid=(), clock=time.monotonic):
        super().__init__(pet)
        self.pet, self.eligible, self.give_candy = pet, eligible, give_candy
        self.avoid, self.clock = tuple(avoid), clock
        self.round = HalloweenRound()
        self.prompt = self.prank = None
        for window in (pet, *self.avoid):
            window.installEventFilter(self)

    @property
    def phase(self):
        return self.round.phase

    def windows(self):
        return tuple(w for w in (self.prompt,self.prank) if w is not None and w.isVisible())

    def _sync(self, now):
        if self.phase == "asking":
            if self.prompt is None:
                self.prompt = _Invitation(self.pet,self.avoid)
                self.prompt.answered.connect(self.answer)
            if not self.prompt.isVisible():
                self.prompt.reposition()
                self.prompt.show()
                self.invited.emit()
            self.prompt.remaining = _clamp((self.round.deadline-now)/ANSWER_SECONDS,0.,1.)
            self.prompt.update()
        elif self.prompt is not None:
            self.prompt.hide()
        if self.phase == "prank":
            if self.prank is None:
                self.prank = _Prank(self.pet,self.clock)
            if not self.prank.isVisible() and now < self.round.deadline:
                self.prank.release(self.round.deadline-PRANK_SECONDS)
        elif self.prank is not None:
            self.prank.hide()

    def tick(self, day, *, available, automatic, completed):
        now = self.clock()
        outcome = self.round.poll(day, now, available=available, automatic=automatic, completed=completed)
        self._sync(now)
        if outcome:
            self.resolved.emit(self.round.day,outcome)

    def offer_candy(self, day):
        if not _halloween_day(day) or not self.eligible() or self.give_candy() is False:
            return False
        self.round.set_day(day)
        now = self.clock()
        self.round.finish(now, "treat")
        self._sync(now)
        self.resolved.emit(self.round.day, "treat")
        return True

    def invite(self, day):
        self.round.set_day(day)
        now = self.clock()
        if not self.eligible():
            self.cancel()
            return False
        if self.round.last_poll is not None and now-self.round.last_poll > 120.:
            self.round.interrupt()
        started = self.round.ask(now)
        self.round.last_poll = now
        self._sync(now)
        return started

    def answer(self, give):
        if self.phase != "asking":
            return False
        if not self.eligible():
            self.cancel()
            return False
        now = self.clock()
        if self.round.last_poll is not None and now-self.round.last_poll > 120.:
            self.cancel()
            return False
        if now >= self.round.deadline:
            outcome = "timeout"
        elif give:
            return self.offer_candy(self.round.day)
        else:
            outcome = "declined"
        self.round.finish(now, outcome)
        self._sync(now)
        self.resolved.emit(self.round.day,outcome)
        return True

    def cancel(self):
        self.round.interrupt()
        self._sync(self.clock())

    def eventFilter(self, watched, event):
        if watched is self.pet and self.phase != "idle" and event.type() == QEvent.Hide:
            self.cancel()
        elif self.phase == "asking" and self.prompt is not None and self.prompt.isVisible() and event.type() in (
                QEvent.Move, QEvent.Resize, QEvent.Show, QEvent.Hide, QEvent.Type.ScreenChangeInternal):
            self.prompt.reposition()
        return super().eventFilter(watched,event)

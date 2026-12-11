"""Non-activating calendar cards illustrated with the desktop pet's own puppet."""

from functools import lru_cache
import math

from PySide6.QtCore import QElapsedTimer, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QGuiApplication, QLinearGradient,
                           QPainter, QPainterPath, QPen, QPolygonF, QTextOption)
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QTextBrowser,
                               QVBoxLayout, QWidget)

from miku_fonts import (
    MIKU_SPEECH_COLOR,
    speech_css_font_stack,
    speech_font,
    tabular_num_font,
    ui_sans_font,
)
from miku_core.runtime_log import log_exception_throttled
from motion import Pose
from rig import PuppetRenderer


_SCENES = {
    "event": ("日程提醒", "#edf5e7", "#cce8da", "#215d51"),
    "user_birthday": ("你的生日", "#fff2df", "#f6dcd5", "#834c49"),
    "miku_birthday": ("Miku 的生日", "#e5f6f3", "#dadff4", "#405b72"),
}


@lru_cache(maxsize=1)
def _illustration():
    from app_paths import app_root
    return PuppetRenderer(app_root() / "assets")


def _pen(color, width):
    return QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def _star(p, x, y, r, color):
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawPolygon(QPolygonF([QPointF(x+dx*r, y+dy*r) for dx, dy in
                             ((0, -1), (.25, -.25), (.85, 0), (.25, .25),
                              (0, 1), (-.25, .25), (-.85, 0), (-.25, -.25))]))


def _bell(p, swing):
    p.save()
    p.rotate(swing)
    p.setPen(_pen("#9b7439", 1.2))
    p.setBrush(QColor("#f8ddb0"))
    p.drawEllipse(QRectF(-2.3, -1, 4.6, 5.6))
    p.setBrush(QColor("#c98246"))
    p.drawEllipse(QRectF(-2.6, 16, 5.2, 5.2))
    shell = QPainterPath(QPointF(-10, 15))
    shell.cubicTo(-5, 11, -8, 4, -2, 2)
    shell.cubicTo(5, -1, 7, 5, 7, 9)
    shell.quadTo(7, 13, 11, 16)
    shell.quadTo(3, 20, -10, 17)
    shell.closeSubpath()
    brass = QLinearGradient(-7, 3, 9, 17)
    brass.setColorAt(0, QColor("#fff0a8"))
    brass.setColorAt(.55, QColor("#efc36d"))
    brass.setColorAt(1, QColor("#e59f59"))
    p.setBrush(brass)
    p.drawPath(shell)
    p.setPen(_pen("#fff8cd", 1.5))
    p.drawLine(QPointF(-3, 5), QPointF(-5, 10))
    p.restore()


def _cake(p, t):
    p.setPen(_pen("#a78476", 1))
    p.setBrush(QColor("#d6eee6"))
    p.drawEllipse(QRectF(-25, 1, 50, 8))
    p.setBrush(QColor("#f4bb94"))
    p.drawRoundedRect(QRectF(-19, -10, 38, 15), 4, 4)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#cc7576"))
    p.drawRoundedRect(QRectF(-18.6, -2, 37.2, 2.7), 1, 1)
    icing = QPainterPath(QPointF(-19, -10))
    icing.cubicTo(-19, -16, 19, -16, 19, -10)
    icing.lineTo(19, -5)
    icing.quadTo(17, -2, 15, -6)
    icing.quadTo(12, -10, 10, -5)
    icing.quadTo(7, 0, 5, -5)
    icing.quadTo(2, -8, 0, -5)
    icing.quadTo(-3, -1, -6, -6)
    icing.quadTo(-9, -8, -12, -5)
    icing.quadTo(-17, -1, -19, -6)
    icing.closeSubpath()
    p.setPen(_pen("#ca9a8e", .8))
    p.setBrush(QColor("#fff5df"))
    p.drawPath(icing)
    for x in (-11, 11):
        p.setPen(_pen("#ae5b62", .8))
        p.setBrush(QColor("#e98c8b"))
        p.drawEllipse(QRectF(x-3.6, -17, 7.2, 6))
        p.setPen(_pen("#6b9782", 1.5))
        p.drawLine(QPointF(x, -16), QPointF(x-1.4, -18.8))
    p.setPen(_pen("#b48276", .8))
    p.setBrush(QColor("#efbc95"))
    p.drawRoundedRect(QRectF(-1.5, -21, 3, 8), 1, 1)
    flame = QPainterPath(QPointF(0, -21))
    tip = math.sin(t*7)*1.3
    flame.cubicTo(-5, -22, 0, -26, tip+.5, -29)
    flame.cubicTo(tip+.5, -25, 5, -22, 0, -21)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#df9254"))
    p.drawPath(flame)
    p.setBrush(QColor("#fff1a2"))
    p.drawEllipse(QRectF(-1.2, -24, 2.6, 3))


def _note(p, x, y, size, angle, color):
    p.save()
    p.translate(x, y)
    p.rotate(angle)
    p.scale(size, size)
    p.setPen(_pen(color, 1.7))
    p.drawLine(QPointF(2, 1), QPointF(2, -10))
    p.drawLine(QPointF(2, -10), QPointF(6, -8))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(QRectF(-4, -1, 6.9, 4.5))
    p.restore()


class Scene(QWidget):
    """Paint the same illustration at any elapsed time, independent of frame rate."""

    PERIOD = 3.6

    def __init__(self, notice, *, rig=None):
        super().__init__()
        self.notice = notice
        self.kind = notice.kind
        # 优先复用主桌宠已加载的 PuppetRenderer，避免为提醒卡片重复常驻一整份骨骼图集。
        self.rig = rig if rig is not None else _illustration()
        self.clock = QElapsedTimer()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._frame)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAccessibleName(_SCENES[self.kind][0])
        self.setFixedHeight(147)

    def showEvent(self, event):
        super().showEvent(event)
        self.clock.start()
        self._frame()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def _elapsed(self):
        total = self.clock.elapsed()/1000 if self.clock.isValid() else 0
        if total < 3*self.PERIOD:
            return total, 42
        # Acknowledgement can come hours later. Let her rest for most of each
        # subsequent half-minute instead of keeping two puppet rigs painting.
        cycle = (total-3*self.PERIOD) % 30
        if cycle < self.PERIOD:
            return cycle, 42
        return 0, max(1, math.ceil((30-cycle)*1000))

    def _frame(self):
        self.update()
        self.timer.start(self._elapsed()[1])

    def _pose(self, t):
        phase = math.tau*t/self.PERIOD
        sway = math.sin(phase)
        lift = .5-.5*math.cos(phase)
        ring = math.sin(phase*3)
        blink = max(0., 1-abs(t/self.PERIOD-.78)/.036)
        if self.kind == "event":
            head, body, up = -3-2*sway, 1.8*sway, 0
            left, right = 2., 11+7*ring
            mouth = .1+.22*lift
        elif self.kind == "user_birthday":
            # Bow forward as the plate is offered, letting the sleeves settle in.
            head, body, up = -2+4*lift, -1.6*sway, -.5*lift
            left, right = 8+7*lift, -8-7*lift
            mouth = .12+.28*lift
        else:
            # Two light steps in a measure, with an answering wave from each sleeve.
            head, body, up = 4.2*sway, -3.5*sway, -2.5*math.sin(phase)**2
            left, right = -9-7*sway, 9-7*sway
            mouth = .20+.46*(.5-.5*math.cos(4*phase))
        hair = tuple((1+.46*i)*math.sin(phase-.32*i) for i in range(4))
        return Pose(time=t, head_angle=head, body_angle=body, bob=up,
                    breath=.6*sway, head_y=1.8*lift if self.kind=="user_birthday" else 0,
                    hair_left=hair, hair_right=tuple(.88*h for h in hair),
                    gesture_l=left, gesture_r=right, wrist_l=2*sway, wrist_r=3*ring,
                    blink=blink, gaze_x=-.13, gaze_y=.32*lift if self.kind=="user_birthday" else 0,
                    mouth_open=mouth, touch_smile=.25, sung_vowel_width=.6 if self.kind=="miku_birthday" else 0)

    def paint_scene(self, p, width, height, elapsed):
        t = elapsed % self.PERIOD
        phase = math.tau*t/self.PERIOD
        name, light, deep, ink = _SCENES[self.kind]
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        # Preserve the puppet's aspect ratio when the usable screen is narrow.
        p.scale(width/360, height/147)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, 360, 147), 16, 16)
        p.setClipPath(clip)
        paper = QLinearGradient(0, 0, 335, 155)
        paper.setColorAt(0, QColor(light))
        paper.setColorAt(1, QColor(deep))
        p.fillRect(QRectF(0, 0, 360, 147), paper)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 249, 105))
        p.drawEllipse(QRectF(185, -27, 179, 179))
        p.setPen(_pen("#fffcf1", .8))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QRectF(180, -32, 189, 189))
        if self.kind == "event":
            # Small clock ticks form the frame around the ringing hand bell.
            p.save()
            p.translate(273, 62)
            p.setPen(_pen("#b6d0ba", 1.4))
            for i in range(12):
                p.drawLine(QPointF(0, -83), QPointF(0, -79 if i%3==0 else -81))
                p.rotate(30)
            p.restore()
        elif self.kind == "user_birthday":
            for i in range(13):
                angle = i*2.4
                x = 168+(i*61)%191 + 3*math.sin(phase+angle)
                y = (i*39+8) % 147 + 4*math.sin(phase+angle)
                p.save()
                p.translate(x, y)
                p.rotate(20+27*math.sin(phase+angle))
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(("#d49d88", "#93bba4", "#eac783")[i%3]))
                p.drawRoundedRect(QRectF(-1.4,-2.7,2.8,5.4),1,1)
                p.restore()
        else:
            for i, (x, y, size) in enumerate(((186, 34, .80), (332, 40, .9), (194, 87, .66), (343, 97, .78))):
                _note(p, x+3*math.sin(phase+i), y+5*math.cos(phase+i), size,
                      -14+8*math.sin(phase+i), ("#80ada8","#9999b4")[i%2])
        for i, (x,y,r) in enumerate(((155,28,3), (181,112,4), (329,18,3.5), (341,79,3))):
            _star(p,x,y,r*(.8+.2*math.cos(phase+i)),"#fffef2")

        # Cream paper and ink furniture keep the large text readable over any desktop.
        stamp = self.notice.when
        sub = stamp.strftime("%Y.%m.%d") if self.kind=="event" else f"{stamp.month:02d} 月 {stamp.day:02d} 日"
        title = stamp.strftime("%H:%M") if self.kind=="event" else ("生日快乐" if self.kind=="user_birthday" else "08.31")
        p.setPen(_pen(ink, 1.5))
        p.drawLine(QPointF(20, 32), QPointF(34, 32))
        p.setPen(QColor(ink))
        small = ui_sans_font(12, weight=QFont.Weight.DemiBold)
        p.setFont(small)
        p.drawText(QRectF(40, 22, 117, 20), Qt.AlignVCenter|Qt.AlignLeft, name)
        large = (
            ui_sans_font(29, weight=QFont.Weight.DemiBold)
            if self.kind == "user_birthday"
            else tabular_num_font(40, weight=QFont.Weight.DemiBold)
        )
        p.setFont(large)
        p.drawText(QRectF(18, 44, 154, 53), Qt.AlignVCenter|Qt.AlignLeft, title)
        if self.kind=="miku_birthday":
            p.setPen(_pen("#abc6c5", .7))
            for y in (104, 107, 110, 113, 116):
                p.drawLine(QPointF(21, y), QPointF(99, y))
            for x,y in ((28, 114), (48, 113), (68, 110), (89, 108)):
                _note(p,x,y,.64,0,"#60878a")
        else:
            p.setFont(small)
            p.drawText(QRectF(21, 99, 144, 24), Qt.AlignVCenter|Qt.AlignLeft, sub)

        p.setPen(Qt.NoPen)
        p.setBrush(QColor(83, 110, 102, 29))
        p.drawEllipse(QRectF(230, 132, 78, 7))
        p.save()
        p.translate(200, 3)
        p.scale(141/512, 141/512)
        pose = self._pose(t)
        self.rig.paint(p, pose, speaking=True, supersampled_mesh=True)
        p.restore()
        if self.kind == "event":
            ring = math.sin(phase*3)
            p.save()
            p.translate(307, 77+2*ring)
            _bell(p, -8+26*ring)
            p.restore()
            p.setBrush(Qt.NoBrush)
            p.setPen(_pen("#c69757", 1.7))
            p.drawArc(QRectF(316, 71, 9, 17), -48*16, (62+round(25*ring))*16)
            p.drawArc(QRectF(320, 68, 12, 20), -40*16, (49+round(14*ring))*16)
        elif self.kind == "user_birthday":
            p.save()
            offer = .5-.5*math.cos(phase)
            p.translate(270, 107-6*offer)
            p.scale(.92+.12*offer, .92+.12*offer)
            _cake(p, t)
            p.restore()
        else:
            # A teal performance microphone on its own stand sits in front of her.
            p.setPen(_pen("#819b9b", 2.4))
            p.drawLine(QPointF(304, 131), QPointF(304, 80))
            p.drawLine(QPointF(304, 84), QPointF(294, 77))
            p.drawLine(QPointF(296, 134), QPointF(304, 130))
            p.drawLine(QPointF(304, 130), QPointF(313, 134))
            p.save()
            p.translate(292, 75)
            p.rotate(-60)
            p.setPen(_pen("#648a87", 1))
            p.setBrush(QColor("#77b8ae"))
            p.drawRoundedRect(QRectF(-2, 0, 4, 12), 1.8, 1.8)
            p.setBrush(QColor("#d8e5db"))
            p.drawRoundedRect(QRectF(-3.6, -6, 7.2, 9), 3.5, 3.5)
            p.restore()
        p.restore()

    def paintEvent(self, event):
        painter = QPainter(self)
        self.paint_scene(painter, self.width(), self.height(), self._elapsed()[0])
        painter.end()


class ReminderPopup(QWidget):
    acknowledged = Signal()
    snooze_requested = Signal(str, int)

    def __init__(self, notice, parent=None, *, rig=None):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus)
        self.notice = notice
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWindowTitle(_SCENES[notice.kind][0])
        self.setObjectName("agendaReminder")
        outer = QVBoxLayout(self)
        # 四周预留柔和青黛外投影安全边距，避免深/浅壁纸下边缘硬切
        outer.setContentsMargins(6, 4, 6, 8)
        card = QFrame()
        card.setObjectName("card")
        self.card = card
        outer.addWidget(card)
        stack = QVBoxLayout(card)
        stack.setSpacing(0)
        stack.setContentsMargins(6, 6, 6, 10)
        self.scene = Scene(notice, rig=rig)
        stack.addWidget(self.scene)
        self.message = QTextBrowser()
        self.message.setObjectName("message")
        self.message.setAccessibleName("提醒内容")
        self.message.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.message.setFocusPolicy(Qt.NoFocus)
        self.message.setOpenLinks(False)
        self.message.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.message.document().setDocumentMargin(0)
        self.message.setPlainText(notice.text)
        self.error = QLabel()
        self.error.setTextFormat(Qt.PlainText)
        self.error.setObjectName("storageError")
        self.error.setWordWrap(True)
        self.error.hide()
        interior = QVBoxLayout()
        interior.setContentsMargins(14, 13, 11, 0)
        interior.setSpacing(8)
        stack.addLayout(interior)
        interior.addWidget(self.message)
        interior.addWidget(self.error)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch()
        self.snooze = QPushButton("5 分钟后再提醒")
        self.snooze.setObjectName("snooze")
        self.snooze.setFocusPolicy(Qt.NoFocus)
        self.snooze.setCursor(Qt.PointingHandCursor)
        self.snooze.clicked.connect(lambda: self.snooze_requested.emit(getattr(self.notice, "key", ""), 5))
        row.addWidget(self.snooze)
        self.confirm = QPushButton("知道啦")
        self.confirm.setObjectName("confirm")
        self.confirm.setFocusPolicy(Qt.NoFocus)
        self.confirm.setCursor(Qt.PointingHandCursor)
        self.confirm.clicked.connect(self.acknowledged)
        row.addWidget(self.confirm)
        interior.addLayout(row)
        self._area = None
        self._anchor = None
        self._bell_played = False
        self.apply_miku_font()
        self.resize(384, 272)

    def apply_miku_font(self, mode=None):
        """提醒正文固定采用 Miku 说话字体（霞鹜文楷 Lite Regular）与定案黛竹青，按钮维持清晰无衬线。"""
        font = speech_font(15) if mode is None else speech_font(15, mode=mode)
        stack = speech_css_font_stack() if mode is None else speech_css_font_stack(mode)
        self.setStyleSheet(f"""
            QFrame#card {{background:#fffefa;border:1px solid #b4c9bd;border-radius:20px;}}
            QTextBrowser#message {{background:transparent;border:0;padding:0;color:{MIKU_SPEECH_COLOR};
                font-family:{stack};font-size:15px;selection-background-color:#d7ece4;}}
            QPushButton#snooze {{background:#e7f2ec;color:#285a4d;border:0;border-radius:12px;
                font-family:'Microsoft YaHei UI';font-size:13px;font-weight:500;padding:7px 14px;}}
            QPushButton#snooze:hover {{background:#d6e9df;}}
            QPushButton#snooze:pressed {{background:#c6dfd2;}}
            QPushButton#confirm {{background:#347565;color:white;border:0;border-radius:12px;
                font-family:'Microsoft YaHei UI';font-size:14px;font-weight:600;padding:7px 22px;}}
            QPushButton#confirm:hover {{background:#285e53;}}
            QPushButton#confirm:pressed {{background:#204e44;}}
            QLabel#storageError {{color:#934743;font-family:'Microsoft YaHei UI';font-size:12px;padding:0;}}
        """)
        self.message.setFont(font)
        self.message.document().setDefaultFont(font)
        self.message.ensurePolished()
        if self._area is not None:
            self._fit()
        self.update()

    def paintEvent(self, _event):
        if not hasattr(self, "card"):
            return
        rect = QRectF(self.card.geometry())
        if rect.width() <= 0 or rect.height() <= 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        # 两层轻柔青黛外投影（同 speech_bubble.py 风格），消除深/浅桌面壁纸上的生硬边缘
        outer_shadow = QPainterPath()
        outer_shadow.addRoundedRect(rect.adjusted(-2.5, 0.5, 2.5, 5.0), 22.0, 22.0)
        p.setBrush(QColor(38, 68, 56, 16))
        p.drawPath(outer_shadow)
        inner_shadow = QPainterPath()
        inner_shadow.addRoundedRect(rect.adjusted(-1.0, 1.5, 1.0, 3.0), 21.0, 21.0)
        p.setBrush(QColor(38, 68, 56, 28))
        p.drawPath(inner_shadow)
        p.end()

    def show_error(self, message):
        self.error.setText(message)
        self.error.setVisible(bool(message))
        if self._area is not None:
            self._fit()

    def _fit(self):
        area, anchor = self._area, self._anchor
        width = max(1, min(384, area.width()-12))
        self.setFixedWidth(width)
        self.scene.setFixedHeight(max(58, min(round((width-24)*147/360), area.height()//2)))
        self.ensurePolished()
        self.message.ensurePolished()
        # The browser can still be hidden and have Qt's default 640px
        # viewport. Measure a detached copy so its resize handler cannot
        # replace the requested wrap width with that provisional width.
        measure = self.message.document().clone()
        measure.setDefaultFont(self.message.font())
        measure.setTextWidth(max(36, width - 70))
        natural = math.ceil(measure.size().height()) + 6
        available = max(24, area.height()-self.scene.height()-128-self.error.sizeHint().height()*self.error.isVisible())
        self.message.setFixedHeight(min(max(27, natural), 132, available))
        # Qt normally propagates a nested layout change one event loop later.
        # Refit synchronously so clamping also works on a smaller display.
        self.scene.parentWidget().layout().invalidate()
        self.scene.parentWidget().layout().activate()
        self.layout().invalidate()
        self.adjustSize()
        if anchor is None:
            x,y = area.right()-self.width()-10, area.bottom()-self.height()-10
        else:
            x = anchor.left()-self.width()-7
            if x < area.left()+4:
                x = anchor.right()+8 if anchor.right()+8+self.width() <= area.right() else anchor.center().x()-self.width()//2
            y = anchor.bottom()-self.height()+1
        self.move(max(area.left(),min(x,area.right()-self.width()+1)),
                  max(area.top(),min(y,area.bottom()-self.height()+1)))

    @staticmethod
    def _trigger_agenda_bell(pet_widget):
        controller = getattr(pet_widget, "controller", None) if pet_widget is not None else None
        play_sfx = getattr(controller, "play_ui_sfx", None) if controller is not None else None
        if callable(play_sfx):
            try:
                play_sfx("agenda_bell")
            except Exception as exc:
                log_exception_throttled("agenda_reminder", "play_sfx", exc, context="日程提醒播放微音效失败")
        play_ev = getattr(controller, "play_voice_event", None) if controller is not None else None
        if callable(play_ev):
            def _deliver_agenda_voice():
                if getattr(controller, "closing", False):
                    return
                try:
                    play_ev("agenda_reminder", allow_in_focus=True)
                except Exception as exc:
                    log_exception_throttled("agenda_reminder", "play_voice", exc, context="日程提醒播放语音事件失败")

            try:
                if isinstance(controller, QObject):
                    QTimer.singleShot(150, controller, _deliver_agenda_voice)
                else:
                    QTimer.singleShot(150, _deliver_agenda_voice)
            except TypeError:
                QTimer.singleShot(150, _deliver_agenda_voice)

    def show_for_pet(self, pet_widget):
        anchor = pet_widget.frameGeometry() if pet_widget is not None and pet_widget.isVisible() else None
        screen = QGuiApplication.screenAt(anchor.center()) if anchor is not None else None
        screen = screen or (pet_widget.screen() if pet_widget is not None else None) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        was_visible = self.isVisible()
        self._area, self._anchor = screen.availableGeometry(), anchor
        self._fit()
        self.show()
        if not was_visible and not self._bell_played:
            self._bell_played = True
            self._trigger_agenda_bell(pet_widget)

    def closeEvent(self, event):
        if event.spontaneous():
            event.ignore()
            self.acknowledged.emit()
        else:
            super().closeEvent(event)

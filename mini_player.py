"""A small, non-activating SMTC media transport that follows the singing pet."""
import math
import time

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QLinearGradient, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider,
                               QStyle, QStyleOptionSlider, QToolTip, QVBoxLayout, QWidget)

from miku_core.music_title import clean_music_title
from miku_fonts import tabular_num_css_font_stack, tabular_num_font, ui_sans_css_font_stack
from qq_music_monitor import TrackInfo, friendly_app_name, normalize_music_source
from skin_manifest import skin_ui_theme_key


def _icon(kind, color, opacity=1.0):
    pixmap = QPixmap(40, 40)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    if opacity < 1.0:
        painter.setOpacity(max(0.0, min(1.0, float(opacity))))
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(color))
    if kind in ("play", "previous", "next"):
        if kind == "previous":
            painter.translate(20, 0)
            painter.scale(-1, 1)
        x = 6.4 if kind == "play" else 4.4
        painter.drawPolygon(QPolygonF([QPointF(x, 3.8), QPointF(x+9, 10), QPointF(x, 16.2)]))
        if kind != "play":
            painter.drawRoundedRect(QRectF(13.7, 4.1, 2.25, 11.8), .8, .8)
    elif kind == "pause":
        for x in (5.5, 11.1):
            painter.drawRoundedRect(QRectF(x, 4.1, 3.4, 11.8), 1, 1)
    elif kind == "learn":
        # 紧凑八分音符图标（边听边学）
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(color), 1.65, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawLine(QPointF(9.2, 13.8), QPointF(9.2, 5.2))
        painter.drawLine(QPointF(9.2, 5.2), QPointF(15.2, 4.1))
        painter.drawLine(QPointF(15.2, 4.1), QPointF(15.2, 11.6))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(QPointF(7.1, 14.3), 2.35, 1.85)
        painter.drawEllipse(QPointF(13.1, 12.1), 2.35, 1.85)
    elif kind == "library":
        # 紧凑三行歌单图标（Miku 翻唱歌单）
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(color), 1.65, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QPointF(4.2, 6.0), QPointF(15.8, 6.0))
        painter.drawLine(QPointF(4.2, 10.0), QPointF(15.8, 10.0))
        painter.drawLine(QPointF(4.2, 14.0), QPointF(11.8, 14.0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(QPointF(14.8, 14.0), 1.55, 1.55)
    elif kind == "cancel":
        # 紧凑取消叉号图标（停止练歌任务）
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(color), 1.85, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QPointF(6.0, 6.0), QPointF(14.0, 14.0))
        painter.drawLine(QPointF(14.0, 6.0), QPointF(6.0, 14.0))
    else:
        painter.drawPolygon(QPolygonF([QPointF(2.2, 8), QPointF(5.3, 8), QPointF(9, 4.9),
                                       QPointF(9, 15.1), QPointF(5.3, 12), QPointF(2.2, 12)]))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(color), 1.55, Qt.SolidLine, Qt.RoundCap))
        if kind == "muted":
            painter.drawLine(QPointF(12.1, 7.7), QPointF(16.6, 12.3))
            painter.drawLine(QPointF(16.6, 7.7), QPointF(12.1, 12.3))
        else:
            for x, h in ((10.5, 7), (10.7, 13)):
                painter.drawArc(QRectF(x-h/2, 10-h/2, h, h), -53*16, 106*16)
    painter.end()
    return QIcon(pixmap)


_THEMES = {
    "kimono": {
        "shadow_soft": (28, 52, 42, 16),
        "shadow": (36, 64, 52, 34),
        "bg_top": "#fffdf5",
        "bg_bottom": "#eaf4ec",
        "border": "#aecab8",
        "title": "#294e46",
        "time": "#54746b",
        "btn_hover": "#e0ede4",
        "btn_pressed": "#cedfd5",
        "main_bg": "#427d6d",
        "main_hover": "#316958",
        "main_pressed": "#29584b",
        "main_disabled": "#c4d3ca",
        "main_icon": "#fafcf7",
        "sub_icon": "#51786a",
        "speaker_disabled": "#9db3a6",
        "badge_bg": "rgba(66, 125, 109, 26)",
        "badge_fg": "#476f63",
        "badge_paused_bg": "rgba(181, 142, 86, 36)",
        "badge_paused_fg": "#8a6636",
        "groove": "#d6e1da",
        "sub_page": "#70a38e",
        "handle": "#4b816e",
        "handle_disabled": "#a8beb2",
        "sub_disabled": "#c4d4ca",
        "prog_track": "#dbe7df",
        "prog_start": "#629e8b",
        "prog_end": "#629e8b",
        "disc": ("#426b65", "#355750", "#223d39"),
        "groove_a": "#799a8b",
        "groove_b": "#799a8b",
        "label": "#dbbba6",
        "label_mark": "#865e51",
        "spindle": "#f6efdb",
        "star_accents": False,
    },
    "pajama": {
        "shadow_soft": (62, 46, 102, 18),
        "shadow": (78, 58, 124, 36),
        "bg_top": "#fdfaff",
        "bg_bottom": "#eee7fb",
        "border": "#c4b3e6",
        "title": "#3f2f63",
        "time": "#726199",
        "btn_hover": "#ece3fc",
        "btn_pressed": "#dfd2f7",
        "main_bg": "#8267c9",
        "main_hover": "#6f53b8",
        "main_pressed": "#5c41a3",
        "main_disabled": "#d3c7ea",
        "main_icon": "#fffdff",
        "sub_icon": "#6e58a3",
        "speaker_disabled": "#aba0c7",
        "badge_bg": "rgba(130, 103, 201, 28)",
        "badge_fg": "#66509c",
        "badge_paused_bg": "rgba(196, 144, 178, 42)",
        "badge_paused_fg": "#845276",
        "groove": "#e1d7f4",
        "sub_page": "#6ec9be",
        "handle": "#7c61bf",
        "handle_disabled": "#c4b8de",
        "sub_disabled": "#dcd4ed",
        "prog_track": "#e4dcf5",
        "prog_start": "#6ec9be",
        "prog_end": "#9077dc",
        "disc": ("#685896", "#52437d", "#392d5c"),
        "groove_a": "#95dfd5",
        "groove_b": "#c8b8f0",
        "label": "#f7cfe0",
        "label_mark": "#7a5086",
        "spindle": "#b3f2e8",
        "star_accents": True,
    },
}


def _resolve_theme_key(pet_or_key) -> str:
    key = skin_ui_theme_key(pet_or_key)
    return key if key in _THEMES else "kimono"


class _Record(QWidget):
    SECONDS_PER_TURN = 6.0

    def __init__(self):
        super().__init__()
        self.setFixedSize(32, 32)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.theme_key = "kimono"
        self._rest_angle = 0.0
        self._started_at = None
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self.update)

    def set_theme(self, theme_key):
        key = _resolve_theme_key(theme_key)
        if self.theme_key != key:
            self.theme_key = key
            self.update()

    def angle(self):
        if self._started_at is None:
            return self._rest_angle
        elapsed = time.monotonic() - self._started_at
        return (self._rest_angle + 360 * elapsed / self.SECONDS_PER_TURN) % 360

    def set_spinning(self, spinning):
        if spinning == self._timer.isActive():
            return
        if spinning:
            self._started_at = time.monotonic()
            self._timer.start()
        else:
            self._rest_angle = self.angle()
            self._started_at = None
            self._timer.stop()
        self.update()

    def paintEvent(self, _event):
        theme = _THEMES[self.theme_key]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        disk = QLinearGradient(3, 3, 28, 29)
        disk.setColorAt(0, QColor(theme["disc"][0]))
        disk.setColorAt(.54, QColor(theme["disc"][1]))
        disk.setColorAt(1, QColor(theme["disc"][2]))
        p.setPen(Qt.NoPen)
        p.setBrush(disk)
        p.drawEllipse(QRectF(1, 1, 30, 30))
        # Keep the light on the vinyl fixed while its grooves and label rotate.
        p.translate(16, 16)
        p.rotate(self.angle())
        p.translate(-16, -16)
        p.setBrush(Qt.NoBrush)
        for idx, r in enumerate((9.2, 11.3, 13)):
            col = theme["groove_a"] if idx % 2 == 0 else theme["groove_b"]
            p.setPen(QPen(QColor(col), .75, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(QRectF(16-r, 16-r, 2*r, 2*r), 30*16, 67*16)
            p.drawArc(QRectF(16-r, 16-r, 2*r, 2*r), 207*16, 50*16)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme["label"]))
        p.drawEllipse(QPointF(16, 16), 5.6, 5.6)
        p.setPen(QPen(QColor(theme["label_mark"]), 1.4, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(16.5, 12.5), QPointF(18.5, 13.5))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme["spindle"]))
        p.drawEllipse(QPointF(16, 16), 1.65, 1.65)
        p.end()


class _MarqueeTitleLabel(QLabel):
    """静止态保持标准右省略（零定时器开销），仅在长歌名溢出且鼠标悬停时慢速平滑滚动。"""

    SCROLL_SPEED = 26.0
    RETURN_SPEED = 220.0
    LOOP_GAP = 36
    INITIAL_HOLD = 0.12
    LOOP_HOLD = 0.55

    def __init__(self):
        super().__init__()
        self.setObjectName("trackTitle")
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setAccessibleName("当前歌曲")
        self._full_text = ""
        self._hovered = False
        self._returning = False
        self._offset = 0.0
        self._text_width = 0
        self._overflow = False
        self._last_tick = 0.0
        self._pause_until = 0.0
        self._marquee_timer = QTimer(self)
        self._marquee_timer.setInterval(33)
        self._marquee_timer.timeout.connect(self._step_marquee)

    @property
    def is_overflowing(self) -> bool:
        return self._overflow

    @property
    def marquee_offset(self) -> float:
        return self._offset

    def is_marquee_active(self) -> bool:
        return self._marquee_timer.isActive()

    def set_full_text(self, full: str):
        text = str(full or "")
        changed = text != self._full_text
        self._full_text = text
        if changed:
            self._offset = 0.0
            self._returning = False
            self._pause_until = time.monotonic() + self.INITIAL_HOLD
        self.refresh_elide()
        self._sync_timer()

    def refresh_elide(self):
        rect_w = self.contentsRect().width()
        avail = max(1, rect_w if rect_w > 0 else self.width())
        fm = self.fontMetrics()
        self._text_width = fm.horizontalAdvance(self._full_text)
        self._overflow = bool(self._full_text) and self._text_width > avail
        super().setText(fm.elidedText(self._full_text, Qt.ElideRight, avail))
        self.setToolTip(self._full_text)
        self.setAccessibleDescription(self._full_text)
        if not self._overflow:
            self._offset = 0.0
            self._returning = False
            self._marquee_timer.stop()
        self.update()

    def _sync_timer(self):
        if self._hovered and self._overflow and self.isVisible():
            self._returning = False
            if not self._marquee_timer.isActive():
                now = time.monotonic()
                self._last_tick = now
                self._pause_until = now + self.INITIAL_HOLD
                self._marquee_timer.start()
        elif self._returning and self._offset > 0.0 and self._overflow and self.isVisible():
            if not self._marquee_timer.isActive():
                self._last_tick = time.monotonic()
                self._marquee_timer.start()
        else:
            self._marquee_timer.stop()

    def set_hovered(self, hovered: bool):
        hovered = bool(hovered)
        if hovered == self._hovered:
            return
        self._hovered = hovered
        if hovered:
            self._returning = False
            self.refresh_elide()
            if self._overflow and self.isVisible():
                now = time.monotonic()
                self._last_tick = now
                self._pause_until = now + self.INITIAL_HOLD
                self._marquee_timer.start()
        else:
            if self._offset > 0.0 and self._overflow and self.isVisible():
                self._returning = True
                self._last_tick = time.monotonic()
                if not self._marquee_timer.isActive():
                    self._marquee_timer.start()
            else:
                self._offset = 0.0
                self._returning = False
                self._marquee_timer.stop()
                self.update()

    def reset_marquee(self):
        self._hovered = False
        self._returning = False
        self._offset = 0.0
        self._marquee_timer.stop()
        self.update()

    def _step_marquee(self):
        now = time.monotonic()
        dt = max(0.0, min(0.1, now - self._last_tick))
        self._last_tick = now
        if not self._overflow or not self.isVisible():
            self.reset_marquee()
            return
        if self._returning:
            self._offset = max(0.0, self._offset - self.RETURN_SPEED * dt)
            if self._offset <= 0.0:
                self._offset = 0.0
                self._returning = False
                self._marquee_timer.stop()
            self.update()
            return
        if not self._hovered:
            self._marquee_timer.stop()
            return
        if now < self._pause_until:
            return
        cycle = float(self._text_width + self.LOOP_GAP)
        prev = self._offset
        self._offset += self.SCROLL_SPEED * dt
        if self._offset >= cycle:
            self._offset = 0.0
            self._pause_until = now + self.LOOP_HOLD
        if self._offset != prev:
            self.update()

    def paintEvent(self, event):
        if not self._overflow or (self._offset <= 0.0 and not self._returning):
            return super().paintEvent(event)
        rect = self.contentsRect()
        p = QPainter(self)
        p.setClipRect(rect)
        p.setFont(self.font())
        p.setPen(self.palette().color(self.foregroundRole()))
        fm = self.fontMetrics()
        baseline = rect.top() + (rect.height() + fm.ascent() - fm.descent()) / 2.0
        x = rect.left() - self._offset
        p.drawText(QPointF(x, baseline), self._full_text)
        if self._hovered:
            p.drawText(QPointF(x + self._text_width + self.LOOP_GAP, baseline), self._full_text)
        p.end()


class _VolumeSlider(QSlider):
    """Click anywhere on the track; publish one value when a drag finishes."""

    def __init__(self):
        super().__init__(Qt.Horizontal)
        self.setRange(0, 100)
        self.setTracking(False)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAccessibleName("当前播放器音量")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(66, 23)

    def _point_value(self, event):
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        handle = self.style().subControlRect(QStyle.CC_Slider, option, QStyle.SC_SliderHandle, self)
        span = max(1, self.width() - handle.width())
        return QStyle.sliderValueFromPosition(0, 100, round(event.position().x() - handle.width()/2),
                                              span, option.upsideDown)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        self.setSliderDown(True)
        self.setSliderPosition(self._point_value(event))
        event.accept()

    def mouseMoveEvent(self, event):
        if not self.isSliderDown():
            return super().mouseMoveEvent(event)
        self.setSliderPosition(self._point_value(event))
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or not self.isSliderDown():
            return super().mouseReleaseEvent(event)
        self.setSliderPosition(self._point_value(event))
        self.setSliderDown(False)
        event.accept()


class _Progress(QWidget):
    def __init__(self):
        super().__init__()
        self.fraction = None
        self.theme_key = "kimono"
        self.setFixedHeight(5)
        self.setAccessibleName("播放进度")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_theme(self, theme_key):
        key = _resolve_theme_key(theme_key)
        if self.theme_key != key:
            self.theme_key = key
            self.update()

    def set_fraction(self, value):
        if self.fraction != value:
            self.fraction = value
            self.update()

    def paintEvent(self, _event):
        theme = _THEMES[self.theme_key]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme["prog_track"]))
        p.drawRoundedRect(QRectF(0, 1, self.width(), 3), 1.5, 1.5)
        if self.fraction is not None and self.fraction > 0:
            w = self.width() * self.fraction
            if theme["prog_start"] != theme["prog_end"]:
                grad = QLinearGradient(0, 0, max(1.0, float(self.width())), 0)
                grad.setColorAt(0, QColor(theme["prog_start"]))
                grad.setColorAt(1, QColor(theme["prog_end"]))
                p.setBrush(grad)
            else:
                p.setBrush(QColor(theme["prog_start"]))
            p.drawRoundedRect(QRectF(0, 1, w, 3), 1.5, 1.5)
        p.end()


def _timestamp(value):
    if value is None or not math.isfinite(value) or value < 0:
        return "–:––"
    minutes, seconds = divmod(int(value), 60)
    if minutes >= 60:
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02}:{seconds:02}"
    return f"{minutes}:{seconds:02}"


def _position(area, pet, size):
    """Return a global position in logical pixels, accounting for negative monitor origins."""
    def clamp(value, lower, upper):
        return max(lower, min(value, upper))

    left, right = area.left(), area.right()-size.width()+1
    top, bottom = area.top(), area.bottom()-size.height()+1
    # The rig's upper hair reaches y=8 in 512-unit artwork. The renderer
    # adds 5 pixels of headroom to the pet window before scaling the artwork.
    above = pet.top() + 5 + round(pet.width()*8/512) - size.height() - 5
    center_x = clamp(pet.center().x()-size.width()//2, left, right)
    if above >= top:
        return QPoint(center_x, clamp(above, top, bottom))
    if pet.left()-size.width()-6 >= left:
        return QPoint(pet.left()-size.width()-6, clamp(pet.top(), top, bottom))
    if pet.right()+7 <= right:
        return QPoint(pet.right()+7, clamp(pet.top(), top, bottom))
    return QPoint(center_x, clamp(pet.bottom()+6, top, bottom))


class MiniPlayer(QWidget):
    command_requested = Signal(str)
    volume_requested = Signal(int)
    learn_cover_requested = Signal()
    cover_library_requested = Signal()
    cancel_cover_job_requested = Signal()

    _BASE_HEIGHT = 89
    _JOB_BAR_EXTRA_HEIGHT = 24

    def __init__(self, pet_widget):
        super().__init__(pet_widget, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus)
        self.pet = pet_widget
        self.theme_key = "kimono"
        self.track = None
        self.state = "unknown"
        self._controls = set()
        self._volume = None
        self._full_title = ""
        self._artist = ""
        self._source_app = ""
        self._source_mode = "all"
        self._source_name = "当前播放器"
        self._speaker_dimmed = True
        self._hovered = False
        self._sing_cover_enabled = False
        self._local_cover_title = None
        self._local_cover_playing = False
        self._local_cover_track = None
        self._cover_job_active = False
        self._cover_job_text = ""
        self._bound_cover_manager = None
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWindowTitle("Miku · 小播放器")
        self.setObjectName("miniPlayer")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 7, 14, 6)
        layout.setSpacing(4)
        info = QHBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(8)
        self.record = _Record()
        info.addWidget(self.record)
        caption = QVBoxLayout()
        caption.setSpacing(0)
        self.title = _MarqueeTitleLabel()
        self.time_label = QLabel("–:–– / –:––")
        self.time_label.setObjectName("trackTime")
        self.time_label.setFont(tabular_num_font(11))
        self.time_label.setAccessibleName("已播时间与总时长")
        self.time_label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.source_badge = QLabel()
        self.source_badge.setObjectName("sourceBadge")
        self.source_badge.setTextFormat(Qt.PlainText)
        self.source_badge.setAlignment(Qt.AlignCenter)
        self.source_badge.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.source_badge.setAccessibleName("播放器来源")
        self.source_badge.setProperty("paused", False)
        self.source_badge.hide()
        time_row = QHBoxLayout()
        time_row.setContentsMargins(0, 0, 0, 0)
        time_row.setSpacing(6)
        time_row.addWidget(self.time_label)
        time_row.addStretch(1)
        time_row.addWidget(self.source_badge)
        caption.addWidget(self.title)
        caption.addLayout(time_row)
        info.addLayout(caption, 1)
        self._icons = {}
        self._rebuild_icons("kimono")
        # 本机初音翻唱快捷按钮（默认完全隐藏，零占位，未启用时日常用户 0 感知）
        self._cover_actions = QWidget()
        cover_row = QHBoxLayout(self._cover_actions)
        cover_row.setContentsMargins(0, 0, 0, 0)
        cover_row.setSpacing(2)
        self.learn_btn = self._cover_button("learn", "边听边学（录制/导入学唱）")
        self.library_btn = self._cover_button("library", "打开 Miku 翻唱歌单")
        self.learn_btn.clicked.connect(self.learn_cover_requested)
        self.library_btn.clicked.connect(self.cover_library_requested)
        cover_row.addWidget(self.learn_btn)
        cover_row.addWidget(self.library_btn)
        self.learn_btn.hide()
        self.library_btn.hide()
        self._cover_actions.hide()
        info.addWidget(self._cover_actions, 0, Qt.AlignTop)
        layout.addLayout(info)
        self.progress = _Progress()
        layout.addWidget(self.progress)
        controls = QHBoxLayout()
        controls.setSpacing(3)
        self.previous = self._button("previous", "上一首")
        self.toggle = self._button("play", "播放")
        self.toggle.setObjectName("transportMain")
        self.next = self._button("next", "下一首")
        controls.addWidget(self.previous)
        controls.addWidget(self.toggle)
        controls.addWidget(self.next)
        controls.addStretch(1)
        self.speaker = QLabel()
        self.speaker.setFixedSize(20, 20)
        self.speaker.setAlignment(Qt.AlignCenter)
        controls.addWidget(self.speaker)
        self.volume = _VolumeSlider()
        self.volume.valueChanged.connect(self.volume_requested)
        controls.addWidget(self.volume)
        layout.addLayout(controls)
        # 活动翻唱练歌进度条与一键取消区（默认完全隐藏，零占位，绝不影响非翻唱态 254x89 几何）
        self._cover_job_bar = QWidget()
        job_bar_box = QVBoxLayout(self._cover_job_bar)
        job_bar_box.setContentsMargins(0, 1, 0, 0)
        job_bar_box.setSpacing(2)
        self.cover_job_progress = _Progress()
        self.cover_job_progress.setFixedHeight(3)
        self.cover_job_progress.setAccessibleName("练歌进度")
        job_row = QHBoxLayout()
        job_row.setContentsMargins(0, 0, 0, 0)
        job_row.setSpacing(4)
        self.cover_job_label = QLabel("")
        self.cover_job_label.setObjectName("coverJobLabel")
        self.cover_job_label.setTextFormat(Qt.PlainText)
        self.cover_job_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.cover_job_cancel_btn = QPushButton(self._icons["cancel"], "取消")
        self.cover_job_cancel_btn.setObjectName("coverJobCancel")
        self.cover_job_cancel_btn.setAccessibleName("取消练歌")
        self.cover_job_cancel_btn.setToolTip("取消当前练歌任务并释放显存")
        self.cover_job_cancel_btn.setIconSize(QSize(11, 11))
        self.cover_job_cancel_btn.setFixedHeight(17)
        self.cover_job_cancel_btn.setFocusPolicy(Qt.NoFocus)
        self.cover_job_cancel_btn.setCursor(Qt.PointingHandCursor)
        self.cover_job_cancel_btn.clicked.connect(self._on_cancel_cover_job_clicked)
        job_row.addWidget(self.cover_job_label, 1)
        job_row.addWidget(self.cover_job_cancel_btn)
        job_bar_box.addWidget(self.cover_job_progress)
        job_bar_box.addLayout(job_row)
        self.cover_job_cancel_btn.hide()
        self._cover_job_bar.hide()
        layout.addWidget(self._cover_job_bar)
        self.previous.clicked.connect(lambda: self.command_requested.emit("previous"))
        self.toggle.clicked.connect(lambda: self.command_requested.emit(self._toggle_command()))
        self.next.clicked.connect(lambda: self.command_requested.emit("next"))
        self.timer = QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self._refresh_progress)
        self.setFixedSize(254, self._BASE_HEIGHT)
        self._apply_theme("kimono")
        self.set_volume(None)
        self._update_buttons()
        self._update_title()
        self._update_source_badge()
        self.pet.installEventFilter(self)

    @property
    def source_name(self) -> str:
        return self._source_name

    def _rebuild_icons(self, theme_key):
        theme = _THEMES[theme_key]
        self._icons = {
            key: _icon(key, theme["main_icon"] if key in ("play", "pause") else theme["sub_icon"])
            for key in ("previous", "next", "play", "pause", "volume", "muted", "learn", "library", "cancel")
        }
        self._icons["volume_disabled"] = _icon("volume", theme["speaker_disabled"], opacity=0.42)
        self._icons["muted_disabled"] = _icon("muted", theme["speaker_disabled"], opacity=0.42)

    def _cover_button(self, kind, tip):
        button = QPushButton(self._icons[kind], "")
        button.setAccessibleName("学唱" if kind == "learn" else "翻唱歌单")
        button.setToolTip(tip)
        button.setIconSize(QSize(14, 14))
        button.setFixedSize(21, 21)
        button.setFocusPolicy(Qt.NoFocus)
        button.setCursor(Qt.PointingHandCursor)
        return button

    def set_sing_cover_enabled(self, enabled: bool):
        """控制「学唱 / 歌单」快捷图标显隐；默认关闭态完全隐藏不占任何布局空间。"""
        flag = bool(enabled)
        self._sing_cover_enabled = flag
        self.learn_btn.setVisible(flag)
        self.library_btn.setVisible(flag)
        self._cover_actions.setVisible(flag)
        if not flag:
            self.clear_cover_job_status()
        self._update_title()
        self._update_source_badge()

    def _on_cancel_cover_job_clicked(self):
        self.cover_job_cancel_btn.setEnabled(False)
        self.cancel_cover_job_requested.emit()
        mgr = self._bound_cover_manager
        if mgr is not None and hasattr(mgr, "cancel_active_job"):
            mgr.cancel_active_job()

    def _refresh_cover_job_label(self):
        if not self._cover_job_active:
            return
        avail = max(48, self.width() - 88)
        fm = self.cover_job_label.fontMetrics()
        self.cover_job_label.setText(fm.elidedText(self._cover_job_text, Qt.ElideRight, avail))
        self.cover_job_label.setToolTip(self._cover_job_text)

    def set_cover_job_status(self, job_id: str | None, progress: int = 0, label: str = ""):
        """展示或隐藏活动翻唱练歌进度与一键取消按钮；仅练歌进行中展开，平时零占位。"""
        clean_label = " ".join(str(label or "").split())
        if (not job_id and not clean_label) or int(progress or 0) >= 100:
            self.clear_cover_job_status()
            return
        pct = max(0, min(100, int(progress or 0)))
        self._cover_job_active = True
        self._cover_job_text = f"{clean_label or '练歌中…'} {pct}%"
        self.cover_job_progress.set_fraction(pct / 100.0)
        self.cover_job_cancel_btn.setEnabled(True)
        self.cover_job_cancel_btn.show()
        self._cover_job_bar.show()
        target_h = self._BASE_HEIGHT + self._JOB_BAR_EXTRA_HEIGHT
        if self.height() != target_h:
            self.setFixedHeight(target_h)
        self._refresh_cover_job_label()
        if self.isVisible():
            self.reposition()
        self.update()

    def clear_cover_job_status(self, *_args):
        """收起练歌进度与取消按钮并严格恢复默认 89px 高度。"""
        changed = self._cover_job_active or self._cover_job_bar.isVisible() or self.height() != self._BASE_HEIGHT
        self._cover_job_active = False
        self._cover_job_text = ""
        self.cover_job_label.setText("")
        self.cover_job_progress.set_fraction(None)
        self.cover_job_cancel_btn.hide()
        self._cover_job_bar.hide()
        if self.height() != self._BASE_HEIGHT:
            self.setFixedHeight(self._BASE_HEIGHT)
        if changed:
            if self.isVisible():
                self.reposition()
            self.update()

    def bind_cover_manager(self, cover_manager):
        """绑定 SingCoverManager 信号以自动同步练歌进度条与一键取消按钮。"""
        prev = self._bound_cover_manager
        if prev is not None and prev is not cover_manager:
            for sig_name, slot in (
                ("status_changed", self.set_cover_job_status),
                ("job_finished", self.clear_cover_job_status),
                ("job_failed", self.clear_cover_job_status),
                ("job_cancelled", self.clear_cover_job_status),
            ):
                sig = getattr(prev, sig_name, None)
                if sig is not None:
                    try:
                        sig.disconnect(slot)
                    except (RuntimeError, TypeError):
                        pass
        self._bound_cover_manager = cover_manager
        if cover_manager is None:
            self.clear_cover_job_status()
            return
        cover_manager.status_changed.connect(self.set_cover_job_status)
        cover_manager.job_finished.connect(self.clear_cover_job_status)
        cover_manager.job_failed.connect(self.clear_cover_job_status)
        if hasattr(cover_manager, "job_cancelled"):
            cover_manager.job_cancelled.connect(self.clear_cover_job_status)
        active = cover_manager.active_job_info() if hasattr(cover_manager, "active_job_info") else None
        if active is not None:
            self.set_cover_job_status(
                str(active.get("job_id") or ""),
                int(active.get("progress") or 0),
                str(active.get("stage_label") or "练歌中…"),
            )
        else:
            self.clear_cover_job_status()

    def set_local_cover_active(
        self,
        title: str | None,
        playing: bool = False,
        *,
        duration: float | None = None,
        position: float | None = None,
    ):
        """切换或退出本地初音翻唱曲目展示态，同步驱动唱片旋转、进度与播控按钮。"""
        clean = clean_music_title(str(title or "")) if title else ""
        if clean:
            self._local_cover_title = clean
            self._local_cover_playing = bool(playing)
            self._local_cover_track = TrackInfo(
                title=clean,
                position=0.0 if position is None else max(0.0, float(position)),
                duration=None if duration is None else max(0.0, float(duration)),
                rate=1.0 if playing else 0.0,
                source_app="初音翻唱",
            )
            self.record.set_spinning(bool(playing) and self.isVisible())
        else:
            self._local_cover_title = None
            self._local_cover_playing = False
            self._local_cover_track = None
            self.record.set_spinning(self.state == "playing" and self.isVisible())
        self._update_title()
        self._update_buttons()
        self._update_source_badge()
        self._refresh_progress()

    def _update_speaker_icon(self):
        enabled = self.volume.isEnabled()
        muted = self._volume == 0
        key = ("muted" if muted else "volume") + ("" if enabled else "_disabled")
        self._speaker_dimmed = not enabled
        self.speaker.setEnabled(enabled)
        self.speaker.setPixmap(self._icons[key].pixmap(QSize(17, 17), self.devicePixelRatioF()))

    def _apply_theme(self, theme_key):
        theme_key = _resolve_theme_key(theme_key)
        theme = _THEMES[theme_key]
        self.theme_key = theme_key
        ui_sans_css = ui_sans_css_font_stack()
        tabular_css = tabular_num_css_font_stack()
        self.setStyleSheet(f"""
            QWidget#miniPlayer QLabel {{background:transparent; padding:0; border:0;}}
            QLabel#trackTitle {{font-family:{ui_sans_css};font-size:14px;
                               color:{theme["title"]};font-weight:600;}}
            QLabel#trackTime {{font-family:{tabular_css};font-size:11px;color:{theme["time"]};}}
            QLabel#sourceBadge {{font-family:{ui_sans_css};font-size:11px;
                                padding:0px 5px; border-radius:6px;
                                background:{theme["badge_bg"]}; color:{theme["badge_fg"]};}}
            QLabel#sourceBadge[paused="true"] {{background:{theme["badge_paused_bg"]};
                                                color:{theme["badge_paused_fg"]};}}
            QPushButton {{border:0; padding:0; background:transparent; border-radius:11px;}}
            QPushButton:hover {{background:{theme["btn_hover"]};}}
            QPushButton:pressed {{background:{theme["btn_pressed"]};}}
            QPushButton#transportMain {{background:{theme["main_bg"]}; border-radius:12px;}}
            QPushButton#transportMain:hover {{background:{theme["main_hover"]};}}
            QPushButton#transportMain:pressed {{background:{theme["main_pressed"]};}}
            QPushButton#transportMain:disabled {{background:{theme["main_disabled"]};}}
            QSlider::groove:horizontal {{height:4px; border-radius:2px; background:{theme["groove"]};}}
            QSlider::sub-page:horizontal {{border-radius:2px; background:{theme["sub_page"]};}}
            QSlider::handle:horizontal {{width:10px; margin:-3px 0; border-radius:5px;
                                        background:{theme["handle"]};}}
            QSlider::handle:horizontal:disabled {{background:{theme["handle_disabled"]};}}
            QSlider::sub-page:horizontal:disabled {{background:{theme["sub_disabled"]};}}
            QLabel#coverJobLabel {{font-family:{ui_sans_css};font-size:11px;
                                   color:{theme["time"]};}}
            QPushButton#coverJobCancel {{font-family:{ui_sans_css};font-size:11px;
                                         padding:0px 5px; border-radius:7px;
                                         background:rgba(190, 74, 54, 24); color:#a64336;}}
            QPushButton#coverJobCancel:hover {{background:rgba(190, 74, 54, 44);}}
            QPushButton#coverJobCancel:disabled {{color:#a8b3ad; background:rgba(140, 155, 148, 22);}}
        """)
        self.time_label.setFont(tabular_num_font(11))
        self.record.set_theme(theme_key)
        self.progress.set_theme(theme_key)
        if hasattr(self, "cover_job_progress"):
            self.cover_job_progress.set_theme(theme_key)
        self._rebuild_icons(theme_key)
        if hasattr(self, "cover_job_cancel_btn"):
            self.cover_job_cancel_btn.setIcon(self._icons["cancel"])
        self._update_buttons()
        self._update_speaker_icon()
        self._update_source_badge()
        self.update()

    def set_theme(self, skin_key):
        """按皮肤清单主题键切换播放器视觉主题，未知主题优雅回退 kimono。"""
        target = _resolve_theme_key(skin_key)
        if target != self.theme_key:
            self._apply_theme(target)

    def set_source_label(self, source_app: str = "", source_mode: str = "all") -> str:
        """动态更新当前联动播放器名称、按钮/音量提示及柔和来源微标。"""
        mode = normalize_music_source(source_mode)
        raw_app = source_app.strip() if isinstance(source_app, str) else ""
        fallback = "QQ 音乐" if mode == "qq" else "当前播放器"
        resolved = friendly_app_name(raw_app, default=fallback)
        self._source_app = raw_app
        self._source_mode = mode
        self._source_name = resolved
        self.volume.setAccessibleName(f"{resolved}音量")
        self._update_buttons()
        self._volume_tooltip()
        self._update_source_badge()
        return resolved

    def _update_source_badge(self):
        if self._local_cover_title:
            paused = not self._local_cover_playing
            badge_text = "已暂停" if paused else "初音翻唱"
            tip = "初音翻唱 · 已暂停" if paused else "正在播放本地初音翻唱"
            visible = True
        else:
            paused = self.state == "paused"
            has_specific_source = bool(self._source_app) or self._source_mode == "qq"
            if paused:
                badge_text = "已暂停"
                tip = f"{self._source_name} · 已暂停" if has_specific_source else "播放已暂停"
                visible = True
            elif has_specific_source:
                max_w = min(92, max(44, self.width() - 148))
                badge_text = self.source_badge.fontMetrics().elidedText(self._source_name, Qt.ElideRight, max_w)
                tip = f"当前联动：{self._source_name}"
                visible = bool(badge_text)
            else:
                badge_text = ""
                tip = ""
                visible = False
        if bool(self.source_badge.property("paused")) != paused:
            self.source_badge.setProperty("paused", paused)
            style = self.source_badge.style()
            style.unpolish(self.source_badge)
            style.polish(self.source_badge)
        self.source_badge.setText(badge_text)
        self.source_badge.setToolTip(tip)
        self.source_badge.setVisible(visible)
        self.update()

    def _button(self, kind, name):
        button = QPushButton(self._icons[kind], "")
        button.setAccessibleName(name)
        button.setToolTip(name)
        button.setIconSize(QSize(16, 16))
        button.setFixedSize(31, 24)
        button.setFocusPolicy(Qt.NoFocus)
        button.setCursor(Qt.PointingHandCursor)
        return button

    def _toggle_command(self):
        if self._local_cover_title:
            return "pause" if self._local_cover_playing else "play"
        return "pause" if self.state == "playing" else "play"

    def _update_buttons(self):
        command = self._toggle_command()
        if hasattr(self, "learn_btn"):
            self.learn_btn.setIcon(self._icons["learn"])
        if hasattr(self, "library_btn"):
            self.library_btn.setIcon(self._icons["library"])
        if self._local_cover_title:
            for button, action, label in (
                (self.previous, "previous", "上一首翻唱"),
                (self.toggle, command, "暂停翻唱" if command == "pause" else "继续翻唱"),
                (self.next, "next", "下一首翻唱"),
            ):
                button.setEnabled(True)
                button.setIcon(self._icons[action])
                button.setAccessibleName(label)
                button.setToolTip(label)
            self.volume.setEnabled(self._volume is not None)
            self._update_speaker_icon()
            return
        changing = self.state in ("changing", "unknown", "absent")
        for button, action, label in ((self.previous, "previous", "上一首"),
                                      (self.toggle, command, "暂停" if command=="pause" else "播放"),
                                      (self.next, "next", "下一首")):
            button.setEnabled(action in self._controls and not changing)
            button.setIcon(self._icons[action])
            button.setAccessibleName(label)
            button.setToolTip(label if button.isEnabled() else f"{self._source_name}暂不支持{label}")
        self.volume.setEnabled("volume" in self._controls and self._volume is not None)
        self._update_speaker_icon()

    def set_controls(self, controls):
        self._controls = set(controls)
        self._update_buttons()
        self._volume_tooltip()

    def set_playback_state(self, state):
        self.state = state
        if not self._local_cover_title:
            self.record.set_spinning(state == "playing" and self.isVisible())
        self._update_buttons()
        self._update_source_badge()

    def set_track(self, track):
        self.track = track
        source_app = (getattr(track, "source_app", "") or "").strip() if track is not None else ""
        if source_app and source_app != self._source_app:
            self.set_source_label(source_app, self._source_mode)
        artist = " ".join(str(getattr(track, "artist", "") or "").split()) if track is not None else ""
        self._artist = artist
        self._full_title = (
            clean_music_title(track.title, artist=artist, source_app=source_app)
            if track is not None
            else ""
        )
        self._update_title()
        self._refresh_progress()

    def _update_title(self):
        if self._local_cover_title:
            full = self._local_cover_title
            self.title.set_full_text(full)
        else:
            full = self._full_title or "正在获取歌名…"
            self.title.set_full_text(full)
            if self._full_title and self._artist and self._artist.casefold() not in self._full_title.casefold():
                self.title.setToolTip(f"{self._full_title} — {self._artist}")

    def _refresh_progress(self):
        active_track = self._local_cover_track if self._local_cover_track is not None else self.track
        current = active_track.position_at(time.monotonic()) if active_track is not None else None
        duration = active_track.duration if active_track is not None else None
        fraction = None
        if current is not None and duration is not None and duration > 0:
            fraction = min(1., max(0., current/duration))
        self.progress.set_fraction(fraction)
        self.time_label.setText(f"{_timestamp(current)} / {_timestamp(duration)}")

    def _volume_tooltip(self):
        text = (
            f"{self._source_name}音量 {self.volume.value()}%"
            if self.volume.isEnabled()
            else f"{self._source_name}音量暂不可用"
        )
        self.speaker.setToolTip(text)
        self.volume.setToolTip(text)

    def set_volume(self, level):
        self._volume = None if level is None else min(100, max(0, round(level)))
        if not self.volume.isSliderDown():
            blocked = self.volume.blockSignals(True)
            self.volume.setValue(self._volume or 0)
            self.volume.blockSignals(blocked)
        self.volume.setEnabled(self._volume is not None and ("volume" in self._controls or bool(self._local_cover_title)))
        self._update_speaker_icon()
        self._volume_tooltip()

    def show_error(self, message):
        if self.isVisible() and message:
            QToolTip.showText(self.mapToGlobal(QPoint(12, self.height())), message, self, self.rect(), 3800)

    def eventFilter(self, watched, event):
        if watched is self.pet and self.isVisible() and event.type() in (
                QEvent.Move, QEvent.Resize, QEvent.Type.ScreenChangeInternal):
            self.reposition()
        return super().eventFilter(watched, event)

    def reposition(self):
        pet = self.pet.frameGeometry()
        screen = QGuiApplication.screenAt(pet.center()) or self.pet.screen() or QGuiApplication.primaryScreen()
        if screen:
            area = screen.availableGeometry()
            width = min(area.width(), max(222, min(276, round(pet.width()*.92))))
            if self.width() != width:
                self.setFixedWidth(width)
            self.move(_position(area, pet, self.size()))

    def present(self):
        self.reposition()
        if not self.isVisible():
            self.show()

    def enterEvent(self, event):
        self._hovered = True
        self.title.set_hovered(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.title.set_hovered(False)
        super().leaveEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        spinning = self._local_cover_playing if self._local_cover_title else (self.state == "playing")
        self.record.set_spinning(spinning)
        self._update_title()
        self._update_source_badge()
        self._refresh_progress()
        self.timer.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_title()
        self._update_source_badge()
        self._refresh_cover_job_label()

    def hideEvent(self, event):
        self._hovered = False
        self.title.reset_marquee()
        self.record.set_spinning(False)
        self.timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _event):
        theme = _THEMES[self.theme_key]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        frame = QRectF(2.5, 1.5, self.width() - 5.0, self.height() - 5.5)
        p.setPen(Qt.NoPen)
        # 双层柔扩散外投影：外层广角浅晕 + 内层贴底承托，提升深/浅桌面壁纸下的立体通透感
        p.setBrush(QColor(*theme["shadow_soft"]))
        p.drawRoundedRect(frame.adjusted(-1.5, 0.5, 1.5, 3.5), 17.5, 17.5)
        p.setBrush(QColor(*theme["shadow"]))
        p.drawRoundedRect(frame.adjusted(-0.5, 1.0, 0.5, 2.2), 16.5, 16.5)
        surface = QLinearGradient(frame.left(), frame.top(), frame.right(), frame.bottom())
        surface.setColorAt(0, QColor(theme["bg_top"]))
        surface.setColorAt(1, QColor(theme["bg_bottom"]))
        p.setBrush(surface)
        p.setPen(QPen(QColor(theme["border"]), 1))
        p.drawRoundedRect(frame, 16, 16)
        # 内侧一圈轻透宣纸亮边，深色壁纸下边缘轮廓更柔和立体
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 120), 0.8))
        p.drawRoundedRect(frame.adjusted(0.8, 0.8, -0.8, -0.8), 15.2, 15.2)
        if theme["star_accents"]:
            # 居家睡衣卡片在留白处点缀细腻星点（若右侧显示来源微标则避让至右上角，零文字碰撞）
            p.setPen(Qt.NoPen)
            if self.source_badge.isVisible():
                sx, sy = frame.right() - 10.5, frame.top() + 9.5
                scale = 0.72
            else:
                sx, sy = frame.right() - 16.0, frame.top() + 29.5
                scale = 1.0
            r_out, r_in = 4.4 * scale, 1.35 * scale
            star = QPolygonF([
                QPointF(sx, sy - r_out), QPointF(sx + r_in, sy - r_in),
                QPointF(sx + r_out, sy), QPointF(sx + r_in, sy + r_in),
                QPointF(sx, sy + r_out), QPointF(sx - r_in, sy + r_in),
                QPointF(sx - r_out, sy), QPointF(sx - r_in, sy - r_in),
            ])
            p.setBrush(QColor(110, 201, 190, 185))
            p.drawPolygon(star)
            p.setBrush(QColor(242, 168, 198, 200))
            p.drawEllipse(QPointF(sx - 9.0 * scale, sy + 2.6 * scale), 1.8 * scale, 1.8 * scale)
            p.setBrush(QColor(178, 156, 226, 175))
            p.drawEllipse(QPointF(sx - 6.2 * scale, sy - 3.6 * scale), 1.35 * scale, 1.35 * scale)
        p.end()

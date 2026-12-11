"""专注模式桌面迷你悬浮计时条：仿头顶小播放器风格，不抢占焦点。"""
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QLinearGradient, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ambient_sound import AMBIENT_LABELS
from focus_timer import PHASE_NAMES
from miku_fonts import tabular_num_css_font_stack, tabular_num_font, ui_sans_css_font_stack
from skin_manifest import skin_ui_theme_key


_MINI_AMBIENT_SHORT = {
    "off": "静音",
    "rain": "轻雨",
    "wind": "林风",
    "study": "书页",
    "fireplace": "暖炉",
    "night": "夏夜",
    "auto_weather": "天气",
    "random": "随机",
    "mixer": "混音",
}


_THEMES = {
    "kimono": {
        "shadow_soft": (48, 76, 60, 14),
        "shadow": (48, 76, 60, 32),
        "bg_top": (253, 255, 250, 248),
        "bg_bottom": (236, 246, 239, 248),
        "border": "#b2cebc",
        "phase": "#396859",
        "clock": "#224b40",
        "task": "#5b796e",
        "btn_bg": "#e4f0e8",
        "btn_fg": "#2b5949",
        "btn_hover": "#d4e8dc",
        "primary_bg": "#3b7c68",
        "primary_hover": "#2f6957",
        "prog_track": "#dce9df",
        "prog_start": "#528f78",
        "prog_end": "#528f78",
        "star_accents": False,
    },
    "pajama": {
        "shadow_soft": (88, 68, 134, 15),
        "shadow": (88, 68, 134, 34),
        "bg_top": (253, 250, 255, 248),
        "bg_bottom": (238, 231, 251, 248),
        "border": "#c4b3e6",
        "phase": "#5e4a8c",
        "clock": "#3f2f63",
        "task": "#726199",
        "btn_bg": "#ede5fb",
        "btn_fg": "#533f82",
        "btn_hover": "#dfd2f7",
        "primary_bg": "#8267c9",
        "primary_hover": "#6f53b8",
        "prog_track": "#e4dcf5",
        "prog_start": "#6ec9be",
        "prog_end": "#9077dc",
        "star_accents": True,
    },
}


def _resolve_theme_key(pet_or_key) -> str:
    key = skin_ui_theme_key(pet_or_key)
    return key if key in _THEMES else "kimono"


class _ThinBar(QWidget):
    """纤细的专注进度条。"""

    def __init__(self):
        super().__init__()
        self._fraction = 0.0
        self.theme_key = "kimono"
        self.setFixedHeight(4)

    def set_theme(self, theme_key):
        key = _resolve_theme_key(theme_key)
        if self.theme_key != key:
            self.theme_key = key
            self.update()

    def set_fraction(self, value):
        clamped = max(0.0, min(1.0, float(value)))
        if abs(clamped - self._fraction) > 1e-4:
            self._fraction = clamped
            self.update()

    def paintEvent(self, _event):
        theme = _THEMES[self.theme_key]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme["prog_track"]))
        p.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 2, 2)
        if self._fraction > 0:
            if theme["prog_start"] != theme["prog_end"]:
                grad = QLinearGradient(0, 0, max(1.0, float(self.width())), 0)
                grad.setColorAt(0, QColor(theme["prog_start"]))
                grad.setColorAt(1, QColor(theme["prog_end"]))
                p.setBrush(grad)
            else:
                p.setBrush(QColor(theme["prog_start"]))
            p.drawRoundedRect(QRectF(0, 0, self.width() * self._fraction, self.height()), 2, 2)
        p.end()


class FocusMiniBar(QWidget):
    """专注期间跟随在桌宠附近的极简计时胶囊。"""

    open_dialog_requested = Signal()
    toggle_ambient_requested = Signal()

    def __init__(self, pet, pomodoro):
        super().__init__(
            None,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus,
        )
        self.pet = pet
        self.pomodoro = pomodoro
        self.theme_key = "kimono"
        self._last_pet_skin = self._detect_pet_skin()
        self._raw_task_text = ""
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWindowTitle("Miku · 专注计时条")
        self.setObjectName("focusMiniBar")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 12)
        outer.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.phase_label = QLabel("专注中")
        self.phase_label.setObjectName("phase")
        self.clock_label = QLabel("25:00")
        self.clock_label.setObjectName("clock")
        self.clock_label.setFont(tabular_num_font(17, weight=QFont.Bold))
        top.addWidget(self.phase_label)
        top.addStretch(1)
        top.addWidget(self.clock_label)
        outer.addLayout(top)

        self.task_label = QLabel()
        self.task_label.setObjectName("task")
        self.task_label.setTextFormat(Qt.PlainText)
        self.task_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.task_label.hide()
        outer.addWidget(self.task_label)

        self.progress = _ThinBar()
        outer.addWidget(self.progress)

        row = QHBoxLayout()
        row.setSpacing(5)
        self.toggle_button = QPushButton("暂停")
        self.toggle_button.setObjectName("primary")
        self.toggle_button.setFocusPolicy(Qt.NoFocus)
        self.toggle_button.clicked.connect(self._toggle_timer)

        self.skip_button = QPushButton("休息")
        self.skip_button.setFocusPolicy(Qt.NoFocus)
        self.skip_button.clicked.connect(self.pomodoro.skip)

        self.ambient_button = QPushButton("白噪")
        self.ambient_button.setFocusPolicy(Qt.NoFocus)
        self.ambient_button.setToolTip("切换专注环境白噪音")
        self.ambient_button.clicked.connect(self.toggle_ambient_requested)

        self.detail_button = QPushButton("详情")
        self.detail_button.setFocusPolicy(Qt.NoFocus)
        self.detail_button.clicked.connect(self.open_dialog_requested)

        for btn in (self.toggle_button, self.skip_button, self.ambient_button, self.detail_button):
            row.addWidget(btn)
        outer.addLayout(row)

        self.setFixedWidth(220)
        self._ambient_popover = None
        self._apply_theme(self._last_pet_skin)
        self.pomodoro.changed.connect(self.refresh)
        if self.pet is not None:
            self.pet.installEventFilter(self)
        self.refresh()

    def _detect_pet_skin(self) -> str:
        return _resolve_theme_key(self.pet)

    def _sync_theme_from_pet(self):
        detected = self._detect_pet_skin()
        if detected != self._last_pet_skin:
            self._last_pet_skin = detected
            self.set_theme(detected)

    def _apply_theme(self, theme_key: str):
        key = _resolve_theme_key(theme_key)
        theme = _THEMES[key]
        self.theme_key = key
        ui_sans_css = ui_sans_css_font_stack()
        tabular_css = tabular_num_css_font_stack()
        self.setStyleSheet(
            f"""
            QLabel#phase {{ color: {theme["phase"]}; font-family: {ui_sans_css}; font-size: 11px; font-weight: 600; background: transparent; }}
            QLabel#clock {{ color: {theme["clock"]}; font-family: {tabular_css}; font-size: 17px; font-weight: 700; background: transparent; }}
            QLabel#task {{ color: {theme["task"]}; font-family: {ui_sans_css}; font-size: 11px; background: transparent; }}
            QPushButton {{ background: {theme["btn_bg"]}; color: {theme["btn_fg"]}; border: 0; border-radius: 7px;
                           padding: 3px 8px; font-family: {ui_sans_css}; font-size: 11px; }}
            QPushButton:hover {{ background: {theme["btn_hover"]}; }}
            QPushButton#primary {{ background: {theme["primary_bg"]}; color: white; font-weight: 600; }}
            QPushButton#primary:hover {{ background: {theme["primary_hover"]}; }}
            """
        )
        self.clock_label.setFont(tabular_num_font(17, weight=QFont.Bold))
        self.progress.set_theme(key)
        pop = getattr(self, "_ambient_popover", None)
        if pop is not None and callable(getattr(pop, "set_theme", None)):
            pop.set_theme(key)
        if self._raw_task_text:
            self._update_task_label_elide()
        self.update()

    def _update_task_label_elide(self):
        """按当前可用像素宽度动态省略长专注任务名，并保留完整原文为 toolTip。"""
        if not self._raw_task_text:
            self.task_label.clear()
            self.task_label.setToolTip("")
            self.task_label.hide()
            return
        self.task_label.ensurePolished()
        margins = self.layout().contentsMargins() if self.layout() is not None else None
        margin_w = (margins.left() + margins.right()) if margins is not None else 28
        fallback_w = max(24, self.width() - margin_w)
        rect_w = self.task_label.contentsRect().width()
        avail_w = max(24, min(rect_w, fallback_w)) if rect_w > 20 else fallback_w
        full = f"目标：{self._raw_task_text}"
        fm = QFontMetrics(self.task_label.font())
        self.task_label.setText(fm.elidedText(full, Qt.ElideRight, avail_w))
        self.task_label.setToolTip(self._raw_task_text)
        self.task_label.show()

    def set_theme(self, skin_key: str):
        """按皮肤清单主题键切换专注浮层主题，未知主题优雅回退 kimono。"""
        target = _resolve_theme_key(skin_key)
        if target != self.theme_key:
            self._apply_theme(target)

    def _toggle_timer(self):
        t = self.pomodoro
        if t.waiting:
            t.start()
        elif t.running:
            t.pause()
        elif t.paused:
            t.resume()

    def set_ambient_mode(self, mode, summary=""):
        label = AMBIENT_LABELS.get(mode, "关闭白噪音")
        short = _MINI_AMBIENT_SHORT.get(mode, "静音" if mode == "off" else label[:2])
        self.ambient_button.setText(short)
        detail = str(summary or "").strip()
        if mode != "off" and detail and detail != label:
            self.ambient_button.setToolTip(f"当前白噪音：{label}（{detail} · 点击切换）")
        else:
            self.ambient_button.setToolTip(f"当前白噪音：{label}（点击切换）")

    def refresh(self):
        self._sync_theme_from_pet()
        t = self.pomodoro
        if t.phase == "idle":
            return
        name = PHASE_NAMES.get(t.phase, "专注")
        suffix = "结束" if t.waiting else "已暂停" if t.paused else "中"
        self.phase_label.setText(f"{name}{suffix} · 第 {t.round_number} 轮")
        seconds = t.remaining_seconds
        m, s = divmod(seconds, 60)
        self.clock_label.setText(f"{m:02d}:{s:02d}")
        total = max(1, getattr(t, t.phase + "_minutes", 25) * 60)
        self.progress.set_fraction((total - seconds) / total)
        self._raw_task_text = getattr(t, "task_label", "").strip()
        self._update_task_label_elide()
        if t.waiting:
            self.toggle_button.setText("下一段")
            self.skip_button.hide()
        else:
            self.toggle_button.setText("继续" if t.paused else "暂停")
            is_focus = t.phase == "focus"
            self.skip_button.setText("休息" if is_focus else "跳过")
            self.skip_button.setToolTip("提前进入休息" if is_focus else "跳过剩余休息")
            self.skip_button.show()
        self.adjustSize()
        if self.isVisible():
            self.reposition()

    def present(self):
        self.refresh()
        self.reposition()
        self.show()

    def reposition(self):
        if self.pet is None:
            return
        pet_rect = self.pet.frameGeometry()
        screen = QGuiApplication.screenAt(pet_rect.center()) or self.pet.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry().adjusted(6, 6, -6, -6)
        w, h = self.width(), self.height()
        # 优先置于书桌上方居中，避开遮挡 Miku 脸部；顶边不够放时移至侧方或下方。
        candidates = (
            QPoint(pet_rect.center().x() - w // 2, pet_rect.top() - h - 6),
            QPoint(pet_rect.left() - w - 8, pet_rect.top() + 18),
            QPoint(pet_rect.right() + 8, pet_rect.top() + 18),
            QPoint(pet_rect.center().x() - w // 2, pet_rect.bottom() + 6),
        )
        chosen = None
        for pt in candidates:
            x = max(area.left(), min(pt.x(), area.right() - w + 1))
            y = max(area.top(), min(pt.y(), area.bottom() - h + 1))
            rect = self.rect().translated(x, y)
            if not rect.intersects(pet_rect):
                chosen = QPoint(x, y)
                break
        if chosen is None:
            pt = candidates[0]
            chosen = QPoint(
                max(area.left(), min(pt.x(), area.right() - w + 1)),
                max(area.top(), min(pt.y(), area.bottom() - h + 1)),
            )
        if self.pos() != chosen:
            self.move(chosen)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._raw_task_text:
            self._update_task_label_elide()

    def eventFilter(self, watched, event):
        if watched is self.pet and self.isVisible():
            if event.type() in (QEvent.Move, QEvent.Resize):
                self.reposition()
            elif event.type() == QEvent.Hide:
                self.hide()
        return super().eventFilter(watched, event)

    def paintEvent(self, _event):
        self._sync_theme_from_pet()
        theme = _THEMES[self.theme_key]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        frame = QRectF(2.5, 1.5, self.width() - 5.0, self.height() - 5.5)
        # 参照 mini_player.py 绘制两层柔和外投影，提升浅色壁纸/纯白文档上的浮层层次感
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(*theme["shadow_soft"]))
        p.drawRoundedRect(frame.adjusted(-1.0, 0.5, 1.0, 3.0), 15, 15)
        p.setBrush(QColor(*theme["shadow"]))
        p.drawRoundedRect(frame.translated(0, 2.0), 14, 14)
        surface = QLinearGradient(frame.left(), frame.top(), frame.right(), frame.bottom())
        surface.setColorAt(0, QColor(*theme["bg_top"]))
        surface.setColorAt(1, QColor(*theme["bg_bottom"]))
        p.setBrush(surface)
        p.setPen(QPen(QColor(theme["border"]), 1.0))
        p.drawRoundedRect(frame, 14, 14)
        if theme["star_accents"]:
            p.setPen(Qt.NoPen)
            sx, sy = frame.left() + 9.0, frame.top() + 9.0
            star = QPolygonF([
                QPointF(sx, sy - 3.6), QPointF(sx + 1.1, sy - 1.1),
                QPointF(sx + 3.6, sy), QPointF(sx + 1.1, sy + 1.1),
                QPointF(sx, sy + 3.6), QPointF(sx - 1.1, sy + 1.1),
                QPointF(sx - 3.6, sy), QPointF(sx - 1.1, sy - 1.1),
            ])
            p.setBrush(QColor(110, 201, 190, 185))
            p.drawPolygon(star)
            p.setBrush(QColor(242, 168, 198, 190))
            p.drawEllipse(QPointF(frame.right() - 8.5, frame.top() + 7.5), 1.6, 1.6)
        p.end()

    def hideEvent(self, event):
        pop = getattr(self, "_ambient_popover", None)
        if pop is not None and pop.isVisible():
            pop.hide()
        super().hideEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.open_dialog_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

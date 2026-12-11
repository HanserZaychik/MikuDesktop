"""Companion attendance and a local, editable scrapbook page."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import re
import time

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (QButtonGroup, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QSizePolicy, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

from desktop_memory import DesktopMemory, LABELS, MEMORY_ERRORS
from focus_heatmap import FocusHeatmapWidget, query_month_focus_heatmap
from miku_core.runtime_log import log_exception_throttled
from settings_widgets import install_no_wheel_guard


class JournalTracker(QObject):
    """Serialize disk work away from the pet's animation thread."""
    finished = Signal(int, object, str)

    def __init__(self, controller):
        super().__init__(controller)
        self.controller = controller
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="MikuJournal")
        self.stopped = False
        self.music_title = ""
        self.sampled = time.monotonic()
        self.last_flush = self.sampled
        self.songs = {}
        self.day = controller.local_now().date()
        self._unwritten = {}  # Accessed only from the serial disk worker.
        self._flush()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.sample)
        self.timer.start(10000)
        monitor = controller.qq_monitor
        monitor.playback_changed.connect(self.sample)
        monitor.track_changed.connect(self.sample)
        controller.app.aboutToQuit.connect(self.stop)

    def _store(self):
        s = self.controller.store
        return DesktopMemory(s.root, s.settings["bot_root"])

    def _flush(self):
        day, songs, self.songs = self.day, self.songs, {}
        memory = self._store()
        def write():
            pending = self._unwritten.setdefault(day, {})
            for title, seconds in songs.items():
                pending[title] = pending.get(title, 0.) + seconds
            for when, values in list(self._unwritten.items()):
                try:
                    memory.record_activity(when, values)
                except MEMORY_ERRORS:
                    return  # Retry at the next flush after a temporary disk/configuration error.
                del self._unwritten[when]
        self.worker.submit(write)

    def sample(self, *_):
        if self.stopped:
            return
        now = time.monotonic()
        elapsed = now - self.sampled
        if self.music_title and 0 < elapsed <= 20:
            self.songs[self.music_title] = self.songs.get(self.music_title, 0.) + elapsed
        self.sampled = now
        monitor = self.controller.qq_monitor
        self.music_title = " ".join(monitor.track.title.split())[:240] if monitor.state == "playing" else ""
        today = self.controller.local_now().date()
        if today != self.day:
            self._flush()
            self.day = today
            self._flush()
            self.last_flush = now
        elif now-self.last_flush >= 30:
            self._flush()
            self.last_flush = now

    def request(self, number, operation):
        if self.stopped:
            return
        self.sample()
        if self.songs:
            self._flush()
        memory = self._store()
        def run():
            try:
                result, error = operation(memory), ""
            except MEMORY_ERRORS as exc:
                result = None
                error = str(exc) if isinstance(exc, ValueError) and str(exc).startswith(("这条", "记忆", "内容", "每条")) else "手账暂时无法读写，请检查机器人目录和本地存储后刷新。"
            if not self.stopped:
                self.finished.emit(number, result, error)
        self.worker.submit(run)

    def record_focus(self, day, minutes, label="", *, completed_at=None):
        """异步记录一轮已完成的番茄钟专注，不阻塞界面动画线程。"""
        if self.stopped or int(minutes) <= 0:
            return
        memory = self._store()
        def write():
            try:
                memory.record_focus(day, minutes, label, completed_at=completed_at)
            except MEMORY_ERRORS:
                pass
        self.worker.submit(write)

    def add_note(self, text):
        """异步写入一条外部手记（例如每日花笺收录）。"""
        if self.stopped or not isinstance(text, str) or not text.strip():
            return
        memory = self._store()
        def write():
            try:
                memory.add(text)
            except MEMORY_ERRORS:
                pass
        self.worker.submit(write)

    def stop(self):
        if not self.stopped:
            self.timer.stop()
            self.sample()
            self._flush()
            self.stopped = True
            self.worker.shutdown(wait=True)


_NOTE_EDITOR_STYLE = """
QDialog#journalNoteDialog { background: #f5faf7; color: #24443f; }
QLabel#noteHint { color: #617d72; font-size: 12px; background: transparent; }
QPlainTextEdit {
    background: #ffffff; color: #24443f; border: 1px solid #cfe0d8;
    border-radius: 10px; padding: 8px 10px; selection-background-color: #c5e9df;
}
QPlainTextEdit:focus { border: 1px solid #64aa95; }
QPushButton { background: #e6f1ea; color: #295848; border: 0; border-radius: 9px; padding: 7px 14px; }
QPushButton:hover { background: #d5eadd; }
QPushButton#primary { background: #397e6e; color: #ffffff; font-weight: 600; }
QPushButton#primary:hover { background: #2b685b; }
QPushButton:disabled { background: #dbe6df; color: #8ca399; }
"""


_JOURNAL_BADGE_STYLES = {
    "花笺": ("#fdf1f3", "#ecced5", "#994b5b"),
    "常听单曲": ("#eaf5f8", "#c4dfe7", "#2b697c"),
    "重要日子": ("#fbf5e6", "#e6d5ab", "#825e21"),
    "偏好": ("#e8f5ee", "#c3e1d2", "#266453"),
    "约定": ("#f5f3e6", "#ddd7b8", "#6d5f29"),
    "近况": ("#ebf4f2", "#c8ded8", "#34685f"),
    "手记": ("#f4f1ea", "#ded7c6", "#655744"),
}


def _entry_badge_spec(row: dict) -> tuple[str, str, str, str]:
    """根据手账条目内容与类别推断柔和分类胶囊徽章（仅用于视觉展示，不改动存储结构）。"""
    content = str(row.get("content") or "")
    kind = str(row.get("kind") or "note")
    if "花笺" in content or "每日花笺" in content:
        label = "花笺"
    elif any(k in content for k in ("单曲", "常听", "听歌", "歌单", "曲子", "首歌", "音乐")):
        label = "常听单曲"
    elif any(k in content for k in ("生日", "纪念日", "周年", "答辩", "考试")):
        label = "重要日子"
    elif kind == "preference":
        label = "偏好"
    else:
        label = LABELS.get(kind, "手记")
    bg, border, fg = _JOURNAL_BADGE_STYLES.get(label, _JOURNAL_BADGE_STYLES["手记"])
    return label, bg, border, fg


class _JournalEntryDelegate(QStyledItemDelegate):
    """为记忆手账列表绘制轻柔分类胶囊徽章、右省略摘要与 #e2ede7 淡分隔线。"""

    ROW_HEIGHT = 38

    def sizeHint(self, option, index):
        hint = super().sizeHint(option, index)
        return QSize(hint.width(), max(self.ROW_HEIGHT, hint.height() + 6))

    def paint(self, painter: QPainter, option, index):
        meta = index.data(Qt.UserRole)
        if not isinstance(meta, dict):
            super().paint(painter, option, index)
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        if selected:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#dceee4"))
            painter.drawRoundedRect(QRectF(rect).adjusted(2, 2, -2, -3), 7, 7)
        elif hovered:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#f3f9f5"))
            painter.drawRoundedRect(QRectF(rect).adjusted(2, 2, -2, -3), 7, 7)

        x = rect.left() + 8
        cy = rect.center().y()
        badge_font = QFont(option.font)
        badge_font.setPixelSize(11)
        badge_font.setWeight(QFont.DemiBold)
        bfm = QFontMetrics(badge_font)

        if meta.get("archived"):
            arch_w = bfm.horizontalAdvance("往期回望") + 12
            arch_rect = QRectF(x, cy - 10, arch_w, 20)
            painter.setPen(QPen(QColor("#ddd8cb"), 1.0))
            painter.setBrush(QColor("#f2f0eb"))
            painter.drawRoundedRect(arch_rect, 9, 9)
            painter.setFont(badge_font)
            painter.setPen(QColor("#7c7466"))
            painter.drawText(arch_rect, Qt.AlignCenter, "往期回望")
            x += int(arch_w) + 5
        elif meta.get("pinned"):
            pin_w = bfm.horizontalAdvance("置顶") + 12
            pin_rect = QRectF(x, cy - 10, pin_w, 20)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#397e6e"))
            painter.drawRoundedRect(pin_rect, 9, 9)
            painter.setFont(badge_font)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(pin_rect, Qt.AlignCenter, "置顶")
            x += int(pin_w) + 5

        badge_text = str(meta.get("badge") or "手记")
        badge_w = bfm.horizontalAdvance(badge_text) + 14
        badge_rect = QRectF(x, cy - 10, badge_w, 20)
        painter.setPen(QPen(QColor(meta.get("border", "#ded7c6")), 1.0))
        painter.setBrush(QColor(meta.get("bg", "#f4f1ea")))
        painter.drawRoundedRect(badge_rect, 9, 9)
        painter.setFont(badge_font)
        painter.setPen(QColor(meta.get("fg", "#655744")))
        painter.drawText(badge_rect, Qt.AlignCenter, badge_text)
        x += int(badge_w) + 8

        avail_w = max(20, rect.right() - x - 8)
        body_font = QFont(option.font)
        painter.setFont(body_font)
        body_fm = QFontMetrics(body_font)
        snippet = body_fm.elidedText(str(meta.get("snippet") or ""), Qt.ElideRight, avail_w)
        if meta.get("archived"):
            text_color = QColor("#3a5a50") if selected else QColor("#74857e")
        else:
            text_color = QColor("#20493e") if selected else QColor("#2a4a42")
        painter.setPen(text_color)
        text_rect = QRectF(x, rect.top(), avail_w, rect.height() - 1)
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, snippet)

        model = index.model()
        if model is not None and index.row() < model.rowCount() - 1:
            painter.setRenderHint(QPainter.Antialiasing, False)
            painter.setPen(QPen(QColor("#e2ede7"), 1.0))
            painter.drawLine(rect.left() + 10, rect.bottom(), rect.right() - 10, rect.bottom())
        painter.restore()


class JournalPage(QWidget):
    PAGE = 30
    source_requested = Signal(int)
    codex_requested = Signal()

    def __init__(self, tracker):
        super().__init__()
        self.tracker = tracker
        self.serial = 0
        self._heatmap_serial = 0
        self.offset = 0
        self.scope = "active"
        self.selection = None
        self.rows = []
        self.editing = False
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(6)

        self.scroll_area = QScrollArea(self)
        self.scroll_area.setObjectName("journalScroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.scroll_area.setStyleSheet(
            "QScrollArea#journalScroll{background:transparent;border:none;}"
            "QScrollArea#journalScroll > QWidget > QWidget{background:transparent;}"
            "QScrollArea#journalScroll QScrollBar:vertical{background:transparent;width:6px;margin:2px 0;}"
            "QScrollArea#journalScroll QScrollBar::handle:vertical{background:#c5dcd2;border-radius:3px;min-height:24px;}"
            "QScrollArea#journalScroll QScrollBar::add-line:vertical,"
            "QScrollArea#journalScroll QScrollBar::sub-line:vertical{height:0px;}"
        )
        content_host = QWidget(self.scroll_area)
        content_host.setMinimumWidth(0)
        layout = QVBoxLayout(content_host)
        layout.setContentsMargins(0, 0, 2, 0)
        layout.setSpacing(6)

        cover = QFrame(content_host)
        cover.setObjectName("journalCover")
        cover.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        cover.setStyleSheet(
            "QFrame#journalCover{background:#f7f1e8;border:1px solid #eadfce;border-radius:12px} "
            "QLabel{color:#695745} "
            "QPushButton#weeklyLetterBtn, QPushButton#codexBtn{"
            "background:#eef6f1;color:#276353;border:1px solid #c9dfd4;"
            "border-radius:9px;padding:4px 8px;font-size:12px;font-weight:600;} "
            "QPushButton#weeklyLetterBtn:hover, QPushButton#codexBtn:hover{background:#dceee4;}"
        )
        cover.setToolTip("初遇取最早可核实的陪伴日期。陪伴按实际有记录的不同日期累计。歌曲按共同播放时长排序。")
        cover_layout = QVBoxLayout(cover)
        cover_layout.setContentsMargins(12, 8, 12, 8)
        cover_layout.setSpacing(4)
        dates = QHBoxLayout()
        dates.setSpacing(8)
        self.anniversary = QLabel("…")
        self.attendance = QLabel("…")
        for label, value in (("初遇纪念日", self.anniversary), ("累计陪伴", self.attendance)):
            block = QVBoxLayout()
            block.setSpacing(0)
            caption = QLabel(label)
            caption.setStyleSheet("font-size:11px;color:#857360")
            value.setStyleSheet("font-size:15px;font-weight:600;color:#5d503e")
            block.addWidget(caption)
            block.addWidget(value)
            dates.addLayout(block, 1)
        self.codex_button = QPushButton("花间图鉴", cover)
        self.codex_button.setObjectName("codexBtn")
        self.codex_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.codex_button.setToolTip("打开花间图鉴 · 时光收集册")
        self.codex_button.setAccessibleName("花间图鉴")
        self.codex_button.clicked.connect(self._open_codex)

        self.weekly_letter_button = QPushButton("花间周记", cover)
        self.weekly_letter_button.setObjectName("weeklyLetterBtn")
        self.weekly_letter_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.weekly_letter_button.setToolTip("打开本周陪伴手账周记")
        self.weekly_letter_button.setAccessibleName("花间周记")
        self.weekly_letter_button.clicked.connect(self._open_weekly_letter)

        cover_btns = QHBoxLayout()
        cover_btns.setContentsMargins(0, 0, 0, 0)
        cover_btns.setSpacing(5)
        cover_btns.addWidget(self.codex_button)
        cover_btns.addWidget(self.weekly_letter_button)
        dates.addLayout(cover_btns, 0)
        dates.setAlignment(cover_btns, Qt.AlignTop | Qt.AlignRight)
        cover_layout.addLayout(dates)
        self.stats = QLabel("一起听得最多")
        self.stats.setTextFormat(Qt.PlainText)
        self.stats.setWordWrap(True)
        cover_layout.addWidget(self.stats)
        self.focus_stats_label = QLabel("一起专注")
        self.focus_stats_label.setTextFormat(Qt.PlainText)
        self.focus_stats_label.setWordWrap(True)
        cover_layout.addWidget(self.focus_stats_label)
        layout.addWidget(cover)

        self.focus_heatmap = FocusHeatmapWidget(content_host, today_provider=self._today_date)
        self.focus_heatmap.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.focus_heatmap.month_changed.connect(self._on_heatmap_month_changed)
        layout.addWidget(self.focus_heatmap)
        search_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("在记忆里找一句话…")
        self.search.setAccessibleName("搜索记忆手账")
        self.add_button = QPushButton("记一笔")
        self.add_button.setObjectName("primary")
        self.add_button.clicked.connect(lambda: self.edit_note(new=True))
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.add_button)
        layout.addLayout(search_row)

        scope_bar = QFrame(content_host)
        scope_bar.setObjectName("journalScopeBar")
        scope_bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        scope_bar.setStyleSheet(
            "QFrame#journalScopeBar{background:transparent;border:none;} "
            "QPushButton[journalScope='true']{"
            "background:#edf5f0;color:#4a6b60;border:1px solid #d5e5dc;"
            "border-radius:9px;padding:3px 10px;font-size:12px;font-weight:500;} "
            "QPushButton[journalScope='true']:hover{background:#dfeee6;color:#27594b;} "
            "QPushButton[journalScope='true']:checked{"
            "background:#397e6e;color:#ffffff;border:1px solid #397e6e;font-weight:600;}"
        )
        scope_row = QHBoxLayout(scope_bar)
        scope_row.setContentsMargins(0, 0, 0, 0)
        scope_row.setSpacing(5)
        self.scope_group = QButtonGroup(self)
        self.scope_group.setExclusive(True)
        self.scope_buttons = {}
        for scope_key, label, tip in (
            ("active", "活跃", "查看当前生效中的记忆手账"),
            ("archived", "往期回望", "查看已随时间自然沉降的过往短期记忆"),
            ("all", "全部", "同时查看活跃记忆与往期回望"),
        ):
            btn = QPushButton(label, scope_bar)
            btn.setProperty("journalScope", True)
            btn.setCheckable(True)
            btn.setChecked(scope_key == self.scope)
            btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            btn.setToolTip(tip)
            btn.setAccessibleName(f"筛选记忆：{label}")
            btn.clicked.connect(lambda checked=False, s=scope_key: self.set_scope(s))
            self.scope_group.addButton(btn)
            self.scope_buttons[scope_key] = btn
            scope_row.addWidget(btn)
        self.scope_active_button = self.scope_buttons["active"]
        self.scope_archived_button = self.scope_buttons["archived"]
        self.scope_all_button = self.scope_buttons["all"]
        scope_row.addStretch(1)
        layout.addWidget(scope_bar)
        self.entries = QListWidget()
        self.entries.setAccessibleName("手账条目")
        self.entries.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.entries.setTextElideMode(Qt.ElideRight)
        self.entries.setSpacing(0)
        self.entries.setStyleSheet(
            "QListWidget{background:#fffdf9;border:1px solid #e2ede7;border-radius:10px;padding:4px;outline:0;}"
            "QListWidget::item{border:0;}"
        )
        self._entry_delegate = _JournalEntryDelegate(self.entries)
        self.entries.setItemDelegate(self._entry_delegate)
        self.entries.setMinimumHeight(104)
        self.entries.currentRowChanged.connect(self.display)
        layout.addWidget(self.entries, 2)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setAccessibleName("选中的记忆原文")
        self.detail.setPlaceholderText("点选条目可查看全文和来源。")
        self.detail.setMinimumHeight(64)
        self.detail.setStyleSheet("background:#fffdf9;border:1px solid #e2ede7;border-radius:10px;padding:8px 10px;")
        layout.addWidget(self.detail, 1)
        actions = QHBoxLayout()
        self.pin = QPushButton("置顶")
        self.restore = QPushButton("恢复活跃")
        self.restore.setObjectName("restoreMemoryBtn")
        self.restore.setToolTip("将这条往期回望恢复为常驻活跃记忆")
        self.restore.setAccessibleName("恢复活跃")
        self.restore.setVisible(False)
        self.edit = QPushButton("编辑")
        self.remove = QPushButton("删除")
        self.source = QPushButton("看原句")
        self.source.clicked.connect(lambda: self.source_requested.emit(self.source_seq))
        self.pin.clicked.connect(self.toggle_pin)
        self.restore.clicked.connect(self.restore_note)
        self.edit.clicked.connect(lambda: self.edit_note(new=False))
        self.remove.clicked.connect(self.delete_note)
        for button in (self.pin, self.restore, self.edit, self.remove, self.source):
            actions.addWidget(button)
        actions.addStretch()
        self.previous = QPushButton("‹")
        self.next = QPushButton("›")
        for button, label, delta in ((self.previous, "上一页", -1), (self.next, "下一页", 1)):
            button.setToolTip(label)
            button.setAccessibleName(label)
            button.clicked.connect(lambda checked=False, step=delta: self.turn(step))
            actions.addWidget(button)
        layout.addLayout(actions)
        self.scroll_area.setWidget(content_host)
        outer_layout.addWidget(self.scroll_area, 1)
        footer = QHBoxLayout()
        self.hint = QLabel()
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.clicked.connect(lambda: self.refresh())
        footer.addWidget(self.hint, 1)
        footer.addWidget(self.refresh_button)
        outer_layout.addLayout(footer)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.timeout.connect(self.search_again)
        self.search.textChanged.connect(lambda: self.debounce.start(160))
        self.tracker.finished.connect(self.loaded)
        install_no_wheel_guard(self)
        self.display(-1)

    def set_scope(self, scope: str):
        norm = str(scope or "active").strip().lower()
        if norm not in ("active", "archived", "all"):
            norm = "active"
        btn = self.scope_buttons.get(norm)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        if norm == self.scope and self.offset == 0:
            return
        self.scope = norm
        self.offset = 0
        self.refresh()

    def _today_date(self) -> date:
        controller = getattr(self.tracker, "controller", None)
        now_fn = getattr(controller, "local_now", None)
        if callable(now_fn):
            try:
                val = now_fn()
                if isinstance(val, datetime):
                    return val.date()
                if isinstance(val, date):
                    return val
            except Exception as exc:
                log_exception_throttled("memory_journal", "today_provider", exc, context="获取记忆手账本地日期失败")
        return date.today()

    def _open_codex(self):
        self.codex_requested.emit()
        opener = getattr(getattr(self.tracker.controller, "shell", None), "open_codex", None)
        if callable(opener):
            opener()

    def _open_weekly_letter(self):
        opener = getattr(getattr(self.tracker.controller, "shell", None), "open_weekly_letter", None)
        if callable(opener):
            opener()

    def _on_heatmap_month_changed(self, year: int, month: int):
        self._heatmap_serial -= 1
        req_no = self._heatmap_serial

        def load_heatmap(store):
            return year, month, query_month_focus_heatmap(store.path, year, month)

        self.tracker.request(req_no, load_heatmap)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def search_again(self):
        self.offset = 0
        self.refresh()

    def turn(self, direction):
        self.offset = max(0, self.offset + self.PAGE*direction)
        self.refresh()

    def refresh(self, mutation=None):
        if self.editing:
            return
        self.debounce.stop()
        self.serial += 1
        key, offset, scope = self.search.text().strip(), self.offset, self.scope
        today = self._today_date()
        hm_year, hm_month = self.focus_heatmap.year, self.focus_heatmap.month
        if mutation is not None:
            self.editing = True
            self.setEnabled(False)
        def load(store):
            store.sync()
            store.metabolize(today)
            created = mutation(store) if mutation else None
            stats, rows, more = store.page(key, offset, self.PAGE, scope=scope)
            # Removing the only note on the last page moves back one page.
            actual = max(0, offset - self.PAGE) if offset and not rows else offset
            if actual != offset:
                stats, rows, more = store.page(key, actual, self.PAGE, scope=scope)
            focus = store.focus_stats()
            heatmap = (hm_year, hm_month, query_month_focus_heatmap(store.path, hm_year, hm_month))
            return stats, rows, more, actual, created, focus, heatmap
        self.tracker.request(self.serial, load)

    def loaded(self, number, result, error):
        if number < 0:
            if number == self._heatmap_serial and not error and result is not None:
                hm_year, hm_month, cells = result
                self.focus_heatmap.set_month_data(hm_year, hm_month, cells)
            return
        if number != self.serial:
            return
        self.editing = False
        self.setEnabled(True)
        if error:
            self.hint.setText(error)
            return
        if len(result) == 7:
            (first, days, song), self.rows, more, self.offset, created, focus, heatmap = result
        else:
            (first, days, song), self.rows, more, self.offset, created, focus = result
            heatmap = None
        if heatmap is not None:
            hm_year, hm_month, cells = heatmap
            self.focus_heatmap.set_month_data(hm_year, hm_month, cells)
        favorite = (f"{song[0]} · {max(1,round(song[1]/60))} 分钟" if song and song[1]>=60 else
                    f"{song[0]} · {max(1,int(song[1]))} 秒" if song else "等我们一起听首歌")
        self.anniversary.setText(first or "今天")
        self.attendance.setText(f"{days} 天")
        self.stats.setText(f"一起听得最多   {favorite}")
        rounds, total_mins = focus
        if rounds > 0:
            hours, rem = divmod(total_mins, 60)
            span = f"{hours} 小时 {rem} 分钟" if hours and rem else f"{hours} 小时" if hours else f"{total_mins} 分钟"
            self.focus_stats_label.setText(f"一起专注读书   累计 {span} · {rounds} 轮")
        else:
            self.focus_stats_label.setText("一起专注读书   随时开启番茄钟陪你")
        selected = created if isinstance(created, str) and created else self.selection
        self.entries.blockSignals(True)
        self.entries.clear()
        for row in self.rows:
            snippet = " ".join(row["content"].split())
            is_archived = bool(row.get("archived"))
            prefix = "[往期回望] " if is_archived else ("置顶 · " if row["pinned"] else "")
            title = prefix + LABELS.get(row["kind"], "手记") + "   " + snippet
            item = QListWidgetItem(title)
            badge, bg, border, fg = _entry_badge_spec(row)
            item.setData(
                Qt.UserRole,
                {
                    "badge": badge,
                    "bg": bg,
                    "border": border,
                    "fg": fg,
                    "pinned": bool(row["pinned"]),
                    "archived": is_archived,
                    "snippet": snippet,
                },
            )
            item.setToolTip(("[往期回望] " if is_archived else "") + row["content"])
            self.entries.addItem(item)
        self.entries.blockSignals(False)
        idx = next((i for i, r in enumerate(self.rows) if r["id"] == selected), 0 if self.rows else -1)
        self.entries.setCurrentRow(idx)
        self.display(idx)
        self.previous.setEnabled(self.offset > 0)
        self.next.setEnabled(more)
        if self.rows:
            if self.scope == "archived":
                self.hint.setText(f"第 {self.offset//self.PAGE+1} 页 · 往期回望可点「恢复活跃」重新置为常驻记忆。")
            else:
                self.hint.setText(f"第 {self.offset//self.PAGE+1} 页 · 置顶的记忆会优先被想起。")
        elif self.search.text().strip():
            self.hint.setText("没有找到这条记忆。")
        elif self.scope == "archived":
            self.hint.setText("还没有往期回望记录。过期的短期近况会温柔收纳到这里。")
        else:
            self.hint.setText("还没有手记。聊聊你的喜好或约定，也可以自己记一笔。")

    def current(self):
        i = self.entries.currentRow()
        return self.rows[i] if 0 <= i < len(self.rows) else None

    def display(self, index):
        row = self.rows[index] if 0 <= index < len(self.rows) else None
        self.selection = row["id"] if row else None
        is_archived = bool(row and row.get("archived"))
        match = re.fullmatch(r"桌面聊天 · 第 (\d+) 条", row["evidence"]) if row else None
        self.source_seq = int(match[1]) if match else 0
        self.source.setVisible(bool(self.source_seq))
        self.pin.setVisible(not is_archived)
        self.restore.setVisible(is_archived)
        self.restore.setEnabled(is_archived)
        self.pin.setText("取消置顶" if row and row["pinned"] else "置顶")
        for action in (self.pin, self.edit, self.remove):
            action.setEnabled(bool(row))
        if row:
            day = datetime.fromtimestamp(row["created"]).strftime("%Y-%m-%d") if row["created"] else "日期未记录"
            meta_prefix = "[往期回望]  " if is_archived else ""
            self.detail.setPlainText(f'{row["content"]}\n\n{meta_prefix}{row["evidence"]}  ·  {day}')
        else:
            self.detail.clear()

    def toggle_pin(self):
        if row := self.current():
            self.refresh(lambda db: db.change(row, pinned=not row["pinned"]))

    def restore_note(self):
        """将当前选中的往期回望一键恢复为活跃记忆。"""
        row = self.current()
        if row and row.get("archived"):
            self.refresh(lambda db: db.restore_memory(row["id"]))

    def _build_note_editor_dialog(self, *, new, row=None):
        dialog = QDialog(self)
        dialog.setObjectName("journalNoteDialog")
        dialog.setWindowTitle("记一笔" if new else "编辑这条记忆")
        dialog.setStyleSheet(_NOTE_EDITOR_STYLE)
        dialog.resize(400, 260)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(16, 14, 16, 14)
        box.setSpacing(10)
        hint = QLabel("写下想让 Miku 记住的喜好、约定或小事。")
        hint.setObjectName("noteHint")
        box.addWidget(hint)
        editor = QPlainTextEdit(row["content"] if row else "")
        editor.setPlaceholderText("想让 Miku 记住什么？")
        box.addWidget(editor, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        save_btn = buttons.button(QDialogButtonBox.Save)
        save_btn.setText("保存")
        save_btn.setObjectName("primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        save_btn.setEnabled(bool(editor.toPlainText().strip()))
        editor.textChanged.connect(lambda: save_btn.setEnabled(
            0 < len(editor.toPlainText().strip()) <= 2000))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        box.addWidget(buttons)
        return dialog, editor

    def edit_note(self, *, new):
        row = self.current() if not new else None
        if not new and not row:
            return
        dialog, editor = self._build_note_editor_dialog(new=new, row=row)
        if dialog.exec() == QDialog.Accepted:
            value = editor.toPlainText().strip()
            if new:
                self.offset = 0
                self.search.clear()
            self.refresh(lambda db: db.add(value) if new else db.change(row, content=value))

    def delete_note(self):
        row = self.current()
        if row and QMessageBox.question(self, "删除记忆", "从手账中删除这条记忆？聊天归档仍会保留原始消息。",
                   QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.refresh(lambda db: db.change(row, delete=True))

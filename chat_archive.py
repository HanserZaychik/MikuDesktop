"""Browse the desktop transcript by keyword or local date and open a message in context."""
from html import escape
import math
from sqlite3 import Error as DatabaseError
from threading import Event

from PySide6.QtCore import (QDate, QLocale, QObject, QRectF, QRunnable, QSignalBlocker, QSize, QThreadPool, QTimer, Qt,
                            Signal, Slot)
from PySide6.QtGui import QColor, QFont, QTextCursor, QTextDocument, QTextOption
from PySide6.QtWidgets import (QApplication, QCalendarWidget, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QPushButton, QStackedWidget, QStyle, QStyledItemDelegate,
                               QStyleOptionViewItem, QTextEdit, QVBoxLayout, QWidget, QWidgetAction)

from chat_history import keyword_pattern, message_local_time
from chat_quote import CONTEXT_RADIUS, build_archive_quote, quote_summary
from chat_stickers import StickerBrowser, sticker_html
from miku_fonts import MIKU_SPEECH_COLOR
from settings_widgets import ensure_ui_icons_registered, install_no_wheel_guard

_ITEM_ROLE_KEY = Qt.UserRole + 1

ARCHIVE_STYLE = """
QDialog#chatArchive { background: #f5faf7; color: #24443f; }
QLabel#title { font-size: 22px; font-weight: 700; color: #245e54; }
QLabel#hint { color: #67837a; font-size: 12px; }
QLineEdit {
    background: #ffffff; color: #24443f; border: 1px solid #cfe0d8;
    border-radius: 10px; padding: 7px 10px;
}
QLineEdit:focus { border: 1px solid #589f8b; }
QTextBrowser {
    background: #ffffff; border: 1px solid #cfe0d8;
    border-radius: 12px; padding: 10px; selection-background-color: #c5e9df;
}
QPushButton {
    background: #e6f1ea; color: #285649; border: 0;
    border-radius: 8px; padding: 7px 12px;
}
QPushButton:hover { background: #d7e9dd; }
QPushButton:disabled { background: #e2ece6; color: #8ca399; }
QPushButton#primary { background: #397e6e; color: #ffffff; font-weight: 600; }
QPushButton#primary:hover { background: #2b685b; }
QPushButton#dateFilterButton {
    background: #ffffff; color: #24443f; border: 1px solid #cfe0d8;
    border-radius: 8px; padding: 6px 26px 6px 12px;
}
QPushButton#dateFilterButton:hover { background: #f2f9f5; border-color: #8cc0ae; }
QPushButton#dateFilterButton:pressed, QPushButton#dateFilterButton:open {
    background: #eaf5ef; border-color: #397e6e;
}
QPushButton#dateFilterButton::menu-indicator {
    image: url(:/miku_ui/chevron_down.png);
    subcontrol-origin: border; subcontrol-position: right center;
    right: 10px; width: 10px; height: 10px;
}
QPushButton#dateFilterButton::menu-indicator:disabled {
    image: url(:/miku_ui/chevron_down_disabled.png);
}
QListWidget#archiveResults {
    background: #ffffff; border: 1px solid #cfe0d8; border-radius: 12px; outline: 0;
}
QListWidget#archiveResults::item { padding: 9px; border-bottom: 1px solid #edf3ef; }
QListWidget#archiveResults::item:selected { background: #dcefe5; color: #1f4d43; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px 0; border: 0; }
QScrollBar::handle:vertical { background: #c5dad0; min-height: 28px; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: #9bc0b0; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; border: 0; background: none; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
"""


class _SearchResultDelegate(QStyledItemDelegate):
    """按视口宽度任意位置折行渲染搜索结果条目，并以黛竹青点缀 Miku 原句正文，消除横向滚动条与裁切。"""

    _USER_TEXT_COLOR = QColor("#243B35")
    _MIKU_TEXT_COLOR = QColor(MIKU_SPEECH_COLOR)
    _USER_HEADER_COLOR = QColor("#5F7C71")
    _MIKU_HEADER_COLOR = QColor("#397E6E")
    _HEADER_GAP = 3

    def _viewport_width(self, option: QStyleOptionViewItem) -> int:
        widget = option.widget
        if widget is not None and hasattr(widget, "viewport"):
            vp_w = widget.viewport().width()
            if vp_w > 0:
                return vp_w
        return max(120, option.rect.width())

    @staticmethod
    def _split_lines(text: str) -> tuple[str, str]:
        if "\n" in text:
            header, body = text.split("\n", 1)
            return header, body
        return "", text

    @staticmethod
    def _header_font(base_font: QFont) -> QFont:
        f = QFont(base_font)
        px = f.pixelSize()
        if px > 0:
            f.setPixelSize(max(10, px - 1))
        else:
            pt = f.pointSizeF()
            if pt > 0:
                f.setPointSizeF(max(8.5, pt - 0.8))
        return f

    def _measure_text_height(self, text: str, font, text_width: int) -> int:
        doc = QTextDocument()
        doc.setDefaultFont(font)
        doc.setDocumentMargin(0.0)
        opt = doc.defaultTextOption()
        opt.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        doc.setDefaultTextOption(opt)
        doc.setPlainText(text)
        doc.setTextWidth(float(max(40, text_width)))
        return math.ceil(doc.size().height())

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        vp_w = self._viewport_width(opt)
        # QListWidget::item 默认上下左右 padding 约 9px，预留 22px 水平与 20px 垂直余量
        text_w = max(60, vp_w - 22)
        header, body = self._split_lines(opt.text or "")
        total_h = 0
        if header:
            total_h += self._measure_text_height(header, self._header_font(opt.font), text_w) + self._HEADER_GAP
        total_h += self._measure_text_height(body, opt.font, text_w)
        return QSize(vp_w, max(36, total_h + 20))

    def paint(self, painter, option: QStyleOptionViewItem, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text or ""
        opt.text = ""
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, widget)
        text_rect = style.subElementRect(QStyle.SE_ItemViewItemText, opt, widget)
        if not text_rect.isValid() or text_rect.width() <= 4:
            text_rect = opt.rect.adjusted(9, 9, -9, -9)

        header, body = self._split_lines(text)
        role_val = index.data(_ITEM_ROLE_KEY)
        is_miku = (role_val != "user") if role_val is not None else header.startswith("Miku")
        selected = bool(opt.state & QStyle.State_Selected)

        painter.save()
        text_opt = QTextOption(Qt.AlignLeft | Qt.AlignTop)
        text_opt.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        y_offset = float(text_rect.top())
        avail_w = max(40, text_rect.width())

        if header:
            h_font = self._header_font(opt.font)
            h_height = self._measure_text_height(header, h_font, avail_w)
            painter.setFont(h_font)
            painter.setPen(self._MIKU_HEADER_COLOR if is_miku else self._USER_HEADER_COLOR)
            painter.drawText(
                QRectF(float(text_rect.left()), y_offset, float(avail_w), float(h_height + 2)),
                header,
                text_opt,
            )
            y_offset += float(h_height + self._HEADER_GAP)

        painter.setFont(opt.font)
        if is_miku:
            body_color = QColor("#155344") if selected else self._MIKU_TEXT_COLOR
        else:
            body_color = QColor("#1D3831") if selected else self._USER_TEXT_COLOR
        painter.setPen(body_color)
        rem_h = max(12.0, float(text_rect.bottom()) - y_offset + 2.0)
        painter.drawText(
            QRectF(float(text_rect.left()), y_offset, float(avail_w), rem_h),
            body,
            text_opt,
        )
        painter.restore()


def _byline(record):
    user = record.get("role") == "user"
    speaker = "你" if user else "Miku"
    if not user and record.get("source") == "proactive":
        speaker += " · 主动找你"
    stamp = record.get("time")
    local_time = message_local_time(stamp)
    if local_time is not None:
        stamp = local_time.isoformat(sep=" ", timespec="seconds")
    elif not isinstance(stamp, str):
        stamp = ""
    return speaker, stamp


def _html_text(text):
    return escape(text).replace("\r\n", "\n").replace("\n", "<br>")


def _message_html(record, seq=None, pattern=None, *, highlight_message=False, offer_continue=False):
    speaker, stamp = _byline(record)
    user = record.get("role") == "user"
    text = record["text"]
    message = _html_text(text)
    if pattern is not None:
        parts, end = [], 0
        for match in pattern.finditer(text):
            parts.append(_html_text(text[end:match.start()]))
            found = _html_text(match.group())
            if not end:
                found = f"<a name='match' style='color:#62451f'>{found}</a>"
            parts.append(f"<span style='background-color:#ffdf91;color:#62451f'>{found}</span>")
            end = match.end()
        parts.append(_html_text(text[end:]))
        message = "".join(parts)
    elif highlight_message:
        message = f"<span style='background-color:#ffebbe'>{message}</span>"
    if seq is not None:
        speaker = f"<a name='m{seq}'>{speaker}</a>"
    action = (f" &nbsp; <a href='miku-continue:{seq}' style='color:#397e6e'>接着聊</a>"
              if offer_continue else "")
    summary = quote_summary(record.get("archive_quote"))
    quoted = f"<span style='color:#697d73'>{escape(summary)}</span><br>" if summary else ""
    body_color = "#243b35" if user else MIKU_SPEECH_COLOR
    return (f"<p style='margin:12px 0 2px;color:{'#526f64' if user else '#397e6e'}'>"
            f"<b>{speaker}</b> &nbsp; <span style='color:#697d73;font-size:11px'>{escape(stamp)}</span>{action}</p>"
            f"<p style='margin:0 0 9px;color:{body_color};white-space:pre-wrap'>{quoted}{message}{sticker_html(record)}</p>")


def _excerpt(text, pattern):
    match = pattern.search(text) if pattern else None
    start = max(0, match.start() - 24) if match else 0
    end = min(len(text), start + 110)
    return ("…" if start else "") + " ".join(text[start:end].split()) + ("…" if end < len(text) else "")


class _DateFilterButton(QPushButton):
    dateChanged = Signal()

    def __init__(self, label):
        super().__init__(label)
        self.setObjectName("dateFilterButton")
        self._label = label
        self._date = QDate()
        self.setAccessibleName(label)
        self.setAutoDefault(False)
        self.setToolTip(f"选择{label}（含当天）")
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background: #fcfdfb; border: 1px solid #cfe0d8; border-radius: 10px; padding: 6px; }"
            "QMenu::item { padding: 6px 14px; border-radius: 6px; color: #24443f; }"
            "QMenu::item:selected { background: #dff0e8; color: #1f4d43; }"
        )
        self.calendar = QCalendarWidget()
        self.calendar.setLocale(QLocale(QLocale.Chinese, QLocale.China))
        self.calendar.setAccessibleName(label)
        self.calendar.setDateRange(QDate(1, 1, 1), QDate(9999, 12, 31))
        self.calendar.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        calendar_action = QWidgetAction(menu)
        calendar_action.setDefaultWidget(self.calendar)
        menu.addAction(calendar_action)
        self._clear = menu.addAction(f"不限{label}")
        self._clear.triggered.connect(lambda: self.setDate(QDate()))
        self.calendar.clicked.connect(self._choose)
        self.calendar.activated.connect(self._choose)
        self.setMenu(menu)

    def date(self):
        return self._date

    def setDate(self, date):
        if date == self._date:
            return
        self._date = date
        display = date.toString("yyyy-MM-dd") if date.isValid() else self._label
        self.setText(display)
        self.setAccessibleName(f"{self._label} {display}" if date.isValid() else self._label)
        self.dateChanged.emit()

    def prepare_calendar(self, other_date):
        date = self._date if self._date.isValid() else other_date
        if not date.isValid():
            date = QDate.currentDate()
        self.calendar.setSelectedDate(date)
        self.calendar.setCurrentPage(date.year(), date.month())
        self._clear.setEnabled(self._date.isValid())

    def _choose(self, date):
        self.setDate(date)
        self.menu().close()


class _SearchSignals(QObject):
    finished = Signal(int, object, object)


class _SearchTask(QRunnable):
    def __init__(self, history, keyword, start_date, end_date, version, before, limit):
        super().__init__()
        self.history, self.keyword = history, keyword
        self.start_date, self.end_date = start_date, end_date
        self.version, self.before, self.limit = version, before, limit
        self.signals = _SearchSignals()
        self.cancelled = Event()

    def run(self):
        try:
            if self.cancelled.is_set():
                rows = []
            else:
                rows = self.history.search_messages(self.keyword, before=self.before, limit=self.limit,
                                                    start_date=self.start_date, end_date=self.end_date,
                                                    cancelled=self.cancelled.is_set)
        except (DatabaseError, OSError):
            rows = None
        try:
            self.signals.finished.emit(self.version, self.before, rows)
        except RuntimeError:
            pass


class ChatArchiveDialog(QDialog):
    continue_requested = Signal(dict)
    PAGE_SIZE = 30

    def __init__(self, history, parent=None):
        super().__init__(parent)
        ensure_ui_icons_registered()
        self.setObjectName("chatArchive")
        self.setStyleSheet(ARCHIVE_STYLE)
        self.history = history
        self._total = 0
        self._offset = 0
        self._version = 0
        self._task = None
        self._pending = None
        self._before = None
        self._target = None
        self._from_journal = False
        self._context_rows = []
        self.setWindowTitle("Miku · 聊天归档")
        self.resize(510, 590)
        self.setMinimumSize(320, 275)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 15, 18, 15)
        title = QLabel("聊天归档")
        title.setObjectName("title")
        layout.addWidget(title)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索全部聊天记录")
        self.search_input.setAccessibleName("搜索全部聊天记录")
        self.search_input.setClearButtonEnabled(True)
        layout.addWidget(self.search_input)
        date_row = QHBoxLayout()
        self.start_date_edit = _DateFilterButton("开始日期")
        self.end_date_edit = _DateFilterButton("结束日期")
        for button, other in ((self.start_date_edit, self.end_date_edit), (self.end_date_edit, self.start_date_edit)):
            button.menu().aboutToShow.connect(lambda b=button, o=other: b.prepare_calendar(o.date()))
            button.dateChanged.connect(self._edit_search)
        self.clear_dates_button = QPushButton("清除日期")
        self.clear_dates_button.setAutoDefault(False)
        self.clear_dates_button.clicked.connect(self._clear_dates)
        date_row.addWidget(self.start_date_edit, 1)
        date_row.addWidget(QLabel("至"))
        date_row.addWidget(self.end_date_edit, 1)
        date_row.addWidget(self.clear_dates_button)
        layout.addLayout(date_row)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        self.archive_page = QWidget()
        self.pages.addWidget(self.archive_page)
        archive_layout = QVBoxLayout(self.archive_page)
        archive_layout.setContentsMargins(0, 0, 0, 0)
        self.transcript = StickerBrowser(getattr(history, "root", None))
        self.transcript.setAccessibleName("归档消息")
        self.transcript.setOpenLinks(False)
        self.transcript.setOpenExternalLinks(False)
        self.transcript.anchorClicked.connect(self._continue_link)
        archive_layout.addWidget(self.transcript, 1)
        self.archive_status = QLabel()
        self.archive_status.setObjectName("hint")
        self.archive_status.setWordWrap(True)
        self.archive_status.hide()
        archive_layout.addWidget(self.archive_status)
        nav = QHBoxLayout()
        self.older = QPushButton("更早的消息")
        self.newer = QPushButton("更新的消息")
        self.older.setAutoDefault(False)
        self.newer.setAutoDefault(False)
        self.range_label = QLabel()
        self.range_label.setAlignment(Qt.AlignCenter)
        self.range_label.setTextFormat(Qt.PlainText)
        nav.addWidget(self.older)
        nav.addWidget(self.range_label, 1)
        nav.addWidget(self.newer)
        archive_layout.addLayout(nav)
        self.older.clicked.connect(lambda: self._read_page(self._offset + self.PAGE_SIZE))
        self.newer.clicked.connect(lambda: self._read_page(self._offset - self.PAGE_SIZE))
        self._make_search_pages()
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.setInterval(180)
        self._delay.timeout.connect(self._submit_search)
        self.search_input.textChanged.connect(self._edit_search)
        self.search_input.returnPressed.connect(self._submit_search)
        install_no_wheel_guard(self)
        self.refresh()

    def _make_search_pages(self):
        self.results_page = QWidget()
        self.pages.addWidget(self.results_page)
        results_layout = QVBoxLayout(self.results_page)
        results_layout.setContentsMargins(0, 0, 0, 0)
        self.search_status = QLabel()
        self.search_status.setObjectName("hint")
        self.search_status.setWordWrap(True)
        results_layout.addWidget(self.search_status)
        self.results = QListWidget()
        self.results.setObjectName("archiveResults")
        self.results.setAccessibleName("搜索结果")
        self.results.setWordWrap(True)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results.setTextElideMode(Qt.ElideRight)
        self.results.setResizeMode(QListWidget.Adjust)
        self.results.setItemDelegate(_SearchResultDelegate(self.results))
        self.results.itemClicked.connect(self._open_match)
        self.results.itemActivated.connect(self._open_match)
        results_layout.addWidget(self.results, 1)
        self.more_results = QPushButton("更多结果")
        self.more_results.setAutoDefault(False)
        self.more_results.clicked.connect(lambda: self._queue_search(self._before))
        results_layout.addWidget(self.more_results)

        self.context_page = QWidget()
        self.pages.addWidget(self.context_page)
        context_layout = QVBoxLayout(self.context_page)
        context_layout.setContentsMargins(0, 0, 0, 0)
        self.back_to_results = QPushButton("返回搜索结果")
        self.back_to_results.setAutoDefault(False)
        self.back_to_results.clicked.connect(self._back)
        context_actions = QHBoxLayout()
        context_actions.addWidget(self.back_to_results)
        context_actions.addStretch()
        self.continue_button = QPushButton("接着聊")
        self.continue_button.setObjectName("primary")
        self.continue_button.setToolTip("把这条消息和相邻的对话带到聊天输入框")
        self.continue_button.setAutoDefault(False)
        self.continue_button.clicked.connect(lambda: self._continue_from(self._target))
        context_actions.addWidget(self.continue_button)
        context_layout.addLayout(context_actions)
        self.context_view = StickerBrowser(getattr(self.history, "root", None))
        self.context_view.setAccessibleName("消息上下文")
        self.context_view.setOpenLinks(False)
        self.context_view.setOpenExternalLinks(False)
        self.context_view.anchorClicked.connect(self._continue_link)
        context_layout.addWidget(self.context_view, 1)
        self.context_status = QLabel()
        self.context_status.setObjectName("hint")
        self.context_status.setWordWrap(True)
        self.context_status.hide()
        context_layout.addWidget(self.context_status)
        nav = QHBoxLayout()
        self.context_older = QPushButton("查看更早的对话")
        self.context_newer = QPushButton("查看后续对话")
        for button, direction in ((self.context_older, "older"), (self.context_newer, "newer")):
            button.setAutoDefault(False)
            button.clicked.connect(lambda _checked=False, way=direction: self._extend_context(way))
            nav.addWidget(button)
        context_layout.addLayout(nav)

    def refresh(self):
        """Open a fresh view of the newest archived messages."""
        with QSignalBlocker(self.search_input):
            self.search_input.clear()
        self._clear_dates()
        self._read_page(0, reset=True)
        self.search_input.setFocus(Qt.OtherFocusReason)

    def _cancel_active_search(self):
        self._delay.stop()
        self._pending = None
        self._version += 1
        if self._task is not None:
            self._task.cancelled.set()

    def hideEvent(self, event):
        self._cancel_active_search()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._cancel_active_search()
        super().closeEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if self.pages.currentWidget() is self.archive_page:
            self._scroll_to_end()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "results"):
            self.results.scheduleDelayedItemsLayout()

    def _scroll_to_end(self):
        scrollbar = self.transcript.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _clear_dates(self):
        with QSignalBlocker(self.start_date_edit), QSignalBlocker(self.end_date_edit):
            self.start_date_edit.setDate(QDate())
            self.end_date_edit.setDate(QDate())
        self._edit_search()

    @Slot()
    def _edit_search(self):
        self._delay.stop()
        if self._task is not None:
            self._task.cancelled.set()
        self._version += 1
        self._keyword = self.search_input.text().strip()
        start, end = self.start_date_edit.date(), self.end_date_edit.date()
        self._start_date = start.toPython() if start.isValid() else None
        self._end_date = end.toPython() if end.isValid() else None
        has_dates = start.isValid() or end.isValid()
        self.clear_dates_button.setEnabled(has_dates)
        prompt = "在所选日期内搜索关键词" if has_dates else "搜索全部聊天记录"
        self.search_input.setPlaceholderText(prompt)
        self.search_input.setAccessibleName(prompt)
        self._pending = self._before = None
        self.results.clear()
        self.more_results.hide()
        self._can_search = False
        if not self._keyword and not has_dates:
            self.pages.setCurrentWidget(self.archive_page)
            return
        self.pages.setCurrentWidget(self.results_page)
        if start.isValid() and end.isValid() and start > end:
            self.search_status.setText("开始日期晚于结束日期，请调整其中一个日期。")
            return
        self._can_search = True
        self.search_status.setText("正在搜索…")
        self._delay.start()

    def _submit_search(self):
        self._delay.stop()
        if self._can_search:
            self.pages.setCurrentWidget(self.results_page)
            self._queue_search(None)

    def _queue_search(self, before):
        if self._task is not None:
            if (self._task.version, self._task.before) != (self._version, before):
                self._pending = (self._version, before)
            return
        self.more_results.setEnabled(False)
        task = self._task = _SearchTask(self.history, self._keyword, self._start_date, self._end_date,
                                        self._version, before, self.PAGE_SIZE + 1)
        task.signals.finished.connect(self._finish_search, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(task)

    @Slot(int, object, object)
    def _finish_search(self, version, before, rows):
        self._task = None
        if version == self._version:
            if rows is None:
                self.search_status.setText("暂时无法读取聊天记录，请重试。")
                self.more_results.setEnabled(True)
            else:
                if before is None:
                    self.results.clear()
                pattern = keyword_pattern(self._keyword)
                for seq, record in rows[:self.PAGE_SIZE]:
                    speaker, stamp = _byline(record)
                    snippet = _excerpt(record["text"], pattern)
                    item = QListWidgetItem(f"{speaker}    {stamp}\n{snippet}")
                    item.setData(Qt.UserRole, seq)
                    item.setData(_ITEM_ROLE_KEY, record.get("role", "assistant"))
                    self.results.addItem(item)
                count = self.results.count()
                more = len(rows) > self.PAGE_SIZE
                self._before = rows[self.PAGE_SIZE - 1][0] if more else None
                self.more_results.setEnabled(more)
                self.more_results.setVisible(more)
                if count:
                    self.search_status.setText(f"已显示 {count} 条匹配消息" if more else f"找到 {count} 条匹配消息")
                    if before is None:
                        self.results.setCurrentRow(0)
                elif self._start_date or self._end_date:
                    self.search_status.setText("这段时间里没有匹配的消息，可以更换关键词或调整日期。"
                                               if self._keyword else "这段时间里没有聊天记录，可以调整日期。")
                else:
                    self.search_status.setText("没有找到匹配的消息。可以换个关键词再试。")
        pending, self._pending = self._pending, None
        if pending and pending[0] == self._version:
            self._queue_search(pending[1])

    def _back(self):
        if self._from_journal:
            self.hide()
            return
        self.pages.setCurrentWidget(self.results_page)
        self.results.setFocus()

    def _continue_link(self, url):
        if url.scheme() == "miku-continue" and url.path().isascii() and url.path().isdecimal():
            self._continue_from(int(url.path()))

    def show_continue_notice(self, text):
        page = self.pages.currentWidget()
        status = {self.context_page: self.context_status, self.results_page: self.search_status,
                  self.archive_page: self.archive_status}[page]
        status.setText(text)
        status.show()

    def _continue_from(self, seq):
        status = self.context_status if self.pages.currentWidget() is self.context_page else self.archive_status
        try:
            rows = self.history.context_messages(seq, radius=CONTEXT_RADIUS)
            quote = build_archive_quote(rows, seq, self._keyword)
        except (OSError, DatabaseError):
            self.show_continue_notice("暂时无法读取这段对话，请稍后再试。")
            return
        if not quote:
            self.show_continue_notice("这条消息已不可用。")
            return
        status.hide()
        self.continue_requested.emit(quote)

    def _open_match(self, item):
        if self.pages.currentWidget() is not self.results_page:
            return
        self.open_record(item.data(Qt.UserRole))

    def open_record(self, seq, *, from_journal=False):
        self._target = seq
        self._from_journal = from_journal
        self.back_to_results.setText("返回记忆手账" if from_journal else "返回搜索结果")
        self.pages.setCurrentWidget(self.context_page)
        self.context_status.hide()
        self.continue_button.setEnabled(False)
        self.context_older.setEnabled(False)
        self.context_newer.setEnabled(False)
        self.context_view.setExtraSelections([])
        try:
            # One extra row on each side tells us whether there is more to read.
            rows = self.history.context_messages(self._target, radius=6)
        except (OSError, DatabaseError):
            self.context_view.set_messages("暂时无法读取这段对话，请返回搜索结果再试。", [])
            return
        index = next((i for i, (seq, _) in enumerate(rows) if seq == self._target), None)
        if index is None:
            self.context_view.set_messages("这条消息已不可用。", [])
            return
        self._context_rows = rows[max(0, index - 5):index + 6]
        self.continue_button.setEnabled(True)
        self.context_older.setEnabled(index > 5)
        self.context_newer.setEnabled(len(rows) > index + 6)
        self._render_context("match" if self._keyword else f"m{self._target}")
        self.context_view.setFocus()

    def _extend_context(self, direction):
        older = direction == "older"
        edge = self._context_rows[0 if older else -1][0]
        try:
            rows = self.history.adjacent_messages(edge, direction, limit=11)
        except (OSError, DatabaseError):
            self.context_status.setText("暂时无法读取更多消息，请重试。")
            self.context_status.show()
            return
        self.context_status.hide()
        button = self.context_older if older else self.context_newer
        button.setEnabled(len(rows) > 10)
        rows = rows[-10:] if older else rows[:10]
        if rows:
            self._context_rows = rows + self._context_rows if older else self._context_rows + rows
            self._render_context(f"m{rows[0][0]}")

    def _render_context(self, anchor):
        pattern = keyword_pattern(self._keyword)
        target = next(record for seq, record in self._context_rows if seq == self._target)
        match = pattern.search(target["text"]) if pattern else None
        matched_text = match.group().replace("\r\n", "\n") if match else ""
        match_units = len(matched_text.encode("utf-16-le", errors="surrogatepass")) // 2
        content = "".join(_message_html(record, seq, pattern if seq == self._target else None,
                                        highlight_message=seq == self._target and pattern is None,
                                        offer_continue=seq != self._target)
                          for seq, record in self._context_rows)
        self.context_view.set_messages(content, (record for _, record in self._context_rows))
        # Use Qt text positions from the rendered document. Python character
        # offsets differ from QTextCursor offsets after non-BMP characters.
        doc = self.context_view.document()
        match_cursor = None
        target_cursor = None
        block = doc.begin()
        while block.isValid() and (match_cursor is None or target_cursor is None):
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                names = fragment.charFormat().anchorNames()
                if "match" in names:
                    match_cursor = QTextCursor(doc)
                    match_cursor.setPosition(fragment.position())
                    # Qt stores an HTML name anchor on just the first character.
                    match_cursor.setPosition(min(doc.characterCount() - 1, fragment.position() + match_units),
                                             QTextCursor.KeepAnchor)
                if anchor in names:
                    target_cursor = QTextCursor(doc)
                    target_cursor.setPosition(fragment.position())
                it += 1
            block = block.next()
        selections = []
        if match_cursor is not None:
            selected = QTextEdit.ExtraSelection()
            selected.cursor = match_cursor
            selected.format.setBackground(QColor("#ffdc83"))
            selections.append(selected)
        self.context_view.setExtraSelections(selections)
        if target_cursor is not None:
            self.context_view.setTextCursor(target_cursor)
            bar = self.context_view.verticalScrollBar()
            y = self.context_view.cursorRect(target_cursor).center().y()
            bar.setValue(bar.value() + y - self.context_view.viewport().height() // 2)

    def _read_page(self, offset, *, reset=False):
        self.archive_status.hide()
        try:
            current_total = self.history.archive_count
            # New arrivals during a visit are beyond the opening snapshot.
            # Skip them on subsequent queries to retain the same page boundaries.
            total = current_total if reset else min(self._total, current_total)
            last_offset = max(0, (total - 1) // self.PAGE_SIZE * self.PAGE_SIZE)
            offset = max(0, min(offset, last_offset))
            rows = self.history.indexed_archive_page(current_total - total + offset, self.PAGE_SIZE) if total else []
        except (DatabaseError, OSError):
            self.transcript.set_messages("暂时无法读取本地聊天归档。请稍后重新打开。", [])
            self.range_label.clear()
            self.older.setEnabled(False)
            self.newer.setEnabled(False)
            return
        towards_newer = not reset and offset < self._offset
        self._total, self._offset = total, offset
        self.older.setEnabled(offset < last_offset)
        self.newer.setEnabled(offset > 0)
        if not rows:
            self.transcript.set_messages("还没有归档消息。聊天超过 30 条后，更早的消息会出现在这里。", [])
            self.range_label.clear()
            return
        end = total - offset
        self.range_label.setText(f"{end - len(rows) + 1}–{end} / {total} 条")
        self.transcript.set_messages("".join(_message_html(row, seq, offer_continue=True) for seq, row in rows),
                                     (row for _, row in rows))
        self.transcript.moveCursor(QTextCursor.Start if towards_newer else QTextCursor.End)
        if not towards_newer:
            self._scroll_to_end()

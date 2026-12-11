"""The desktop pet's local schedule and annual birthday editor."""
from calendar import monthrange
from datetime import datetime, timedelta

from PySide6.QtCore import QDate, QLocale, QSignalBlocker, Qt, QTime, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDateEdit, QDialog, QFrame, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton,
    QStackedWidget, QTabWidget, QTimeEdit, QVBoxLayout, QWidget,
)
from agenda import MIKU_BIRTHDAY
from settings_widgets import ensure_ui_icons_registered, install_no_wheel_guard


STYLE = """
QDialog#agenda { background: #f5faf7; color: #24443f; }
QFrame#card { background: #ffffff; border: 1px solid #cfe0d8; border-radius: 14px; }
QLabel#agendaTitle { color: #245e54; font-size: 24px; font-weight: 700; }
QLabel#section { color: #2b685b; font-size: 15px; font-weight: 600; }
QLabel#quiet { color: #5f7a71; }
QLabel#birthdayDate { color: #397e6e; font-size: 21px; font-weight: 600; }
QLabel#error { color: #a24342; }
QLabel#notice { color: #397e6e; }
QPlainTextEdit, QDateEdit, QTimeEdit, QSpinBox, QComboBox {
    background: #ffffff; color: #24443f; border: 1px solid #cfe0d8;
    border-radius: 8px; padding: 5px 8px;
}
QPlainTextEdit:focus, QDateEdit:focus, QTimeEdit:focus, QSpinBox:focus, QComboBox:focus { border-color: #589f8b; }
QComboBox, QDateEdit { padding-right: 26px; }
QTimeEdit, QSpinBox { padding-right: 22px; }
QComboBox::drop-down, QDateEdit::drop-down {
    subcontrol-origin: padding; subcontrol-position: top right; width: 22px;
    border: 0; border-left: 1px solid #e1ede6;
    border-top-right-radius: 7px; border-bottom-right-radius: 7px;
    background: #f2f8f5;
}
QComboBox::drop-down:hover, QDateEdit::drop-down:hover { background: #e2f0e8; }
QComboBox::down-arrow, QDateEdit::down-arrow {
    image: url(:/miku_ui/chevron_down.png); width: 10px; height: 10px;
}
QComboBox::down-arrow:disabled, QDateEdit::down-arrow:disabled {
    image: url(:/miku_ui/chevron_down_disabled.png);
}
QComboBox QAbstractItemView {
    background: #ffffff; border: 1px solid #cfe0d8; border-radius: 8px;
    selection-background-color: #dff0e8; selection-color: #1f4d43; outline: 0; padding: 3px;
}
QDateEdit::up-button, QTimeEdit::up-button, QSpinBox::up-button {
    subcontrol-origin: border; subcontrol-position: top right; width: 19px;
    margin: 1px 1px 0px 0px;
    border: 0; border-left: 1px solid #d7e6de; border-bottom: 1px solid #dceae2;
    border-top-right-radius: 7px; background: #edf6f1;
}
QDateEdit::down-button, QTimeEdit::down-button, QSpinBox::down-button {
    subcontrol-origin: border; subcontrol-position: bottom right; width: 19px;
    margin: 0px 1px 1px 0px;
    border: 0; border-left: 1px solid #d7e6de;
    border-bottom-right-radius: 7px; background: #edf6f1;
}
QDateEdit::up-button:hover, QTimeEdit::up-button:hover, QSpinBox::up-button:hover,
QDateEdit::down-button:hover, QTimeEdit::down-button:hover, QSpinBox::down-button:hover {
    background: #dff0e7;
}
QDateEdit::up-arrow, QTimeEdit::up-arrow, QSpinBox::up-arrow {
    image: url(:/miku_ui/chevron_up.png); width: 9px; height: 9px;
}
QTimeEdit::down-arrow, QSpinBox::down-arrow {
    image: url(:/miku_ui/chevron_down.png); width: 9px; height: 9px;
}
QDateEdit::up-arrow:disabled, QTimeEdit::up-arrow:disabled, QSpinBox::up-arrow:disabled {
    image: url(:/miku_ui/chevron_up_disabled.png);
}
QTimeEdit::down-arrow:disabled, QSpinBox::down-arrow:disabled {
    image: url(:/miku_ui/chevron_down_disabled.png);
}
QPushButton { background: #e6f1ea; color: #285649; border: 0; border-radius: 9px; padding: 7px 13px; }
QPushButton:hover { background: #d7e9dd; }
QPushButton#primary { background: #397e6e; color: #ffffff; font-weight: 600; }
QPushButton#primary:hover { background: #2b685b; }
QPushButton:disabled { background: #dbe6df; color: #8ca399; }
QListWidget, QLabel#empty { border: 1px solid #cfe0d8; background: #ffffff; border-radius: 10px; }
QLabel#empty { color: #67837a; padding: 15px; }
QListWidget::item { padding: 7px 10px; border-bottom: 1px solid #edf3ef; }
QListWidget::item:selected { color: #1f4d43; background: #dff0e8; }
QTabWidget::pane { border: 0; }
QTabBar::tab { background: transparent; color: #718c83; padding: 8px 18px; }
QTabBar::tab:selected { border-bottom: 2px solid #397e6e; color: #245e54; font-weight: 600; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px 0; border: 0; }
QScrollBar::handle:vertical { background: #c5dad0; min-height: 28px; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: #9bc0b0; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; border: 0; background: none; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
"""


def label(text, name, wrap=False):
    widget = QLabel(text)
    widget.setObjectName(name)
    widget.setTextFormat(Qt.PlainText)
    widget.setWordWrap(wrap)
    return widget


def card():
    frame = QFrame()
    frame.setObjectName("card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(8)
    return frame, layout


class AgendaEditor(QDialog):
    changed = Signal()
    preview_requested = Signal(str)

    def __init__(self, agenda, now_callable, parent=None):
        super().__init__(parent)
        ensure_ui_icons_registered()
        self.agenda = agenda
        self.now = now_callable
        self.editing_id = None
        self._saved_birthday = object()
        self.setObjectName("agenda")
        from app_paths import app_root
        self.setWindowTitle("Miku · 日程与生日")
        self.setWindowIcon(QIcon(str(app_root() / "assets" / "miku.ico")))
        self.setLocale(QLocale(QLocale.Chinese, QLocale.China))
        self.setStyleSheet(STYLE)
        self.resize(480, 555)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(7)
        layout.addWidget(label("日程与生日", "agendaTitle"))
        self.storage_error = label("", "error", True)
        layout.addWidget(self.storage_error)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._schedule_page(), "我的日程")
        self.tabs.addTab(self._birthday_page(), "生日")
        layout.addWidget(self.tabs, 1)
        self.status = label("", "notice", True)
        self.status.hide()
        layout.addWidget(self.status)
        self.tabs.currentChanged.connect(lambda _: self.status.hide())
        self._new_event()
        self.refresh()
        install_no_wheel_guard(self)

    @staticmethod
    def _button(text, slot, primary=False):
        button = QPushButton(text)
        button.setAutoDefault(False)
        if primary:
            button.setObjectName("primary")
        button.clicked.connect(slot)
        return button

    def _schedule_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(9)
        frame, form = card()
        layout.addWidget(frame)
        top = QHBoxLayout()
        self.form_title = label("新建日程", "section")
        top.addWidget(self.form_title)
        top.addStretch()
        self.preview_event = self._button("预览提醒", lambda: self.preview_requested.emit("event"))
        top.addWidget(self.preview_event)
        form.addLayout(top)
        timing = QHBoxLayout()
        self.date = QDateEdit()
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("yyyy / MM / dd")
        self.date.setAccessibleName("提醒日期")
        self.time = QTimeEdit()
        self.time.setDisplayFormat("HH:mm")
        self.time.setAccessibleName("提醒时间")
        timing.addWidget(label("提醒时间", "quiet"))
        timing.addWidget(self.date, 2)
        timing.addWidget(self.time, 1)
        form.addLayout(timing)
        self.text = QPlainTextEdit()
        self.text.setAccessibleName("事件内容")
        self.text.setPlaceholderText("到时候，要提醒你什么？")
        self.text.setTabChangesFocus(True)
        self.text.setFixedHeight(62)
        form.addWidget(self.text)
        actions = QHBoxLayout()
        actions.addStretch()
        self.cancel_edit = self._button("取消修改", self._new_event)
        actions.addWidget(self.cancel_edit)
        self.save_event = self._button("添加日程", self._save_event, primary=True)
        actions.addWidget(self.save_event)
        form.addLayout(actions)

        lists = QHBoxLayout()
        self.list_filter = QComboBox()
        self.list_filter.setAccessibleName("日程列表")
        self.list_filter.addItems(["待提醒", "已提醒"])
        self.list_filter.currentIndexChanged.connect(self._refresh_list)
        lists.addWidget(self.list_filter)
        lists.addStretch()
        self.edit_button = self._button("编辑", self._edit_selected)
        self.remove_button = self._button("删除", self._remove_selected)
        lists.addWidget(self.edit_button)
        lists.addWidget(self.remove_button)
        layout.addLayout(lists)
        self.list_pages = QStackedWidget()
        self.list = QListWidget()
        self.list.setAccessibleName("日程")
        self.list.setUniformItemSizes(True)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.itemSelectionChanged.connect(self._selection_changed)
        self.list.itemActivated.connect(lambda _: self._edit_selected())
        self.list_pages.addWidget(self.list)
        self.empty = label("", "empty", True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.list_pages.addWidget(self.empty)
        layout.addWidget(self.list_pages, 1)
        return page

    def _birthday_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(12)
        frame, form = card()
        layout.addWidget(frame)
        form.addWidget(label("我的生日", "section"))
        self.birthday_status = label("", "quiet", True)
        form.addWidget(self.birthday_status)
        fields = QHBoxLayout()
        self.month = QComboBox()
        self.month.setAccessibleName("生日月份")
        self.month.addItem("选择月份", 0)
        for month in range(1, 13):
            self.month.addItem(f"{month} 月", month)
        self.day = QComboBox()
        self.day.setAccessibleName("生日日期")
        self.month.currentIndexChanged.connect(self._update_days)
        fields.addWidget(self.month)
        fields.addWidget(self.day)
        fields.addStretch()
        form.addLayout(fields)
        actions = QHBoxLayout()
        self.preview_user = self._button("预览庆生", lambda: self.preview_requested.emit("user_birthday"))
        actions.addWidget(self.preview_user)
        actions.addStretch()
        self.clear_birth = self._button("清除", self._clear_birthday)
        self.save_birth = self._button("保存生日", self._save_birthday, primary=True)
        actions.addWidget(self.clear_birth)
        actions.addWidget(self.save_birth)
        form.addLayout(actions)

        frame, form = card()
        layout.addWidget(frame)
        form.addWidget(label("Miku 的生日", "section"))
        row = QHBoxLayout()
        row.addWidget(label(f"{MIKU_BIRTHDAY[0]} 月 {MIKU_BIRTHDAY[1]} 日", "birthdayDate"))
        row.addStretch()
        self.preview_miku = self._button("预览 Miku 庆生", lambda: self.preview_requested.emit("miku_birthday"))
        row.addWidget(self.preview_miku)
        form.addLayout(row)
        layout.addStretch()
        return page

    def _new_event(self):
        self.editing_id = None
        self.form_title.setText("新建日程")
        self.save_event.setText("添加日程")
        self.cancel_edit.hide()
        self.text.clear()
        self._set_time(self.now().replace(second=0, microsecond=0) + timedelta(minutes=5))

    def _set_time(self, when):
        self.date.setDate(QDate(when.year, when.month, when.day))
        self.time.setTime(QTime(when.hour, when.minute))

    def _time_value(self):
        return datetime.combine(self.date.date().toPython(), self.time.time().toPython()).replace(second=0, microsecond=0)

    def showEvent(self, event):
        if self.editing_id is None and not self.text.toPlainText() and self._time_value() < self.now().replace(second=0, microsecond=0):
            self._new_event()
        super().showEvent(event)

    def _selection_changed(self):
        selected = bool(self.list.selectedItems())
        self.edit_button.setEnabled(selected)
        self.remove_button.setEnabled(selected)

    def _selected(self):
        items = self.list.selectedItems()
        if not items:
            return None
        key = items[0].data(Qt.UserRole)
        return next((event for event in self.agenda.events if event.id == key), None)

    def _refresh_list(self):
        selected = self.list.selectedItems()
        selected_id = selected[0].data(Qt.UserRole) if selected else None
        acknowledged = bool(self.list_filter.currentIndex())
        entries = [event for event in self.agenda.events if event.acknowledged == acknowledged]
        self.list.clear()
        for event in reversed(entries) if acknowledged else entries:
            summary = " ".join(event.text.split())
            item = QListWidgetItem(f"{event.when:%Y/%m/%d  %H:%M}\n{summary}")
            item.setData(Qt.UserRole, event.id)
            item.setToolTip(f"{event.when:%Y/%m/%d  %H:%M}\n{event.text}")
            self.list.addItem(item)
            if event.id == selected_id:
                self.list.setCurrentItem(item)
        self.empty.setText("还没有已提醒的日程。" if acknowledged else "还没有待提醒的日程。")
        self.list_pages.setCurrentWidget(self.list if entries else self.empty)
        self._selection_changed()

    def _edit_selected(self):
        event = self._selected()
        if event is None:
            return
        self.editing_id = event.id
        self._set_time(event.when)
        self.text.setPlainText(event.text)
        self.form_title.setText("编辑日程")
        self.save_event.setText("保存修改")
        self.cancel_edit.show()
        self.status.hide()
        self.text.setFocus()

    def _message(self, text, error=False):
        self.status.setObjectName("error" if error else "notice")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setText(text)
        self.status.show()

    def _commit(self, operation):
        try:
            operation()
        except (OSError, ValueError, KeyError) as exc:
            self._message(str(exc) if isinstance(exc, ValueError) else "写入日程失败，请重新打开日程或检查文件权限。", error=True)
            return False
        self.refresh()
        self.changed.emit()
        return True

    def _save_event(self):
        content = self.text.toPlainText().strip()
        if not content:
            self._message("请填写事件内容。", error=True)
            self.text.setFocus()
            return
        when = self._time_value()
        old = next((e for e in self.agenda.events if e.id == self.editing_id), None)
        unchanged_time = old is not None and old.when == when
        if not unchanged_time and when < self.now().replace(second=0, microsecond=0):
            self._message("请选择当前这一分钟或之后的提醒时间。", error=True)
            self.date.setFocus()
            return
        adding = self.editing_id is None
        if adding:
            saved = self._commit(lambda: self.agenda.add(when, content))
        else:
            saved = self._commit(lambda: self.agenda.update(self.editing_id, when, content))
        if saved:
            keep_history = unchanged_time and old.acknowledged
            self.list_filter.setCurrentIndex(int(keep_history))
            self._new_event()
            self._message("已更新这条已提醒的日程。" if keep_history else
                          f"已{'添加' if adding else '更新'}日程，提醒时间为 {when:%m/%d %H:%M}。")

    def _remove_selected(self):
        event = self._selected()
        if event is None:
            return
        question = QMessageBox(QMessageBox.Question, "删除日程", "删除选中的这条日程？", parent=self)
        question.setTextFormat(Qt.PlainText)
        question.setInformativeText(f"{event.when:%Y/%m/%d  %H:%M}\n{event.text[:100]}")
        delete = question.addButton("删除", QMessageBox.DestructiveRole)
        cancel = question.addButton("保留", QMessageBox.RejectRole)
        question.setDefaultButton(cancel)
        question.exec()
        if question.clickedButton() is delete and self._commit(lambda: self.agenda.remove(event.id)):
            if self.editing_id == event.id:
                self._new_event()
            self._message("已删除日程。")

    def _update_days(self):
        value = self.day.currentData()
        month = self.month.currentData()
        self.day.clear()
        self.day.addItem("选择日期", 0)
        if month:
            for day in range(1, monthrange(2000, month)[1] + 1):
                self.day.addItem(f"{day} 日", day)
        self.day.setEnabled(bool(month))
        self.day.setCurrentIndex(max(0, self.day.findData(value)))

    def _save_birthday(self):
        month, day = self.month.currentData(), self.day.currentData()
        if not month or not day:
            self._message("请选择生日的月份和日期。", error=True)
            return
        if self._commit(lambda: self.agenda.set_birthday(month, day)):
            self._message("已保存你的生日。")

    def _clear_birthday(self):
        if self._commit(self.agenda.clear_birthday):
            self._message("已清除你的生日。")

    def refresh(self):
        load_error = self.agenda.load_error
        self.storage_error.setText(load_error or "")
        self.storage_error.setVisible(bool(load_error))
        self._refresh_list()
        birthday = self.agenda.birthday
        if birthday != self._saved_birthday:
            month, day = birthday or (0, 0)
            with QSignalBlocker(self.month):
                self.month.setCurrentIndex(self.month.findData(month))
            self._update_days()
            self.day.setCurrentIndex(self.day.findData(day))
            self._saved_birthday = birthday
        if birthday == (2, 29):
            self.birthday_status.setText("每年 2 月 29 日庆祝，平年在 2 月 28 日庆祝。")
        elif birthday:
            self.birthday_status.setText(f"每年 {birthday[0]} 月 {birthday[1]} 日庆祝。")
        else:
            self.birthday_status.setText("填写月日后，Miku 会在生日当天为你庆祝。")
        self.clear_birth.setEnabled(birthday is not None)

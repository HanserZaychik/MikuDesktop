"""专注待办闭环：今日 3–5 项轻量勾选待办存储（SQLite）与宣纸淡青待办卡片控件。"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
import sqlite3

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QVBoxLayout,
    QWidget,
)

from settings_widgets import ensure_ui_icons_registered

MAX_DAILY_TODOS = 5
MAX_TODO_LEN = 48
_LIMIT_REACHED_MESSAGE = "今日待办最多保留 5 项，先专注完成眼前的吧♪"

_TODOS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS journal_todos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    text TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    completed_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS journal_todos_day ON journal_todos(day);
"""


def _normalize_day(day: date | datetime | str) -> str:
    """将日期参数规范为 ISO 字符串 YYYY-MM-DD。"""
    if isinstance(day, datetime):
        return day.date().isoformat()
    if isinstance(day, date):
        return day.isoformat()
    if isinstance(day, str):
        raw = day.strip()
        if len(raw) >= 10:
            return date.fromisoformat(raw[:10]).isoformat()
    raise ValueError(f"无效日期格式：{day!r}")


def _clean_todo_text(text: str) -> str:
    return " ".join(str(text or "").split())[:MAX_TODO_LEN].strip()


def ensure_todos_schema(conn: sqlite3.Connection) -> None:
    """在任意 SQLite 连接上幂等创建 journal_todos 表与日期索引。"""
    conn.executescript(_TODOS_SCHEMA_SQL)


def _configure_sqlite(conn: sqlite3.Connection) -> None:
    for stmt in ("PRAGMA journal_mode=WAL", "PRAGMA synchronous=NORMAL", "PRAGMA busy_timeout=5000"):
        try:
            conn.execute(stmt)
        except sqlite3.Error:
            pass


@dataclass(frozen=True)
class TodoItem:
    id: int
    day: str
    text: str
    done: bool
    completed_at: str = ""


class FocusTodoStore:
    """专注弹窗与记忆手账共享的每日待办 SQLite 存储（共用 desktop_memory.sqlite3）。"""

    def __init__(self, data_root: Path | str):
        self.root = Path(data_root)
        self.path = self.root / "desktop_memory.sqlite3"

    @contextmanager
    def _connect(self):
        self.root.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5)) as conn:
            _configure_sqlite(conn)
            ensure_todos_schema(conn)
            with conn:
                yield conn

    def list_for_day(self, day: date | str) -> list[TodoItem]:
        day_iso = _normalize_day(day)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, day, text, done, completed_at FROM journal_todos "
                "WHERE day = ? ORDER BY id ASC",
                (day_iso,),
            ).fetchall()
        return [
            TodoItem(
                id=int(row[0]),
                day=str(row[1]),
                text=str(row[2]),
                done=bool(row[3]),
                completed_at=str(row[4] or ""),
            )
            for row in rows
        ]

    def add_item(self, day: date | str, text: str) -> TodoItem:
        day_iso = _normalize_day(day)
        clean = _clean_todo_text(text)
        if not clean:
            raise ValueError("待办内容不能为空。")
        with self._connect() as conn:
            count_row = conn.execute(
                "SELECT COUNT(*) FROM journal_todos WHERE day = ?",
                (day_iso,),
            ).fetchone()
            current_count = int(count_row[0] or 0) if count_row else 0
            if current_count >= MAX_DAILY_TODOS:
                raise ValueError(_LIMIT_REACHED_MESSAGE)
            cursor = conn.execute(
                "INSERT INTO journal_todos(day, text, done, completed_at) VALUES (?, ?, 0, '')",
                (day_iso, clean),
            )
            item_id = int(cursor.lastrowid)
        return TodoItem(id=item_id, day=day_iso, text=clean, done=False, completed_at="")

    def set_done(self, item_id: int, done: bool, *, now_iso: str = "") -> TodoItem | None:
        target_id = int(item_id)
        done_flag = bool(done)
        stamp = (str(now_iso).strip() or datetime.now().isoformat(timespec="seconds")) if done_flag else ""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, day, text FROM journal_todos WHERE id = ?",
                (target_id,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE journal_todos SET done = ?, completed_at = ? WHERE id = ?",
                (1 if done_flag else 0, stamp, target_id),
            )
        return TodoItem(
            id=int(row[0]),
            day=str(row[1]),
            text=str(row[2]),
            done=done_flag,
            completed_at=stamp,
        )

    def delete_item(self, item_id: int) -> bool:
        target_id = int(item_id)
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM journal_todos WHERE id = ?", (target_id,))
            return cursor.rowcount > 0

    def day_counts(self, start_day: date | str, end_day: date | str) -> dict[str, tuple[int, int]]:
        start_iso = _normalize_day(start_day)
        end_iso = _normalize_day(end_day)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT day, SUM(CASE WHEN done != 0 THEN 1 ELSE 0 END), COUNT(*) "
                "FROM journal_todos WHERE day BETWEEN ? AND ? GROUP BY day",
                (start_iso, end_iso),
            ).fetchall()
        return {str(row[0]): (int(row[1] or 0), int(row[2] or 0)) for row in rows}

    def today_summary(self, day: date | str) -> tuple[int, int]:
        day_iso = _normalize_day(day)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT SUM(CASE WHEN done != 0 THEN 1 ELSE 0 END), COUNT(*) "
                "FROM journal_todos WHERE day = ?",
                (day_iso,),
            ).fetchone()
        if not row:
            return 0, 0
        return int(row[0] or 0), int(row[1] or 0)


class _TodoLineEdit(QLineEdit):
    """拦截回车键仅用于添加待办，避免误触发外层 QDialog 的默认主按钮。"""

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.returnPressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _TodoCheckBox(QCheckBox):
    """保留完整原文 text() 便于读取，同时对超长待办自动右省略以防止撑宽固定对话框。"""

    _MAX_HINT_WIDTH = 246

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumWidth(0)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(min(hint.width(), self._MAX_HINT_WIDTH), max(21, hint.height()))

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return QSize(min(hint.width(), 90), max(21, hint.height()))

    def paintEvent(self, event):
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        text_rect = self.style().subElementRect(QStyle.SE_CheckBoxContents, opt, self)
        avail_w = max(24, text_rect.width())
        opt.text = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, avail_w)
        painter = QPainter(self)
        self.style().drawControl(QStyle.CE_CheckBox, opt, painter, self)


_TODO_SECTION_STYLE = """
QFrame#focusTodoCard {
    background: #ffffff;
    border: 1px solid #d5e6dd;
    border-radius: 12px;
}
QLabel#focusTodoTitle {
    color: #244d43;
    font-size: 12px;
    font-weight: 600;
    background: transparent;
}
QLabel#focusTodoBadge {
    background: #eaf5ef;
    color: #2a6355;
    border: 1px solid #cde3d8;
    border-radius: 9px;
    padding: 1px 8px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#focusTodoHint {
    color: #7e978d;
    font-size: 11px;
    background: transparent;
}
QLineEdit#focusTodoInput {
    background: #f9fcfa;
    border: 1px solid #cfe0d8;
    border-radius: 7px;
    padding: 4px 8px;
    min-width: 0px;
    font-size: 12px;
    color: #24443f;
}
QLineEdit#focusTodoInput:focus {
    background: #ffffff;
    border: 1px solid #589f8b;
}
QLineEdit#focusTodoInput:disabled {
    background: #eff5f2;
    color: #8ca399;
    border-color: #dce7e1;
}
QPushButton#focusTodoAddBtn {
    background: #e6f1ea;
    color: #285649;
    border: 1px solid #cfe0d8;
    border-radius: 7px;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#focusTodoAddBtn:hover {
    background: #d7e9dd;
}
QPushButton#focusTodoAddBtn:disabled {
    background: #edf3ef;
    color: #9bb0a7;
    border-color: #dde8e2;
}
QCheckBox#focusTodoCheck {
    spacing: 7px;
    padding: 1px 0px;
    color: #24443f;
    font-size: 12px;
    background: transparent;
}
QCheckBox#focusTodoCheck[done="true"] {
    text-decoration: line-through;
    color: #7e978d;
}
QCheckBox#focusTodoCheck::indicator {
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1.5px solid #b5cdc2;
    background: #ffffff;
}
QCheckBox#focusTodoCheck::indicator:hover {
    border-color: #397e6e;
    background: #f4fbf7;
}
QCheckBox#focusTodoCheck::indicator:checked {
    background: #397e6e;
    border-color: #397e6e;
    image: url(:/miku_ui/check_white.png);
}
QCheckBox#focusTodoCheck::indicator:checked:hover {
    background: #2f6d5f;
    border-color: #2f6d5f;
}
QCheckBox#focusTodoCheck::indicator:disabled {
    background: #eff5f2;
    border-color: #cfe0d8;
}
QCheckBox#focusTodoCheck::indicator:checked:disabled {
    background: #a8c7bc;
    border-color: #a8c7bc;
    image: url(:/miku_ui/check_white_disabled.png);
}
QPushButton#focusTodoDeleteBtn {
    background: transparent;
    color: #8da59c;
    border: 0;
    border-radius: 6px;
    padding: 0px;
    font-size: 13px;
    font-weight: 600;
}
QPushButton#focusTodoDeleteBtn:hover {
    background: #fdf1ef;
    color: #b45345;
}
"""


class FocusTodoSection(QFrame):
    """专注弹窗嵌入的宣纸淡青圆角待办卡片（今日最多 5 项，支持持久化或内存临时模式）。"""

    todo_completed = Signal(str)
    todos_changed = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        todo_store: FocusTodoStore | None = None,
        day_provider=None,
    ):
        super().__init__(parent)
        ensure_ui_icons_registered()
        self.todo_store = todo_store
        self.day_provider = day_provider or date.today
        self._current_day = self._resolve_day(None)
        self._items: list[TodoItem] = []
        self._checkbox_map: dict[int, QCheckBox] = {}
        self._memory_items: dict[str, list[TodoItem]] = {}
        self._memory_next_id = 1

        self.setObjectName("focusTodoCard")
        self.setStyleSheet(_TODO_SECTION_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 9)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.title_label = QLabel("今日专注小目标")
        self.title_label.setObjectName("focusTodoTitle")
        self.progress_badge = QLabel("已完成 0/0")
        self.progress_badge.setObjectName("focusTodoBadge")
        header.addWidget(self.title_label)
        header.addStretch(1)
        header.addWidget(self.progress_badge)
        root.addLayout(header)

        input_row = QHBoxLayout()
        input_row.setContentsMargins(0, 0, 0, 0)
        input_row.setSpacing(6)
        self.input = _TodoLineEdit(self)
        self.input.setObjectName("focusTodoInput")
        self.input.setMaxLength(MAX_TODO_LEN)
        self.input.setPlaceholderText("写下今日小目标（最多 5 项），回车添加…")
        self.input.setAccessibleName("添加今日专注小目标")
        self.input.returnPressed.connect(self.add_from_input)
        self.add_button = QPushButton("添加", self)
        self.add_button.setObjectName("focusTodoAddBtn")
        self.add_button.setAutoDefault(False)
        self.add_button.setDefault(False)
        self.add_button.setAccessibleName("添加待办")
        self.add_button.clicked.connect(self.add_from_input)
        input_row.addWidget(self.input, 1)
        input_row.addWidget(self.add_button)
        root.addLayout(input_row)

        self.limit_hint = QLabel(_LIMIT_REACHED_MESSAGE, self)
        self.limit_hint.setObjectName("focusTodoHint")
        self.limit_hint.hide()
        root.addWidget(self.limit_hint)

        self.list_container = QWidget(self)
        self.list_container.setStyleSheet("background: transparent;")
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(2)
        root.addWidget(self.list_container)

        self.empty_label = QLabel("写下今天最想推进的 3–5 件小事吧♪", self)
        self.empty_label.setObjectName("focusTodoHint")
        root.addWidget(self.empty_label)

        self.reload_day()

    def _resolve_day(self, day) -> str:
        if day is not None:
            return _normalize_day(day)
        provided = self.day_provider()
        return _normalize_day(provided)

    def _load_day_items(self, day_iso: str) -> list[TodoItem]:
        if self.todo_store is not None:
            return self.todo_store.list_for_day(day_iso)
        return list(self._memory_items.get(day_iso, ()))

    def _store_add(self, day_iso: str, text: str) -> TodoItem:
        if self.todo_store is not None:
            return self.todo_store.add_item(day_iso, text)
        clean = _clean_todo_text(text)
        if not clean:
            raise ValueError("待办内容不能为空。")
        bucket = self._memory_items.setdefault(day_iso, [])
        if len(bucket) >= MAX_DAILY_TODOS:
            raise ValueError(_LIMIT_REACHED_MESSAGE)
        item = TodoItem(id=self._memory_next_id, day=day_iso, text=clean, done=False, completed_at="")
        self._memory_next_id += 1
        bucket.append(item)
        return item

    def _store_set_done(self, item_id: int, done: bool) -> TodoItem | None:
        if self.todo_store is not None:
            return self.todo_store.set_done(item_id, done)
        stamp = datetime.now().isoformat(timespec="seconds") if done else ""
        for bucket in self._memory_items.values():
            for idx, item in enumerate(bucket):
                if item.id == item_id:
                    updated = TodoItem(
                        id=item.id,
                        day=item.day,
                        text=item.text,
                        done=bool(done),
                        completed_at=stamp,
                    )
                    bucket[idx] = updated
                    return updated
        return None

    def _store_delete(self, item_id: int) -> bool:
        if self.todo_store is not None:
            return self.todo_store.delete_item(item_id)
        for bucket in self._memory_items.values():
            for idx, item in enumerate(bucket):
                if item.id == item_id:
                    del bucket[idx]
                    return True
        return False

    def items(self) -> list[TodoItem]:
        return list(self._items)

    def checkboxes(self) -> list[QCheckBox]:
        return [self._checkbox_map[item.id] for item in self._items if item.id in self._checkbox_map]

    def _clear_rows(self) -> None:
        self._checkbox_map.clear()
        while self.list_layout.count():
            child = self.list_layout.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    @staticmethod
    def _apply_checkbox_done_style(checkbox: QCheckBox, done: bool) -> None:
        checkbox.setProperty("done", bool(done))
        font = checkbox.font()
        font.setStrikeOut(bool(done))
        checkbox.setFont(font)
        style = checkbox.style()
        if style is not None:
            style.unpolish(checkbox)
            style.polish(checkbox)

    def _sync_chrome(self) -> None:
        total = len(self._items)
        done_count = sum(1 for item in self._items if item.done)
        self.progress_badge.setText(f"已完成 {done_count}/{total}")
        at_limit = total >= MAX_DAILY_TODOS
        self.input.setEnabled(not at_limit)
        self.add_button.setEnabled(not at_limit)
        self.limit_hint.setVisible(at_limit)
        self.list_container.setVisible(total > 0)
        self.empty_label.setVisible(total == 0)

    def reload_day(self, day=None) -> list[TodoItem]:
        """重新加载指定日（默认今日）待办并刷新 UI。"""
        self._current_day = self._resolve_day(day)
        try:
            self._items = self._load_day_items(self._current_day)
        except (OSError, sqlite3.Error):
            self._items = []
        self._clear_rows()

        for item in self._items:
            row_widget = QWidget(self.list_container)
            row_widget.setStyleSheet("background: transparent;")
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(4)

            cb = _TodoCheckBox(item.text, row_widget)
            cb.setObjectName("focusTodoCheck")
            cb.setChecked(item.done)
            cb.setToolTip(item.text)
            cb.setAccessibleName(f"专注小目标：{item.text}")
            self._apply_checkbox_done_style(cb, item.done)
            cb.toggled.connect(lambda checked, tid=item.id: self._on_item_toggled(tid, checked))

            del_btn = QPushButton("×", row_widget)
            del_btn.setObjectName("focusTodoDeleteBtn")
            del_btn.setFixedSize(20, 20)
            del_btn.setAutoDefault(False)
            del_btn.setDefault(False)
            del_btn.setToolTip("删除这项待办")
            del_btn.setAccessibleName(f"删除待办：{item.text}")
            del_btn.clicked.connect(lambda _=False, tid=item.id: self._on_item_deleted(tid))

            row_layout.addWidget(cb, 1)
            row_layout.addWidget(del_btn, 0, Qt.AlignVCenter)
            self.list_layout.addWidget(row_widget)
            self._checkbox_map[item.id] = cb

        self._sync_chrome()
        return self.items()

    def add_from_input(self) -> TodoItem | None:
        raw = self.input.text()
        clean = _clean_todo_text(raw)
        if not clean:
            return None
        try:
            created = self._store_add(self._current_day, clean)
        except (ValueError, OSError, sqlite3.Error) as exc:
            if isinstance(exc, ValueError) and str(exc):
                self.limit_hint.setText(str(exc))
                self.limit_hint.show()
            return None
        self.input.clear()
        self.limit_hint.setText(_LIMIT_REACHED_MESSAGE)
        self.reload_day(self._current_day)
        self.todos_changed.emit()
        return created

    def _on_item_toggled(self, item_id: int, checked: bool) -> None:
        previous = next((it for it in self._items if it.id == item_id), None)
        if previous is None:
            return
        was_done = previous.done
        try:
            updated = self._store_set_done(item_id, checked)
        except (OSError, sqlite3.Error):
            updated = None
        if updated is None:
            self.reload_day(self._current_day)
            return
        self._items = [updated if it.id == item_id else it for it in self._items]
        cb = self._checkbox_map.get(item_id)
        if cb is not None:
            self._apply_checkbox_done_style(cb, updated.done)
        self._sync_chrome()
        self.todos_changed.emit()
        if (not was_done) and updated.done:
            self.todo_completed.emit(updated.text)

    def _on_item_deleted(self, item_id: int) -> None:
        try:
            deleted = self._store_delete(item_id)
        except (OSError, sqlite3.Error):
            deleted = False
        if deleted:
            self.reload_day(self._current_day)
            self.todos_changed.emit()

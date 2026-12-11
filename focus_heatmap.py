"""记忆手账青竹色调月度专注热力图：纯标准库只读 SQLite 聚合 + 自绘 5 阶黛竹青月历矩阵。"""
from __future__ import annotations

import calendar
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path
import sqlite3

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from miku_core.runtime_log import log_exception_throttled

HEATMAP_LEVEL_COLORS = ("#EDF3EF", "#C9E7DC", "#8CCDB8", "#4AA389", "#1E6B58")
_WEEKDAY_LABELS = ("一", "二", "三", "四", "五", "六", "日")


def focus_level_for_minutes(minutes: int) -> int:
    """将当日累计专注分钟数映射到 0..4 五阶黛竹青热力等级。"""
    try:
        mins = int(minutes or 0)
    except (TypeError, ValueError):
        mins = 0
    if mins <= 0:
        return 0
    if mins < 25:
        return 1
    if mins < 60:
        return 2
    if mins < 120:
        return 3
    return 4


@dataclass(frozen=True)
class DayFocusCell:
    day: date
    minutes: int = 0
    rounds: int = 0
    todos_done: int = 0


def query_month_focus_heatmap(db_path: Path | str, year: int, month: int) -> dict[str, DayFocusCell]:
    """只读聚合指定年月的专注分钟/轮数与已完成待办数；表缺失或库不存在时返回空字典。"""
    y = int(year)
    m = int(month)
    if not 1 <= m <= 12:
        return {}
    path = Path(db_path)
    if not path.is_file():
        return {}

    _, last_dom = calendar.monthrange(y, m)
    start_iso = date(y, m, 1).isoformat()
    end_iso = date(y, m, last_dom).isoformat()

    focus_by_day: dict[str, tuple[int, int]] = {}
    todos_by_day: dict[str, int] = {}

    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
            try:
                conn.execute("PRAGMA busy_timeout=5000")
            except sqlite3.Error:
                pass
            tables = {
                str(row[0])
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "journal_focus" in tables:
                for day_iso, mins, rounds in conn.execute(
                    "SELECT day, COALESCE(SUM(minutes), 0), COUNT(*) "
                    "FROM journal_focus WHERE day BETWEEN ? AND ? GROUP BY day",
                    (start_iso, end_iso),
                ).fetchall():
                    focus_by_day[str(day_iso)] = (int(mins or 0), int(rounds or 0))
            if "journal_todos" in tables:
                for day_iso, done_cnt in conn.execute(
                    "SELECT day, SUM(CASE WHEN done != 0 THEN 1 ELSE 0 END) "
                    "FROM journal_todos WHERE day BETWEEN ? AND ? GROUP BY day",
                    (start_iso, end_iso),
                ).fetchall():
                    cnt = int(done_cnt or 0)
                    if cnt > 0:
                        todos_by_day[str(day_iso)] = cnt
    except (OSError, sqlite3.Error, ValueError):
        return {}

    result: dict[str, DayFocusCell] = {}
    for day_iso in sorted(set(focus_by_day) | set(todos_by_day)):
        try:
            day_obj = date.fromisoformat(day_iso[:10])
        except ValueError:
            continue
        mins, rounds = focus_by_day.get(day_iso, (0, 0))
        todos_done = todos_by_day.get(day_iso, 0)
        if mins > 0 or rounds > 0 or todos_done > 0:
            result[day_obj.isoformat()] = DayFocusCell(
                day=day_obj,
                minutes=mins,
                rounds=rounds,
                todos_done=todos_done,
            )
    return result


class _HeatmapGridCanvas(QWidget):
    """自绘 7 列月历热力格子画布，支持精准 hover 定位与当天深青描边。"""

    def __init__(self, owner: "FocusHeatmapWidget"):
        super().__init__(owner)
        self._owner = owner
        self._cell_rects: list[tuple[QRectF, str]] = []
        self._hovered_day: str = ""
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(74)
        self.setMinimumWidth(0)

    def _compute_cells(self) -> list[tuple[QRectF, str, int, bool]]:
        year, month = self._owner.year, self._owner.month
        first_wd, num_days = calendar.monthrange(year, month)  # 0=Mon..6=Sun
        weeks = (first_wd + num_days + 6) // 7
        weeks = max(4, min(6, weeks))

        w = max(140, self.width())
        h = max(60, self.height())
        header_h = 12.0
        gap_x = 4.0
        gap_y = 2.0 if weeks >= 6 else 3.0
        avail_h = max(24.0, h - header_h - 2.0)
        cell_h = max(7.0, min(11.0, (avail_h - gap_y * (weeks - 1)) / weeks))
        cell_w = max(14.0, min(42.0, (w - gap_x * 6.0 - 2.0) / 7.0))
        grid_w = cell_w * 7.0 + gap_x * 6.0
        origin_x = max(1.0, (w - grid_w) * 0.5)
        grid_h = cell_h * weeks + gap_y * (weeks - 1)
        origin_y = header_h + max(0.0, (avail_h - grid_h) * 0.5)

        today_iso = self._owner._today_iso()
        out: list[tuple[QRectF, str, int, bool]] = []
        for dom in range(1, num_days + 1):
            slot = first_wd + (dom - 1)
            row, col = divmod(slot, 7)
            x = origin_x + col * (cell_w + gap_x)
            y = origin_y + row * (cell_h + gap_y)
            day_iso = date(year, month, dom).isoformat()
            out.append((QRectF(x, y, cell_w, cell_h), day_iso, dom, day_iso == today_iso))
        return out

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        entries = self._compute_cells()
        self._cell_rects = [(rect, day_iso) for rect, day_iso, _, _ in entries]

        # 顶部周一至周日紧凑表头，与列严格居中对齐
        w = max(140, self.width())
        gap_x = 4.0
        cell_w = max(14.0, min(42.0, (w - gap_x * 6.0 - 2.0) / 7.0))
        grid_w = cell_w * 7.0 + gap_x * 6.0
        origin_x = max(1.0, (w - grid_w) * 0.5)

        hdr_font = QFont(self.font())
        hdr_font.setPixelSize(9)
        painter.setFont(hdr_font)
        painter.setPen(QColor("#78968b"))
        for col, label in enumerate(_WEEKDAY_LABELS):
            hx = origin_x + col * (cell_w + gap_x)
            painter.drawText(QRectF(hx, 0.0, cell_w, 11.0), Qt.AlignCenter, label)

        cells_map = self._owner.cells
        for rect, day_iso, _dom, is_today in entries:
            cell = cells_map.get(day_iso)
            level = focus_level_for_minutes(cell.minutes if cell is not None else 0)
            fill = QColor(HEATMAP_LEVEL_COLORS[level])

            painter.setPen(Qt.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, 3.0, 3.0)

            # 当日未有番茄钟但完成了待办时，在右下角点一枚细巧青竹微点以示记录
            if cell is not None and cell.minutes <= 0 and cell.todos_done > 0:
                painter.setBrush(QColor("#4AA389"))
                dot_r = 1.8
                painter.drawEllipse(QPointF(rect.center().x(), rect.center().y()), dot_r, dot_r)

            if is_today:
                border_color = QColor("#12473a") if level >= 4 else QColor("#1E6B58")
                painter.setPen(QPen(border_color, 1.4))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(rect.adjusted(0.6, 0.6, -0.6, -0.6), 2.8, 2.8)
            elif day_iso == self._hovered_day:
                painter.setPen(QPen(QColor("#5b9987"), 1.0))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 2.8, 2.8)

        painter.end()

    def hit_day_at(self, pos: QPointF) -> str:
        if not self._cell_rects:
            self._cell_rects = [(rect, day_iso) for rect, day_iso, _, _ in self._compute_cells()]
        for rect, day_iso in self._cell_rects:
            if rect.contains(pos):
                return day_iso
        return ""

    def mouseMoveEvent(self, event):
        pos = event.position()
        hit = self.hit_day_at(pos)
        if hit != self._hovered_day:
            self._hovered_day = hit
            self.update()
        if hit:
            tip = self._owner.cell_tooltip_for(hit)
            QToolTip.showText(event.globalPosition().toPoint(), tip, self)
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hovered_day:
            self._hovered_day = ""
            self.update()
        QToolTip.hideText()
        super().leaveEvent(event)


_HEATMAP_STYLE = """
QFrame#focusHeatmapCard {
    background: #f8fcfa;
    border: 1px solid #d9eae1;
    border-radius: 11px;
}
QLabel#heatmapTitle {
    color: #245247;
    font-size: 12px;
    font-weight: 600;
    background: transparent;
}
QLabel#heatmapSummary {
    color: #5b7c71;
    font-size: 10.5px;
    background: transparent;
}
QLabel#heatmapLegendText {
    color: #78968b;
    font-size: 10px;
    background: transparent;
}
QPushButton#heatmapNavBtn {
    background: #eaf4ef;
    color: #2c6456;
    border: 1px solid #d1e4da;
    border-radius: 6px;
    padding: 0px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#heatmapNavBtn:hover {
    background: #d9ece2;
}
"""


class FocusHeatmapWidget(QFrame):
    """青竹色调月度专注热力图卡片：标题/切月 + 自绘 7 列月历矩阵 + 5 阶图例。"""

    month_changed = Signal(int, int)

    def __init__(self, parent: QWidget | None = None, *, today_provider=None):
        super().__init__(parent)
        self.today_provider = today_provider or date.today
        today = self._today_date()
        self.year = today.year
        self.month = today.month
        self.cells: dict[str, DayFocusCell] = {}

        self.setObjectName("focusHeatmapCard")
        self.setStyleSheet(_HEATMAP_STYLE)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumWidth(0)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 6, 10, 6)
        root.setSpacing(3)

        # 顶部紧凑标题栏
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(5)
        self.prev_button = QPushButton("‹", self)
        self.prev_button.setObjectName("heatmapNavBtn")
        self.prev_button.setFixedSize(20, 20)
        self.prev_button.setToolTip("上个月")
        self.prev_button.setAccessibleName("上个月")
        self.prev_button.clicked.connect(lambda: self.step_month(-1))

        self.title_label = QLabel(self)
        self.title_label.setObjectName("heatmapTitle")

        self.next_button = QPushButton("›", self)
        self.next_button.setObjectName("heatmapNavBtn")
        self.next_button.setFixedSize(20, 20)
        self.next_button.setToolTip("下个月")
        self.next_button.setAccessibleName("下个月")
        self.next_button.clicked.connect(lambda: self.step_month(1))

        self.summary_label = QLabel(self)
        self.summary_label.setObjectName("heatmapSummary")
        self.summary_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.summary_label.setMinimumWidth(0)

        top.addWidget(self.prev_button)
        top.addWidget(self.title_label)
        top.addWidget(self.next_button)
        top.addStretch(1)
        root.addLayout(top)

        # 中间月历热力网格
        self.grid = _HeatmapGridCanvas(self)
        root.addWidget(self.grid)

        # 底部左侧当月汇总 + 右侧紧凑 5 阶图例，既视觉均衡又确保 450px 最小窗零水平溢出
        legend = QHBoxLayout()
        legend.setContentsMargins(0, 0, 0, 0)
        legend.setSpacing(3)
        legend.addWidget(self.summary_label, 1)
        less_lbl = QLabel("少", self)
        less_lbl.setObjectName("heatmapLegendText")
        legend.addWidget(less_lbl)
        self._legend_swatches: list[QLabel] = []
        for idx, color in enumerate(HEATMAP_LEVEL_COLORS):
            swatch = QLabel(self)
            swatch.setFixedSize(9, 9)
            swatch.setStyleSheet(
                f"background: {color}; border: 1px solid #d7e5dd; border-radius: 2px;"
                if idx == 0
                else f"background: {color}; border: 0; border-radius: 2px;"
            )
            legend.addWidget(swatch)
            self._legend_swatches.append(swatch)
        more_lbl = QLabel("多", self)
        more_lbl.setObjectName("heatmapLegendText")
        legend.addWidget(more_lbl)
        root.addLayout(legend)

        self._refresh_labels()

    def _today_date(self) -> date:
        try:
            val = self.today_provider()
            if isinstance(val, date):
                return val
        except Exception as exc:
            log_exception_throttled("focus_heatmap", "today_provider", exc, context="获取专注热力图本地日期失败")
        return date.today()

    def _today_iso(self) -> str:
        return self._today_date().isoformat()

    def _refresh_labels(self) -> None:
        self.title_label.setText(f"{self.year}年{self.month}月 专注热力图")
        total_minutes = sum(int(c.minutes) for c in self.cells.values())
        total_todos = sum(int(c.todos_done) for c in self.cells.values())
        self.summary_label.setText(f"累计 {total_minutes} 分钟 · {total_todos} 项待办")

    def set_month_data(self, year: int, month: int, cells: dict[str, DayFocusCell]) -> None:
        self.year = int(year)
        self.month = int(month)
        self.cells = dict(cells or {})
        self._refresh_labels()
        self.grid.update()

    def step_month(self, delta: int) -> tuple[int, int]:
        step = int(delta)
        total_months = self.year * 12 + (self.month - 1) + step
        new_year, zero_month = divmod(total_months, 12)
        self.year = new_year
        self.month = zero_month + 1
        self.cells = {}
        self._refresh_labels()
        self.grid.update()
        self.month_changed.emit(self.year, self.month)
        return self.year, self.month

    def cell_tooltip_for(self, day_iso: str) -> str:
        key = str(day_iso or "").strip()[:10]
        cell = self.cells.get(key)
        if cell is None or (cell.minutes <= 0 and cell.rounds <= 0 and cell.todos_done <= 0):
            return f"{key} · 暂无专注记录"
        return f"{key} · 专注 {cell.minutes} 分钟（{cell.rounds} 轮）· 完成 {cell.todos_done} 项待办"

"""设置面板与独立对话框共享的基础控件与事件守卫工具。

包含：
- ensure_ui_icons_registered(): 幂等注册纯内存 Qt 控件箭头与复选框对勾资源（:/miku_ui/chevron_*.png、:/miku_ui/check_white*.png）
- NoWheelEventFilter / install_no_wheel_guard(): 防止鼠标滚轮在滚动页面时误改下拉框/数值框/滑块
- _AutoHeightLabel: 基于独立 QTextDocument 单向测量高度的自动换行标签（零自反馈高度泄漏）
- ElidedComboBox: 窄宽下自动右侧平滑省略（…）并按需补全悬浮全文提示的下拉框
"""
from __future__ import annotations

import math
import sys
import struct

from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QEvent,
    QIODevice,
    QObject,
    QPointF,
    Qt,
    qRegisterResourceData,
)
from PySide6.QtGui import QColor, QImage, QPainter, QPalette, QPen, Qt as QtGuiQt, QTextDocument, QTextOption
from PySide6.QtWidgets import (
    QAbstractSlider,
    QAbstractSpinBox,
    QComboBox,
    QLabel,
    QScrollBar,
    QSizePolicy,
    QStyle,
    QStyleOptionComboBox,
    QStylePainter,
    QWidget,
)

_UI_ICON_RCC_REFS = None


def _qt_resource_hash(name: str) -> int:
    h = 0
    for ch in name:
        h = ((h << 4) + ord(ch)) & 0xFFFFFFFF
        g = h & 0xF0000000
        if g:
            h ^= (g >> 23)
        h &= ~g & 0xFFFFFFFF
    return h


def _render_chevron_png(direction: str, color: str) -> bytes:
    """绘制 2x 抗锯齿青绿折线箭头 PNG 字节，供 QComboBox/QSpinBox/QDateEdit/QTimeEdit QSS 引用。"""
    img = QImage(20, 20, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), 2.1, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    painter.setPen(pen)
    if direction == "down":
        painter.drawPolyline([QPointF(5.0, 7.6), QPointF(10.0, 12.6), QPointF(15.0, 7.6)])
    else:
        painter.drawPolyline([QPointF(5.0, 12.4), QPointF(10.0, 7.4), QPointF(15.0, 12.4)])
    painter.end()
    raw = QByteArray()
    buf = QBuffer(raw)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(raw)


def _render_check_png(color: str) -> bytes:
    """绘制 24×24 抗锯齿白色对勾 PNG 字节，供全局 QCheckBox::indicator:checked QSS 引用。"""
    img = QImage(24, 24, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    painter.setPen(pen)
    painter.drawPolyline([QPointF(5.4, 12.6), QPointF(10.0, 17.2), QPointF(18.6, 7.6)])
    painter.end()
    raw = QByteArray()
    buf = QBuffer(raw)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(raw)


def _build_rcc_v1(prefix: str, files: dict[str, bytes]) -> tuple[bytes, bytes, bytes]:
    items = sorted(files.items(), key=lambda kv: _qt_resource_hash(kv[0]))
    names_buf = bytearray()

    def _add_name(text: str) -> int:
        offset = len(names_buf)
        names_buf.extend(struct.pack(">HI", len(text), _qt_resource_hash(text)))
        names_buf.extend(text.encode("utf-16-be"))
        return offset

    prefix_off = _add_name(prefix)
    file_name_offs = [_add_name(name) for name, _ in items]
    data_buf = bytearray()
    file_data_offs = []
    for _, payload in items:
        file_data_offs.append(len(data_buf))
        data_buf.extend(struct.pack(">I", len(payload)))
        data_buf.extend(payload)

    tree = bytearray()
    tree.extend(struct.pack(">IHII", 0, 2, 1, 1))
    tree.extend(struct.pack(">IHII", prefix_off, 2, len(items), 2))
    for name_off, data_off in zip(file_name_offs, file_data_offs):
        tree.extend(struct.pack(">IHHHI", name_off, 0, 0, 1, data_off))
    return bytes(tree), bytes(names_buf), bytes(data_buf)


def ensure_ui_icons_registered() -> bool:
    """幂等注册纯内存 Qt 控件图标资源（:/miku_ui/chevron_*.png 与 check_white*.png），锚定至 sys 防重载悬垂指针。"""
    global _UI_ICON_RCC_REFS
    anchored = getattr(sys, "_miku_ui_icon_rcc_refs", None)
    if anchored is not None:
        _UI_ICON_RCC_REFS = anchored
        return True
    if _UI_ICON_RCC_REFS is not None:
        setattr(sys, "_miku_ui_icon_rcc_refs", _UI_ICON_RCC_REFS)
        return True
    files = {
        "chevron_down.png": _render_chevron_png("down", "#487e70"),
        "chevron_up.png": _render_chevron_png("up", "#487e70"),
        "chevron_down_disabled.png": _render_chevron_png("down", "#a3b9b0"),
        "chevron_up_disabled.png": _render_chevron_png("up", "#a3b9b0"),
        "check_white.png": _render_check_png("#ffffff"),
        "check_white_disabled.png": _render_check_png("#eef5f2"),
    }
    tree, names, data = _build_rcc_v1("miku_ui", files)
    if qRegisterResourceData(1, tree, names, data):
        _UI_ICON_RCC_REFS = (tree, names, data)
        setattr(sys, "_miku_ui_icon_rcc_refs", _UI_ICON_RCC_REFS)
        return True
    return False


def _is_no_wheel_target(widget: object) -> bool:
    """判断控件是否属于需要防滚轮误改的输入控件（排除 QScrollBar 以免影响滚动条本身）。"""
    if isinstance(widget, (QAbstractSpinBox, QComboBox)):
        return True
    if isinstance(widget, QAbstractSlider) and not isinstance(widget, QScrollBar):
        return True
    return False


class NoWheelEventFilter(QObject):
    """拦截滑块、数值/日期时间微调框与未展开下拉框的滚轮事件，让滚轮自然冒泡给外层滚动区。"""

    def guard_widget(self, widget: QWidget) -> None:
        if _is_no_wheel_target(widget) and not widget.property("_miku_no_wheel_guarded"):
            widget.setProperty("_miku_no_wheel_guarded", True)
            widget.installEventFilter(self)

    def guard_tree(self, root: QWidget) -> None:
        self.guard_widget(root)
        for child in root.findChildren(QWidget):
            self.guard_widget(child)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        etype = event.type()
        if etype == QEvent.Wheel and _is_no_wheel_target(watched):
            if isinstance(watched, QComboBox):
                view = watched.view()
                if view is not None and view.isVisible():
                    # 下拉列表已展开时放行滚轮，便于在列表内滚动选项
                    return False
            event.ignore()
            return True
        if etype in (QEvent.ChildAdded, QEvent.ChildPolished):
            child = event.child()
            if isinstance(child, QWidget):
                self.guard_tree(child)
        return False


def install_no_wheel_guard(root: QWidget) -> NoWheelEventFilter:
    """幂等挂载滚轮防误改守卫：覆盖 root 下所有既有与后续新增的目标输入控件。"""
    existing = getattr(root, "_miku_no_wheel_filter", None)
    if isinstance(existing, NoWheelEventFilter):
        existing.guard_tree(root)
        return existing
    guard = NoWheelEventFilter(root)
    setattr(root, "_miku_no_wheel_filter", guard)
    if not root.property("_miku_no_wheel_root_watched"):
        root.setProperty("_miku_no_wheel_root_watched", True)
        root.installEventFilter(guard)
    guard.guard_tree(root)
    return guard


class _AutoHeightLabel(QLabel):
    """基于独立 QTextDocument 单向测量的自动换行 QLabel，杜绝 heightForWidth 自反馈增高泄漏。"""

    _MIN_LAYOUT_WIDTH = 80

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setWordWrap(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.setMinimumWidth(0)
        self._updating_height = False

    def _measure_height_for_width(self, width: int) -> int:
        raw = self.text() or ""
        if not raw.strip():
            return 0
        self.ensurePolished()
        margins = self.contentsMargins()
        frame = self.frameWidth() * 2
        extra_margin = max(0, self.margin()) * 2
        avail_w = max(40, int(width) - margins.left() - margins.right() - frame - extra_margin)

        doc = QTextDocument()
        doc.setDefaultFont(self.font())
        doc.setDocumentMargin(0.0)
        text_option = doc.defaultTextOption()
        text_option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        doc.setDefaultTextOption(text_option)

        fmt = self.textFormat()
        might_be_rich = getattr(QtGuiQt, "mightBeRichText", None)
        if fmt == Qt.RichText or (fmt == Qt.AutoText and callable(might_be_rich) and might_be_rich(raw)):
            doc.setHtml(raw)
        else:
            doc.setPlainText(raw)

        doc.setTextWidth(float(avail_w))
        doc_h = math.ceil(doc.size().height())
        return doc_h + margins.top() + margins.bottom() + frame + extra_margin + 2

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        raw = self.text() or ""
        if not raw.strip():
            return 0
        if width <= 0:
            return 0
        return self._measure_height_for_width(width)

    def _sync_min_height(self) -> None:
        if self._updating_height:
            return
        self._updating_height = True
        try:
            raw = self.text() or ""
            w = self.width()
            if not raw.strip() or w < self._MIN_LAYOUT_WIDTH:
                # 文本为空或尚未获得合理布局宽度时绝不锁死窄高
                if self.minimumHeight() != 0:
                    self.setMinimumHeight(0)
                    self.updateGeometry()
                return
            target = self._measure_height_for_width(w)
            if target != self.minimumHeight():
                self.setMinimumHeight(target)
                self.updateGeometry()
        finally:
            self._updating_height = False

    def setText(self, text) -> None:
        super().setText("" if text is None else str(text))
        self._sync_min_height()

    def clear(self) -> None:
        super().clear()
        self._sync_min_height()

    def setTextFormat(self, fmt: Qt.TextFormat) -> None:
        super().setTextFormat(fmt)
        self._sync_min_height()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._sync_min_height()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_min_height()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._sync_min_height()


class ElidedComboBox(QComboBox):
    """在窄宽度下自动对当前选项执行右侧平滑省略（…）并按需补全悬浮全文提示的下拉框。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._custom_tooltip: str = ""
        self._auto_tooltip_text: str = ""
        self._auto_tooltip_active: bool = False
        self._setting_auto_tooltip: bool = False
        self._last_elided_text: str = ""
        self.currentIndexChanged.connect(self._refresh_elided_tooltip)
        self.currentTextChanged.connect(self._refresh_elided_tooltip)

    def setToolTip(self, tip: str) -> None:
        if not self._setting_auto_tooltip:
            self._custom_tooltip = str(tip or "")
            self._auto_tooltip_active = False
            self._auto_tooltip_text = ""
        super().setToolTip(tip)

    def _set_auto_tooltip(self, tip: str) -> None:
        self._setting_auto_tooltip = True
        try:
            super().setToolTip(tip)
        finally:
            self._setting_auto_tooltip = False
        self._auto_tooltip_active = bool(tip)
        self._auto_tooltip_text = tip

    def _compute_elided(self, opt: QStyleOptionComboBox | None = None) -> tuple[str, str, int]:
        if opt is None:
            opt = QStyleOptionComboBox()
            self.initStyleOption(opt)
        full_text = opt.currentText or ""
        edit_rect = self.style().subControlRect(
            QStyle.CC_ComboBox, opt, QStyle.SC_ComboBoxEditField, self
        )
        avail_w = edit_rect.width() - 2
        if not opt.currentIcon.isNull():
            icon_w = opt.iconSize.width()
            if icon_w <= 0:
                icon_w = self.style().pixelMetric(QStyle.PM_SmallIconSize, opt, self)
            avail_w -= icon_w + 4
        if avail_w <= 0:
            return full_text, ("" if self.width() > 0 else full_text), max(0, avail_w)
        elided = self.fontMetrics().elidedText(full_text, Qt.ElideRight, avail_w)
        return full_text, elided, avail_w

    def elided_text(self) -> str:
        """返回当前尺寸下实际绘制的（可能已右省略的）文本，不改变 currentText() 原文。"""
        self.ensurePolished()
        full_text, elided, avail_w = self._compute_elided()
        return elided if avail_w > 0 else full_text

    def _sync_auto_tooltip(self, full_text: str, is_elided: bool) -> None:
        current_tip = self.toolTip()
        has_custom = bool(self._custom_tooltip) or (
            bool(current_tip) and current_tip != self._auto_tooltip_text
        )
        if has_custom:
            return
        if is_elided and full_text:
            if current_tip != full_text or not self._auto_tooltip_active:
                self._set_auto_tooltip(full_text)
        elif self._auto_tooltip_active:
            self._set_auto_tooltip("")

    def _refresh_elided_tooltip(self, *_) -> None:
        if self.isEditable() or self.width() <= 0:
            return
        self.ensurePolished()
        full_text, elided, avail_w = self._compute_elided()
        if avail_w <= 0:
            return
        self._last_elided_text = elided
        self._sync_auto_tooltip(full_text, elided != full_text)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh_elided_tooltip()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._refresh_elided_tooltip()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._refresh_elided_tooltip()

    def paintEvent(self, event) -> None:
        painter = QStylePainter(self)
        painter.setPen(self.palette().color(QPalette.Text))
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        painter.drawComplexControl(QStyle.CC_ComboBox, opt)
        if not self.isEditable():
            full_text, elided, avail_w = self._compute_elided(opt)
            if avail_w >= 0:
                opt.currentText = elided
                self._last_elided_text = elided
                if avail_w > 0:
                    self._sync_auto_tooltip(full_text, elided != full_text)
        painter.drawControl(QStyle.CE_ComboBoxLabel, opt)
